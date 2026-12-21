"""Как кисть с образцом воспроизводит исходные цвета, прозрачность и ритм штриха."""
from dataclasses import replace

import numpy as np
from PIL import Image

from app.core import retouch as rt


def _render(base, stroke, left=0, top=0, page=(48, 32)):
    h, w = base.shape[:2]
    box = (left, top, left + w, top + h)
    return rt.apply(base, None, (stroke,), box, page, "blue", True)


def test_sample_clips_edges_without_shifting_and_is_immutable():
    src = np.zeros((8, 8, 4), np.uint8)
    src[0, 0] = (41, 52, 200, 1)
    src[0, 1] = (50, 90, 166, 119)
    src[1, 0] = (34, 13, 144, 255)
    src[1, 1] = (245, 50, 7, 255)  # вне круглой кисти диаметром 4
    sample = rt.sample_ink(src, 0, 0, 4)
    assert sample is not None
    original = src.copy()
    src[0, 1], src[1, 0] = src[1, 0].copy(), src[0, 1].copy()
    assert rt.sample_ink(src, 0, 0, 4) != sample
    assert rt.sample_ink(src, 0, 0, 1).image(1)[0, 0, 3] == 1
    assert rt.sample_ink(src, 7, 7, 4) is None
    stroke = rt.Stroke(rt.PAINT, 2/48, ((.5, .5),), sample=sample)
    blank = np.zeros((32, 48, 4), np.uint8)
    out = _render(blank, stroke)
    expected = blank.copy()
    original[1, 1] = 0
    expected[16:18, 24:26] = original[:2, :2]
    np.testing.assert_array_equal(out, expected)
    # Отрезали половину образца. За границей ничего не заворачивается обратно.
    np.testing.assert_array_equal(_render(blank[:17, :25], stroke), expected[:17, :25])
    labels = rt.rasterize((stroke,), (0, 0, 48, 32), (48, 32))
    np.testing.assert_array_equal(labels == 4, out[..., 3] > 0)


def test_sample_drag_has_fixed_phase_across_retrace_crop_and_opacity():
    src = np.zeros((5, 5, 4), np.uint8)
    src[2] = [(15, 17, 107, 175), (28, 27, 159, 255), (0, 0, 0, 0),
              (61, 43, 195, 25), (86, 93, 197, 195)]
    sample = replace(rt.sample_ink(src, 2, 2, 5), opacity=128)
    stroke = rt.Stroke(rt.PAINT, 2.5/48, ((9.5/48, .5), (37.5/48, .5)), sample=sample)
    base = np.full((32, 48, 4), (32, 16, 11, 171), np.uint8)
    out = _render(base, stroke)
    again = replace(stroke, points=stroke.points + (stroke.points[0],))
    np.testing.assert_array_equal(_render(base, again), out)
    np.testing.assert_array_equal(_render(base[13:22, 17:40], stroke, 17, 13), out[13:22, 17:40])
    tile = src.copy()
    tile[2, :, 3] = [88, 128, 0, 13, 98]
    expected = Image.alpha_composite(Image.fromarray(base[14:19, 7:12]), Image.fromarray(tile))
    for x in range(7, 36, 5):
        np.testing.assert_array_equal(out[14:19, x:x + 5], np.asarray(expected))


def test_sample_resize_and_dpi_keep_colors_and_solid_interior():
    src = np.full((7, 7, 4), (52, 24, 132, 117), np.uint8)
    src[3, 3] = (27, 34, 119, 255)
    src[0, 0] = (180, 0, 0, 255)
    sample = rt.sample_ink(src, 3, 3, 7)
    stroke = rt.Stroke(rt.PAINT, 3.5/48, ((.25, .5), (.75, .5)), sample=sample)
    large = np.zeros((64, 96, 4), np.uint8)
    out = _render(large, stroke, page=(96, 64))
    assert np.all(out[26:38, 24:72, 3] > 0)
    colors = {tuple(c) for c in out[out[..., 3] > 0]}
    assert colors == {(52, 24, 132, 117), (27, 34, 119, 255)}
    stamp = replace(stroke, radius=7/48, points=((.5, .5),))
    resized = _render(large[:32, :48], stamp)
    np.testing.assert_array_equal(resized[9:23, 17:31], sample.image(14))
