"""Жесты трекпада в окне ручной доработки. Прогоняем и с нативным Qt на macOS."""
import math

import numpy as np
import pymupdf
import pytest
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QNativeGestureEvent, QPointingDevice, QWheelEvent
from PySide6.QtTest import QTest

from app.core.pdfutil import NRect
from app.ui.retouch_dialog import RetouchDialog, RetouchView
from e2e_lib import app, wait_until


@pytest.fixture
def editor():
    with pymupdf.open() as doc:
        page = doc.new_page(width=320, height=96)
        page.draw_line((45, 50), (267, 39), width=2, color=(.06, .12, .68))
        dlg = RetouchDialog(None, doc, 0, NRect(0, 0, 1, 1), "blue", .5, True)
        dlg.resize(875, 620)
        dlg.show()
        app.processEvents()
        yield dlg
        dlg.close()


def _send(view, pos, kind, value=0.):
    # В Cocoa у NativeGesture координаты относительно окна, даже если получатель
    # вложен в него на несколько уровней. Позиция мыши может быть устаревшей.
    vp = view.viewport()
    window_pos = vp.mapTo(view.window(), pos)
    e = QNativeGestureEvent(kind, QPointingDevice.primaryPointingDevice(), 2,
                            window_pos, window_pos, vp.mapToGlobal(pos), value, QPointF())
    assert app.sendEvent(vp, e) and e.isAccepted()


def _wheel(view, pos, steps, mod=Qt.NoModifier, phase=Qt.NoScrollPhase):
    event = QWheelEvent(pos, view.viewport().mapToGlobal(pos), QPoint(), QPoint(0, steps),
                        Qt.NoButton, mod, phase, False)
    app.sendEvent(view.viewport(), event)


def _pos(view):
    size = view.viewport().size()
    return QPointF(int(.31 * size.width()) + .25, int(.57 * size.height()) + .75)


def _scene(view, pos):
    return view.viewportTransform().inverted()[0].map(pos)


def _check_anchor(view, mark, pos):
    assert (view.viewportTransform().map(mark) - pos).manhattanLength() < 1.


@pytest.mark.parametrize("scroll", [False, True])
def test_pinch_keeps_same_point_and_all_deltas(editor, scroll):
    d, v = editor, editor.view
    d.chk_orig.setChecked(True)
    if scroll:
        v.zoom(3.75)
        app.processEvents()
        v.centerOn(v.scene().sceneRect().center())
        assert v.horizontalScrollBar().value() > 0
    pos = _pos(v)
    v.place_cursor(_scene(v, QPointF(16, 23)))
    mark = _scene(v, pos)
    before = v.transform().m11()
    pixels = d.composed().copy()
    changes = []
    v.scaleChanged.connect(changes.append)
    step = 2 ** (1 / 80)
    for factor, expected in ((step, 2 * before), (1 / step, before)):
        _send(v, pos, Qt.BeginNativeGesture)
        for _ in range(80):
            _send(v, pos, Qt.ZoomNativeGesture, factor - 1)
        _wheel(v, pos, 120, phase=Qt.ScrollMomentum)
        _send(v, pos, Qt.EndNativeGesture)
        _wheel(v, pos, -120, phase=Qt.ScrollMomentum)
        app.processEvents()
        assert v.transform().m11() == pytest.approx(expected)
        _check_anchor(v, mark, pos)
        _check_anchor(v, v.cursor_item.rect().center(), pos)
        assert d.lbl_zoom.text() == f"{v.transform().m11():.0%}"
    assert 0 < len(changes) < 10  # несколько пакетов событий, без обработки очереди между ними
    assert d.orig_item.isVisible() and d.res_item.isVisible()
    assert d.bg_item.transformationMode() == Qt.SmoothTransformation
    assert not d.strokes()
    np.testing.assert_array_equal(d.composed(), pixels)


def test_pinch_timeout_and_fit_cancel_pending_updates(editor):
    v = editor.view
    pos = _pos(v)
    start = v.transform().m11()
    _send(v, pos, Qt.ZoomNativeGesture, .2)
    _send(v, pos, Qt.ZoomNativeGesture, .3)
    # Отпустили пальцы уже за пределами окна. Финальное событие не пришло.
    expected = start * 1.2 * 1.3
    assert wait_until(app, lambda: math.isclose(v.transform().m11(), expected)
                      and editor.bg_item.transformationMode() == Qt.SmoothTransformation, timeout=1)
    _send(v, pos, Qt.ZoomNativeGesture, .2)
    _send(v, pos, Qt.ZoomNativeGesture, .2)
    editor.btn_fit.click()
    QTest.qWait(170)
    assert v.transform().m11() == pytest.approx(start)
    assert v.viewport().rect().contains(v.mapFromScene(v.scene().sceneRect()).boundingRect())


def test_large_scan_small_pinch_and_zero_wheel_events():
    v = RetouchView()
    v.scene().setSceneRect(QRectF(0, 0, 4900, 7000))
    v.resize(900, 510)
    v.show()
    try:
        app.processEvents()
        before = v.transform().m11()
        assert 0 < before < .1
        pos = _pos(v)
        _send(v, pos, Qt.ZoomNativeGesture, .005)
        _send(v, pos, Qt.EndNativeGesture)
        _wheel(v, pos, 0, Qt.ControlModifier, Qt.ScrollEnd)
        app.processEvents()
        assert v.transform().m11() == pytest.approx(before * 1.005)
        for value in (0., -1., float("nan")):
            _send(v, pos, Qt.ZoomNativeGesture, value)
        assert v.transform().m11() == pytest.approx(before * 1.005)
    finally:
        v.close()


def test_paint_immediately_after_pinch_and_undo(editor):
    d, v = editor, editor.view
    d.btn_paint.click()
    d.sp_size.setValue(1)
    pos = _pos(v).toPoint()
    start = v.transform().m11()
    before = d.composed().copy()
    mark = _scene(v, QPointF(pos))
    _send(v, QPointF(pos), Qt.ZoomNativeGesture, .18)
    _send(v, QPointF(pos), Qt.ZoomNativeGesture, .25)
    QTest.mouseClick(v.viewport(), Qt.LeftButton, pos=pos)
    _send(v, QPointF(pos), Qt.EndNativeGesture)
    assert v.transform().m11() == pytest.approx(start * 1.18 * 1.25)
    assert len(d.strokes()) == 1
    expected = before.copy()
    expected[math.floor(mark.y()), math.floor(mark.x())] = d.paint_color.getRgb()
    np.testing.assert_array_equal(d.composed(), expected)
    d.btn_undo.click()
    np.testing.assert_array_equal(d.composed(), before)
    d.btn_redo.click()
    np.testing.assert_array_equal(d.composed(), expected)


def test_manual_zoom_survives_resize_and_pan(editor):
    v = editor.view
    pos = _pos(v)
    _send(v, pos, Qt.ZoomNativeGesture, .9)
    _send(v, pos, Qt.EndNativeGesture)
    app.processEvents()
    sc = v.transform().m11()
    y = v.verticalScrollBar().value()
    _wheel(v, pos, -120)
    assert v.verticalScrollBar().value() > y
    editor.resize(720, 520)
    editor.hide()
    editor.show()
    app.processEvents()
    assert v.transform().m11() == pytest.approx(sc)
    mark = _scene(v, pos)
    _wheel(v, pos, 120, Qt.ControlModifier)
    _check_anchor(v, mark, pos)
    assert v.transform().m11() == pytest.approx(sc * 1.15)


def test_pinch_delivered_to_window_and_keyboard_zoom(editor):
    v = editor.view
    pos = _pos(v)
    vp = v.viewport()
    initial = v.transform().m11()
    mark = _scene(v, pos)
    v.place_cursor(mark)
    wpos = vp.mapTo(editor, pos)
    for kind, change in [(Qt.BeginNativeGesture, 0.), (Qt.ZoomNativeGesture, .35), (Qt.EndNativeGesture, 0.)]:
        event = QNativeGestureEvent(kind, QPointingDevice.primaryPointingDevice(), 2,
                                    wpos, wpos, vp.mapToGlobal(pos), change, QPointF())
        app.sendEvent(editor.windowHandle(), event)
    app.processEvents()
    assert v.transform().m11() == pytest.approx(initial * 1.35)
    _check_anchor(v, mark, pos)
    v.zoom(1.25)
    _check_anchor(v, v.cursor_item.rect().center(), pos)


def test_pinch_out_at_edge_and_back(editor):
    v = editor.view
    r = v.viewportTransform().mapRect(v.scene().sceneRect())
    pos = QPointF(r.left() + .94 * r.width(), r.center().y())
    mark = _scene(v, pos)
    scale = v.transform().m11()
    for factor in (.25, 4.):
        _send(v, pos, Qt.BeginNativeGesture)
        _send(v, pos, Qt.ZoomNativeGesture, factor - 1.)
        _send(v, pos, Qt.EndNativeGesture)
        app.processEvents()
        _check_anchor(v, mark, pos)
    assert v.transform().m11() == pytest.approx(scale)
