import os

import pymupdf
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QMessageBox

from app.core import compress, sorting, textedit
from app.core.pdfutil import Cancelled
from app.ui.tab_sign import C_ACT
from e2e_lib import app, pump


def document(path, count=3):
    with pymupdf.open() as doc:
        for i in range(count):
            doc.new_page().insert_text((35, 70), f"Sheet {i + 1}")
        doc.save(path)
    return str(path)


def test_pair_load_is_atomic_and_shares_page_choices(win, tmp_path):
    source = document(tmp_path / "Источник.pdf", 12)
    target = document(tmp_path / "Назначение.pdf", 8)
    other = document(tmp_path / "Другая пара.pdf")
    tab = win.sign
    win.show_screen(tab)
    assert tab.load_pair(source, target)
    choices = tab.table.cellWidget(0, C_ACT).model()
    assert all(tab.table.cellWidget(i, C_ACT).model() is choices for i in range(8))
    mapping = [7, None, 1, 0, 4, 5, 6, 8]
    tab.set_mapping(mapping)
    assert tab.job.mapping == mapping
    assert tab.undo_stack.count() == 1
    assert not tab.load_pair(other, str(tmp_path / "missing.pdf"))
    assert (tab.acts_path, tab.rec_path) == (source, target)
    assert tab.job.mapping == mapping and tab.is_dirty()
    tab.undo_stack.undo()
    assert tab.job.mapping == list(range(8))
    tab.undo_stack.redo()
    assert tab.table.cellWidget(0, C_ACT).currentData() == 7
    assert tab.table.cellWidget(1, C_ACT).currentData() is None


def test_idle_and_accepted_close_release_thumbnail_workers(win, tmp_path):
    source = document(tmp_path / "A.pdf")
    target = document(tmp_path / "B.pdf")
    win.sign.load_pair(source, target)
    win.pages.open(source)
    win.sort.open(source)
    workers = [tab.loader for tab in (win.sign, win.pages, win.sort)]
    pump(app, 0.15)
    assert not win._step_timer.isActive()
    win.close()
    assert all(not loader._th.is_alive() for loader in workers)


def test_close_prompt_keeps_other_edits_if_user_stays(win, tmp_path, monkeypatch):
    pages = win.pages
    pages.open(document(tmp_path / "Текст.pdf"))
    pages.grid.setCurrentRow(0)
    pages.rotate(90)
    win.batch._set_running(True)
    prompts = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: (prompts.append(args[2]), QMessageBox.No)[1])
    try:
        event = QCloseEvent()
        win.closeEvent(event)
        assert not event.isAccepted()
        assert pages.is_dirty() and "Страницы" in prompts[0] and win.batch.running
    finally:
        win.batch._set_running(False)


def test_split_uses_edited_order_and_rotation(win, tmp_path):
    tab = win.pages
    tab.open(document(tmp_path / "Схема.pdf", 4))
    tab.set_state(dict(merge=[], pages=[(3, 90), (1, 0)]))
    tab.ed_ranges.setText("2-1")
    ranged = tmp_path / "Диапазоны"
    single = tmp_path / "Страницы"
    ranged.mkdir()
    single.mkdir()
    tab.split_ranges(str(ranged))
    tab.split_every(str(single))
    with pymupdf.open(next(ranged.glob("*.pdf"))) as out:
        assert [(p.get_text().strip(), p.rotation) for p in out] == [("Sheet 2", 0), ("Sheet 4", 90)]
    files = sorted(single.glob("*.pdf"))
    assert len(files) == 2
    with pymupdf.open(files[0]) as out:
        assert out[0].get_text().strip() == "Sheet 4" and out[0].rotation == 90
    with pymupdf.open(tab.path) as original:
        assert len(original) == 4 and original[3].rotation == 0


@pytest.mark.parametrize("angle", [90, 270])
def test_paper_sample_at_bottom_of_rotated_scan(angle):
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=650)
        color = (.73, .83, .61)
        page.draw_rect(page.rect, color=None, fill=color)
        page.set_rotation(angle)
        assert textedit.paper_color(page, (35, 550, 175, 580)) == pytest.approx(color, abs=.01)


def test_compression_can_cancel_during_image_inventory(tmp_path, monkeypatch):
    source = document(tmp_path / "Длинный.pdf", 12)
    visited = []
    read = pymupdf.Page.get_image_info
    def track(page, **kwargs):
        visited.append(page.number)
        return read(page, **kwargs)
    monkeypatch.setattr(pymupdf.Page, "get_image_info", track)
    def cancel(i, n):
        if i:
            raise Cancelled()
    out = tmp_path / "Готовый.pdf"
    out.write_bytes(b"previous PDF output")
    with pytest.raises(Cancelled):
        compress.compress(source, str(out), progress=cancel)
    assert visited == [0]
    assert out.read_bytes() == b"previous PDF output"


def test_csv_write_failure_preserves_existing_file(tmp_path, monkeypatch):
    out = tmp_path / "Отчёт.csv"
    out.write_bytes(b"previous CSV")
    def fail(source, dest):
        assert os.path.dirname(source) == str(tmp_path)
        raise PermissionError("locked for editing")
    monkeypatch.setattr(sorting.os, "replace", fail)
    with pytest.raises(PermissionError):
        sorting.export_csv(["B", "A"], str(out))
    assert out.read_bytes() == b"previous CSV" and list(tmp_path.iterdir()) == [out]
