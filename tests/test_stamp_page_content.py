"""Подпись и штамп после сохранения — часть содержимого страницы, не вставленный объект."""
import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageDraw

from app.core import fragment as fr
from app.core import imageinsert, signatures
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.core.stamps import StampPlacement, apply_stamps


def _logo():
    image = Image.new("RGBA", (8, 4), (0, 0, 0, 0))
    image.paste((255, 0, 0, 255), (0, 0, 2, 4))
    image.paste((0, 0, 255, 128), (6, 0, 8, 4))
    return to_png_bytes(image)


def _page(path, rotation=0):
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=160)
        page.draw_rect(page.rect, color=None, fill=(0, 1, 0))
        page.set_rotation(rotation)
        doc.save(path)
    return path


def assert_painted_not_inserted(path, *, source_images=0):
    with pymupdf.open(path) as doc:
        for page in doc:
            images = page.get_images(full=True)
            assert len(images) == source_images
            assert all(not image[1] for image in images)
            contents = page.read_contents()
            assert b"BI" in contents and b"/fzImg" not in contents
            resources = doc.xref_get_key(page.xref, "Resources/XObject")
            assert resources[0] == "null" or "/fzImg" not in resources[1]


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_saved_stamp_is_page_content(tmp_path, rotation):
    source = _page(tmp_path / "source.pdf", rotation)
    out = tmp_path / "stamped.pdf"
    rect = NRect(.15, .25, .75, .78)
    assert apply_stamps(source, out, [StampPlacement(0, rect, _logo())]) == 1
    assert_painted_not_inserted(out)
    with pymupdf.open(out) as doc:
        pix = doc[0].get_pixmap()

        def pixel(px, py):
            return pix.pixel(int(px * pix.width), int(py * pix.height))

        assert pixel(.20, .35) == (255, 0, 0)
        assert pixel(.45, .35) == (0, 255, 0)
        assert pixel(.70, .35) == pytest.approx((0, 127, 128), abs=2)


def test_saved_signature_is_page_content(tmp_path):
    acts, receipts, out = tmp_path / "acts.pdf", tmp_path / "receipts.pdf", tmp_path / "signed.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=200)
        page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
        page.draw_bezier((40, 150), (80, 110), (120, 170), (180, 130), color=(0.1, 0.2, 0.8), width=3)
        doc.save(acts)
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=200)
        page.draw_rect(page.rect, color=None, fill=(1, 1, 0.9))
        doc.save(receipts)
    src, dst = NRect(0.08, 0.45, 0.70, 0.90), NRect(0.20, 0.30, 0.80, 0.70)
    job = signatures.TransferJob(str(acts), str(receipts), [0], src_rect=src, dst_rect=dst,
                                 ink_mode="blue", trim_left=False)
    report = signatures.apply_transfer(job, str(out))
    assert report["placed"] == [(0, 0)]
    assert_painted_not_inserted(out)
    with pymupdf.open(out) as signed, pymupdf.open(receipts) as plain:
        after = np.frombuffer(signed[0].get_pixmap(dpi=72).samples, np.uint8)
        before = np.frombuffer(plain[0].get_pixmap(dpi=72).samples, np.uint8)
    assert (np.abs(after.astype(int) - before.astype(int)) > 30).sum() > 80


def test_saved_fragment_and_image_are_page_content(tmp_path):
    source, target, stamped, pictured = (tmp_path / name for name in
                                          ("source.pdf", "target.pdf", "fragment.pdf", "image.pdf"))
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=160)
        page.draw_rect(pymupdf.Rect(20, 20, 90, 70), color=None, fill=(0.1, 0.2, 0.8))
        doc.save(source)
        doc.save(target)
    placement = fr.Placement(str(source), 0, NRect(.08, .08, .5, .5), 0, NRect(.4, .4, .9, .85), "none")
    fr.apply(str(target), [placement], str(stamped)).close()
    assert_painted_not_inserted(stamped)
    image = Image.new("RGBA", (30, 20), (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((0, 0, 14, 19), fill=(255, 0, 0, 255))
    ImageDraw.Draw(image).rectangle((15, 0, 29, 19), fill=(0, 0, 255, 100))
    blank = tmp_path / "blank.pdf"
    with pymupdf.open() as doc:
        doc.new_page(width=200, height=160).draw_rect(doc[0].rect, color=None, fill=(1, 1, 1))
        doc.save(blank)
    imageinsert.insert_image(str(blank), image, NRect(.1, .1, .5, .4), [0], str(pictured))
    assert_painted_not_inserted(pictured)
    with pymupdf.open(pictured) as doc:
        pix = doc[0].get_pixmap()
        assert pix.pixel(int(.2 * pix.width), int(.2 * pix.height)) == (255, 0, 0)
        assert pix.pixel(int(.4 * pix.width), int(.2 * pix.height)) == pytest.approx((155, 155, 255), abs=3)
        assert doc.xref_get_key(doc[0].xref, "Resources/XObject")[0] == "null"
