"""Выбор отдельного оттиска из сохранённого набора через общий диалог штампов."""
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest

from app.core import stamp_sets, stamps
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.ui.stamp_library import StampPickerDialog
from e2e_lib import app, shot, wait_until


@pytest.fixture
def library(win):
    images = [to_png_bytes(Image.new("RGB", (36, 16), c)) for c in ("red", "green", "blue")]
    originals = [stamps.save_stamp(f"Источник {n}", png) for n, png in enumerate(images)]
    stamps.save_stamp("Обычный штамп", images[0])
    rect = NRect(.1, .2, .4, .5)
    placements = [stamps.StampPlacement(page, rect, png) for page, png in zip((2, 0, 1), images)]
    saved = stamp_sets.save_set("Образец", placements, ("Логотип", "Отметка", "Логотип"),
                                {i: (200, 320) for i in range(3)})
    for stamp in originals:
        stamps.remove_stamp(stamp.id)
    selected = []
    picker = StampPickerDialog(win, lambda png, name: selected.append((png, name)))
    return picker, selected, saved, images


def open_set_items(picker):
    picker.open()
    picker.activateWindow()
    assert wait_until(app, picker.isVisible, timeout=3)
    picker.sources.setCurrentWidget(picker.set_items)
    return picker.set_items.list


def test_keeps_layer_order_and_loads_only_confirmed_item(library, monkeypatch):
    picker, selected, saved, images = library
    before = stamp_sets.load_set(saved.id)
    loads = []
    original_load = stamp_sets.load_set

    def observe_load(set_id, **kwargs):
        indices = kwargs.get("indices")
        if indices is not None:
            kwargs["indices"] = tuple(indices)
        loads.append((set_id, kwargs.get("expected_revision"), kwargs.get("indices")))
        return original_load(set_id, **kwargs)

    monkeypatch.setattr(stamp_sets, "load_set", observe_load)
    for method in ("enter", "double-click"):
        choices = open_set_items(picker)
        picker.resize(460, 430)
        assert choices.count() == 3
        assert all(name in choices.item(i).text() for i, name in enumerate(before.names))
        choices.setCurrentRow(0)
        choices.setCurrentRow(1)
        choices.setCurrentRow(2)
        button = picker.choose_button
        assert wait_until(app, lambda: picker.rect().contains(QRect(button.mapTo(picker, QPoint()), button.size())),
                          timeout=3)
        shot(picker, "stamp-picker-set-items")
        assert len(loads) == len(selected)
        if method == "enter":
            choices.setFocus()
            assert wait_until(app, choices.hasFocus, timeout=3)
            QTest.keyClick(choices, Qt.Key_Return)
        else:
            point = choices.visualItemRect(choices.currentItem()).center()
            QTest.mouseClick(choices.viewport(), Qt.LeftButton, pos=point)
            QTest.mouseDClick(choices.viewport(), Qt.LeftButton, pos=point)
        assert wait_until(app, lambda: not picker.isVisible(), timeout=3)
        assert selected[-1] == (images[2], "Логотип")
    assert selected == [(images[2], "Логотип")] * 2
    assert loads == [(saved.id, saved.revision, (2,))] * 2
    assert original_load(saved.id) == before


def test_cancel_and_switch_back_to_individual_stamps(library):
    picker, selected, _, images = library
    stamp_sets.save_set("Проверка", [stamps.StampPlacement(0, NRect(.4, .4, .6, .6), images[1])],
                        ["Для проверки"], {0: (200, 320)})
    choices = open_set_items(picker)
    sets = picker.set_items.sets
    assert sets.count() == 2
    sets.setCurrentIndex(sets.findText("Проверка", Qt.MatchContains))
    assert choices.count() == 1 and "Для проверки" in choices.item(0).text()
    QTest.keyClick(picker, Qt.Key_Escape)
    assert not picker.isVisible() and selected == []
    open_set_items(picker)
    picker.sources.setCurrentWidget(picker.library)
    assert picker.library.current_stamp().name == "Обычный штамп"
    assert picker.choose_button.isEnabled()
    picker.choose_button.click()
    assert selected == [(images[0], "Обычный штамп")] and not picker.isVisible()


def test_search_previews_only_requested_stamp_and_clears_old_image(library, monkeypatch):
    picker, selected, _, images = library
    places = [stamps.StampPlacement(0, NRect(.1, .2, .4, .5), images[i % 3]) for i in range(9)]
    stamp_sets.save_set("Справочник", places, [f"Оттиск {i}" for i in range(9)], {0: (200, 320)})
    checked = []
    check_png = stamps._check_png

    def observe_check(png):
        checked.append(png)
        return check_png(png)

    monkeypatch.setattr(stamps, "_check_png", observe_check)
    choices = open_set_items(picker)
    panel = picker.set_items
    panel.sets.setCurrentIndex(panel.sets.findText("Справочник", Qt.MatchContains))
    panel.search.setText("ОТТИСК 8")
    assert choices.currentRow() == 8 and checked == []
    panel.btn_preview.click()
    assert panel.preview.isVisible() and panel.preview.image.pixelColor(4, 4).getRgb()[:3] == (0, 0, 255)
    assert checked == [images[2]] and selected == []
    panel.search.setText("несуществующий")
    assert choices.currentRow() == -1 and not panel.preview.isVisible()
    assert not panel.btn_preview.isEnabled() and not picker.choose_button.isEnabled()
    picker.reject()


@pytest.mark.parametrize("removed", [False, True], ids=["changed", "deleted"])
def test_stale_item_requires_new_selection(library, removed):
    picker, selected, saved, images = library
    choices = open_set_items(picker)
    choices.setCurrentRow(2)
    if removed:
        stamp_sets.remove_set(saved.id, expected_revision=saved.revision)
    else:
        stamp_sets.update_set(saved.id, saved.name, [stamps.StampPlacement(0, NRect(.1, .1, .3, .3), images[1])],
                              ["Новая версия"], {0: (200, 320)}, expected_revision=saved.revision)
    picker.choose_button.click()
    assert picker.isVisible() and selected == []
    assert picker.set_items.message.isVisible() and picker.set_items.message.text().strip()
    if removed:
        assert choices.count() == 0 and not picker.choose_button.isEnabled()
        picker.reject()
    else:
        assert choices.count() == 1 and "Новая версия" in choices.item(0).text()
        choices.setCurrentRow(0)
        picker.choose_button.click()
        assert selected == [(images[1], "Новая версия")]
