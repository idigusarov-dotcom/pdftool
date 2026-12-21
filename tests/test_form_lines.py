"""Линии бланка и ручка нарисованы раздельно, поэтому потерю штрихов можно измерить."""
from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from app.core.form_lines import strip_form_lines


@pytest.mark.parametrize(("kind", "angle"), [
    ("solid", 0), ("solid", -4.5), ("dashed", 2.4), ("vertical", -1.7), ("short", 1.3),
])
def test_jpeg_rules_with_crossing_strokes(kind, angle):
    paper = Image.new("L", (640, 180), 255)
    pen = paper.copy()
    d = ImageDraw.Draw(paper)
    if kind == "vertical":
        d.line((305, 4, 305, 170), 40, 2)
    elif kind == "dashed":
        for x in range(40, 580, 18):
            d.line((x, 125, x + 10, 125), 40, 2)
    else:
        d.line((40, 125, 120 if kind == "short" else 580, 125), 40, 2)

    d = ImageDraw.Draw(pen)
    d.ellipse((75, 33, 154, 144), outline=30, width=4)
    d.line((168, 40, 230, 154, 298, 55, 329, 139, 356, 56, 440, 148), 30, 4)
    paper, pen = (im.rotate(angle, Image.Resampling.BICUBIC, fillcolor=255) for im in (paper, pen))
    scan = ImageChops.darker(paper, pen).filter(ImageFilter.GaussianBlur(.64))
    jpeg = io.BytesIO()
    scan.save(jpeg, "JPEG", quality=61)
    with Image.open(jpeg) as decoded:
        alpha = np.clip((230 - np.asarray(decoded, np.float32)) / 40, 0, 1)
    result = strip_form_lines(alpha)
    hand = np.asarray(pen) < 150
    line = np.asarray(paper) < 150
    clear = np.asarray(pen.filter(ImageFilter.MinFilter(5))) > 245
    assert (result[hand] > .35).mean() > .99
    assert (result[line & hand] > .35).mean() > .9
    assert (result[line & clear] > .35).mean() < .02


def test_preserve_caps_loops_and_dot():
    pen = Image.new("L", (400, 110))
    d = ImageDraw.Draw(pen)
    d.line([(30, 75), (35, 22), (102, 22), (105, 75)], 255, 5)
    d.line([(150, 78), (150, 18), (195, 18)], 255, 5)
    d.ellipse((220, 15, 350, 70), outline=255, width=5)
    d.ellipse((360, 72, 364, 76), fill=255)
    alpha = np.asarray(pen, np.float32) / 255
    np.testing.assert_array_equal(strip_form_lines(alpha), alpha)


def test_bottom_rule_ignores_protected_ink_and_preserves_input():
    alpha = np.zeros((80, 320), np.float32)
    alpha[-2:] = 1
    alpha[-3] = .25
    protected = np.zeros_like(alpha, bool)
    protected[-4:, 92:118] = True
    result = strip_form_lines(alpha, protected=protected)
    assert result.dtype == np.float32
    assert alpha[-1].all()
    np.testing.assert_array_equal(result, alpha * protected)


def test_long_pen_flourish_above_rule_is_kept():
    # У подписи может быть почти прямой росчерк параллельно строке бланка.
    pen = Image.new("L", (720, 190))
    d = ImageDraw.Draw(pen)
    d.line([(185, 87), (264, 44), (197, 149), (305, 83)], 255, 7)
    d.line([(298, 141), (472, 136)], 255, 8)
    hand = np.asarray(pen, np.float32) / 255
    alpha = hand.copy()
    alpha[158:161, 30:696] = 1
    np.testing.assert_array_equal(strip_form_lines(alpha), hand)


def test_clipped_caption_cannot_hide_main_rule():
    alpha = np.zeros((155, 880), np.float32)
    alpha[130:134, 115:] = 1
    # В рамку попали только верхние пиксели части печатных букв под строкой.
    for x in range(330, 595, 14):
        alpha[-1, x:x + 8] = 1
    assert not strip_form_lines(alpha)[125:140].any()
