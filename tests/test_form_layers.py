"""Разделение печати и ручки при наличии или отсутствии объектов PDF."""
import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

from app.core.fragment import cut_parts
from app.core.ink import extract_ink, refine_ink
from app.core.pdfutil import NRect, render_page
from pen_samples import SERIF, SERIF_B


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_native_letter_preserves_pen_behind_it_and_ink_annotation(rotation):
    # Фон и перо одного цвета. Попиксельное сравнение с таким же листом
    # без шрифтовых объектов ловит вырезание всего прямоугольника буквы.
    rect = NRect(.09, .16, .86, .93)
    with pymupdf.open() as doc:
        page = doc.new_page(width=185.4, height=135.2)
        page.draw_bezier((36, 82), (69, 28), (78, 123), (115, 52), width=1.8)
        note = page.add_ink_annot([[(45, 37), (90, 88), (110, 67)]])
        note.set_colors(stroke=(.1, .2, .8))
        note.update()
        page.set_cropbox(pymupdf.Rect(10, 12, 176, 128))
        page.set_rotation(rotation)
        expected = cut_parts(doc, 0, rect, "any", dpi=150)[0]
        page.insert_text((50, 75), "X", fontsize=47)
        page.insert_text((108, 74), "A", fontsize=18, color=(.1, .2, .7))
        before = render_page(doc, 0, 150)
        auto, raw, (l, t, r, b), _ = cut_parts(doc, 0, rect, "any", dpi=150)
        np.testing.assert_array_equal(raw, before[t:b, l:r])
        np.testing.assert_array_equal(render_page(doc, 0, 150), before)
        assert page.get_text().strip() and len(list(page.annots())) == 1
        assert np.count_nonzero(raw.max(-1) < 140) > 400
        assert np.count_nonzero(expected[..., 3]) > 200
        np.testing.assert_array_equal(auto, expected)


def test_invisible_ocr_preserves_original_pixels():
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=90)
        page.draw_bezier((30, 43), (70, 5), (115, 89), (160, 50), width=2)
        rect = NRect(.1, .1, .9, .9)
        expected = cut_parts(doc, 0, rect, "any", dpi=144)[0]
        page.insert_text((32, 54), "HIDDEN", fontsize=30, render_mode=3)
        auto = cut_parts(doc, 0, rect, "any", dpi=144)[0]
        np.testing.assert_array_equal(expected, auto)
        assert auto[..., 3].max() > 200


@pytest.mark.parametrize("angle", [0, 1.3, -1.6])
def test_printed_number_column_and_handwritten_marks(angle):
    page = Image.new("RGB", (580, 280), "white")
    d = ImageDraw.Draw(page)
    for x in (24, 98, 398, 558):
        d.line((x, 20, x, 259), "black", width=3)
    for y in (20, 85, 172, 259):
        d.line((24, y, 558, y), "black", width=3)
    for i, (y, label) in enumerate([(62, "Список"), (138, "Материалы"), (225, "Документы")]):
        d.text((44, y), str(i) if i else "№", "black",
               font=ImageFont.truetype(SERIF if i else SERIF_B, 26), anchor="ls")
        d.text((124, y), label, "black", font=ImageFont.truetype(SERIF, 26), anchor="ls")
        if i:
            d.line([(427, y-18), (449, y+7), (486, y-31)], (21, 37, 132), width=6)
    scan = np.asarray(page.rotate(angle, Image.Resampling.BICUBIC, fillcolor="white"))
    alpha = extract_ink(scan, mode="any")[..., 3]
    assert not alpha[:, :370].any()
    assert (alpha[scan[..., 2].astype(int) - scan[..., 0] > 80] > 100).mean() > .98


def test_second_pass_uses_distinct_ink_tones_and_preserves_crossing():
    page = Image.new("RGB", (480, 160), "white")
    draw = ImageDraw.Draw(page)
    for y in (48, 113):
        draw.text((24, y), "Подпись представителя", (76, 76, 76), font=ImageFont.truetype(SERIF, 26), anchor="ls")
    draw.line((55, 102, 329, 110), (18, 18, 18), width=4)
    source = np.asarray(page)
    auto = extract_ink(source, mode="any")
    drop = refine_ink(auto, source, "any")
    pen = source[..., 0] == 18
    print_only = (source[..., 0] == 76) & (auto[..., 3] > 80)
    assert not drop[pen].any()
    assert print_only.sum() > 100
    assert drop[print_only].mean() > .65


def test_same_tone_letters_touching_a_long_stroke():
    page = Image.new("RGB", (580, 150), "white")
    d = ImageDraw.Draw(page)
    color = (30, 30, 30)
    for y in (41, 98):
        d.text((24, y), "Заявитель проверил документы", color,
               font=ImageFont.truetype(SERIF, 26), anchor="ls")
    stroke = Image.new("L", page.size)
    ImageDraw.Draw(stroke).line((135, 95, 430, 95), 255, width=4)
    page.paste(color, (0, 0, *page.size), mask=stroke)
    source = np.asarray(page)
    auto = extract_ink(source, mode="any")
    drop = refine_ink(auto, source, "any")
    visible = auto[..., 3] > 60
    pen = np.asarray(stroke) > 0
    assert visible[pen].all() and not drop[pen].any()
    assert (visible & ~pen).sum() > 1000
    assert drop[visible & ~pen].mean() > .7
