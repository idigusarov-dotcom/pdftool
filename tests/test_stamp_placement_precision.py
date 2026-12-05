"""Жесты размещения, размеры оттисков и их сохранение после перемещения."""
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QKeySequence, QPainter
from PySide6.QtTest import QTest

from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.core.stamps import StampPlacement
from app.ui.stamp_placement import StampPlacementDialog
from app.ui.stamp_target import from_pdf
from e2e_lib import app, wait_until


@pytest.fixture
def document(tmp_path):
    path = tmp_path / "Листы разных размеров.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=320, height=240)
        pdf.new_page(width=60, height=50)
        pdf.new_page(width=240, height=320).set_rotation(90)
        pdf.save(path)
    return path


def png(color, size=(60, 28)):
    return to_png_bytes(Image.new("RGB", size, color))


def point(view, x, y):
    w, h = view._size()
    return view.mapFromScene(QPointF(x * w, y * h))


def drag(view, start, end):
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=start)
    QTest.mouseMove(view.viewport(), end, delay=10)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=end)


def coords(r):
    return r.x0, r.y0, r.x1, r.y1


@pytest.mark.parametrize("repeat", [False, True])
def test_preview_preserves_size_after_visiting_smaller_page(win, document, repeat):
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(str(document))
    tab.choose_stamp(png("blue"), "Печать", repeat=repeat)
    v = tab.view
    QTest.mouseClick(v.viewport(), Qt.LeftButton, pos=point(v, .71, .59))
    box = v.box
    start = v.mapFromScene(box.mapToScene(box.handle_rect().center()))
    drag(v, start, start + point(v, .09, .04) - point(v, 0, 0))
    before = v.get_nrect()
    grip_width = v.box.handle_rect().width() * v.transform().m11()
    assert 8 <= grip_width <= 17
    if repeat:
        win.activateWindow()
        v.setFocus()
        assert wait_until(app, v.hasFocus, timeout=3)
        QTest.keyClick(v, Qt.Key_Return)
        assert len(tab.placements) == 1
    tab.spin.setFocus()
    QTest.keyClick(tab.spin, Qt.Key_Up)
    assert tab.number == 1
    small = v.get_nrect()
    assert 0 <= small.x0 < small.x1 <= 1 and 0 <= small.y0 < small.y1 <= 1
    assert v.box.handle_rect().width() * v.transform().m11() == pytest.approx(grip_width)
    v.zoom_in()
    assert v.box.handle_rect().width() * v.transform().m11() == pytest.approx(grip_width)
    v.fit()
    QTest.keyClick(tab.spin, Qt.Key_Down)
    assert tab.number == 0
    assert coords(v.get_nrect()) == pytest.approx(coords(before), abs=1e-10)
    win.activateWindow()
    v.setFocus()
    assert wait_until(app, v.hasFocus, timeout=3)
    QTest.keyClick(v, Qt.Key_Escape)
    assert v.box is None and len(tab.placements) == int(repeat)


@pytest.mark.parametrize("rect", [NRect(.262, .392, .73, .394), NRect(.32, .33, .34, .35)],
                         ids=("thin", "small"))
def test_small_layer_can_be_moved_without_resizing(win, document, rect):
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(str(document))
    img = png("blue", (520, 3))
    tab.set_state(((StampPlacement(0, rect, img),), ("Линия",)))
    tab.reset_undo()
    tab.list.setFocus()
    QTest.keyClick(tab.list, Qt.Key_End)
    assert tab.list.currentIndex() == 1
    assert coords(tab.view.get_nrect()) == pytest.approx(coords(rect), abs=1e-10)
    tab.view.setFocus()
    QTest.keyClick(tab.view, Qt.Key_Right)
    moved = tab.placements[0].rect
    assert (moved.y0, moved.y1) == pytest.approx((rect.y0, rect.y1), abs=1e-10)
    assert moved.x0 > rect.x0
    tab.btn_undo.click()
    assert tab.placements[0].rect == rect and tab.list.currentIndex() == 1
    tab.btn_redo.click()
    assert tab.placements[0].rect == moved and tab.list.currentIndex() == 1
    v = tab.view
    start = v.mapFromScene(v.box.mapToScene(v.box.rect().center()))
    drag(v, start, start + point(v, .06, .05) - point(v, 0, 0))
    after = tab.placements[0].rect
    assert (after.x0 - moved.x0, after.y0 - moved.y0) == pytest.approx((.06, .05), abs=.009)
    assert (after.x1 - after.x0, after.y1 - after.y0) == pytest.approx((rect.x1 - rect.x0, rect.y1 - rect.y0))


def test_switch_preview_from_repeat_to_single_without_losing_stamp(win, document):
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(str(document))
    tab.choose_stamp(png("green"), "Отметка", repeat=True)
    QTest.mouseClick(tab.view.viewport(), Qt.LeftButton, pos=point(tab.view, .26, .37))
    expected = tab.view.get_nrect()
    QTest.mouseClick(tab.repeat, Qt.LeftButton)
    assert tab.has_pending and not tab.repeat.isChecked() and tab.btn_place.isEnabled()
    assert coords(tab.view.get_nrect()) == pytest.approx(coords(expected), abs=1e-10)
    tab.btn_place.click()
    assert len(tab.placements) == 1 and not tab.has_pending
    assert coords(tab.placements[0].rect) == pytest.approx(coords(expected), abs=1e-10)


def test_drag_selected_overlapped_layer_and_keep_its_print_order(win, document):
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(str(document))
    below = StampPlacement(0, NRect(.25, .25, .60, .55), png("red"))
    above = StampPlacement(0, NRect(.30, .30, .64, .58), png("blue"))
    tab.set_state(((below, above), ("Задний", "Передний")))
    tab.reset_undo()
    tab.list.setFocus()
    QTest.keyClick(tab.list, Qt.Key_Down)
    v = tab.view
    assert tab.list.currentIndex() == 1
    image = QImage(3, 3, QImage.Format_RGB32)
    w, h = v._size()
    with QPainter(image) as painter:
        v.scene().render(painter, QRectF(0, 0, 3, 3), QRectF(.42 * w, .4 * h, 3, 3))
    assert image.pixelColor(1, 1).getRgb()[:3] == (0, 0, 255)
    drag(v, point(v, .42, .40), point(v, .48, .46))
    after = tab.placements[0].rect
    assert tab.list.currentIndex() == 1 and tab.placements[1] == above
    assert (after.x0, after.y0) == pytest.approx((.31, .31), abs=.009)
    assert after.x1 - after.x0 == pytest.approx(.35)
    tab.btn_undo.click()
    assert tab.placements[0] == below
    # Ручка выделенного нижнего штампа также должна оставаться доступной.
    handle = v.mapFromScene(v.box.mapToScene(v.box.handle_rect().center()))
    drag(v, handle, handle + point(v, .06, .04) - point(v, 0, 0))
    r = tab.placements[0].rect
    assert (r.x0, r.y0) == pytest.approx((.25, .25))
    assert r.x1 > .62 and tab.placements[1] == above and tab.list.currentIndex() == 1


def test_dialog_keeps_resize_anchor_and_edits_correct_layer(win, document, tmp_path):
    dlg = StampPlacementDialog(win, from_pdf(str(document)))
    try:
        dlg.prepare()
        dlg.open()
        dlg.activateWindow()
        tab, v = dlg.tab, dlg.tab.view
        assert wait_until(app, lambda: dlg.isVisible() and v.width() > 200, timeout=3)
        for color, x in (("red", .28), ("blue", .77)):
            tab.choose_stamp(png(color), color)
            QTest.mouseClick(v.viewport(), Qt.LeftButton, pos=point(v, x, .5))
            v.setFocus()
            QTest.keyClick(v, Qt.Key_Return)
        red, blue = tab.placements
        box = v.box
        start = v.mapFromScene(box.mapToScene(box.handle_rect().center()))
        drag(v, start, point(v, 1.05, .72))
        resized = tab.placements[1].rect
        assert resized.x1 == pytest.approx(1, abs=.005)
        assert (resized.x0, resized.y0) == pytest.approx((blue.rect.x0, blue.rect.y0), abs=.005)
        assert tab.placements[0] == red

        v.setFocus()
        QTest.keySequence(v, QKeySequence(QKeySequence.Undo))
        assert tab.placements[1] == blue and tab.list.currentIndex() == 2
        QTest.keySequence(v, QKeySequence(QKeySequence.Redo))
        assert coords(tab.placements[1].rect) == pytest.approx(coords(resized))
        QTest.keyClick(v, Qt.Key_Escape)
        assert dlg.isVisible() and tab.list.currentIndex() == 0 and len(tab.placements) == 2
        tab.choose_stamp(png("green"), "Не ставить", repeat=True)
        QTest.keyClick(v, Qt.Key_Escape)
        assert dlg.isVisible() and not tab.has_pending and len(tab.placements) == 2
        out = tmp_path / "Проверка расположения.pdf"
        assert dlg.export_copy(str(out))
        with pymupdf.open(out) as pdf:
            target = pdf[0].get_pixmap()
            assert target.pixel(90, 120) == (255, 0, 0)
            assert target.pixel(315, 120) == (0, 0, 255)
    finally:
        dlg.release_document()
        dlg.close()
