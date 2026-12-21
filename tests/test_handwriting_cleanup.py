"""Проверка очистки в режиме «всё, кроме белого» на вымышленных бланках."""
from pathlib import Path

import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

from app.core.fragment import cut_parts
from app.core.ink import extract_ink
from app.core.pdfutil import NRect
from pen_samples import SERIF


@pytest.mark.parametrize("size", [16, 24, 33, 42])
def test_print_only_is_transparent_even_without_taller_pen_strokes(size):
    page = Image.new("RGB", (size * 15, size * 5), "white")
    d = ImageDraw.Draw(page)
    font = ImageFont.truetype(SERIF, size)
    for i, text in enumerate(("Дата", "(Ф.И.О.)", "М.П.")):
        d.text((size + 4 * size * i, 5), text, "black", font)
    d.line((size, size * 3, size * 14, size * 3), "black", width=2)
    d.text((size, 3 * size + 4), "(расшифровка подписи)", "black", font)
    result = extract_ink(np.asarray(page), mode="any")
    assert not result[..., 3].any()


@pytest.mark.parametrize("font", ["BadScript-Regular.ttf", "Caveat.ttf", "MarckScript-Regular.ttf"])
def test_handwritten_words_on_straight_baseline_are_not_print(font):
    # Ровная базовая линия и одинаковая высота ещё не означают, что это бланк.
    face = ImageFont.truetype(str(Path(__file__).resolve().parents[1] / "qa/fonts" / font), 42)
    page = Image.new("RGB", (500, 140), "white")
    d = ImageDraw.Draw(page)
    d.text((15, 5), "Подпись", "black", face)
    d.text((15, 65), "Принял", "black", face)
    rgb = np.asarray(page)
    alpha = extract_ink(rgb, mode="any")[..., 3]
    for rows in (slice(0, 70), slice(70, 140)):
        assert (alpha[rows][rgb[rows, :, 0] < 125] > 60).mean() > .9


@pytest.mark.parametrize("x1,y0,y1", [(136, 19, 75), (139, 20, 76), (142, 19.8, 73)])
def test_selection_through_printed_rows(x1, y0, y1):
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=100)
        for x, y, text in [(20, 20, "Подпись представителя"), (36, 80, "(расшифровка подписи)"), (134, 49, "Дата")]:
            page.insert_text((x, y), text, fontsize=8, fontname="Inter", fontfile=SERIF)
        page.draw_line((22, 59), (189, 59), color=(0, 0, 0), width=.6)
        page.draw_bezier((50, 39), (72, 17), (80, 81), (105, 30), color=(0, 0, .7), width=1.5)
        rect = NRect(.04, y0 / 100, x1 / 200, y1 / 100)
        auto, crop, box, page_px = cut_parts(doc, 0, rect, "any")
    assert box == rect.to_pixels(*page_px)
    alpha = auto[..., 3]
    assert alpha.shape == crop.shape[:2] == (box[3] - box[1], box[2] - box[0])
    printed = crop.max(-1) < 140
    ink = crop[..., 2].astype(int) - crop[..., 0] > 120
    assert printed.sum() > 1000 and not (alpha[printed] > 60).any()
    assert ink.sum() > 1000 and (alpha[ink] > 100).mean() > .98


@pytest.mark.parametrize("border", [1, 6, 14])
def test_dark_photo_with_white_page_edge_has_no_bottom_band(border):
    h, w = 260, 680
    y, x = np.mgrid[:h, :w]
    lum = 148 - 40 * x / w - 24 * y / h
    rgb = np.stack((lum, lum * .95, lum * .87), axis=-1).astype(np.uint8)
    rgb[90:150, 210:215] = (12, 12, 38)
    rgb = np.pad(rgb, ((0, border), (0, 0), (0, 0)), constant_values=255)
    alpha = extract_ink(rgb, mode="any")[..., 3]
    assert (alpha[90:150, 210:215] > 100).mean() > .95
    assert not (alpha[h-45:] > 60).any()


@pytest.mark.parametrize("font,size,text", [
    ("Caveat.ttf", 32, "Климов"),
    ("BadScript-Regular.ttf", 32, "Иванов"),
    ("BadScript-Regular.ttf", 60, "Иванов"),
    ("BadScript-Regular.ttf", 42, "20.12.2026"),
])
def test_aligned_surname_or_date_is_not_a_label_or_dotted_rule(font, size, text):
    face = ImageFont.truetype(str(Path(__file__).resolve().parents[1] / "qa/fonts" / font), size)
    page = Image.new("RGB", (480, 120), "white")
    ImageDraw.Draw(page).text((24, 4), text, "black", face)
    rgb = np.asarray(page)
    alpha = extract_ink(rgb, mode="any")[..., 3]
    assert (alpha[rgb[..., 0] < 130] > 60).mean() > .95


def test_dark_blue_pen_line_is_not_a_rule():
    rgb = np.full((120, 480, 3), 255, np.uint8)
    rgb[76:79, 45:370] = (3, 6, 30)
    rgb[96:99, 10:452] = (25, 25, 25)
    alpha = extract_ink(rgb, mode="any")[..., 3]
    assert (alpha[76:79, 45:370] > 100).all()
    assert not alpha[96:].any()
