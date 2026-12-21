"""Пипетка берёт рисунок чернил из фрагмента, независимо от масштаба окна."""
import io

import numpy as np
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest

from app.core import fragment, retouch
from app.core.pdfutil import NRect
from app.ui.retouch_dialog import RetouchDialog
from e2e_lib import app

RECT = NRect(.1, .1, .9, .9)


@pytest.fixture
def editor(tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page(width=144, height=96)
        # При 300 dpi центр штриха в рамке — (140, 160). Отдельная точка
        # попадёт в угол квадрата 33 × 33, но останется за границей круга.
        page.draw_line((46, 49), (50, 47), width=1.1, color=(.21, .36, .78))
        page.draw_line((46.5, 49), (49, 47), width=.58, color=(.05, .13, .52))
        page.draw_circle((51.8, 51.8), 1, color=None, fill=(.06, .16, .68))
        doc.save(tmp_path / "Чернила.pdf")
        d = RetouchDialog(None, doc, 0, RECT, "blue", .5, True)
        d.show()
        app.processEvents()
        yield d
        d.close()


def _click(view, x, y, scale):
    view.zoom(scale / view.transform().m11())
    app.processEvents()
    view.centerOn(x, y)
    app.processEvents()
    pos = view.mapFromScene(QPointF(x + .5, y + .5))
    assert view.viewport().rect().contains(pos)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)


def test_sample_preserves_ink_positions_alpha_and_export(editor, tmp_path):
    d = editor
    before = d.composed().copy()
    source = before[144:177, 124:157]
    y, x = np.ogrid[-16:17, -16:17]
    ink = (x*x + y*y <= 16**2) & (source[..., 3] > 0)
    assert source[-1, -1, 3] and not ink[-1, -1]
    assert len(np.unique(source[ink, :3], axis=0)) > 2
    assert len(np.unique(source[ink, 3])) > 1
    d.btn_pick.click()
    assert d.chk_sample.isVisible()
    d.chk_sample.setChecked(True)
    d.sp_size.setValue(33)
    _click(d.view, 140, 160, 5.25)
    assert d.btn_paint.isChecked() and d.sample is not None
    assert d.sp_size.value() == 33 and not d.strokes()
    _click(d.view, 350, 160, 12)
    assert len(d.strokes()) == 1
    stroke, = d.strokes()
    assert stroke.op == retouch.PAINT and stroke.sample is not None
    expected = before.copy()
    expected[144:177, 334:367][ink] = source[ink]
    np.testing.assert_array_equal(d.composed(), expected)
    d.btn_undo.click()
    np.testing.assert_array_equal(d.composed(), before)
    d.btn_redo.click()
    np.testing.assert_array_equal(d.composed(), expected)

    placement = fragment.Placement(str(tmp_path / "Чернила.pdf"), 0, RECT, 0, RECT, retouch=d.strokes())
    cropped = fragment.trim(expected, retouch=d.strokes())[0]
    with Image.open(io.BytesIO(placement.png())) as image:
        np.testing.assert_array_equal(np.asarray(image), cropped)
    dest = str(tmp_path / "Результат.pdf")
    fragment.apply(placement.src_path, [placement], dest).close()
    with pymupdf.open(dest) as doc:
        rgb, alpha = doc[0].get_images()[0][:2]
        with Image.open(io.BytesIO(doc.extract_image(alpha)["image"])) as mask:
            np.testing.assert_array_equal(np.asarray(mask.convert("L")), cropped[..., 3])
        with Image.open(io.BytesIO(doc.extract_image(rgb)["image"])) as image:
            visible = cropped[..., 3] > 0
            np.testing.assert_array_equal(np.asarray(image.convert("RGB"))[visible], cropped[visible, :3])


def test_empty_sample_and_switch_back_to_plain_paint(editor):
    d = editor
    d.btn_pick.click()
    d.chk_sample.setChecked(True)
    d.sp_size.setValue(21)
    _click(d.view, 350, 160, 8)
    assert d.btn_pick.isChecked() and d.sample is None and not d.strokes()
    _click(d.view, 140, 160, 8)
    assert d.btn_paint.isChecked() and d.sample is not None
    d.swatches["#e53935"].click()
    assert d.sample is None
    d.sp_size.setValue(1)
    _click(d.view, 350, 160, 8)
    assert d.strokes()[-1].sample is None
    assert tuple(d.composed()[160, 350]) == (229, 57, 53, 255)


def test_sample_preview_reset_size_and_single_pixel_picker(editor):
    d = editor
    d.resize(520, 390)
    d.btn_pick.click()
    d.chk_sample.click()
    d.sp_size.setValue(28)
    app.processEvents()
    vp = d.view.viewport()
    start = vp.mapTo(d, vp.rect().topLeft())
    _click(d.view, 140, 160, 7)
    app.processEvents()
    assert vp.mapTo(d, vp.rect().topLeft()) == start
    assert d.btn_sample.isVisible() and d.view.cursor_item.preview.width() == 28
    d.sp_size.setValue(12)
    d.sp_opacity.setValue(50)
    assert d.view.cursor_item.preview.width() == 12
    _click(d.view, 350, 160, 7)
    assert d.strokes()[0].sample.opacity == 128
    d.btn_sample.click()
    assert d.sp_size.value() == 28 and d.sp_opacity.value() == 100
    assert d.strokes()[0].sample.opacity == 128
    d.btn_pick.click()
    d.pick_pixel.click()
    assert d.view.picking and d.view.cursor_item.preview is None
    _click(d.view, 140, 160, 7)
    assert d.sample is None and d.btn_paint.isChecked()
    assert d.paint_color.getRgb() == tuple(d.composed()[160, 140])


def test_shown_original_only_supplies_missing_sample(editor):
    d = editor
    d.chk_orig.setChecked(True)
    d.btn_erase.click()
    d.sp_size.setValue(33)
    _click(d.view, 140, 160, 6)
    assert not d.composed()[150:170, 130:150, 3].any()
    d.btn_pick.click()
    d.chk_sample.click()
    _click(d.view, 140, 160, 6)
    assert d.sample is not None
    recovered = d.sample.image(33)
    assert recovered[5, 16, 3] == 0
    assert recovered[16, 16, 2] > recovered[16, 16, 0] and recovered[16, 16, 3] > 0
    assert "restored" not in vars(d.renderer)  # не требуется рассчитывать весь скан
    # Если в круге осталась хотя бы одна своя точка, скан под ней не примешивается.
    d.swatches["#e53935"].click()
    d.sp_size.setValue(1)
    _click(d.view, 140, 160, 6)
    d.btn_pick.click()
    d.sp_size.setValue(33)
    _click(d.view, 140, 160, 6)
    assert np.count_nonzero(d.sample.image(33)[..., 3]) == 1


def test_zoom_keeps_even_sample_under_cursor_and_tool_change_keeps_stroke(editor):
    d, v = editor, editor.view
    d.btn_pick.click()
    d.chk_sample.click()
    d.sp_size.setValue(28)
    _click(v, 140, 160, 5.25)
    assert d.sample is not None
    pos = v.mapFromScene(QPointF(164.4, 163.4))
    mark = v.viewportTransform().inverted()[0].map(QPointF(pos))
    v.place_cursor(mark)
    v.zoom(1.25)
    assert (v.viewportTransform().map(mark) - pos).manhattanLength() < .01
    assert v.cursor_item.rect().center() == QPointF(164, 163)
    QTest.mousePress(v.viewport(), Qt.LeftButton, pos=pos)
    d.btn_pick.click()
    QTest.mouseRelease(v.viewport(), Qt.LeftButton, pos=pos)
    stroke, = d.strokes()
    assert stroke.op == retouch.PAINT and stroke.sample == d.sample
