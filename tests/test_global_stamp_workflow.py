"""Вырезка из донора попадает в обычный экспорт уже изменённого документа."""
import pymupdf
from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QInputDialog

from app.core import stamps
from app.core.pdfutil import NRect
from app.ui import stamp_output
from e2e_lib import app, blue_mask, render, wait_until


def test_cut_ink_and_stamp_reordered_rotated_pages_through_main_window(win, tmp_path, monkeypatch):
    source, target, out = (tmp_path / name for name in ("Знак.pdf", "Приложения.pdf", "Готово.pdf"))
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=200, height=200)
        for box in ((90, 60, 110, 140), (60, 90, 140, 110)):
            page.draw_rect(box, color=None, fill=(0, 0, 1))
        pdf.save(source)
    with pymupdf.open() as pdf:
        for name in ("One", "Two", "Three"):
            pdf.new_page(width=240, height=180).insert_text((10, 15), name)
        pdf.save(target)
    originals = (source.read_bytes(), target.read_bytes())

    win.show_screen(win.fragment)
    fragment = win.fragment
    fragment.open_src(str(source))
    fragment.cb_mode.setCurrentIndex(fragment.cb_mode.findData("blue"))
    view = fragment.view_src
    app.processEvents()
    extent = view.page_item.boundingRect()
    start = view.mapFromScene(.22 * extent.width(), .22 * extent.height())
    end = view.mapFromScene(.78 * extent.width(), .78 * extent.height())
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=start)
    QTest.mouseMove(view.viewport(), end)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=end)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Синий знак", True))
    assert fragment.btn_stamp.isEnabled()
    fragment.btn_stamp.click()
    assert [s.name for s in stamps.list_stamps()] == ["Синий знак"], win.toasts_seen

    pages = win.pages
    win.show_screen(pages)
    pages.open(str(target))
    assert pages.grid.model().moveRow(QModelIndex(), 1, QModelIndex(), 0)
    pages.grid.setCurrentRow(0)
    pages.btn_rot.click()
    current_layout = pages.state()
    assert current_layout[0] == [1, 0, 2] and current_layout[1][1] == 90
    history = pages.undo_stack.index()

    win.btn_stamps.click()
    picker = win.stamp_picker
    assert wait_until(app, picker.isVisible, timeout=3) and picker.library.current_stamp().name == "Синий знак"
    QTest.keyClick(picker, Qt.Key_Escape)
    assert not picker.isVisible() and win.current() is pages and win.stamp_placement is None

    win.btn_stamps.click()
    picker.choose_button.click()
    dialog = win.stamp_placement
    assert dialog is not None and wait_until(app, dialog.isVisible, timeout=3)
    tab = dialog.tab
    assert win.current() is pages and tab.repeat.isChecked() and not dialog.btn_apply.isEnabled()
    assert tab.doc[0].rotation == 90 and tab.doc[0].get_text().strip() == "Two"
    for number, rect in ((1, NRect(.1, .2, .4, .5)), (2, NRect(.4, .55, .7, .85))):
        tab.spin.setValue(number)
        tab.view.set_nrect(rect, tab.view.box.pixmap)
        tab.btn_place.click()
    assert dialog.btn_apply.isEnabled() and dialog.btn_export.isEnabled()
    dialog.btn_apply.click()
    assert win.current() is pages and win.stamp_placement is None and pages.state() == current_layout
    assert pages.undo_stack.index() == history + 1 and stamp_output.count_for_screen(pages) == 2
    win.undo()
    assert pages.state() == current_layout and stamp_output.count_for_screen(pages) == 0
    win.redo()
    assert stamp_output.count_for_screen(pages) == 2

    # Повторный вход через меню восстанавливает обе копии. Отмена локального удаления оставляет обе в PDF.
    edit, = [a for a in win.btn_stamps.menu().actions() if a.text() == "Расстановка в документе…"]
    edit.trigger()
    dialog = win.stamp_placement
    assert dialog is not None and len(dialog.tab.placements) == 2
    dialog.tab.list.activated.emit(1)
    dialog.tab.btn_remove.click()
    assert len(dialog.tab.placements) == 1
    dialog.btn_cancel.click()
    assert win.current() is pages and win.stamp_placement is None
    assert stamp_output.count_for_screen(pages) == 2 and pages.undo_stack.index() == history + 1

    monkeypatch.setattr("app.ui.tab_pages.ask_save", lambda *args: str(out))
    pages.btn_save.click()
    with pymupdf.open(out) as pdf:
        assert [p.get_text().strip() for p in pdf] == ["Two", "One", "Three"]
        assert [p.rotation for p in pdf] == [90, 0, 0]
        for number, (x, y) in enumerate(((45, 84), (132, 126))):
            mask = blue_mask(render(pdf, number))
            assert mask[y, x] and mask[y, x + 12] and mask[y + 12, x]
            assert not mask[y + 12, x + 12]
        assert not blue_mask(render(pdf, 2)).any()
    assert originals == (source.read_bytes(), target.read_bytes())
