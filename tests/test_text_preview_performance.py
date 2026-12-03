"""Один сеанс ввода переиспользует геометрию и копирует только выбранную страницу."""
from dataclasses import replace
from unittest.mock import patch

import pymupdf as pdf
from PIL import Image

from app.core import textedit as editor


def test_typing_reuses_page_geometry_and_collected_cell_borders(monkeypatch):
    with pdf.open() as doc:
        for _ in range(10):
            doc.new_page(width=800, height=800)
        page = doc[5]
        for row in range(15):
            for col in range(7):
                page.insert_text((20 + col * 100, 25 + row * 50), "Cell", fontsize=10)
        targets = editor.spans(page)
        target = targets[0]
        edit = editor.Edit(5, "line", target, "A", "Helvetica", 10)
        copied = []
        insert = pdf.Document.insert_pdf

        def copy_page(output, source, **kwargs):
            copied.append((len(source), kwargs["from_page"], kwargs["to_page"]))
            return insert(output, source, **kwargs)

        monkeypatch.setattr(pdf.Document, "insert_pdf", copy_page)
        with patch.object(editor, "spans", wraps=editor.spans) as scans, \
                patch.object(editor, "line_limits", wraps=editor.line_limits) as limits:
            preview = editor.TextPreview(page, edit, targets=targets)
            for text in ("A", "AB", "ABC", "ABCD"):
                edit = replace(edit, text=text)
                result, _ = preview.render(edit, 1)
            assert preview.fit_size(edit) == edit.size
            assert scans.call_count == 0
            assert limits.call_count == 1
            assert copied == [(10, 5, 5)]
        editor.apply(page, edit)
        assert result.samples == page.get_pixmap(clip=result.irect).samples


def test_single_jpeg_preview_matches_full_image_lookup(monkeypatch):
    import io

    with pdf.open() as doc:
        page = doc.new_page(width=200, height=300)
        with io.BytesIO() as raw:
            Image.new("RGB", (400, 600), (221, 216, 199)).save(raw, "JPEG")
            page.insert_image(page.rect, stream=raw.getvalue())
        edit = editor.Edit(0, "scan", editor.Target((10, 30, 110, 53)), "New", "Helvetica", 10)
        with patch.object(editor, "_image_key", wraps=editor._image_key) as hashed:
            preview = editor.TextPreview(page, edit)
            result, _ = preview.render(edit, 1)
            assert hashed.call_count == 0
            # Принудительно используем полное сопоставление изображений при экспорте.
            monkeypatch.setattr(pdf.Page, "get_image_bbox", lambda *args: pdf.Rect())
            editor.apply(page, edit)
            assert hashed.call_count == 1
        assert result.samples == page.get_pixmap(clip=result.irect).samples
