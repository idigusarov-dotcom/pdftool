"""Сохранение просмотренной версии PDF, в том числе после удаления наложения."""
import os
from contextlib import contextmanager
from pathlib import Path

import pymupdf
import pytest
from PIL import Image
from PySide6.QtWidgets import QMessageBox

from app.core import pages as page_ops
from app.core.ink import to_png_bytes
from app.core.pdfutil import Cancelled, NRect, file_stamp
from app.core.stamps import StampPlacement
from app.ui import stamp_output, stamp_target


def document(path, title):
    with pymupdf.open() as pdf:
        for i in range(2):
            pdf.new_page(width=200, height=200).insert_text((15, 20), f"{title} {i}")
        pdf.save(path)
    return str(path)


def mark(tab):
    pl = StampPlacement(0, NRect(.2, .4, .45, .6), to_png_bytes(Image.new("RGB", (20, 20), "red")))
    stamp_output.accept(tab, stamp_target.for_screen(tab), (pl,), ("Отметка",))
    return pl


def test_extraction_after_undo_refuses_replaced_source_and_preserves_last_export(win, tmp_path):
    path = document(tmp_path / "source.pdf", "First")
    other = document(tmp_path / "changed.pdf", "Different")
    tab = win.pages
    win.show_screen(tab)
    tab.open(path)
    # Сохранить просмотренную версию в памяти, чтобы Windows позволила заменить файл.
    tab.loader.stop()
    tab.doc.close()
    tab.doc = pymupdf.open("pdf", Path(path).read_bytes())
    tab.doc.source_stamp = file_stamp(path)
    tab.grid.setCurrentRow(0)
    mark(tab)
    out = tmp_path / "extracted.pdf"
    tab.save(str(out), selected_only=True)
    last = out.read_bytes()
    tab.undo_stack.undo()
    assert not stamp_output.count_for_screen(tab)
    os.replace(other, path)
    tab.save(str(out), selected_only=True)
    assert out.read_bytes() == last
    parts = tmp_path / "parts"
    parts.mkdir()
    tab.split_every(str(parts))
    assert list(parts.iterdir()) == []
    assert any("изменился" in message for _, message in win.toasts_seen)


def test_reenter_text_after_removing_all_stamps_preserves_accepted_decision(win, tmp_path, monkeypatch):
    path = document(tmp_path / "source.pdf", "Text")
    pages, text = win.pages, win.text
    win.show_screen(pages)
    pages.open(path)
    pages.grid.setCurrentRow(0)
    pl = mark(pages)
    pages.btn_text.click()
    assert stamp_output.placements_for_screen(text) == (pl,)
    stamp_output.accept(text, stamp_target.for_screen(text), (), ())
    assert not stamp_output.count_for_screen(text)

    win.show_screen(pages)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.No)
    pages.btn_text.click()
    assert win.current() is text and not stamp_output.count_for_screen(text)

    win.show_screen(pages)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    pages.btn_text.click()
    assert stamp_output.placements_for_screen(text) == (pl,)
    win.show_screen(pages)
    stamp_output.accept(pages, stamp_target.for_screen(pages), (), ())
    pages.btn_text.click()
    assert win.current() is text and not stamp_output.count_for_screen(text)
    out = tmp_path / "updated.pdf"
    text.save(str(out))
    with pymupdf.open(out) as pdf:
        assert pdf[0].get_pixmap().pixel(60, 100) == (255, 255, 255)


@pytest.mark.parametrize("interrupt", ["cancel", "changed"])
def test_interrupted_reexport_after_undo_keeps_last_file(win, tmp_path, monkeypatch, interrupt):
    source = document(tmp_path / "source.pdf", "First")
    tab = win.pages
    win.show_screen(tab)
    tab.open(source)
    mark(tab)
    out = tmp_path / "result.pdf"
    tab.save(str(out))
    previous = out.read_bytes()
    tab.undo_stack.undo()
    rebuild = page_ops.rebuild

    def interrupt_after_write(*args, **kwargs):
        result = rebuild(*args, **kwargs)
        if interrupt == "cancel":
            raise Cancelled()
        stat = os.stat(source)
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
        return result

    monkeypatch.setattr(page_ops, "rebuild", interrupt_after_write)
    tab.save(str(out))
    assert out.read_bytes() == previous and tab.is_dirty()
    assert {p.name for p in tmp_path.glob("*.pdf")} == {"source.pdf", "result.pdf"}


@pytest.mark.parametrize("interrupt", ["cancel", "changed"])
def test_split_interruption_preserves_only_completed_parts(win, tmp_path, monkeypatch, interrupt):
    source = document(tmp_path / "source.pdf", "First")
    tab = win.pages
    win.show_screen(tab)
    tab.open(source)
    mark(tab)
    parts = tmp_path / "parts"
    parts.mkdir()
    existing = parts / "source_стр2.pdf"
    existing.write_bytes(b"earlier export")
    stage = page_ops.staged_pdf
    split = page_ops.split
    interrupted = False

    @contextmanager
    def interrupt_second_part(doc, out, **kwargs):
        nonlocal interrupted
        with stage(doc, out, **kwargs) as ready:
            if Path(out).name == "source_стр2_2.pdf":
                interrupted = True
                if interrupt == "changed":
                    stat = os.stat(source)
                    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
            yield ready

    def cancellable_split(*args, progress=None, **kwargs):
        def tick(done, total):
            if interrupted and interrupt == "cancel":
                raise Cancelled()
            return progress(done, total)
        return split(*args, progress=tick, **kwargs)

    monkeypatch.setattr(page_ops, "staged_pdf", interrupt_second_part)
    monkeypatch.setattr(page_ops, "split", cancellable_split)
    tab.split_every(str(parts))
    assert interrupted and existing.read_bytes() == b"earlier export"
    assert sorted(p.name for p in parts.iterdir()) == ["source_стр1.pdf", "source_стр2.pdf"]
    with pymupdf.open(parts / "source_стр1.pdf") as pdf:
        assert pdf[0].get_pixmap().pixel(60, 100) == (255, 0, 0)


@pytest.mark.parametrize(("tool", "opener"), [
    ("sign", "open_receipts"), ("fragment", "open_dst"), ("image", "open_pdf"),
    ("compress", "open"), ("text", "open"), ("pages", "open"), ("sort", "open"), ("merge", "add_files"),
])
def test_last_exported_stamp_can_be_removed_and_redone(tool, opener, win, tmp_path):
    source = document(tmp_path / "source.pdf", "First")
    original = Path(source).read_bytes()
    tab = win.pages if tool == "merge" else getattr(win, tool)
    win.show_screen(tab)
    getattr(tab, opener)([source] if tool == "merge" else source)
    save = tab.do_merge if tool == "merge" else tab.save
    out = tmp_path / "result.pdf"
    assert not stamp_output.has_stamp_output(tab)
    if tool in ("sign", "fragment", "image", "compress", "merge"):
        save(str(out))
        assert not out.exists()
    mark(tab)
    tab.undo_stack.undo()
    assert not stamp_output.has_stamp_output(tab)  # отменён до первого экспорта
    tab.undo_stack.redo()
    save(str(out))
    with pymupdf.open(out) as pdf:
        assert pdf[0].get_pixmap().pixel(60, 100) == (255, 0, 0)
    tab.undo_stack.undo()
    assert stamp_output.has_stamp_output(tab) and not stamp_output.count_for_screen(tab)
    if tool == "merge":
        assert tab.btn_merge.isEnabled()
    save(source)
    assert Path(source).read_bytes() == original and stamp_output.has_stamp_output(tab)
    save(str(out))
    with pymupdf.open(out) as pdf:
        assert pdf[0].get_pixmap().pixel(60, 100) == (255, 255, 255)
        assert not pdf[0].get_images()
    assert not tab.is_dirty() and not stamp_output.has_stamp_output(tab)
    tab.undo_stack.redo()
    assert tab.is_dirty()
    save(str(out))
    with pymupdf.open(out) as pdf:
        assert pdf[0].get_pixmap().pixel(60, 100) == (255, 0, 0)
    assert Path(source).read_bytes() == original


def test_single_merge_save_button_refreshes_when_other_workspace_is_dirty(win, tmp_path):
    source = document(tmp_path / "source.pdf", "First")
    tab = win.pages
    win.show_screen(tab)
    tab.open(source)
    tab.grid.setCurrentRow(0)
    tab.rotate(90)
    tab.add_files([source])
    mark(tab)
    output = str(tmp_path / "merge.pdf")
    tab.do_merge(output)
    tab.undo_stack.undo()
    assert tab.btn_merge.isEnabled()
    tab.do_merge(output)
    assert tab.is_dirty() and not tab.btn_merge.isEnabled()
