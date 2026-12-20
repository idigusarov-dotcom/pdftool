"""Масштаб, точка просмотра и выделение двух PDF при изменении размера окна."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf as pdf
import pytest
import shiboken6
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core.pdfutil import NRect
from app.ui.tab_fragment import FragmentTab


def _document(path, dimensions):
    with pdf.open() as doc:
        for i, (w, h) in enumerate(dimensions):
            page = doc.new_page(width=w, height=h)
            page.insert_text((55, 60), str(i + 1))
        doc.save(path)
    return str(path)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("PDFTOOL_SETTINGS", "PdfToolTestFragmentViewState")
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *_: QMessageBox.Yes))
    first = _document(tmp_path / "source.pdf", [(380, 520), (430, 540), (550, 630)])
    second = _document(tmp_path / "target.pdf", [(320, 450), (500, 400), (460, 580)])
    f = FragmentTab()
    f.resize(850, 700)
    f.show()
    f.open_src(first)
    f.open_dst(second)
    f.cb_mode.setCurrentIndex(f.cb_mode.findData("none"))
    f.sp_src.setValue(2)
    f.sp_dst.setValue(3)
    f.view_src.set_nrect(NRect(.12, .23, .33, .41))
    f.recut()
    app.processEvents()
    yield f
    f.close()
    f.src.close()
    f.dst.close()
    shiboken6.delete(f)


def _pan(view):
    view.zoom(10)
    for bar, fraction in ((view.horizontalScrollBar(), .44), (view.verticalScrollBar(), .61)):
        bar.setValue(int(bar.maximum() * fraction))
    QTest.qWait(20)


def _center(view):
    return view.mapToScene(view.viewport().rect().center()).toTuple()


def test_tabs_and_width_changes_preserve_independent_focused_area(workspace):
    f = workspace
    states = []
    for i, view in enumerate((f.view_src, f.view_dst)):
        f.page_tabs.setCurrentIndex(i)
        QTest.qWait(40)
        _pan(view)
        states.append((view.transform().m11(), _center(view), view.get_nrect()))
    for width, height, index in ((1350, 900, 1), (850, 700, 0), (690, 540, 2),
                                 (690, 540, 1), (1350, 900, 0), (850, 700, 0)):
        f.resize(width, height)
        f.page_tabs.setCurrentIndex(index)
        QTest.qWait(40)
        assert (f.sp_src.value(), f.sp_dst.value()) == (2, 3)
        for view, (zoom, center, rect) in zip((f.view_src, f.view_dst), states):
            assert view.transform().m11() == pytest.approx(zoom)
            assert view.get_nrect() == rect
            if view.isVisible():
                assert _center(view) == pytest.approx(center, abs=2)


def test_opening_replacement_in_hidden_view_fits_first_page(workspace, tmp_path):
    f = workspace
    other = _document(tmp_path / "landscape.pdf", [(720, 210), (125, 150)])
    for i, view in enumerate((f.view_src, f.view_dst)):
        f.page_tabs.setCurrentIndex(i)
        QTest.qWait(30)
        _pan(view)

    f.page_tabs.setCurrentIndex(0)
    f.open_dst(other)
    assert f.sp_src.value() == 2 and f.sp_dst.value() == 1
    assert f.view_dst.get_nrect() is not None
    f.page_tabs.setCurrentIndex(1)
    QTest.qWait(50)
    assert f.view_dst.mapFromScene(f.view_dst.sceneRect()).boundingRect().width() <= f.view_dst.viewport().width() + 1

    f.open_src(other)
    assert f.sp_src.value() == 1 and f.sp_dst.value() == 1
    assert f.cur_rgba is None and not f.btn_retouch.isEnabled()
    assert f.view_src.get_nrect() is None and f.view_dst.get_nrect() is None
    assert f.lbl_prev.pixmap().isNull()
    f.page_tabs.setCurrentIndex(0)
    QTest.qWait(50)
    assert f.view_src.mapFromScene(f.view_src.sceneRect()).boundingRect().width() <= f.view_src.viewport().width() + 1


def test_undo_after_source_replacement_keeps_placed_items_and_drops_old_selection(workspace, tmp_path, monkeypatch):
    from app.core.retouch import ERASE, Stroke
    from app.ui import tab_fragment

    monkeypatch.setattr(tab_fragment, "info", lambda *_args, **_kwargs: None)
    f = workspace
    f.place_current()
    placed = f.placed[:]
    assert len(placed) == 1
    f.view_src.set_nrect(NRect(.22, .1, .4, .3))
    f.recut()
    f.cur_retouch = (Stroke(ERASE, .005, ((.28, .2),)),)
    f._retouch_page = f.sp_src.value() - 1
    f.recut()
    f.open_src(_document(tmp_path / "replacement.pdf", [(380, 520)]))

    for action in (f.undo_stack.undo, f.undo_stack.redo):
        action()
        assert f.placed == placed
        assert f.view_src.get_nrect() is None and f.view_dst.get_nrect() is None
        assert f._retouch_page is None and f.cur_retouch == ()
        assert f.current_placement() is None and not f.btn_retouch.isEnabled()
