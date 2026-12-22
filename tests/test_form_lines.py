"""Линии бланка и ручка нарисованы раздельно, поэтому потерю штрихов можно измерить."""
from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from app.core.form_lines import strip_form_lines


@pytest.mark.parametrize(("kind", "angle"), [
    ("solid", 0), ("solid", -4.5), ("dashed", 2.4), ("vertical", -1.7), ("short", 1.3),
    ("dots", 0), ("dots", 6), ("sparse", -3.35), ("grid", 0), ("grid", 1.3),
])
def test_jpeg_rules_with_crossing_strokes(kind, angle):
    paper = Image.new("L", (640, 180), 255)
    pen = paper.copy()
    d = ImageDraw.Draw(paper)
    if kind == "vertical":
        d.line((305, 4, 305, 170), 40, 2)
    elif kind in ("dots", "sparse", "dashed"):
        step, length = {"dots": (9, 2), "sparse": (24, 7), "dashed": (18, 11)}[kind]
        for x in range(40, 580, step):
            d.line((x, 125, x + length - 1, 125), 40, 2)
    elif kind == "grid":
        for x in range(40, 601, 112):
            d.line((x, 65, x, 125), 40, 2)
        for y in (65, 125):
            d.line((40, y, 600, y), 40, 2)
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


def test_handwritten_underline_bends_gradually():
    pen = Image.new("L", (800, 165))
    ImageDraw.Draw(pen).line([(53, 111), (146, 109), (321, 106), (459, 109), (598, 115)], 255, 4)
    alpha = np.asarray(pen, np.float32) / 255
    np.testing.assert_array_equal(strip_form_lines(alpha), alpha)


def test_checkbox_with_cross_at_corners():
    paper = Image.new("L", (260, 140))
    pen = paper.copy()
    ImageDraw.Draw(paper).rectangle((106, 48, 150, 92), outline=255, width=3)
    d = ImageDraw.Draw(pen)
    d.line((96, 38, 160, 102), 255, 5)
    d.line((160, 38, 96, 102), 255, 5)
    hand = np.asarray(pen) > 0
    clear = np.asarray(pen.filter(ImageFilter.MaxFilter(5))) == 0
    result = strip_form_lines((np.asarray(paper) > 0) | hand)
    assert result[hand].mean() > .96
    assert not result[clear].any()
    # Обе диагонали остаются непрерывными и за пределами рамки.
    assert result[np.arange(38, 103), np.arange(96, 161)].all()
    assert result[np.arange(38, 103), np.arange(160, 95, -1)].all()


def test_table_reports_distinct_column_junctions_only():
    alpha = np.zeros((180, 400), np.float32)
    for x in (20, 84, 380):
        alpha[25:155, x - 1:x + 2] = 1
    for y in (25, 87, 154):
        alpha[y - 1:y + 2, 20:381] = 1
    grid = []
    result = strip_form_lines(alpha, grid=grid)
    assert not result.any()
    np.testing.assert_allclose([line.intercept for line, _ in grid], [20, 84, 380], atol=1)
    for _, junctions in grid:
        np.testing.assert_allclose(junctions, [25, 87, 154], atol=1)


@pytest.mark.parametrize(("angle", "color", "quality"), [
    (1.25, (29, 48, 142), 85),
    (-1.6, (30, 30, 30), 80),
])
def test_skewed_checkboxes_with_ticks_and_cross(angle, color, quality):
    paper = Image.new("L", (800, 310))
    pen = paper.copy()
    d = ImageDraw.Draw(pen)
    for y in (73, 157, 241):
        ImageDraw.Draw(paper).rectangle((662, y - 41, 706, y + 3), outline=255, width=3)
        if y == 157:
            d.line((654, y - 51, 719, y + 14), 255, 5)
            d.line((718, y - 51, 648, y + 14), 255, 5)
        else:
            d.line([(659, y - 29), (677, y + 2), (690, y - 16), (727, y - 58)], 255, 6)
    _check_scanned_form(paper, pen, angle, color, quality)


@pytest.mark.parametrize("angle", [1.25, -1.6])
@pytest.mark.parametrize("layout", [None, ImageFont.Layout.BASIC])
def test_blue_handwriting_on_skewed_dashes(angle, layout):
    paper = Image.new("L", (800, 310))
    pen = paper.copy()
    # На Mac Pillow может быть без RAQM. Расстояния между буквами
    # меняются на пиксель, и пунктир оказывается перекрыт в других местах.
    font = ImageFont.truetype(str(Path(__file__).resolve().parents[1] / "qa/fonts/MarckScript-Regular.ttf"),
                              56, layout_engine=layout)
    d = ImageDraw.Draw(paper)
    for y, step, length, width, text in (
        (76, 27, 15, 2, "16 мая"), (168, 12, 6, 3, "08.45"), (260, 39, 22, 2, "Зам. директора"),
    ):
        for x in range(219, 745, step):
            d.line((x, y, x + length - 1, y), 255, width)
        ImageDraw.Draw(pen).text((277, y + 2), text, font=font, anchor="ls", fill=255)
    _check_scanned_form(paper, pen, angle, (29, 48, 142), 85)


def _check_scanned_form(paper, pen, angle, color, quality):
    from app.core.ink import extract_ink

    paper, pen = (im.rotate(angle, Image.Resampling.BICUBIC) for im in (paper, pen))
    scan = Image.new("RGB", paper.size, (252, 251, 246))
    scan.paste((63, 63, 63), mask=paper)
    scan.paste(color, mask=pen)
    jpeg = io.BytesIO()
    scan.save(jpeg, "JPEG", quality=quality)
    with Image.open(jpeg) as decoded:
        result = extract_ink(np.asarray(decoded), mode="any")[..., 3] > 60
    hand = np.asarray(pen) > 135
    clear = np.asarray(pen.filter(ImageFilter.MaxFilter(5))) < 30
    assert result[hand].mean() > .98
    assert result[(np.asarray(paper) > 120) & clear].mean() < .02
