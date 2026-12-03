"""Перенос фрагмента клавиатурой в компактной компоновке."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.pdfutil import NRect
from app.main import setup_app
from app.ui import tab_fragment
from app.ui.fragment_view import FragmentPageView


def _tab_to(widget):
    for _ in range(75):
        current = QApplication.focusWidget()
        if current is widget:
            return
        assert current is not None
        QTest.keyClick(current, Qt.Key_Tab)
    pytest.fail(f"Фокус не дошёл до {widget} по Tab")


def test_keyboard_cut_resize_position_and_export(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("PDFTOOL_SETTINGS", "PdfToolTestFragmentKeyboard")
    source, target, out = (str(tmp_path / name) for name in ("source.pdf", "target.pdf", "result.pdf"))
    with pymupdf.open() as doc:
        page = doc.new_page(width=250, height=180)
        doc.save(target)
        page.draw_rect(page.rect, fill=(1, 0, 0))
        doc.save(source)
    paths = iter((source, target))
    monkeypatch.setattr(tab_fragment, "ask_open_pdf", lambda *_: next(paths))
    monkeypatch.setattr(tab_fragment, "ask_save", lambda *_: out)
    monkeypatch.setattr(tab_fragment, "info", lambda *_: None)
    setup_app(app)
    tab = tab_fragment.FragmentTab()
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("none"))
    tab.resize(650, 540)
    tab.show()
    tab.activateWindow()
    app.processEvents()
    previous_tab_behavior = app.styleHints().tabFocusBehavior()
    try:
        # macOS при отключённой полной навигации с клавиатуры пропускает обычный QTabBar.
        app.styleHints().setTabFocusBehavior(Qt.TabFocusTextControls)
        tab.dz_src.setFocus()
        QTest.keyClick(tab.dz_src, Qt.Key_Space)
        _tab_to(tab.dz_dst)
        QTest.keyClick(tab.dz_dst, Qt.Key_Space)
        assert tab.src is not None and tab.dst is not None
        _tab_to(tab.page_tabs)
        for _ in range(tab.page_tabs.currentIndex()):
            QTest.keyClick(tab.page_tabs, Qt.Key_Left)
        _tab_to(tab.view_src)
        QTest.keyClick(tab.view_src, Qt.Key_Return)
        selected = tab.view_src.get_nrect()
        QTest.keyClick(tab.view_src, Qt.Key_Up)
        QTest.keyClick(tab.view_src, Qt.Key_Right, Qt.ShiftModifier)
        edited = tab.view_src.get_nrect()
        assert edited.x0 == pytest.approx(selected.x0)
        assert edited.y0 < selected.y0 and edited.x1 > selected.x1
        assert edited.y1 - edited.y0 == pytest.approx(selected.y1 - selected.y0)
        _tab_to(tab.page_tabs)
        QTest.keyClick(tab.page_tabs, Qt.Key_Right)
        _tab_to(tab.view_dst)
        for _ in range(50):
            if tab.view_dst.box is not None:
                break
            QTest.qWait(20)
        assert tab.view_dst.box is not None and tab.view_dst.box.keep_aspect
        before = tab.view_dst.get_nrect()
        QTest.keyClick(tab.view_dst, Qt.Key_Left)
        moved = tab.view_dst.get_nrect()
        assert moved.x0 < before.x0 and moved.y0 == pytest.approx(before.y0)
        QTest.keyClick(tab.view_dst, Qt.Key_Down, Qt.ShiftModifier)
        after = tab.view_dst.get_nrect()
        assert after.x1 > moved.x1 and after.y1 > moved.y1
        assert ((after.x1 - after.x0) / (after.y1 - after.y0)
                == pytest.approx((moved.x1 - moved.x0) / (moved.y1 - moved.y0)))
        _tab_to(tab.btn_undo)
        QTest.keyClick(tab.btn_undo, Qt.Key_Space)
        assert tab.view_dst.get_nrect().y1 == pytest.approx(moved.y1)
        _tab_to(tab.btn_save)
        QTest.keyClick(tab.btn_save, Qt.Key_Space)
        with pymupdf.open(out) as written:
            pixels = written[0].get_pixmap()
            x0, y0, x1, y1 = moved.to_pixels(pixels.width, pixels.height)
            assert pixels.pixel((x0 + x1) // 2, (y0 + y1) // 2) == (255, 0, 0)
            assert pixels.pixel(x0 - 4, (y0 + y1) // 2) == (255, 255, 255)
    finally:
        app.styleHints().setTabFocusBehavior(previous_tab_behavior)
        tab.close()
        if tab.src is not None:
            tab.src.close()
        if tab.dst is not None:
            tab.dst.close()
        shiboken6.delete(tab)


def test_keyboard_adjustments_stop_at_page_edges():
    app = QApplication.instance() or QApplication([])
    view = FragmentPageView(source=False)
    page = QPixmap(300, 240)
    view.set_page(page)
    QTest.keyClick(view, Qt.Key_Return)
    assert view.box is None
    view.set_nrect(NRect(-.1, .7, .3, 1.1), QPixmap(30, 24))
    changed = []
    view.rectChanged.connect(changed.append)
    QTest.keyClick(view, Qt.Key_Left)
    rect = view.get_nrect()
    assert rect.x0 == 0 and rect.y1 == pytest.approx(1)
    assert rect.x1 == pytest.approx(.4)
    assert rect.y1 - rect.y0 == pytest.approx(.4)
    QTest.keyClick(view, Qt.Key_Down)
    QTest.keyClick(view, Qt.Key_Down, Qt.ShiftModifier)
    assert changed == ["main"]
    QTest.keyClick(view, Qt.Key_Up, Qt.ControlModifier)
    assert view.get_nrect() == rect
    view.close()
    shiboken6.delete(view)
