"""Живой предпросмотр использует геометрию, переносы и шрифт сохранённого PDF."""
from dataclasses import replace

import pymupdf as pdf
import pytest

from app.core import textedit as editor


@pytest.mark.parametrize("mode,rotation", [("line", 0), ("block", 90), ("scan", 270), ("add", 0)])
def test_fit_and_expand_match_export(mode, rotation):
    with pdf.open() as doc:
        page = doc.new_page(width=220, height=160)
        if mode in ("line", "block"):
            page.insert_text((20, 72), "Old", fontsize=12)
        elif mode == "scan":
            page.draw_rect((25, 65, 36, 76), fill=(0, 0, 0))
            raster = page.get_pixmap().tobytes("png")
            page.insert_image(page.rect, stream=raster)
        page.set_rotation(rotation)
        target = editor.spans(page)[0] if mode == "line" else editor.Target((18, 55, 59, 80))
        edit = editor.Edit(0, mode, target, "A longer replacement\nwith two lines", "Helvetica", 17)
        preview = editor.TextPreview(page, edit)
        with pytest.raises(editor.TextOverflow):
            preview.render(edit, 1)
        if mode != "line":
            size = preview.fit_size(edit)
            assert 1 <= size < edit.size
            preview.render(replace(edit, size=size), 1)
        unchanged = page.get_pixmap().samples
        expanded = preview.expand_box(edit)
        assert pdf.Rect(expanded).contains(pdf.Rect(target.rect)) and expanded != target.rect
        edit = replace(edit, text_rect=expanded)
        image, _ = preview.render(edit, 1)
        assert page.get_pixmap().samples == unchanged
        editor.apply(page, edit)
        assert "two" in page.get_text()
        assert image.samples == page.get_pixmap(clip=image.irect).samples


def test_preview_is_removed_on_cancel_and_fit_keeps_original(win, tmp_path):
    from app.ui.tab_text import EditDialog
    from e2e_lib import app, wait_until
    from PySide6.QtTest import QTest

    path = str(tmp_path / "source.pdf")
    with pdf.open() as doc:
        page = doc.new_page(width=220, height=160)
        page.insert_text((10, 52), "First")
        page.insert_text((65, 52), "Keep")
        doc.save(path)
    tab = win.text
    win.show_screen(tab)
    assert tab.open(path)
    target = editor.spans(tab.view.page)[0]
    dlg = EditDialog(tab, target)
    dlg.show()
    from PySide6.QtWidgets import QPlainTextEdit
    assert dlg.input.parentWidget() is dlg.page_editor.viewport()
    assert dlg.findChildren(QPlainTextEdit) == [dlg.input]
    assert dlg.page_editor.scene() is tab.view.scene()
    assert not dlg.font.isVisible()
    dlg.options_toggle.click()
    assert dlg.font.isVisible()
    dlg.options_toggle.click()
    dlg.input.selectAll()
    QTest.keyClicks(dlg.input, "An unusually long first label")
    assert wait_until(app, lambda: dlg.fit_button.isEnabled() and not dlg.apply_button.isEnabled(),
                      timeout=3), dlg.font_hint.text()
    dlg.fit_button.click()
    assert dlg.apply_button.isEnabled() and dlg.size.value() < target.size
    assert tab.view.preview_item is not None
    assert "First" in tab.doc[0].get_text() and tab.edits == []
    dlg.reject()
    assert tab.view.preview_item is None and tab.edits == []


def test_block_edit_keeps_same_line_across_font_changes(win, tmp_path):
    from app.ui.tab_text import EditDialog

    path = str(tmp_path / "invoice.pdf")
    with pdf.open() as doc:
        page = doc.new_page(width=400, height=220)
        page.insert_text((32, 68), "Total: ", fontname="helv", fontsize=14)
        x = 32 + pdf.get_text_length("Total: ", fontname="helv", fontsize=14)
        page.insert_text((x, 68), "100", fontname="hebo", fontsize=14)
        page.insert_text((32, 90), "Tax included", fontsize=14)
        doc.save(path)
    tab = win.text
    win.show_screen(tab)
    assert tab.open(path)
    tab.mode.setCurrentIndex(tab.mode.findData("block"))
    dialog = EditDialog(tab, editor.Target((15, 35, 155, 110)))
    assert dialog.input.toPlainText() == "Total: 100\nTax included"
    dialog.input.setPlainText(dialog.input.toPlainText().replace("100", "125"))
    dialog.submit()
    assert tab.doc[0].get_text().splitlines() == ["Total: 125", "Tax included"]
