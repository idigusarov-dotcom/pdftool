"""Ручка, сдвинутые каналы сканера и печатная подложка на вымышленных бланках."""
import io

import numpy as np
import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from app.core.ink import extract_ink
from pen_samples import SERIF_B


def _scan(paper, pen):
    image = Image.new("RGB", (480, 210), paper)
    form = ImageDraw.Draw(image)
    form.text((18, 10), "ПОДПИСЬ  ДАТА  ОТВЕТСТВЕННЫЙ", font=ImageFont.truetype(SERIF_B, 22), fill=(35, 35, 43))
    form.line((10, 74, 470, 80), width=4, fill=(35, 35, 43))
    form.line((10, 192, 470, 192), width=3, fill=(35, 35, 43))
    red, green, blue = image.split()
    image = Image.merge("RGB", (red, green, ImageChops.offset(blue, 1, 0)))
    if pen:
        ink = ImageDraw.Draw(image)
        ink.line((25, 166, 455, 166), width=4, fill=pen)  # длинная черта подписи
        ink.line((360, 45, 380, 114), width=5, fill=pen)  # пересечение с наклонной строкой
        ink.line((50, 142, 60, 109, 71, 142), width=4, fill=pen)
        ink.ellipse((79, 136, 84, 141), fill=pen)
    data = io.BytesIO()
    image.filter(ImageFilter.GaussianBlur(.45)).save(data, format="JPEG", quality=65)
    with Image.open(data) as decoded:
        return np.asarray(decoded)


@pytest.mark.parametrize("paper", [(245, 245, 245), (243, 241, 233), (214, 223, 236), (228, 208, 162)])
@pytest.mark.parametrize("mode", ["blue", "any"])
def test_blue_ignores_chromatic_print_fringes_but_keeps_underlining_and_dot(paper, mode):
    alpha = extract_ink(_scan(paper, (26, 45, 165)), mode=mode)[..., 3]
    assert (alpha[:42] > 60).sum() < 15
    assert (alpha[70:87, :344] > 60).sum() < 15
    assert (alpha[184:] > 60).sum() < 15
    assert (alpha[166, 28:452] > 100).mean() > .99
    assert (alpha[53:109, 355:386].max(1) > 100).all()
    assert alpha[137:141, 80:84].max() > 150


def test_pale_blue_horizontal_pen_on_printed_form():
    alpha = extract_ink(_scan((245, 245, 245), (159, 177, 220)), mode="blue")[..., 3]
    assert (alpha[166, 28:452] > 75).mean() > .95
    assert (alpha[184:] > 60).sum() < 15


def test_yellow_form_without_pen_is_empty():
    alpha = extract_ink(_scan((228, 208, 162), None), mode="blue")[..., 3]
    assert not alpha.any()
