"""Рисование и ластик на тонированной странице через настоящее окно редактора."""
import numpy as np
import pymupdf as pdf
import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest

from app.ui.retouch_dialog import RetouchDialog
from e2e_lib import app


@pytest.fixture
def sheet(win, tmp_path):
    source = tmp_path / "Лист.pdf"
    with pdf.open() as doc:
        page = doc.new_page(width=240, height=180)
        page.draw_rect(page.rect, color=None, fill=(.93, .86, .72))
        page.draw_rect((85, 67, 95, 77), color=None, fill=(.72, .80, .79))  # другой оттенок для ручной пробы
        page.insert_text((16, 25), "KEEP THIS TEXT")
        page.draw_line((30, 90), (210, 90), color=(.12, .23, .66), width=4)
        doc.save(source)
    tab = win.text
    win.show_screen(tab)
    assert tab.open(str(source))
    index = tab.mode.findData("retouch")
    assert index >= 0
    tab.mode.setCurrentIndex(index)
    app.processEvents()
    return tab, source


def _pos(view, x, y):
    area = view.scene().sceneRect()
    pos = view.mapFromScene(area.left() + area.width() * x, area.top() + area.height() * y)
    assert view.viewport().rect().contains(pos)
    return pos


def _select(tab, action):
    """Обвести участок от (60, 54) до (180, 126) и выполнить действие в открывшемся окне."""
    view = tab.view
    w, h = view._size()
    a = view.mapFromScene(.25 * w, .30 * h)
    b = view.mapFromScene(.75 * w, .70 * h)
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=a)
    QTest.mouseMove(view.viewport(), pos=b)
    calls, failures = [], []
    timer = QTimer(interval=10)

    def visit():
        dialog = app.activeModalWidget()
        if dialog is None:
            return
        timer.stop()
        try:
            assert isinstance(dialog, RetouchDialog)
            calls.append(True)
            action(dialog)
        except Exception as exc:  # ошибки внутри Qt-слота должны дойти до pytest
            failures.append(exc)
        finally:
            if dialog.isVisible():
                dialog.reject()

    timer.timeout.connect(visit)
    timer.start()
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=b)
    timer.stop()
    if failures:
        raise failures[0]
    assert calls == [True]


def _erase(d):
    assert d.btn_erase.isChecked()
    d.sp_size.setValue(64)
    QTest.mouseClick(d.view.viewport(), Qt.LeftButton, pos=_pos(d.view, .5, .5))


def test_edit_area_erase_draw_undo_and_save_copy(sheet, win, tmp_path):
    tab, source = sheet
    initial = source.read_bytes()
    pix = tab.doc[0].get_pixmap()
    paper, ink = pix.pixel(120, 70), pix.pixel(120, 90)
    assert paper != ink and paper != (255, 255, 255)

    def draw(d):
        h, w = d.composed().shape[:2]
        assert abs(w - 500) < 20 and abs(h - 300) < 20
        _erase(d)
        np.testing.assert_allclose(d.composed()[h // 2, w // 2], (*paper, 255), atol=3)
        d.btn_restore.click()
        QTest.mouseClick(d.view.viewport(), Qt.LeftButton, pos=_pos(d.view, .5, .5))
        np.testing.assert_allclose(d.composed()[h // 2, w // 2], (*ink, 255), atol=3)
        d.btn_undo.click()
        d.btn_pick.click()
        QTest.mouseClick(d.view.viewport(), Qt.LeftButton, pos=_pos(d.view, .25, .5))
        assert d.btn_paint.isChecked()
        d.sp_size.setValue(36)
        QTest.mousePress(d.view.viewport(), Qt.LeftButton, pos=_pos(d.view, .35, .75))
        QTest.mouseRelease(d.view.viewport(), Qt.LeftButton, pos=_pos(d.view, .65, .75))
        d.btn_ok.click()

    def check(doc):
        assert "KEEP THIS TEXT" in doc[0].get_text()
        result = doc[0].get_pixmap()
        np.testing.assert_allclose(result.pixel(120, 90), paper, atol=3)
        np.testing.assert_allclose(result.pixel(120, 108), ink, atol=3)
        assert result.pixel(90, 90) == result.pixel(40, 90) == ink

    _select(tab, draw)
    assert [edit.mode for edit in tab.edits] == ["retouch"]
    check(tab.doc)
    win.undo()
    assert not tab.edits and tab.doc[0].get_pixmap().samples == pix.samples
    win.redo()
    check(tab.doc)
    out = tmp_path / "Копия.pdf"
    tab.save(str(out))
    with pdf.open(out) as saved:
        check(saved)
    assert source.read_bytes() == initial


def test_cancel_and_accept_without_changes_leave_page_clean(sheet):
    tab, _ = sheet
    before = tab.doc[0].get_pixmap().samples

    def cancel(d):
        initial = d.composed()
        h, w = initial.shape[:2]
        sample = initial[h // 4, w // 4]
        paper = initial[h // 4, w // 2]
        assert not np.array_equal(sample, paper)
        d.btn_pick_paper.click()
        QTest.mouseClick(d.view.viewport(), Qt.LeftButton, pos=_pos(d.view, .25, .25))
        assert not d.strokes() and not d.btn_pick_paper.isChecked()
        _erase(d)
        np.testing.assert_array_equal(d.composed()[h // 2, w // 2], sample)
        d.chk_orig.click()
        np.testing.assert_array_equal(d.composed(), initial)
        d.btn_auto_paper.click()
        _erase(d)
        assert not d.chk_orig.isChecked()
        np.testing.assert_allclose(d.composed()[h // 2, w // 2], paper, atol=3)
        d.reject()

    for action in (cancel, lambda d: d.btn_ok.click()):
        _select(tab, action)
        assert not tab.edits and not tab.undo_stack.canUndo() and not tab.is_dirty()
        assert tab.doc[0].get_pixmap().samples == before
