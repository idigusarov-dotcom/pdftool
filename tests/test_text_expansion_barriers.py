"""Автоматическое расширение оставляет текст в ячейке и за пределами полей и ссылок."""
from dataclasses import replace

import pymupdf as pdf
import pytest

from app.core import textedit


@pytest.mark.parametrize("rotation", [0, 90])
@pytest.mark.parametrize("mode", ["line", "block"])
def test_expansion_stays_in_original_table_cell(mode, rotation):
    with pdf.open() as doc:
        page = doc.new_page(width=220, height=180)
        cell = pdf.Rect(25, 20, 82, 60)
        page.draw_rect(cell, width=1, fill=(.9, .8, .7))
        page.insert_text((32, 42), "Old", fontsize=12)
        page.set_rotation(rotation)
        target = textedit.spans(page)[0]
        edit = textedit.Edit(0, mode, target, "Small label", "Helvetica", 12)
        preview = textedit.TextPreview(page, edit)
        grown = pdf.Rect(preview.expand_box(edit))
        assert grown.contains(pdf.Rect(target.rect)) and (cell + (.5, .5, -.5, -.5)).contains(grown)
        with pytest.raises(textedit.TextOverflow):
            preview.expand_box(replace(edit, text="Extended words for a label that cannot fit in a small cell"))
        textedit.apply(page, replace(edit, text_rect=tuple(grown)))
        assert page.search_for("Small") and not page.search_for("Old")


@pytest.mark.parametrize("kind", ["field", "link"])
@pytest.mark.parametrize("rotation", [0, 90])
def test_expansion_avoids_interactive_area(kind, rotation):
    with pdf.open() as doc:
        page = doc.new_page(width=220, height=180)
        page.insert_text((32, 42), "Old", fontsize=12)
        area = pdf.Rect(15, 48, 210, 90)
        if kind == "field":
            field = pdf.Widget()
            field.field_name = "Input"
            field.field_type = pdf.PDF_WIDGET_TYPE_TEXT
            field.rect = area
            page.add_widget(field)
        else:
            page.insert_link({"kind": pdf.LINK_URI, "from": area, "uri": "https://example.com"})
        page.set_rotation(rotation)
        page = doc.reload_page(page)
        edit = textedit.Edit(0, "line", textedit.spans(page)[0], "Extended words for a label", "Helvetica", 12)
        grown = textedit.TextPreview(page, edit).expand_box(edit)
        assert not area.intersects(pdf.Rect(grown))
        textedit.apply(page, replace(edit, text_rect=grown))
        if kind == "field":
            assert next(page.widgets()).field_name == "Input"
        else:
            assert page.get_links()[0]["uri"] == "https://example.com"
