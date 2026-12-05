"""Штампы получают результат открытого инструмента с текущими правками и страницей."""
import numpy as np
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QModelIndex
from PySide6.QtWidgets import QMessageBox

from app.core import stamps, textedit
from app.core.ink import to_png_bytes
from app.core.pdfutil import Cancelled, NRect, PdfError
from app.ui import stamp_output
from app.ui.stamp_target import for_screen, from_pdf, key_for_screen


def document(path, titles):
    with pymupdf.open() as pdf:
        for title in titles:
            pdf.new_page(width=200, height=200).insert_text((10, 25), title)
        pdf.save(path)
    return str(path)


def test_pages_merge_sort_and_live_text_keep_output_page(win, tmp_path):
    source = document(tmp_path / "source.pdf", ("One", "Two", "Three"))
    second = document(tmp_path / "second.pdf", ("Last",))
    tab = win.pages
    tab.open(source)
    assert tab.grid.model().moveRow(QModelIndex(), 2, QModelIndex(), 0)
    tab.grid.setCurrentRow(1)
    tab.rotate(90)
    pages = for_screen(tab)
    assert pages.page == 1 and pages.direct_path is None
    tab.grid.setCurrentRow(2)
    assert key_for_screen(tab) == (pages.context, pages.layout)
    out = tmp_path / "pages.pdf"
    pages.write(out)
    with pymupdf.open(out) as pdf:
        assert [(p.get_text().strip(), p.rotation) for p in pdf] == [("Three", 0), ("One", 90), ("Two", 0)]
    assert tab.is_dirty()
    tab.add_files([second, source])
    tab.merge_list.setCurrentRow(1)
    merge = for_screen(tab)
    assert merge.page == 1 and merge.context != pages.context
    assert key_for_screen(tab, mode="pages") == (pages.context, pages.layout)
    out = tmp_path / "merge.pdf"
    merge.write(out)
    with pymupdf.open(out) as pdf:
        assert [p.get_text().strip() for p in pdf] == ["Last", "One", "Two", "Three"]
    assert {source, second} <= set(merge.inputs)

    sort = win.sort
    sort.open(source)
    sort.set_values(["3", "1", "2"])
    sort.table.setCurrentCell(1, 1)
    target = for_screen(sort)
    assert target.page == 1
    out = tmp_path / "sort.pdf"
    target.write(out)
    with pymupdf.open(out) as pdf:
        assert [p.get_text().strip() for p in pdf] == ["Two", "Three", "One"]

    text = win.text
    assert text.open(source, 1)
    before = key_for_screen(text)
    line = textedit.spans(text.doc[1])[0]
    text.change([textedit.Edit(1, "line", line, "New")])
    target = for_screen(text)
    assert target.page == 1 and target.direct_path is None and (target.context, target.layout) == before
    text.page_num.setValue(3)
    out = tmp_path / "text.pdf"
    target.write(out)
    with pymupdf.open(out) as pdf:
        assert pdf[1].get_text().strip() == "New"
    assert text.number == 2 and text.is_dirty()
    with pymupdf.open(source) as pdf:
        assert pdf[1].get_text().strip() == "Two"


def test_image_fragment_sign_and_empty_compression(win, tmp_path):
    source = document(tmp_path / "blank.pdf", ("A", "B"))
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=200, height=200)
        page.draw_rect((25, 25, 75, 75), color=(0, 0, 1), fill=(0, 0, 1))
        donor = str(tmp_path / "donor.pdf")
        pdf.save(donor)
    image = win.image
    image.open_pdf(source)
    image.spin.setValue(2)
    plain = for_screen(image)
    assert plain.direct_path == source and plain.page == 1
    picture = tmp_path / "picture.png"
    Image.new("RGB", (40, 40), "red").save(picture)
    image.open_image(str(picture))
    image.view.set_nrect(NRect(.5, .5, .8, .8), image.view.box.pixmap)
    target = for_screen(image)
    assert target.context == plain.context and str(picture) in target.inputs
    out = tmp_path / "image.pdf"
    target.write(out)
    with pymupdf.open(out) as pdf:
        assert pdf[1].get_pixmap().pixel(125, 125) == (255, 0, 0)

    frag = win.fragment
    frag.open_dst(source)
    assert for_screen(frag).direct_path == source
    frag.open_src(donor)
    frag.cb_mode.setCurrentIndex(frag.cb_mode.findData("none"))
    frag.sp_dst.setValue(2)
    frag.view_src.set_nrect(NRect(.15, .15, .35, .35))
    frag.recut()
    frag.view_dst.set_nrect(NRect(.6, .6, .8, .8))
    target = for_screen(frag)
    assert target.page == 1 and donor in target.inputs
    out = tmp_path / "fragment.pdf"
    target.write(out)
    with pymupdf.open(out) as pdf:
        assert pdf[1].get_pixmap().pixel(140, 140) == (0, 0, 255)

    sign = win.sign
    assert sign.open_receipts(source)
    assert for_screen(sign).direct_path == source
    assert sign.open_acts(donor)
    sign.set_mapping([None, 0])
    sign.table.setCurrentCell(1, 0)
    sign.job.src_rect = NRect(.02, .02, .56, .56)
    sign.job.dst_rect = NRect(.6, .6, .9, .9)
    sign.job.trim_left = False
    target = for_screen(sign)
    assert target.page == 1 and donor in target.inputs
    sign.set_mapping([None, None])
    out = tmp_path / "sign.pdf"
    target.write(out)
    with pymupdf.open(out) as pdf:
        assert pdf[0].get_pixmap().pixel(150, 150) == (255, 255, 255)
        assert pdf[1].get_pixmap().pixel(150, 150) != (255, 255, 255)

    win.compress.open(source)
    win.compress.page_spin.setValue(2)
    target = for_screen(win.compress)
    assert target.direct_path == source and target.page == 1

    scan = tmp_path / "scan.pdf"
    pixels = np.random.default_rng(42).integers(0, 256, (600, 600, 3), dtype=np.uint8)
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=200, height=200)
        page.insert_image(page.rect, stream=to_png_bytes(pixels))
        pdf.save(scan)
    win.compress.open(str(scan))
    win.compress.radios["strong"].click()
    out = tmp_path / "compressed.pdf"
    target = for_screen(win.compress)
    assert target.direct_path is None
    target.write(out)
    assert out.stat().st_size < scan.stat().st_size
    with pymupdf.open(out) as pdf:
        assert pdf[0].get_images()


def test_snapshot_rejects_source_or_existing_output_and_removes_cancelled_copy(tmp_path, monkeypatch):
    source = document(tmp_path / "original.pdf", ("Original",))
    target = from_pdf(source)
    with pytest.raises(PdfError):
        target.write(source)
    existing = tmp_path / "occupied.pdf"
    existing.write_bytes(b"keep")
    with pytest.raises(PdfError):
        target.write(existing)
    assert existing.read_bytes() == b"keep"
    fresh = tmp_path / "new.pdf"
    with pytest.raises(Cancelled):
        target.write(fresh, lambda done, total: done == 0)
    assert not fresh.exists()
    monkeypatch.setattr("app.ui.stamp_target.file_stamp", lambda _: (0, 0, 0, 0))
    with pytest.raises(PdfError, match="изменился"):
        target.write(fresh)
    assert not fresh.exists()


def test_stamped_split_keeps_rotated_coordinates_original_names_and_history(win, tmp_path):
    source = document(tmp_path / "Договор.pdf", ("One", "Two", "Three"))
    tab = win.pages
    win.show_screen(tab)
    tab.open(source)
    assert tab.grid.model().moveRow(QModelIndex(), 2, QModelIndex(), 0)
    tab.grid.setCurrentRow(0)
    tab.rotate(90)
    png = to_png_bytes(Image.new("RGB", (20, 20), "red"))
    placement = stamps.StampPlacement(0, NRect(.1, .2, .3, .4), png)
    stamp_output.accept(tab, for_screen(tab), (placement,), ("Штамп",))
    before = tab.undo_stack.index()
    occupied = tmp_path / "Договор_стр3.pdf"
    occupied.write_bytes(b"existing")
    tab.split_every(str(tmp_path))
    assert occupied.read_bytes() == b"existing"
    with pymupdf.open(tmp_path / "Договор_стр3_2.pdf") as pdf:
        assert pdf[0].rotation == 90 and pdf[0].get_text().strip() == "Three"
        assert pdf[0].get_pixmap().pixel(40, 60) == (255, 0, 0)
    tab.ed_ranges.setText("1-2")
    tab.split_ranges(str(tmp_path))
    with pymupdf.open(tmp_path / "Договор_стр3-1.pdf") as pdf:
        assert [p.get_text().strip() for p in pdf] == ["Three", "One"]
        assert pdf[0].get_pixmap().pixel(40, 60) == (255, 0, 0)
        assert pdf[1].get_pixmap().pixel(40, 60) == (255, 255, 255)
    assert tab.undo_stack.index() == before and stamp_output.is_dirty(tab, "pages")
    with pymupdf.open(source) as pdf:
        assert pdf[2].rotation == 0 and not pdf[2].get_images()


def test_pages_to_text_carries_marks_and_preserves_choice_and_undo(win, tmp_path, monkeypatch):
    source = document(tmp_path / "Текст.pdf", ("One", "Two"))
    pages, text = win.pages, win.text
    win.show_screen(pages)
    pages.open(source)
    pages.grid.setCurrentRow(1)
    red, blue = (to_png_bytes(Image.new("RGB", (20, 20), c)) for c in ("red", "blue"))
    first = stamps.StampPlacement(1, NRect(.1, .2, .3, .4), red)
    other = stamps.StampPlacement(0, NRect(.6, .6, .8, .8), blue)
    stamp_output.accept(pages, for_screen(pages), (first,), ("Из страниц",))
    pages.btn_text.click()
    assert win.current() is text and text.number == 1
    assert stamp_output.placements_for_screen(text) == (first,)
    undo_index = text.undo_stack.index()
    win.show_screen(pages)
    pages.btn_text.click()
    assert text.undo_stack.index() == undo_index
    text.change([textedit.Edit(1, "line", textedit.spans(text.doc[1])[0], "Changed")])
    stamp_output.accept(text, for_screen(text), (other,), ("Свой",))
    before = text.undo_stack.index()
    for answer in (QMessageBox.Cancel, QMessageBox.No, QMessageBox.Yes):
        win.show_screen(pages)
        monkeypatch.setattr(QMessageBox, "question", lambda *args: answer)
        pages.btn_text.click()
        assert win.current() is (pages if answer == QMessageBox.Cancel else text)
        if answer == QMessageBox.Yes:
            assert stamp_output.placements_for_screen(text) == (first,)
            text.undo_stack.undo()
        assert text.undo_stack.index() == before
        assert stamp_output.placements_for_screen(text) == (other,) and text.edits
    assert stamp_output.placements_for_screen(pages) == (first,)
