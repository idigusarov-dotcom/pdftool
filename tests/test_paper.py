"""Подбор цвета бумаги для ластика. Проверяем и саму область под чернилами."""
import numpy as np
import pytest

from app.core.paper import PaperMap


def background(scan):
    h, w = scan.shape[:2]
    return PaperMap(scan).region(0, 0, w, h)


@pytest.mark.parametrize("color", [(255, 255, 255), (229, 212, 178), (163, 211, 231), (0, 0, 0)])
def test_uniform_paper_keeps_exact_color_even_on_small_crop(color):
    for h, w in [(1, 1), (2, 57), (39, 3), (199, 282)]:
        source = np.full((h, w, 3), color, np.uint8)
        source.flags.writeable = False
        out = background(source)
        assert out.dtype == np.uint8
        np.testing.assert_array_equal(out, source)


def test_dense_ink_text_and_dust_on_tinted_paper():
    paper = np.full((253, 349, 3), (236, 218, 183), np.uint8)
    scanned = paper.copy()
    scanned[74:185, :] = (24, 58, 158)        # сплошные ряды без единого пикселя бумаги
    scanned[16:235, 137:213] = 18             # пересечение с плотной печатью
    scanned[30:57, ::3] = 75
    scanned[::11, ::19] = 10
    np.testing.assert_array_equal(background(scanned), paper)


def test_white_margins_do_not_bleed_into_tinted_scan():
    sheet = np.full((300, 420, 3), 255, np.uint8)
    sheet[50:250, 50:370] = (231, 211, 179)
    sheet[132:168, 50:370] = 0
    recovered = background(sheet)
    np.testing.assert_array_equal(recovered[150, 210], (231, 211, 179))
    np.testing.assert_array_equal(recovered[150, 12], (255, 255, 255))


@pytest.mark.parametrize("stroke", [(5, 5, 7), (15, 58, 137), (120, 216, 237)])
def test_gradient_and_scanner_noise_under_wide_strokes(stroke):
    y, x = np.mgrid[:242, :430]
    light = 249 - .14*x - .09*y
    paper = np.dstack((light, light - 4, light - 11))
    noise = np.random.default_rng(42).normal(0, 2, paper.shape)
    scanned = np.clip(np.rint(paper + noise), 0, 255).astype(np.uint8)
    stroke_area = np.s_[85:149, 62:377]
    scanned[stroke_area] = stroke
    restored = background(scanned)
    delta = np.abs(restored[stroke_area] - paper[stroke_area])
    assert delta.mean() < 1.5
    assert delta.max() < 5


def test_small_selection_with_single_mark():
    patch = np.full((3, 5, 3), (189, 217, 168), np.uint8)
    patch[1, 2] = 0
    np.testing.assert_array_equal(background(patch)[1, 2], patch[0, 0])
