"""Перенос между файлами в большом и компактном окне."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.pdfutil import NRect
from app.main import MainWindow, setup_app
from app.ui.fragment_review import _FragmentReview
from app.ui.infra import settings
from app.ui.tab_fragment import FragmentTab, SIDE_BY_SIDE_WIDTH


def _wait_for_layout(editor, viewport):
    # QScrollArea пересчитывает минимум после смены вкладки отложенным LayoutRequest.
    # У нативного окна Windows resize и пересчёт полосы прокрутки — разные события.
    for _ in range(100):
        QTest.qWait(20)
        if editor.size() == viewport.size():
            return
    pytest.fail(f"Редактор {editor.size().toTuple()} не поместился в область {viewport.size().toTuple()}")


def test_compact_transfer_keeps_placement_and_opens_written_file(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("PDFTOOL_SETTINGS", "PdfToolTestFragmentWorkspace")
    monkeypatch.setenv("PDFTOOL_TEMPLATES", str(tmp_path / "templates"))
    settings().setValue("tour/fragment", True)
    source, target, saved = (str(tmp_path / name) for name in ("source.pdf", "target.pdf", "saved.pdf"))
    with pymupdf.open() as doc:
        doc.new_page(width=240, height=320)
        doc.new_page(width=240, height=320)
        doc.save(target)
        doc[0].draw_rect((25, 30, 95, 95), fill=(1, 0, 0))
        doc.save(source)

    setup_app(app)
    window = MainWindow()
    window.show()
    f = window.fragment
    window.show_screen(f)
    f.open_src(source)
    f.open_dst(target)
    window.refresh_workspaces()
    f.cb_mode.setCurrentIndex(f.cb_mode.findData("none"))
    f.sp_dst.setValue(2)
    f.view_src.set_nrect(NRect(.08, .08, .42, .32))
    # Сохранение до окончания таймера выделения: надо забрать уже новую область.
    assert f._timer.isActive()
    f.save(saved)
    placement = f.current_placement()
    assert placement is not None
    assert f.btn_review.isEnabled() and f.btn_undo.isEnabled()

    viewport = window.tabs.widget(window.tabs.currentIndex()).viewport()
    modes = set()
    for width, height in ((1440, 900), (1024, 720), (800, 600), (685, 499), (1440, 900)):
        window.resize(width, height)
        _wait_for_layout(f, viewport)
        screen = window.screen()
        screen_info = (f"request={width}x{height}, window={window.size().toTuple()}, "
                       f"viewport={viewport.size().toTuple()}, editor={f.size().toTuple()}, "
                       f"screen={screen.availableGeometry().getRect()}, dpr={window.devicePixelRatioF()}, "
                       f"maximized={window.isMaximized()}, minimized={window.isMinimized()}")
        # Windows ограничивает окно площадью рабочего стола с учётом DPI.
        compact = viewport.width() < SIDE_BY_SIDE_WIDTH
        assert f.page_tabs.isVisible() == compact, screen_info
        modes.add(compact)
        if compact:
            if f.page_tabs.isTabVisible(2):
                f.page_tabs.setCurrentIndex(2)
                assert f.tools_scroll.isVisible() and f.btn_retouch.isVisible(), screen_info
            f.page_tabs.setCurrentIndex(0)
            assert f.card_src.isVisible() and not f.card_dst.isVisible(), screen_info
            f.page_tabs.setCurrentIndex(1)
            _wait_for_layout(f, viewport)
        assert f.card_dst.isVisible(), screen_info
        assert f.current_placement() == placement
        for button in (f.btn_review, f.btn_save, f.btn_undo):
            corner = button.mapTo(viewport, button.rect().bottomRight())
            assert button.isVisible() and viewport.rect().contains(corner), (
                f"{button.text() or button.toolTip()}: corner={corner.toTuple()}, {screen_info}")
    if app.platformName() == "offscreen":
        assert modes == {False, True}

    f.view_dst.zoom(1.3)
    scale = f.view_dst.transform()
    QTest.mousePress(f.btn_before, Qt.LeftButton)
    assert f._before_overlay is not None
    QTest.mouseRelease(f.btn_before, Qt.LeftButton)
    assert f._before_overlay is None and f.view_dst.transform() == scale
    f.btn_review.click()
    app.processEvents()
    review = window.findChild(_FragmentReview)
    assert review.isVisible() and review.pages.currentData() == 1
    assert len(review._outlines) == 1
    review.close()
    window.close()


def test_compact_navigation_follows_files_and_next_fragment(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("PDFTOOL_SETTINGS", "PdfToolTestFragmentNavigation")
    monkeypatch.setattr("app.ui.tab_fragment.info", lambda *_: None)
    target = str(tmp_path / "drawing.pdf")
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        page.draw_rect((25, 25, 75, 75), fill=(1, 0, 0))
        doc.save(target)

    f = FragmentTab()
    f.resize(670, 620)
    f.show()
    try:
        app.processEvents()
        f.open_dst(target)
        assert f.page_tabs.currentIndex() == 1 and f.card_dst.isVisible()
        # Можно вырезать и переносить между страницами двух копий одного PDF.
        f.accept_files([target, target])
        assert f.src is not None and f.dst is not None
        assert f.page_tabs.currentIndex() == 0 and f.card_src.isVisible()
        for last_page in (0, 1):
            QTest.mouseClick(f.page_tabs, Qt.LeftButton, pos=f.page_tabs.tabRect(last_page).center())
            QTest.mouseClick(f.page_tabs, Qt.LeftButton, pos=f.page_tabs.tabRect(2).center())
            assert f.tools_scroll.isVisible() and f.page_tabs.currentIndex() == 2
            f.resize(850, 620)
            app.processEvents()
            assert f.page_tabs.currentIndex() == last_page
            f.resize(670, 620)
            app.processEvents()

        f.cb_mode.setCurrentIndex(f.cb_mode.findData("none"))
        f.page_tabs.setCurrentIndex(0)
        f.view_src.set_nrect(NRect(.12, .12, .38, .38))
        f.page_tabs.setCurrentIndex(2)
        f.place_current()
        assert len(f.placed) == 1
        assert f.page_tabs.currentIndex() == 0 and f.card_src.isVisible()
        assert f.view_src.get_nrect() is None
    finally:
        f.close()
        for document in (f.src, f.dst):
            if document is not None:
                document.close()
        shiboken6.delete(f)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_export_matches_target_on_rotated_cropbox(tmp_path, rotation):
    from app.core.fragment import Placement, apply

    source, target, saved = (str(tmp_path / name) for name in ("source.pdf", "crop.pdf", "saved.pdf"))
    with pymupdf.open() as doc:
        page = doc.new_page(width=100, height=100)
        page.draw_rect((0, 0, 50, 100), color=None, fill=(1, 0, 0))
        page.draw_rect((50, 0, 100, 100), color=None, fill=(0, 0, 1))
        doc.save(source)
    with pymupdf.open() as doc:
        page = doc.new_page(width=600, height=840)
        page.set_cropbox(pymupdf.Rect(120, 200, 520, 700))
        page.set_rotation(rotation)
        doc.save(target)
    rect = NRect(.12, .16, .32, .36)
    apply(target, [Placement(source, 0, NRect(0, 0, 1, 1), 0, rect, "none")], saved).close()
    with pymupdf.open(saved) as doc:
        assert doc[0].rotation == rotation
        image = doc[0].get_pixmap()
        x0, y0, x1, y1 = rect.to_pixels(image.width, image.height)
        middle = (y0 + y1) // 2
        assert image.pixel(x0 + 5, middle) == (255, 0, 0)
        assert image.pixel(x1 - 5, middle) == (0, 0, 255)
        assert image.pixel(x0 - 5, middle) == (255, 255, 255)
