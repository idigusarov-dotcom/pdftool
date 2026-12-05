"""Набор расстановки штампов на экране «Штампы»."""
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QInputDialog, QMessageBox, QStyle, QStyleOptionComboBox

from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from e2e_lib import app, shot, wait_until


def document(path, count):
    with pymupdf.open() as pdf:
        for number in range(count):
            page = pdf.new_page(width=240, height=320)
            page.insert_text((20, 32), f"Form {number + 1}")
        pdf.save(path)
    return str(path)


def place(tab, name, color, page, rect):
    tab.spin.setValue(page)
    tab.choose_stamp(to_png_bytes(Image.new("RGBA", (40, 20), color)), name)
    tab.view.set_nrect(rect, tab.view.box.pixmap)
    tab.btn_place.click()


def open_sets(tab):
    tab.btn_sets.click()
    dialog = tab.sets_dialog
    assert wait_until(app, dialog.isVisible, timeout=3)
    return dialog


@pytest.fixture
def layout_set(win, tmp_path, monkeypatch):
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(document(tmp_path / "Бланк.pdf", 4))
    place(tab, "Логотип", "#007267", 2, NRect(.1, .2, .4, .3))
    place(tab, "Проверено", "#8230a3", 4, NRect(.45, .6, .75, .7))
    before = tab.get_state()
    dialog = open_sets(tab)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("", False))
    dialog.btn_save.click()
    assert dialog.list.count() == 0
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Комплект для отчёта", True))
    dialog.btn_save.click()
    assert dialog.isVisible() and dialog.current_set().name == "Комплект для отчёта"
    assert dialog.list.count() == 1 and tab.get_state() == before
    dialog.btn_close.click()
    monkeypatch.setattr("app.ui.tab_stamps.confirm_discard", lambda *args: True)
    return tab


def test_shift_set_preserves_gaps_layers_and_single_undo(layout_set, tmp_path):
    tab = layout_set
    saved_layout = [(pl.rect, pl.png) for pl in tab.placements]
    assert tab.open(document(tmp_path / "Отчёт.pdf", 5))
    place(tab, "Свой штамп", "#da7041", 3, NRect(.2, .2, .5, .3))
    before = tab.get_state()
    undo_index = tab.undo_stack.index()
    dialog = open_sets(tab)
    assert dialog.start_page.value() == 2
    dialog.start_page.setValue(3)
    assert dialog.btn_apply.isEnabled()
    dialog.btn_apply.click()
    assert not dialog.isVisible()
    placements, names = tab.get_state()
    assert names == ("Свой штамп", "Логотип", "Проверено")
    assert [pl.page for pl in placements] == [2, 2, 4]
    assert [(pl.rect, pl.png) for pl in placements[1:]] == saved_layout
    assert placements[0] == before[0][0]
    assert tab.undo_stack.index() == undo_index + 1
    tab.btn_undo.click()
    assert tab.get_state() == before
    tab.btn_redo.click()
    assert tab.get_state() == (placements, names)


def test_short_document_and_pending_preview_preserve_work(layout_set, tmp_path, monkeypatch):
    tab = layout_set
    assert tab.open(document(tmp_path / "Три страницы.pdf", 3))
    dialog = open_sets(tab)
    assert dialog.start_page.value() == 1 and dialog.btn_apply.isEnabled()
    dialog.btn_close.click()

    assert tab.open(document(tmp_path / "Короткий.pdf", 2))
    place(tab, "Текущий", "#369c81", 1, NRect(.1, .1, .45, .23))
    before = tab.get_state()
    dialog = open_sets(tab)
    assert not dialog.btn_apply.isEnabled() and dialog.detail.text().strip()
    dialog.btn_apply.click()
    assert tab.get_state() == before
    dialog.btn_close.click()

    assert tab.open(document(tmp_path / "Достаточно страниц.pdf", 4))
    place(tab, "Текущий", "#369c81", 1, NRect(.1, .1, .45, .23))
    before = tab.get_state()
    tab.choose_stamp(to_png_bytes(Image.new("RGBA", (20, 20), "#708ab3")), "Примерка")
    dialog = open_sets(tab)
    assert not dialog.btn_apply.isEnabled() and not dialog.btn_save.isEnabled()
    assert dialog.detail.text().strip()
    dialog.btn_close.click()
    assert tab.has_pending and tab.get_state() == before
    tab.btn_remove.click()
    dialog = open_sets(tab)
    assert dialog.btn_apply.isEnabled() and dialog.btn_save.isEnabled()
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.No)
    dialog.action_delete.trigger()
    assert dialog.list.count() == 1 and dialog.btn_apply.isEnabled()
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.Yes)
    dialog.action_delete.trigger()
    assert dialog.list.count() == 0 and not dialog.btn_apply.isEnabled()
    assert tab.get_state() == before
    dialog.btn_close.click()


def test_save_error_can_be_corrected_and_library_browsed_without_document(layout_set, monkeypatch):
    tab = layout_set
    before = tab.get_state()
    dialog = open_sets(tab)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("КОМПЛЕКТ ДЛЯ ОТЧЁТА", True))
    dialog.btn_save.click()
    assert dialog.message.isVisible() and "название" in dialog.message.text()
    assert dialog.list.count() == 1 and tab.get_state() == before
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Второй комплект", True))
    dialog.btn_save.click()
    assert dialog.list.count() == 2 and dialog.current_set().name == "Второй комплект"
    dialog.btn_close.click()

    tab.close_document()
    dialog = open_sets(tab)
    assert dialog.list.count() == 2 and "PDF" in dialog.detail.text()
    assert dialog.btn_more.isEnabled() and dialog.action_delete.isEnabled()
    assert not dialog.btn_save.isEnabled() and not dialog.btn_apply.isEnabled()
    dialog.btn_close.click()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_stamp_set_controls_fit_small_window(win, layout_set, theme):
    tab = layout_set
    win.set_theme_mode(theme)
    win.resize(460, 430)
    tab.header.show_offer(len(tab.tour_steps()))
    page = win.tabs.widget(win.tabs.currentIndex()).viewport()

    def bounds(viewport, widget):
        return QRect(widget.mapTo(viewport, QPoint()), widget.size())

    def inside(viewport, widget):
        return widget.isVisible() and viewport.rect().contains(bounds(viewport, widget))

    assert wait_until(app, lambda: inside(page, tab.btn_sets) and inside(page, tab.btn_save), timeout=3)
    shot(win, "stamp-set-workspace-" + theme)
    body = tab.work_scroll.widget()
    assert wait_until(app, lambda: bounds(body, tab.view).bottom() < bounds(body, tab.spin).top(), timeout=3)
    assert inside(tab.header.offer, tab.header.offer_show) and inside(tab.header.offer, tab.header.offer_skip)
    text = tab.header.offer_text
    assert text.height() >= text.heightForWidth(text.width())
    selector = QStyleOptionComboBox()
    tab.list.initStyleOption(selector)
    field = tab.list.style().subControlRect(QStyle.CC_ComboBox, selector, QStyle.SC_ComboBoxEditField, tab.list)
    assert tab.list.fontMetrics().horizontalAdvance(tab.list.currentText()) <= field.width()
    dialog = open_sets(tab)
    dialog.resize(440, 350)
    controls = (dialog.list, dialog.start_page, dialog.btn_apply, dialog.btn_save, dialog.btn_more, dialog.btn_close)
    assert wait_until(app, lambda: all(inside(dialog, widget) for widget in controls), timeout=3)
    assert dialog.width() <= 460 and dialog.height() <= 430
    assert dialog.btn_apply.isEnabled()
    shot(dialog, "stamp-set-dialog-" + theme)
    dialog.btn_close.click()
