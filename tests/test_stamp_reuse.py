"""Повторные вставки сохраняют прозрачность и не становятся отдельными объектами PDF."""
import pymupdf as pdf
import pytest
from PIL import Image, ImageDraw

from app.core.ink import to_png_bytes
from app.core.pdfutil import Cancelled, NRect
from app.core.stamps import StampPlacement, apply_stamps


def test_repeated_images_keep_alpha_without_image_objects(tmp_path):
    source, result = tmp_path / "source.pdf", tmp_path / "export.pdf"
    with pdf.open() as doc:
        for i in range(8):
            doc.new_page(width=240, height=180).set_rotation(i % 4 * 90)
        doc.save(source)
    images = []
    for alpha in (255, 128):
        image = Image.new("RGBA", (40, 30), (240, 16, 32, alpha))
        ImageDraw.Draw(image).rectangle((0, 0, 12, 9), fill=(240, 16, 32, 0))
        images.append(to_png_bytes(image))
    placements = []
    for page in range(8):
        for row in range(5):
            for col in range(2):
                x, y = col * .5, row * .2
                area = NRect(x + .02, y + .02, x + .42, y + .18)
                # В том числе равные изображения, загруженные раздельно.
                placements.append(StampPlacement(page, area, memoryview(images[col]).tobytes()))

    assert apply_stamps(source, result, placements) == len(placements)
    with pdf.open(result) as doc:
        assert not any(page.get_images() for page in doc)
        for page in doc:
            assert b"/fzImg" not in page.read_contents() and b"BI" in page.read_contents()
            pix = page.get_pixmap()
            y = int(.5 * pix.height)
            assert pix.pixel(int(.22 * pix.width), y) == (240, 16, 32)
            assert pix.pixel(int(.72 * pix.width), y) == pytest.approx((247, 135, 143), abs=2)
            assert pix.pixel(int(.55 * pix.width), int(.43 * pix.height)) == (255, 255, 255)
    previous = result.read_bytes()
    with pytest.raises(Cancelled):
        apply_stamps(source, result, placements, progress=lambda i, total: i < total // 2)
    assert result.read_bytes() == previous
