"""Проверки печатных полей на растровом бланке без текстового слоя PDF."""
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from app.core.ink import extract_ink
from pen_samples import HAND, SERIF, SERIF_B


@pytest.mark.parametrize("mode", ["any", "black"])
@pytest.mark.parametrize("shade", [148, 188, 210])
def test_faint_print_next_to_black_pen(mode, shade):
    page = Image.new("L", (460, 162), 255)
    d = ImageDraw.Draw(page)
    d.text((24, 4), "Иванов", 15, ImageFont.truetype(HAND, 47))
    d.text((24, 96), "(расшифровка подписи)", shade, ImageFont.truetype(SERIF, 24))
    alpha = extract_ink(np.asarray(page.convert("RGB")), mode=mode)[..., 3]
    assert not alpha[94:].any()
    assert (alpha[np.asarray(page) < 110] > 60).mean() > .97


@pytest.mark.parametrize("text,size", [("Сдал", 24), ("Дата", 14), ("М.П.", 12)])
def test_short_labels_with_descenders_or_small_dots(text, size):
    page = Image.new("RGB", (160, 60), "white")
    ImageDraw.Draw(page).text((12, 8), text, "black", ImageFont.truetype(SERIF, size))
    assert not extract_ink(np.asarray(page), mode="any")[..., 3].any()


@pytest.mark.parametrize("font,size", [(SERIF, 16), (SERIF_B, 20)])
def test_ink_spread_joining_neighbouring_letters(font, size):
    page = Image.new("L", (340, 70), 255)
    ImageDraw.Draw(page).text((16, 10), "Должность", 10, ImageFont.truetype(font, size))
    scan = page.filter(ImageFilter.MinFilter(3))
    assert not extract_ink(np.asarray(scan.convert("RGB")), mode="any")[..., 3].any()


def test_straight_hand_drawn_strokes_are_not_joined_type():
    page = Image.new("L", (360, 92), 255)
    d = ImageDraw.Draw(page)
    for x in range(25, 300, 58):
        d.line([(x, 18), (x, 66), (x + 29, 66), (x + 29, 17)], 20, width=3)
        d.line([(x + 14, 17), (x + 15, 65)], 20, width=3)
    alpha = extract_ink(np.asarray(page.convert("RGB")), mode="any")[..., 3]
    assert (alpha[np.asarray(page) < 90] > 60).mean() > .95


def test_repeated_italic_abbreviation_at_the_end_of_each_line():
    row = Image.new("L", (180, 56), 255)
    ImageDraw.Draw(row).text((72, 4), "руб.", 15, ImageFont.truetype(SERIF, 24))
    # Наклоняем надпись, чтобы не зависеть от системных курсивных шрифтов.
    italic = row.transform(row.size, Image.Transform.AFFINE, (1, .23, 0, 0, 1, 0),
                           Image.Resampling.BICUBIC, fillcolor=255)
    page = Image.new("L", (row.width, row.height * 3), 255)
    for i in range(3):
        page.paste(italic, (i, row.height * i))
    assert not extract_ink(np.asarray(page.convert("RGB")), mode="any")[..., 3].any()


@pytest.mark.parametrize("shade", [18, 168])
@pytest.mark.parametrize("text", ["Согласовано", "Екатерина"])
def test_handwritten_letters_of_equal_height_survive_second_pass(text, shade):
    page = Image.new("L", (350, 130), 255)
    d = ImageDraw.Draw(page)
    d.text((24, 6), text, shade, ImageFont.truetype(HAND, 26))
    d.text((24, 75), "Должность", 10, ImageFont.truetype(SERIF, 24))
    alpha = extract_ink(np.asarray(page.convert("RGB")), mode="any")[..., 3]
    assert (alpha[:60][np.asarray(page)[:60] < shade + 30] > 60).mean() > .95
    assert not alpha[65:].any()


def test_detached_fragment_next_to_pale_pen_is_not_a_stroke():
    page = Image.new("L", (230, 80), 255)
    d = ImageDraw.Draw(page)
    d.text((24, 6), "Согласовано", 168, ImageFont.truetype(HAND, 26))
    right = int(np.where(np.asarray(page) < 210)[1].max())
    d.arc((right + 5, 23, right + 13, 30), 180, 360, 168)
    alpha = extract_ink(np.asarray(page.convert("RGB")), mode="any")[..., 3]
    assert (alpha[:, :right] > 60).sum() > 350
    assert not alpha[:, right + 5:].any()
