"""Настоящее окно доработки. Щелчки передаются в viewport после увеличения и прокрутки."""
import io

import numpy as np
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QColorDialog

from app.core import fragment, retouch
from app.core.pdfutil import NRect
from app.ui.retouch_dialog import RetouchDialog
from e2e_lib import app, shot

RECT = NRect(.1, .1, .9, .9)


def _paper(path, marked=True):
    with pymupdf.open() as doc:
        page = doc.new_page(width=192, height=120)
        if marked:
            # Два пятна разных оттенков, синяя печать, красная и зелёная отметки.
            for x, y, color in [(53, 65, (1, .94, .46)), (129, 58, (.98, .96, .8))]:
                page.draw_circle((x, y), 8, fill=color, color=None)
            blue = (.09, .24, .69)
            for radius, width in [(40, 1.8), (36, .65)]:
                page.draw_circle((96, 60), radius, width=width, color=blue)
            page.draw_line((50, 60), (142, 60), color=blue, width=1.2)
            page.insert_text((74, 54), "TEST", fontsize=16, fontname="hebo", color=blue)
            page.insert_text((83, 74), "300 dpi", fontsize=9, color=blue)
            page.draw_rect((67, 63, 74, 70), color=None, fill=(.8, .12, .15))
            page.draw_rect((118, 63, 125, 70), color=None, fill=(.12, .6, .22))
        doc.save(path)


@pytest.fixture
def editor(tmp_path):
    path = tmp_path / "Пример.pdf"
    _paper(path)
    with pymupdf.open(path) as doc:
        dialog = RetouchDialog(None, doc, 0, RECT, "blue", .5, True)
        dialog.resize(900, 680)
        dialog.show()
        app.processEvents()
        yield dialog
        dialog.close()


def _pixel(view, x, y):
    p = view.mapFromScene(QPointF(x + .5, y + .5))
    assert view.viewport().rect().contains(p)
    return p


def _click(view, x, y):
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=_pixel(view, x, y))


def _zoom(view, x, y, scale):
    view.zoom(scale / view.transform().m11())
    app.processEvents()
    view.centerOn(x, y)
    app.processEvents()


@pytest.mark.parametrize("factor", [5.25, 16])
def test_one_pixel_alpha_and_picker_at_zoom(editor, monkeypatch, factor):
    d, view = editor, editor.view
    d.btn_paint.click()
    d.sp_size.setValue(1)
    assert d.sl_size.value() == 1
    monkeypatch.setattr(QColorDialog, "getColor", lambda *_: QColor("#7238a5"))
    d.btn_other_color.click()
    d.sp_opacity.setValue(50)
    x, y = 410, 113
    _zoom(view, x, y, factor)
    assert view.horizontalScrollBar().value() > 0 and view.verticalScrollBar().value() > 0
    before = d.composed().copy()
    assert before[y, x, 3] == 0
    _click(view, x, y)
    expected = before.copy()
    expected[y, x] = (114, 56, 165, 128)
    np.testing.assert_array_equal(d.composed(), expected)
    d.swatches["#e53935"].click()
    d.sp_opacity.setValue(100)
    d.btn_pick.click()
    _click(view, x - 1, y)
    assert d.btn_pick.isChecked() and len(d.strokes()) == 1  # клетчатый фон не берём
    _click(view, x, y)
    assert d.btn_paint.isChecked() and len(d.strokes()) == 1
    assert d.paint_color.getRgb() == (114, 56, 165, 128)
    # Даже если мышь не сообщила промежуточные точки, штрих доходит до отпускания.
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=_pixel(view, x - 15, y + 3))
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=_pixel(view, x + 15, y + 3))
    expected[y + 3, x - 15:x + 16] = expected[y, x]
    np.testing.assert_array_equal(d.composed(), expected)
    # История не меняет цвет, прозрачность или конечную точку.
    d.btn_undo.click()
    assert d.composed()[y + 3, x, 3] == 0
    d.btn_redo.click()
    np.testing.assert_array_equal(d.composed(), expected)
    d.btn_erase.click()
    _click(view, x, y)
    assert d.composed()[y, x, 3] == 0
    d.btn_undo.click()
    np.testing.assert_array_equal(d.composed(), expected)
    d.btn_paint.click()
    _click(view, x, y)
    assert tuple(d.composed()[y, x]) == (114, 56, 165, 192)
    assert not d.btn_redo.isEnabled()


def test_restore_remove_yellow_and_undo(editor, tmp_path):
    d, view = editor, editor.view
    d.btn_restore.click()
    d.sp_size.setValue(112)
    _zoom(view, 320, 210, 1.25)
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=_pixel(view, 135, 220))
    QTest.mouseMove(view.viewport(), _pixel(view, 305, 220))
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=_pixel(view, 485, 220))
    before = d.composed().copy()
    yellow = retouch.yellow_stains(d.crop) & (before[..., 3] > 0)
    assert yellow[:, :240].sum() > 1000 and yellow[:, 390:].sum() > 1000
    assert before[220, 140, 3] > 150 and before[190, 460, 3] > 70
    assert before[200, 145, 2] > 130
    assert before[225, 210, 0] > 150 and before[225, 425, 1] > 120
    d.btn_fit.click()
    app.processEvents()
    shot(d, "yellow-before")
    d.btn_clean.click()
    after = d.composed().copy()
    assert not after[yellow, 3].any()
    np.testing.assert_array_equal(after[~yellow], before[~yellow])
    assert not d.btn_clean.isEnabled()
    shot(d, "yellow-after")
    d.btn_undo.click()
    np.testing.assert_array_equal(d.composed(), before)
    d.btn_redo.click()
    np.testing.assert_array_equal(d.composed(), after)
    with pymupdf.open(tmp_path / "Пример.pdf") as doc:
        result = fragment.cut(doc, 0, RECT, retouch=d.strokes())
    np.testing.assert_array_equal(result, after)
    d.btn_pick.click()
    _zoom(view, 145, 200, 8)
    _click(view, 145, 200)
    assert d.paint_color.getRgb() == tuple(after[200, 145])
    assert d.btn_paint.isChecked() and len(d.strokes()) == 1
    d.sp_size.setValue(1)
    d.btn_fit.click()
    app.processEvents()
    shot(d, "paint")


def test_save_single_faint_pixel_through_main_window(win, tmp_path):
    path = tmp_path / "Для штампа.pdf"
    _paper(path, marked=False)
    win.open_task("fragment")
    tab = win.fragment
    tab.open_src(str(path))
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("blue"))
    tab.view_src.set_nrect(RECT)
    tab.recut()

    def edit():
        dialog = app.activeModalWidget()
        try:
            dialog.btn_paint.click()
            dialog.sp_size.setValue(1)
            dialog.sp_opacity.setValue(4)
            _zoom(dialog.view, 335, 180, 9.5)
            _click(dialog.view, 335, 180)
        finally:
            dialog.btn_ok.click()

    QTimer.singleShot(0, edit)
    tab.btn_retouch.click()
    assert len(tab.cur_retouch) == 1 and not tab._cur_empty()
    with Image.open(io.BytesIO(tab._current_png())) as image:
        assert image.size == (13, 13)
        assert image.getpixel((6, 6)) == (28, 48, 160, 10)
        assert np.count_nonzero(np.asarray(image)[..., 3]) == 1
