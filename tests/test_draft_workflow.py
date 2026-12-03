"""Один локальный черновик объединяет три инструмента и переживает перезапуск."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from app.core.drafts import Draft
from app.core.pdfutil import NRect, PdfError
from app.core.textedit import Edit, spans
from app.ui.draft_editor import DraftEditor


def document(path, label):
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        page.insert_text((15, 25), label)
        page.draw_rect((60, 60, 140, 140), fill=(1, 0, 0))
        doc.new_page(width=200, height=200).insert_text((15, 25), "Page two")
        doc.save(path)


def test_failed_draft_checkpoint_keeps_previous_revision(tmp_path):
    source = tmp_path / "input.pdf"
    document(source, "original")
    draft = Draft.create(tmp_path / "drafts", str(source), str(source))

    def fail(path):
        with open(path, "wb") as stream:
            stream.write(b"incomplete")
        raise OSError("no space")

    with pytest.raises(OSError):
        draft.checkpoint("text", 0, fail)
    assert Draft.load(draft.folder) == draft
    assert list(draft.folder.glob("*.pdf")) == [draft.folder / draft.revision]
    with pytest.raises(PdfError):
        draft.export(str(source))


def test_fragment_text_pages_persist_and_export(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    monkeypatch.setattr(QMessageBox, "information", lambda *_: QMessageBox.Ok)
    source, donor = tmp_path / "main.pdf", tmp_path / "drawing.pdf"
    document(source, "Before")
    document(donor, "Donor")
    original = source.read_bytes()
    draft = Draft.create(tmp_path / "drafts", str(source), str(source))
    dlg = DraftEditor(parent, draft)
    with pytest.raises(PdfError, match="уже открыт"):
        DraftEditor(parent, draft)
    dlg.tools.setCurrentIndex(2)
    frag = dlg.tab
    frag.open_src(str(donor))
    frag.cb_mode.setCurrentIndex(frag.cb_mode.findData("none"))
    frag.view_src.set_nrect(NRect(.34, .34, .52, .52))
    frag.recut()
    frag.view_dst.set_nrect(NRect(.10, .70, .28, .88))
    dlg.tools.setCurrentIndex(1)
    target = next(t for t in spans(dlg.tab.doc[0]) if "Before" in t.text)
    dlg.tab.change([Edit(0, "line", target, "After")])
    dlg.tools.setCurrentIndex(0)
    dlg.tab.grid.setCurrentRow(1)
    dlg.tab.rotate(90)
    dlg.reject()
    assert source.read_bytes() == original
    source.unlink()
    donor.unlink()
    reopened = DraftEditor(parent, Draft.load(draft.folder))
    assert reopened.tab.grid.currentRow() == 1
    assert reopened.tab.doc[1].rotation == 90
    assert "After" in reopened.tab.doc[0].get_text()
    assert reopened.tab.doc[0].get_pixmap().pixel(38, 158) == (255, 0, 0)
    exported = tmp_path / "final.pdf"
    with pytest.raises(PdfError):
        reopened.draft.export(str(donor))
    reopened.draft.export(str(exported))
    assert original != exported.read_bytes()
    with pymupdf.open(exported) as doc:
        assert len(doc) == 2 and doc[1].rotation == 90
    reopened.reject()
    app.processEvents()
