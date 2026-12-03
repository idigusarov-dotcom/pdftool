from pathlib import Path

import pymupdf as pdf
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core.drafts import Draft
from app.ui import draft_editor as ui
from e2e_lib import wait_until


def source_file(path):
    with pdf.open() as doc:
        doc.new_page().insert_text((35, 60), "first")
        doc.new_page().insert_text((35, 60), "second")
        doc.save(path)
    return str(path)


def inside(window, widget):
    return widget.isVisible() and window.rect().contains(QRect(widget.mapTo(window, QPoint()), widget.size()))


def test_library_keeps_selection_and_dates_for_long_names(win, tmp_path, monkeypatch):
    root = tmp_path / "drafts"
    library = ui.DraftLibrary(win, root)
    library.resize(400, 270)
    library.open()
    assert library.empty.isVisible() and not library.resume.isEnabled() and not library.remove.isEnabled()
    path = source_file(tmp_path / "pages.pdf")
    drafts = [Draft.create(root, path, str(tmp_path / ("длинное название " * 6 + suffix + ".pdf")))
              for suffix in ("один", "два")]
    library.reload(drafts[0].folder)
    app = QApplication.instance()
    assert wait_until(app, lambda: all(inside(library, b) for b in (library.new_button, library.resume,
                                                                  library.close_button, library.remove)), timeout=3)
    assert library.detail.isVisible() and " · стр. 1" in library.detail.text()
    assert str(drafts[0].folder) == library.list.currentItem().data(Qt.UserRole)
    assert library.list.currentItem().toolTip().startswith(drafts[0].original)
    item_rect = library.list.visualItemRect(library.list.currentItem())
    assert library.list.viewport().width() - 8 <= item_rect.width() <= library.list.viewport().width()
    assert library.width() <= 400
    library.reload()
    assert str(drafts[0].folder) == library.list.currentItem().data(Qt.UserRole)
    opened = []
    monkeypatch.setattr(library, "edit", lambda draft: opened.append(draft.folder))
    library.activateWindow()
    library.list.setFocus()
    assert wait_until(app, library.list.hasFocus, timeout=3)
    QTest.keyClick(library.list, Qt.Key_Return)
    assert wait_until(app, lambda: opened == [drafts[0].folder], timeout=3), opened
    library.close()


def test_failed_delete_keeps_draft_openable_and_cancel_preserves_selection(win, tmp_path, monkeypatch):
    path = source_file(tmp_path / "pages.pdf")
    draft = Draft.create(tmp_path / "drafts", path, path)
    library = ui.DraftLibrary(win, draft.folder.parent)
    library.open()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.No)
    library.remove.click()
    assert Draft.load(draft.folder) == draft and library.resume.isEnabled()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    messages = []
    monkeypatch.setattr(ui, "error", lambda _, text: messages.append(text))
    original_unlink = Path.unlink

    def deny_revision(self, *args, **kwargs):
        if self == Path(draft.pdf):
            raise PermissionError("файл открыт")
        return original_unlink(self, *args, **kwargs)

    with monkeypatch.context() as blocked:
        blocked.setattr(Path, "unlink", deny_revision)
        library.remove.click()
    assert messages and Draft.load(draft.folder) == draft
    assert library.resume.isEnabled() and library.list.currentItem().data(Qt.UserRole) == str(draft.folder)
    library.remove.click()
    assert library.empty.isVisible() and not library.resume.isEnabled()
    assert Path(path).is_file()
    library.close()


def test_editor_exposes_local_save_and_pdf_export_on_small_screen(win, tmp_path, monkeypatch):
    path = source_file(tmp_path / "source.pdf")
    draft = Draft.create(tmp_path / "drafts", path, path)
    dlg = ui.DraftEditor(win, draft)
    dlg.resize(440, 400)
    dlg.open()
    app = QApplication.instance()
    for w, h in ((440, 400), (550, 460), (760, 540)):
        dlg.resize(w, h)
        assert wait_until(app, lambda: all(inside(dlg, b) for b in (dlg.tools, dlg.btn_export, dlg.btn_checkpoint,
                                                                    dlg.close_button)), timeout=3), (w, h, dlg.size())
        assert dlg.width() <= w
    dlg.tab.grid.setCurrentRow(1)
    dlg.tab.rotate(90)
    dlg.btn_checkpoint.click()
    saved = Draft.load(draft.folder)
    assert saved.revision != draft.revision and saved.page == 1
    with pdf.open(saved.pdf) as file:
        assert file[1].rotation == 90
    out = tmp_path / "export.pdf"
    monkeypatch.setattr(ui, "ask_save", lambda *_: str(out))
    dlg.btn_export.click()
    with pdf.open(out) as exported:
        assert len(exported) == 2 and exported[1].rotation == 90
    dlg.reject()
