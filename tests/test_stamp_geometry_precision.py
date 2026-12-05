"""Положение и ориентация самого оттиска на листах со смещённым началом координат PDF."""
import shutil
import subprocess

import numpy as np
import pymupdf as pdf
import pytest
from PIL import Image, ImageDraw

from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.core.stamps import StampPlacement, apply_stamps


AREA = NRect(.134, .247, .720, .753)
ROTATIONS = (0, 90, 180, 270) * 2


@pytest.fixture
def mixed_pages(tmp_path):
    source, result = tmp_path / "source.pdf", tmp_path / "stamped.pdf"
    with pdf.open() as doc:
        for i, rotation in enumerate(ROTATIONS):
            page = doc.new_page(width=400, height=400)
            page.draw_rect((-1000, -1000, 1500, 1500), color=None, fill=(.2, .6, .4))
            if i < 4:
                doc.xref_set_key(page.xref, "MediaBox", "[-70 -48 250 222]")
                doc.xref_set_key(page.xref, "CropBox", "[-49.5 -19 198.5 169]")
            else:
                # Второй формат наследует размеры из дерева страниц.
                parent = int(doc.xref_get_key(page.xref, "Parent")[1].split()[0])
                doc.xref_set_key(parent, "MediaBox", "[48 -137 368 133]")
                doc.xref_set_key(parent, "CropBox", "[67 -131.5 339 52.5]")
                doc.xref_set_key(page.xref, "MediaBox", "null")
                doc.xref_set_key(page.xref, "UserUnit", "1.5")
            page.set_rotation(rotation)
        doc.save(source)
    original = source.read_bytes()
    image = Image.new("RGBA", (60, 40))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 29, 19), fill="red")
    draw.rectangle((30, 0, 59, 19), fill=(0, 0, 255, 128))
    draw.rectangle((30, 20, 59, 39), fill="gold")
    png = to_png_bytes(image)
    assert apply_stamps(source, result, [StampPlacement(i, AREA, png) for i in range(len(ROTATIONS))]) == 8
    assert source.read_bytes() == original
    return source, result


def check_stamp_pixels(image):
    height, width = image.shape[:2]
    x0, y0, x1, y1 = AREA.to_pixels(width, height)
    background = image[4, 4].astype("int16")
    assert background == pytest.approx((51, 153, 102), abs=3)
    # Три окрашенных четверти задают также все четыре внешние границы штампа.
    ys, xs = np.where(np.abs(image.astype("int16") - background).max(axis=2) > 25)
    assert len(xs) and (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1) == pytest.approx((x0, y0, x1, y1), abs=1)
    translucent_blue = (background * 127 + np.array([0, 0, 255]) * 128) / 255
    for x, y, expected in ((.25, .25, (255, 0, 0)), (.75, .25, translucent_blue),
                           (.25, .75, background), (.75, .75, (255, 215, 0))):
        assert image[int(y0 + y * (y1 - y0)), int(x0 + x * (x1 - x0))] == pytest.approx(expected, abs=3)


def test_stamp_keeps_physical_bounds_orientation_and_alpha_on_offset_boxes(mixed_pages):
    source, result = mixed_pages
    with pdf.open(source) as before, pdf.open(result) as after:
        for i, page in enumerate(after):
            assert (page.mediabox, page.cropbox, page.rotation) == (before[i].mediabox, before[i].cropbox, ROTATIONS[i])
            expected_size = (248, 188) if i < 4 else (408, 276)
            if page.rotation in (90, 270):
                expected_size = expected_size[::-1]
            assert (page.rect.width, page.rect.height) == pytest.approx(expected_size)
            pixmap = page.get_pixmap(matrix=pdf.Matrix(2, 2), alpha=False)
            check_stamp_pixels(np.frombuffer(pixmap.samples, np.uint8).reshape(pixmap.height, pixmap.width, 3))


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="Poppler не установлен")
def test_offset_stamp_bounds_in_independent_pdf_renderer(mixed_pages, tmp_path):
    _, result = mixed_pages
    subprocess.run(["pdftoppm", "-cropbox", "-r", "144", "-png", result, tmp_path / "render"],
                   check=True, capture_output=True, timeout=60)
    images = list(tmp_path.glob("render-*.png"))
    assert len(images) == len(ROTATIONS)
    for path in images:
        with Image.open(path) as image:
            check_stamp_pixels(np.asarray(image.convert("RGB")))
