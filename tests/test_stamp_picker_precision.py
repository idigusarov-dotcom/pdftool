import os
from pathlib import Path
import subprocess
import sys
import unicodedata

import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog, QMessageBox

from app.core import stamp_sets, stamps
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.ui.stamp_library import StampPickerDialog
from app.ui.tab_stamps import StampsTab
from e2e_lib import app


def picture(index):
    color = (19 * index, 200 - 13 * index, 100 + 11 * index)
    image = Image.new("RGBA", (18, 12), color + (255,))
    image.putpixel((0, 0), (0, 0, 0, 0))
    return to_png_bytes(image), color


def library():
    rect = NRect(.1, .2, .4, .45)
    placements = [stamps.StampPlacement(0, rect, picture(i)[0]) for i in range(9)]
    names = ["Синий штамп" if i in (2, 7) else f"Знак {i}" for i in range(9)]
    saved = stamp_sets.save_set("Ящик", placements, names, {0: (300, 180)})
    stamp_sets.save_set("Альбом", placements[:1], ["Другой набор"], {0: (300, 180)})
    return saved


def reopen_and_export(folder):
    from app.main import setup_app

    setup_app(app)
    tab = StampsTab()
    tab.show()
    assert tab.open(str(folder / "Бланк.pdf"))
    picker = tab.library_dialog
    panel = picker.set_items
    query = unicodedata.normalize("NFD", "СИНИЙ")
    for slot, position in enumerate((7, 2, 7, 7)):
        tab.btn_library.click()
        picker.sources.setCurrentWidget(panel)
        if slot == 0:
            assert [panel.sets.itemText(i) for i in range(2)] == ["Альбом", "Ящик"]
            panel.sets.setCurrentIndex(1)
            panel.search.setText(query)
        else:
            assert panel.search.text() == query
        # Строка в отсортированном представлении может отличаться от исходной позиции слоя.
        panel.list.sortItems(Qt.DescendingOrder)
        visible = [panel.list.item(i) for i in range(panel.list.count()) if not panel.list.item(i).isHidden()]
        assert len(visible) == 2 and len({item.text() for item in visible}) == 2
        panel.list.setCurrentItem(next(item for item in visible if item.text().endswith(f"слой {position + 1}")))
        panel.btn_preview.click()
        image = panel.preview.image
        assert image.pixelColor(4, 4).getRgb()[:3] == picture(position)[1]
        assert image.pixelColor(0, 0).alpha() == 0
        picker.choose_button.click()
        assert not picker.isVisible()
        left = .04 + slot * .24
        tab.view.set_nrect(NRect(left, .2, left + .18, .5), tab.view.box.pixmap)
        tab.btn_place.click()
    placements, names = tab.get_state()
    assert names == ("Синий штамп",) * 4
    assert [item.png for item in placements] == [picture(i)[0] for i in (7, 2, 7, 7)]
    assert tab.save(str(folder / "Заполнено.pdf"))
    tab.close_document()
    tab.close()


def test_repeat_matching_layers_after_restart_keep_names_and_pixels(win, tmp_path):
    saved = library()
    before = stamp_sets.load_set(saved.id)
    with pymupdf.open() as pdf:
        pdf.new_page(width=300, height=180)
        pdf.save(tmp_path / "Бланк.pdf")
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(root), str(root / "qa"), env.get("PYTHONPATH"))))
    subprocess.run([sys.executable, __file__, str(tmp_path)], cwd=root, env=env, check=True, timeout=60)
    assert stamp_sets.load_set(saved.id) == before
    with pymupdf.open(tmp_path / "Заполнено.pdf") as pdf:
        rendered = pdf[0].get_pixmap()
        for n, index in enumerate((7, 2, 7, 7)):
            assert rendered.pixel(40 + n * 72, 65) == picture(index)[1]


def test_edit_and_delete_in_another_window_require_explicit_reselection(win, monkeypatch):
    saved = library()
    choices = []
    picker = StampPickerDialog(win, lambda png, name: choices.append((png, name)))
    picker.open()
    panel = picker.set_items
    picker.sources.setCurrentWidget(panel)
    panel.sets.setCurrentIndex(panel.sets.findText(saved.name))
    panel.list.setCurrentRow(7)
    tab = win.stamps
    tab.open_sets()
    manager = tab.sets_dialog
    manager.refresh(saved.id)
    manager.btn_edit.click()
    editor = manager.editor
    editor.list.setCurrentRow(7)
    editor.btn_up.click()
    editor.name.setText("00 — переименован")
    editor.btn_save.click()
    manager.btn_close.click()

    picker.choose_button.click()
    assert picker.isVisible() and choices == []
    assert panel.sets.currentText() == "00 — переименован" and panel.sets.currentIndex() == 0
    assert not picker.choose_button.isEnabled() and not panel.btn_preview.isEnabled()
    picker.choose_button.click()
    assert not choices
    panel.list.setCurrentRow(6)
    picker.choose_button.click()
    assert choices == [(picture(7)[0], "Синий штамп")]

    picker.open()
    tab.open_sets()
    manager.refresh(saved.id)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    manager.action_delete.trigger()
    manager.btn_close.click()
    picker.choose_button.click()
    assert not picker.choose_button.isEnabled() and panel.sets.currentIndex() == -1
    assert panel.sets.isEnabled() and len(choices) == 1
    panel.sets.setCurrentIndex(0)
    picker.choose_button.click()
    assert choices[-1] == (picture(0)[0], "Другой набор")


@pytest.mark.parametrize("reopen", [False, True], ids=["already-open", "reopened"])
def test_individual_stamp_uses_confirmed_current_name_and_never_its_neighbor(win, monkeypatch, reopen):
    correct = stamps.save_stamp("Средний", picture(1)[0])
    neighbor = stamps.save_stamp("Якорь", picture(5)[0])
    choices = []
    picker = StampPickerDialog(win, lambda png, name: choices.append((png, name)))
    second = StampPickerDialog(win, lambda *_: None)
    picker.open()
    assert picker.library.current_stamp().id == correct.id
    if reopen:
        picker.reject()
    second.open()
    monkeypatch.setattr(QInputDialog, "getText", lambda *args: ("Яркий", True))
    second.library.rename()
    second.reject()
    if reopen:
        picker.open()
    picker.choose_button.click()
    assert picker.isVisible() and not picker.choose_button.isEnabled() and not choices
    picker.library.list.setCurrentItem(picker.library.list.findItems("Яркий", Qt.MatchExactly)[0])
    picker.choose_button.click()
    assert choices == [(picture(1)[0], "Яркий")]

    picker.open()
    if reopen:
        picker.reject()
    second.open()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    second.library.remove()
    second.reject()
    if reopen:
        picker.open()
    picker.choose_button.click()
    assert picker.isVisible() and not picker.choose_button.isEnabled()
    assert picker.library.current_stamp() is None and len(choices) == 1
    picker.library.list.setCurrentRow(0)
    assert picker.library.current_stamp().id == neighbor.id
    picker.choose_button.click()
    assert choices[-1] == (picture(5)[0], "Якорь")


def test_choosing_another_set_refreshes_its_stale_menu_entry(win):
    saved = library()
    choices = []
    picker = StampPickerDialog(win, lambda png, name: choices.append((png, name)))
    picker.open()
    panel = picker.set_items
    picker.sources.setCurrentWidget(panel)
    stamp_sets.rename_set(saved.id, "Бланки", expected_revision=saved.revision)
    panel.sets.setCurrentIndex(panel.sets.findText("Ящик"))
    assert panel.sets.currentText() == "Бланки" and panel.list.count() == 9
    assert not picker.choose_button.isEnabled() and not choices
    panel.list.setCurrentRow(3)
    picker.choose_button.click()
    assert choices == [(picture(3)[0], "Знак 3")]


if __name__ == "__main__":
    reopen_and_export(Path(sys.argv[1]))
