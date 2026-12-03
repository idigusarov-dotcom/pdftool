"""Перенос на обрезанные страницы с разными /Rotate и /UserUnit в одном документе."""
import shutil
import subprocess

import pymupdf as pdf
import pytest
from PIL import Image

from app.core.fragment import Placement, apply
from app.core.pdfutil import NRect
from app.core.retouch import ERASE, Stroke


DST = NRect(.11, .26, .55, .62)
ROTATIONS = (0, 90, 180, 270) * 2


@pytest.fixture
def exported(tmp_path):
    source, target, result = [str(tmp_path / name) for name in ("source.pdf", "crop.pdf", "out.pdf")]
    with pdf.open() as doc:
        page = doc.new_page(width=100, height=60)
        page.draw_rect((0, 0, 50, 60), color=None, fill=(1, 0, 0))
        page.draw_rect((50, 0, 100, 60), color=None, fill=(0, 0, 1))
        doc.save(source)
    with pdf.open() as doc:
        for i, rot in enumerate(ROTATIONS):
            page = doc.new_page(width=380, height=450)
            page.set_cropbox(pdf.Rect(60, 40, 300, 340))
            page.set_rotation(rot)
            if i >= 4:
                doc.xref_set_key(page.xref, "UserUnit", "2.5")
        doc.save(target)
    erase = Stroke(ERASE, .09, ((.5, .15), (.5, .9)))
    placements = [Placement(source, 0, NRect(0, 0, 1, 1), i, DST, "none", retouch=(erase,))
                  for i in range(len(ROTATIONS))]
    apply(target, placements, result).close()
    return result


def _check(image):
    x0, y0, x1, y1 = DST.to_pixels(image.width, image.height)
    y = (y0 + y1) // 2
    for x, expected in ((x0 - 4, (255, 255, 255)),                  # исходная страница
                        (x0 + (x1 - x0) // 4, (255, 0, 0)),
                        ((x0 + x1) // 2, (255, 255, 255)),         # стёртая полоса
                        (x1 - (x1 - x0) // 4, (0, 0, 255))):
        assert image.getpixel((x, y)) == pytest.approx(expected, abs=4)


def test_rotated_userunit_export(exported):
    with pdf.open(exported) as doc:
        assert tuple(p.rotation for p in doc) == ROTATIONS
        for page in doc:
            pix = page.get_pixmap()
            _check(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="Poppler не установлен")
def test_rotated_userunit_export_in_poppler(exported, tmp_path):
    stem = str(tmp_path / "poppler")
    subprocess.run(["pdftoppm", "-cropbox", "-r", "72", "-png", exported, stem],
                   capture_output=True, check=True, timeout=60)
    outputs = sorted(tmp_path.glob("poppler-*.png"))
    assert len(outputs) == len(ROTATIONS)
    for path in outputs:
        with Image.open(path) as image:
            _check(image.convert("RGB"))
