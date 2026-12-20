"""Перенос между двумя PDF через основные элементы главного окна."""
import io
from dataclasses import astuple

import pymupdf as pdf
import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QMessageBox

from app.core.pdfutil import NRect
from app.core.stamps import StampPlacement
from app.ui import stamp_output, stamp_target
from e2e_lib import app, wait_until


def _document(path, count, marked, color, size):
    with pdf.open() as doc:
        for i in range(count):
            page = doc.new_page(width=size[0], height=size[1])
            page.insert_text((20, 25), f"{path.stem} / {i + 1}")
            area = NRect(.08, .15, .32, .35).to_points(page.rect)
            page.draw_rect(area, fill=color if i + 1 == marked else (0, 0, 0), color=None)
        doc.save(path)
    return str(path)


def _select_and_move(tab, x, y):
    def point(view, fx, fy):
        area = view.sceneRect()
        return view.mapFromScene(area.width() * fx, area.height() * fy)

    tab.page_tabs.setCurrentIndex(0)
    src, dst = tab.view_src, tab.view_dst
    QTest.qWait(30)
    first, last = point(src, .12, .18), point(src, .28, .32)
    QTest.mousePress(src.viewport(), Qt.LeftButton, pos=first)
    QTest.mouseMove(src.viewport(), last)
    QTest.mouseRelease(src.viewport(), Qt.LeftButton, pos=last)
    assert wait_until(app, lambda: dst.box is not None, timeout=4)
    tab.page_tabs.setCurrentIndex(1)
    QTest.qWait(30)
    QTest.mouseClick(dst.viewport(), Qt.LeftButton, pos=point(dst, x, y))
    placement = tab.current_placement()
    rect = placement.dst_rect
    assert ((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2) == pytest.approx((x, y), abs=.01)
    return placement


def _check_copy(original, saved, marked, area, color):
    with pdf.open(original) as before, pdf.open(saved) as after:
        assert len(after) == len(before)
        for i, page in enumerate(after):
            assert page.rect == before[i].rect and page.get_text() == before[i].get_text()
            pixmap = page.get_pixmap()
            if i + 1 != marked:
                assert pixmap.samples == before[i].get_pixmap().samples
                continue
            x0, y0, x1, y1 = area.to_pixels(pixmap.width, pixmap.height)
            assert pixmap.pixel(x0 + 3, y0 + 3) == pixmap.pixel(x1 - 3, y1 - 3) == color
            assert pixmap.pixel(x0 - 3, y0 + 3) == pixmap.pixel(x1 + 3, y1 - 3) == (255, 255, 255)


def _check_selection(actual, expected):
    assert (actual.src_path, actual.src_page, actual.dst_page) == (expected.src_path, expected.src_page, expected.dst_page)
    for rect, previous in ((actual.src_rect, expected.src_rect), (actual.dst_rect, expected.dst_rect)):
        assert astuple(rect) == pytest.approx(astuple(previous), abs=1e-12)


def test_two_way_transfer_in_main_window(win, tmp_path, monkeypatch):
    a = _document(tmp_path / "A.pdf", 3, 2, (1, 0, 0), (360, 480))
    b = _document(tmp_path / "B.pdf", 4, 4, (0, 0, 1), (400, 340))
    originals = [(p, p.read_bytes()) for p in tmp_path.glob("*.pdf")]
    out_a, out_b = str(tmp_path / "copy-A.pdf"), str(tmp_path / "copy-B.pdf")
    sources, targets = iter([a, b]), iter([a, b, out_b, out_a])
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (next(sources), "PDF (*.pdf)"))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (next(targets), "PDF (*.pdf)"))

    tab = win.fragment
    assert win.nav["fragment"].isVisible() and not win.more_tools.isChecked()
    QTest.mouseClick(win.nav["fragment"], Qt.LeftButton)
    assert win.current() is tab and not win.more_tools.isChecked()
    QTest.mouseClick(tab.dz_src, Qt.LeftButton)
    assert not tab.btn_swap.isEnabled()
    QTest.mouseClick(tab.dz_dst, Qt.LeftButton)
    assert tab.btn_swap.isVisible() and tab.btn_swap.isEnabled()
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("none"))
    tab.sp_src.setValue(2)
    tab.sp_dst.setValue(3)
    forward = _select_and_move(tab, .73, .68)
    tab.view_src.zoom_in()
    zoom = tab.view_src.transform().m11()
    tab.r_sel.setChecked(True)
    tab.ed_pages.setText("3")
    QTest.mouseClick(tab.btn_swap, Qt.LeftButton)
    assert (tab.src_path, tab.dst_path) == (b, a)
    assert (tab.sp_src.value(), tab.sp_dst.value()) == (3, 2)
    assert tab.r_cur.isChecked() and tab.ed_pages.text() == ""
    assert tab.current_placement() is None and not win.btn_undo.isEnabled() and tab.is_dirty()
    tab.sp_src.setValue(4)
    tab.sp_dst.setValue(1)
    reverse = _select_and_move(tab, .58, .77)
    tab.tools_scroll.ensureWidgetVisible(tab.btn_place)
    QTest.mouseClick(tab.btn_place, Qt.LeftButton)
    assert tab.placed == [reverse]
    QTest.mouseClick(win.nav["pages"], Qt.LeftButton)
    QTest.mouseClick(win.nav["fragment"], Qt.LeftButton)
    QTest.mouseClick(tab.btn_swap, Qt.LeftButton)
    assert (tab.src_path, tab.dst_path) == (a, b)
    _check_selection(tab.current_placement(), forward)
    assert not tab.placed
    assert tab.r_sel.isChecked() and tab.ed_pages.text() == "3"
    assert tab.view_src.transform().m11() == pytest.approx(zoom)
    for path in (a, b):
        QTest.mouseClick(tab.btn_save, Qt.LeftButton)
        assert "поверх исходного" in win.toasts_seen[-1][1], path
    QTest.mouseClick(tab.btn_save, Qt.LeftButton)
    assert tab.btn_review.isEnabled() and tab.is_dirty()  # Правки в A ещё не выгружены.
    _check_copy(b, out_b, 3, forward.dst_rect, (255, 0, 0))
    QTest.mouseClick(tab.btn_swap, Qt.LeftButton)
    assert not tab.btn_review.isEnabled() and tab.placed == [reverse]
    assert (tab.sp_src.value(), tab.sp_dst.value()) == (4, 1)
    QTest.mouseClick(win.btn_undo, Qt.LeftButton)
    assert not tab.placed
    _check_selection(tab.current_placement(), reverse)
    QTest.mouseClick(tab.btn_redo, Qt.LeftButton)
    assert tab.placed == [reverse]
    QTest.mouseClick(tab.btn_save, Qt.LeftButton)
    _check_copy(a, out_a, 1, reverse.dst_rect, (0, 0, 255))
    assert not tab.is_dirty()
    QTest.mouseClick(tab.btn_swap, Qt.LeftButton)
    assert tab._last_export[0] == out_b
    _check_selection(tab.current_placement(), forward)
    assert all(p.read_bytes() == data for p, data in originals)


def test_swap_keeps_stamp_history_and_protects_unsaved_direction(win, tmp_path, monkeypatch):
    paths = [_document(tmp_path / name, 2, 1, (0, 0, 1), (200, 200)) for name in ("A.pdf", "B.pdf", "C.pdf")]
    tab = win.fragment
    win.show_screen(tab)
    win.open_files(paths[:2])
    png = io.BytesIO()
    Image.new("RGBA", (12, 12), "red").save(png, "PNG")
    stamp = StampPlacement(1, NRect(.3, .7, .4, .8), png.getvalue())
    stamp_output.accept(tab, stamp_target.for_screen(tab), (stamp,), ("Штамп",))
    tab.btn_swap.click()
    assert not stamp_output.has_stamp_output(tab)
    assert not tab.undo_stack.canUndo() and tab.is_dirty()
    assert "несохранённые" in tab.dz_src.s.text()

    questions = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(
        lambda _parent, _title, text, *_: questions.append(text) or QMessageBox.No))
    assert not win.close() and "Вырезать и перенести" in questions[0]
    tab.open_src(paths[2])
    tab.open_dst(paths[2])
    assert (tab.src_path, tab.dst_path) == (paths[1], paths[0])
    tab.btn_swap.click()
    assert stamp_output.placements_for_screen(tab) == (stamp,)
    tab.undo_stack.undo()
    assert not stamp_output.has_stamp_output(tab) and not tab.is_dirty()
    tab.btn_swap.click()
    tab.btn_swap.click()
    tab.undo_stack.redo()
    assert stamp_output.placements_for_screen(tab) == (stamp,)
    tab.btn_swap.click()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *_: QMessageBox.Yes))
    tab.open_dst(paths[2])
    assert "несохранённые" not in tab.dz_src.s.text()
    assert paths[1] in tab.dz_src.toolTip() and paths[2] in tab.dz_dst.toolTip()
    tab.btn_swap.click()
    assert not tab.is_dirty() and not stamp_output.has_stamp_output(tab)
    assert (tab.src_path, tab.dst_path) == (paths[2], paths[1])


@pytest.fixture
def transfer_files(win, tmp_path):
    QTest.mouseClick(win.nav["fragment"], Qt.LeftButton)
    tab = win.fragment
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("none"))
    return [_document(tmp_path / name, 3, 2, (1, 0, 0), (240, 280)) for name in ("A.pdf", "B.pdf", "C.pdf")]


def test_open_target_after_selection_keeps_undo_and_unsaved_warning(win, transfer_files, monkeypatch):
    tab = win.fragment
    a, b, c = transfer_files
    paths = iter((a, b, c))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (next(paths), "PDF (*.pdf)"))
    QTest.mouseClick(tab.dz_src, Qt.LeftButton)
    QTest.keyClick(tab.sp_src, Qt.Key_Up)
    QTest.keyClick(tab.view_src, Qt.Key_Return)
    assert wait_until(app, lambda: tab.cur_rgba is not None, timeout=4)
    QTest.mouseClick(tab.dz_dst, Qt.LeftButton)
    selection = tab.current_placement()
    assert selection.src_page == 1 and selection.dst_page == 0
    assert tab.is_dirty() and tab.btn_undo.isEnabled()
    QTest.mouseClick(tab.btn_undo, Qt.LeftButton)
    assert not tab.all_placements()
    QTest.mouseClick(tab.btn_redo, Qt.LeftButton)
    _check_selection(tab.current_placement(), selection)

    QTest.mouseClick(tab.btn_swap, Qt.LeftButton)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *_: QMessageBox.No))
    QTest.mouseClick(tab.dz_dst, Qt.LeftButton)
    assert (tab.src_path, tab.dst_path) == (b, a)
    QTest.mouseClick(tab.btn_swap, Qt.LeftButton)
    _check_selection(tab.current_placement(), selection)


def test_replace_source_requires_confirmation_for_active_selection(win, transfer_files, monkeypatch):
    tab = win.fragment
    a, b, c = transfer_files
    win.open_files([a, b])
    selection = _select_and_move(tab, .7, .7)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (c, "PDF (*.pdf)"))
    answers = iter([QMessageBox.No, QMessageBox.Yes])
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *_: next(answers)))
    QTest.mouseClick(tab.dz_src, Qt.LeftButton)
    assert (tab.src_path, tab.dst_path) == (a, b)
    _check_selection(tab.current_placement(), selection)
    QTest.mouseClick(tab.dz_src, Qt.LeftButton)
    assert (tab.src_path, tab.dst_path) == (c, b)
    assert tab.current_placement() is None


def test_saved_selection_page_scope_and_range_are_undoable(win, transfer_files, tmp_path):
    tab = win.fragment
    win.open_files(transfer_files[:2])
    selection = _select_and_move(tab, .7, .7)
    saved = tmp_path / "saved.pdf"
    tab.save(str(saved))
    assert saved.exists() and not tab.is_dirty()
    QTest.keyClick(tab.sp_dst, Qt.Key_Up)
    assert tab.is_dirty() and [p.dst_page for p in tab.all_placements()] == [1]
    QTest.mouseClick(tab.btn_undo, Qt.LeftButton)
    assert not tab.is_dirty() and tab.sp_dst.value() == 1
    _check_selection(tab.current_placement(), selection)
    QTest.mouseClick(tab.r_all, Qt.LeftButton)
    assert tab.is_dirty() and [p.dst_page for p in tab.all_placements()] == [0, 1, 2]
    QTest.mouseClick(tab.btn_undo, Qt.LeftButton)
    assert tab.r_cur.isChecked() and tab.target_pages() == [0] and not tab.is_dirty()
    QTest.mouseClick(tab.r_sel, Qt.LeftButton)
    QTest.keyClicks(tab.ed_pages, "2")
    QTest.keyClick(tab.ed_pages, Qt.Key_Return)
    tab.save(str(tmp_path / "selected.pdf"))
    assert not tab.is_dirty() and tab.target_pages() == [1]
    tab.ed_pages.selectAll()
    QTest.keyClicks(tab.ed_pages, "3")
    QTest.keyClick(tab.ed_pages, Qt.Key_Return)
    assert tab.is_dirty() and tab.target_pages() == [2]
    QTest.mouseClick(tab.btn_undo, Qt.LeftButton)
    assert not tab.is_dirty() and tab.ed_pages.text() == "2"
    assert [p.dst_page for p in tab.all_placements()] == [1]
