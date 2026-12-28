"""Рабочая копия и открытая страница остаются общими для инструментов черновика."""
from pathlib import Path

import pymupdf
import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from app.core.drafts import Draft, TOOLS
from app.core.pdfutil import NRect, PdfError
from app.ui.draft_editor import DraftEditor
from app.ui.tab_text import EditDialog


def _source(path):
    with pymupdf.open() as doc:
        for n in range(3):
            pg = doc.new_page(width=180, height=180)
            pg.insert_text((18, 34), f"Original {n + 1}")
        doc.save(path)
    return str(path)


def test_draft_tools_keep_page_do_not_replace_working_pdf_and_close_handles(win, tmp_path, monkeypatch):
    source, donor = _source(tmp_path / "original.pdf"), _source(tmp_path / "donor.pdf")
    original_bytes = (tmp_path / "original.pdf").read_bytes()
    draft = Draft.create(tmp_path / "drafts", source, source).checkpoint("text", 1)
    dlg = DraftEditor(win, draft)
    dlg.setWindowModality(Qt.WindowModal)
    dlg.show()
    dlg.activateWindow()
    QTest.qWait(30)
    try:
        text = dlg.tab
        assert text.number == 1 and text.view.page.number == 1
        previous = text.doc
        text.accept_files([donor, source])
        assert not text.open(donor) and text.doc is previous
        assert text.dz.isHidden() and text.btn_save.isHidden()
        QTest.keySequence(text.view, QKeySequence.Open)
        assert text.doc is previous

        def enter_replacement(dialog):
            dialog.show()
            dialog.input.selectAll()
            QTest.keyClicks(dialog.input, "Revised 2")
            dialog.refresh_preview()
            QTest.mouseClick(dialog.apply_button, Qt.LeftButton)
            return dialog.result()

        monkeypatch.setattr(EditDialog, "exec", enter_replacement)
        point = text.view.scene_rect(text.view.targets[0].rect).center()
        QTest.mouseClick(text.view.viewport(), Qt.LeftButton, pos=text.view.mapFromScene(point))
        assert len(text.edits) == 1 and "Revised 2" in text.doc[1].get_text()
        working = text.doc
        dlg.tools.setCurrentIndex(TOOLS.index("pages"))
        assert working.is_closed
        pages = dlg.tab
        preview_doc, loader = pages.doc, pages.loader
        assert pages.grid.currentRow() == 1 and "Revised 2" in pages.doc[1].get_text()
        pages.accept_files([donor, source])
        pages.open(donor)
        assert pages.doc is preview_doc and not pages.merge_list.count()
        pages.grid.setCurrentRow(2)
        dlg.tools.setCurrentIndex(TOOLS.index("fragment"))
        assert preview_doc.is_closed and not loader._th.is_alive()
        frag = dlg.tab
        assert frag.sp_dst.value() == 3
        destination = frag.dst
        frag.open_dst(donor)
        assert frag.dst is destination
        frag.dz_src.files.emit([donor])
        assert frag.src_path == donor and frag.dst is destination
        frag.cb_mode.setCurrentIndex(frag.cb_mode.findData("none"))
        frag.view_src.set_nrect(NRect(.08, .09, .6, .24))
        chosen = frag.view_src.get_nrect()
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.No)
        frag.dz_src.files.emit([source])
        assert frag.src_path == donor and frag.view_src.get_nrect() == chosen
        assert frag.current_placement().dst_page == 2
        src_handle = frag.src
        dlg.tools.setCurrentIndex(TOOLS.index("stamps"))
        assert destination.is_closed and src_handle.is_closed
        assert dlg.tab.spin.value() == 3 and dlg.tab.draft_mode
        stamp_doc = dlg.tab.doc
        assert not dlg.tab.open(donor) and dlg.tab.doc is stamp_doc
        result = tmp_path / "result.pdf"
        dlg.draft.export(str(result))
        with pymupdf.open(result) as written:
            assert "Revised 2" in written[1].get_text()
            assert not written[2].get_images() and b"BI" in written[2].read_contents()
        dlg.reject()
        assert stamp_doc.is_closed and Path(source).read_bytes() == original_bytes
    finally:
        dlg.reject()
        shiboken6.delete(dlg)


def test_unreadable_current_revision_keeps_the_previous_pdf(win, tmp_path, monkeypatch):
    source = _source(tmp_path / "source.pdf")
    previous = Draft.create(tmp_path / "drafts", source, source)
    draft = previous.checkpoint("pages", 0, lambda out: Path(out).write_bytes(Path(source).read_bytes()))
    Path(draft.pdf).write_bytes(b"Damaged revision")
    monkeypatch.setattr(QMessageBox, "warning", lambda *_: QMessageBox.Ok)
    with pytest.raises(PdfError):
        DraftEditor(win, draft)
    assert Path(previous.pdf).read_bytes() == Path(source).read_bytes()


def test_destroying_editor_directly_releases_worker_pdf_and_lock(win, tmp_path, monkeypatch):
    import sys

    source = _source(tmp_path / "source.pdf")
    draft = Draft.create(tmp_path / "drafts", source, source)
    dlg = DraftEditor(win, draft)
    tab, handle, loader = dlg.tab, dlg.tab.doc, dlg.tab.loader
    tab.rotate(90)   # уничтожение непустого QUndoStack посылает indexChanged
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda _type, message, _trace: errors.append(message))
    shiboken6.delete(dlg)
    assert not errors and not loader._th.is_alive() and handle.is_closed
    reopened = DraftEditor(win, draft)
    reopened.reject()
    shiboken6.delete(reopened)


def test_failed_tool_switch_stops_candidate_loader_and_keeps_active_editor(win, tmp_path, monkeypatch):
    source = _source(tmp_path / "source.pdf")
    draft = Draft.create(tmp_path / "drafts", source, source).checkpoint("text", 2)
    dlg = DraftEditor(win, draft)
    try:
        active = dlg.tab
        failures = []
        original_state = dlg._state

        def reject_page_state(tab=None, key=None, base=None):
            if key == "pages":
                failures.append((tab.loader, tab.doc))
                raise PdfError("Не удалось прочитать порядок страниц")
            return original_state(tab, key, base)

        monkeypatch.setattr(dlg, "_state", reject_page_state)
        with pytest.raises(PdfError, match="порядок"):
            dlg._open_tool("pages", 2)
        worker, handle = failures[0]
        assert not worker._th.is_alive() and handle.is_closed
        assert dlg.tab is active and active.doc[2].get_text().strip() == "Original 3"
    finally:
        dlg.reject()
        shiboken6.delete(dlg)
