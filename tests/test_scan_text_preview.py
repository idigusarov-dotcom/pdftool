"""Автоматическое расширение и точность предпросмотра на растровых документах."""
import io
from dataclasses import replace

import pymupdf as pdf
import pytest
from PIL import Image, ImageDraw, ImageFont

from app.core import ocr, textedit
from app.core.pdfutil import page_derotation
from app.core.resources import resource


def _scan(path, rotation=0, scaled=False):
    image = Image.new("RGB", (480, 280), (229, 219, 196))
    ink = ImageDraw.Draw(image)
    ink.rectangle((48, 48, 75, 64), fill=(34, 33, 66))
    ink.rectangle((40, 92, 155, 111), fill=(45, 45, 65))
    stream = io.BytesIO()
    image.save(stream, "JPEG", quality=90)
    with pdf.open() as doc:
        page = doc.new_page(width=240, height=140)
        page.insert_image(page.rect, stream=stream.getvalue())
        if scaled:
            page.set_cropbox(pdf.Rect(10, 9, 230, 130))
            doc.xref_set_key(page.xref, "UserUnit", "2")
        page.set_rotation(rotation)
        doc.save(path)


def test_scan_expands_into_free_space_and_keeps_printed_neighbour(tmp_path):
    src, out = str(tmp_path / "source.pdf"), str(tmp_path / "result.pdf")
    _scan(src)
    target = textedit.Target((20, 15, 74, 42))
    edit = textedit.Edit(0, "scan", target, "A longer sentence", "Helvetica", 13)
    with pdf.open(src) as doc:
        preview = textedit.TextPreview(doc[0], edit)
        expanded = preview.expand_box(edit)
        assert expanded[2] > target.rect[2] and expanded[3] < 46
        # У этого PDF нет текстового слоя. Полоса снизу напечатана в самих пикселях.
        bad_edit = replace(edit, text_rect=(20, 15, 74, 80))
        with pytest.raises(textedit.TextOverflow, match="скане"):
            preview.render(bad_edit, 1)
        with pytest.raises(textedit.TextOverflow, match="скане"):
            textedit.save(src, out, [bad_edit], textedit.file_stamp(src))
        edit = replace(edit, text_rect=expanded)
        shown, _ = preview.render(edit, 1)
        textedit.save(src, out, [edit], textedit.file_stamp(src))
    with pdf.open(out) as saved:
        assert saved[0].get_pixmap(clip=shown.irect).samples == shown.samples
        assert saved[0].get_pixmap().pixel(40, 50) == pytest.approx((45, 45, 65), abs=6)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_scan_preview_matches_saved_rotated_cropped_user_unit(tmp_path, rotation):
    src, out = str(tmp_path / "source.pdf"), str(tmp_path / "result.pdf")
    _scan(src, rotation, scaled=True)
    target = textedit.Target((20, 20, 128, 64))
    edit = textedit.Edit(0, "scan", target, "XY", "Helvetica", 13, color=0xaa2020)
    scale = pdf.Matrix(1.5, 1.5)
    with pdf.open(src) as doc:
        page = doc[0]
        ink = textedit.ink_color(page, (41, 40))
        assert tuple(round(c * 255) for c in ink) == pytest.approx((34, 33, 65), abs=3)
        shown, _ = textedit.TextPreview(page, edit).render(edit, scale.a)
        clip = (pdf.Rect(target.rect) * ~page_derotation(page)) + (-3, -3, 3, 3)
        textedit.save(src, out, [edit], textedit.file_stamp(src))
    with pdf.open(out) as saved:
        page = saved[0]
        actual = page.get_pixmap(matrix=scale, clip=clip)
        assert shown.irect == actual.irect and shown.samples == actual.samples
        assert page.get_text().strip() == "XY"
        image = saved.extract_image(page.get_images()[0][0])
        assert min(Image.open(io.BytesIO(image["image"])).convert("RGB").getpixel((60, 56))) >= 240


def test_scaled_rotated_scan_ocr_finds_text_and_returns_its_page_coordinates():
    image = Image.new("RGB", (480, 140), "white")
    font = ImageFont.truetype(resource("ui", "assets", "fonts", "Inter-Regular.ttf"), 35)
    ImageDraw.Draw(image).text((26, 41), "Inventory 12345", fill="black", font=font)
    raw = image.transpose(Image.Transpose.ROTATE_90)
    stream = io.BytesIO()
    raw.save(stream, "PNG")
    with pdf.open() as doc:
        page = doc.new_page(width=raw.width / 2, height=raw.height / 2)
        page.insert_image(page.rect, stream=stream.getvalue())
        page.set_rotation(90)
        doc.xref_set_key(page.xref, "UserUnit", "2")
        page = doc.reload_page(page)
        crop = pdf.Rect(16, 35, 311, 98) * page_derotation(page)
        line, = ocr.recognize_lines(page, crop)
        assert line.text == "Inventory 12345"
        box = pdf.Rect(line.rect) * ~page_derotation(page)
        assert tuple(box) == pytest.approx((29, 50, 290, 82), abs=3)
