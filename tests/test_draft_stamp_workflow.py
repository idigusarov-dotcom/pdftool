"""Пользователь сохраняет вырезку, комбинирует четыре инструмента и экспортирует после перезапуска."""
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
from PySide6.QtCore import QModelIndex
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from app.core import stamps, textedit
from app.core.drafts import Draft, TOOLS
from app.core.pdfutil import NRect
from app.ui.draft_editor import DraftEditor


def _resume_and_export(folder, destination):
    app = QApplication.instance() or QApplication([])
    draft = Draft.load(folder)
    assert draft.tool == "stamps"
    editor = DraftEditor(None, draft)
    assert editor.key == "stamps" and editor.tab.number == draft.page
    editor.tab.open_library()
    assert editor.tab.library.current_stamp().name == "Красная метка"
    editor.tab.library_dialog.reject()
    with patch("app.ui.draft_editor.ask_save", return_value=str(destination)):
        editor.btn_export.click()
    assert destination.read_bytes() == Path(editor.draft.pdf).read_bytes()
    editor.reject()
    app.processEvents()


def test_cut_save_stamp_reorder_and_export_after_restart(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "штампы"))
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("Красная метка", True))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: QMessageBox.Ok)
    source, donor = tmp_path / "Документ.pdf", tmp_path / "Рисунок.pdf"
    with pymupdf.open() as doc:
        for title in ("Before", "Second"):
            doc.new_page(width=200, height=200).insert_text((15, 25), title)
        doc.save(source)
    with pymupdf.open() as doc:
        doc.new_page(width=200, height=200).draw_rect((50, 50, 150, 150), fill=(1, 0, 0))
        doc.save(donor)
    originals = [p.read_bytes() for p in (source, donor)]
    draft = Draft.create(tmp_path / "черновики", str(source))
    editor = DraftEditor(None, draft)
    editor.tools.setCurrentIndex(TOOLS.index("fragment"))
    tab = editor.tab
    tab.open_src(str(donor))
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("none"))
    tab.view_src.set_nrect(NRect(.35, .35, .65, .65))
    tab.recut()
    tab.btn_stamp.click()
    assert [s.name for s in stamps.list_stamps()] == ["Красная метка"]
    tab.view_dst.set_nrect(NRect(.1, .7, .3, .9))
    editor.tools.setCurrentIndex(TOOLS.index("text"))
    target = textedit.spans(editor.tab.doc[0])[0]
    editor.tab.change([textedit.Edit(0, "line", target, "After")])
    editor.tools.setCurrentIndex(TOOLS.index("pages"))
    assert editor.tab.grid.model().moveRow(QModelIndex(), 1, QModelIndex(), 0)
    editor.tab.grid.setCurrentRow(0)
    editor.tools.setCurrentIndex(TOOLS.index("stamps"))
    tab = editor.tab
    tab.open_library()
    tab.choose_button.click()
    with patch("app.ui.draft_editor.ask_save") as picker, patch("app.ui.draft_editor.error") as warning:
        editor.btn_export.click()
        picker.assert_not_called()
        assert "Поставить" in warning.call_args.args[1]
    tab.view.set_nrect(NRect(.6, .4, .8, .6), tab.view.box.pixmap)
    tab.btn_place.click()
    assert editor.checkpoint()
    tab.undo_stack.undo()
    assert editor.checkpoint() and not tab.placements
    with pymupdf.open(editor.draft.pdf) as doc:
        assert doc[0].get_pixmap().pixel(140, 100) == (255, 255, 255)
    tab.undo_stack.redo()
    editor.reject()
    app.processEvents()
    assert originals == [p.read_bytes() for p in (source, donor)]
    donor.unlink()
    source.unlink()

    output = tmp_path / "Экспорт.pdf"
    repo = str(Path(__file__).resolve().parents[1])
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (repo, env.get("PYTHONPATH"))))
    subprocess.run([sys.executable, __file__, str(draft.folder), str(output)],
                   check=True, timeout=90, cwd=repo, env=env)
    with pymupdf.open(output) as doc:
        assert [page.get_text().strip() for page in doc] == ["Second", "After"]
        assert doc[0].get_pixmap().pixel(140, 100) == (255, 0, 0)
        assert doc[1].get_pixmap().pixel(40, 160) == (255, 0, 0)


def test_export_explains_empty_cut_without_writing_a_copy(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    source = tmp_path / "blank.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(source)
    draft = Draft.create(tmp_path / "drafts", str(source))
    editor = DraftEditor(None, draft)
    editor.tools.setCurrentIndex(TOOLS.index("fragment"))
    tab = editor.tab
    tab.open_src(str(source))
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("blue"))
    tab.view_src.set_nrect(NRect(.1, .1, .2, .2))
    tab.recut()
    tab.view_dst.set_nrect(NRect(.3, .3, .4, .4))
    output = tmp_path / "out.pdf"
    monkeypatch.setattr("app.ui.draft_editor.ask_save", lambda *args: str(output))
    with patch("app.ui.draft_editor.error") as warning:
        editor.btn_export.click()
        assert "нет видимого фрагмента" in warning.call_args.args[1]
    assert not output.exists()
    editor.reject()
    app.processEvents()


if __name__ == "__main__":
    _resume_and_export(Path(sys.argv[1]), Path(sys.argv[2]))
