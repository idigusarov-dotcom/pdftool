"""Нативная строка и абзац после экспорта: геометрия, шрифт, соседний текст и рисунок."""
from dataclasses import replace

import pymupdf as pdf
import pytest

from app.core import textedit
from app.core.pdfutil import page_derotation


@pytest.mark.parametrize("rotation,font", [(0, "tibi"), (90, "hebi"), (180, "cobi"), (270, "coit")])
def test_replace_selectable_styled_line_on_scaled_cropped_page(tmp_path, rotation, font):
    source, output = str(tmp_path / "source.pdf"), str(tmp_path / "edited.pdf")
    with pdf.open() as doc:
        page = doc.new_page(width=450, height=620)
        page.insert_text((100, 224), "Original", fontsize=12, fontname=font)
        page.insert_text((100, 300), "KEEP", fontsize=13)
        page.set_cropbox(pdf.Rect(48, 50, 400, 560))
        page.set_rotation(rotation)
        doc.xref_set_key(page.xref, "UserUnit", "2.5")
        doc.save(source)

    with pdf.open(source) as doc:
        page = doc[0]
        target, neighbour = textedit.spans(page)
        edit = textedit.Edit(0, "line", target, "Résumé", size=target.size)
        preview, _ = textedit.TextPreview(page, edit).render(edit, 1)
    textedit.save(source, output, [edit], textedit.file_stamp(source))
    with pdf.open(output) as doc:
        page = doc[0]
        updated = next(t for t in textedit.spans(page) if t.text == "Résumé")
        assert updated.font == target.font and updated.size == pytest.approx(target.size, abs=.01)
        assert updated.origin == pytest.approx(target.origin, abs=.02)
        assert neighbour in textedit.spans(page)
        assert page.search_for("Résumé") and not page.search_for("Original")
        assert preview.samples == page.get_pixmap(clip=preview.irect).samples


@pytest.mark.parametrize("rotation", [0, 90])
def test_too_wide_glyph_can_fit_or_expand_without_losing_neighbour(tmp_path, rotation):
    source, output = str(tmp_path / "small-cell.pdf"), str(tmp_path / "result.pdf")
    with pdf.open() as doc:
        page = doc.new_page(width=260, height=230)
        page.draw_rect((25, 30, 220, 200), color=None, fill=(.75, .87, .92))
        page.insert_text((190, 160), "KEEP", fontsize=12)
        page.set_rotation(rotation)
        doc.save(source)
    with pdf.open(source) as doc:
        page = doc[0]
        # Высоты достаточно, но первая буква шире всей исходной рамки.
        r = pdf.Rect(42, 42, 48, 150) * page_derotation(page)
        edit = textedit.Edit(0, "block", textedit.Target(tuple(r)), "W", font="Helvetica", size=24)
        preview = textedit.TextPreview(page, edit)
        with pytest.raises(textedit.TextOverflow):
            preview.render(edit, 1)
        small = replace(edit, size=preview.fit_size(edit))
        assert small.size < 7
        preview.render(small, 1)
        enlarged = replace(edit, text_rect=preview.expand_box(edit))
        preview.render(enlarged, 1)
        keep = textedit.spans(page)[0]
        reference_drawings = page.get_drawings()
        outside = (pdf.Rect(keep.rect) * ~page_derotation(page)) + (-5, -5, 5, 5)
        reference = page.get_pixmap(clip=outside).samples
    textedit.save(source, output, [enlarged], textedit.file_stamp(source))
    with pdf.open(output) as doc:
        page = doc[0]
        assert page.search_for("W") and keep in textedit.spans(page)
        assert page.get_pixmap(clip=outside).samples == reference
        assert page.get_drawings()[0]["fill"] == reference_drawings[0]["fill"]
        assert page.get_drawings()[0]["rect"] == reference_drawings[0]["rect"]


def test_accent_above_page_edge_reports_overflow_before_export():
    with pdf.open() as doc:
        page = doc.new_page(width=240, height=150)
        page.insert_text((25, 22), "Base", fontsize=10)
        target = textedit.spans(page)[0]
        edit = textedit.Edit(0, "line", target, "Á", "Helvetica", 26)
        preview = textedit.TextPreview(page, edit)
        with pytest.raises(textedit.TextOverflow):
            preview.render(edit, 1)
        size = preview.fit_size(edit)
        assert 22 < size < 24
        textedit.apply(page, replace(edit, size=size))
        assert not page.search_for("Base") and page.search_for("Á")
