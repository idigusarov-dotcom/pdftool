"""Сохранённый набор можно снова поставить в другой PDF через редактор черновика."""
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
from PIL import Image
from PySide6.QtWidgets import QApplication, QInputDialog

from app.core import stamps
from app.core.drafts import Draft, TOOLS
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.ui.draft_editor import DraftEditor
from app.ui.tab_stamps import StampsTab


def _place(tab, png, name, rect):
    tab.choose_stamp(png, name)
    tab.view.set_nrect(rect, tab.view.box.pixmap)
    tab.btn_place.click()


def _save_in_first_process(source):
    app = QApplication.instance() or QApplication([])
    tab = StampsTab()
    assert tab.open(str(source))
    red = stamps.save_stamp("Фон", to_png_bytes(Image.new("RGBA", (40, 40), "red")))
    blue = stamps.save_stamp("Отметка", to_png_bytes(Image.new("RGBA", (40, 40), "blue")))
    _place(tab, red.path.read_bytes(), red.name, NRect(.2, .2, .6, .6))
    _place(tab, blue.path.read_bytes(), blue.name, NRect(.4, .4, .7, .7))
    tab.spin.setValue(3)
    _place(tab, blue.path.read_bytes(), blue.name, NRect(.1, .6, .25, .75))
    tab.btn_sets.click()
    dialog = tab.sets_dialog
    with patch.object(QInputDialog, "getText", return_value=("Проверка", True)):
        dialog.btn_save.click()
    assert dialog.list.count() == 1, dialog.message.text()
    dialog.reject()
    tab.close_document()
    tab.close()
    app.processEvents()


def test_saved_set_reopens_in_draft_and_exports_as_one_undo_step(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "штампы"))
    source, target = tmp_path / "Донор.pdf", tmp_path / "Получатель.pdf"
    target_labels = ("Cover", "Target", "Details", "Appendix")
    for path, labels in ((source, ("Source", "Middle", "End")), (target, target_labels)):
        with pymupdf.open() as doc:
            for label in labels:
                doc.new_page(width=200, height=200).insert_text((10, 20), label)
            doc.save(path)
    repo = str(Path(__file__).resolve().parents[1])
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (repo, env.get("PYTHONPATH"))))
    subprocess.run([sys.executable, __file__, str(source)], cwd=repo, env=env, check=True, timeout=60)
    source.unlink()
    individuals = stamps.list_stamps()
    assert len(individuals) == 2
    for individual in individuals:
        stamps.remove_stamp(individual.id)

    original = target.read_bytes()
    editor = DraftEditor(None, Draft.create(tmp_path / "черновики", str(target)))
    editor.tools.setCurrentIndex(TOOLS.index("stamps"))
    tab = editor.tab
    _place(tab, to_png_bytes(Image.new("RGBA", (40, 40), "green")), "Местный", NRect(.75, .75, .9, .9))
    before = tab.get_state()
    tab.btn_sets.click()
    dialog = tab.sets_dialog
    assert dialog.list.count() == 1
    dialog.list.setCurrentRow(0)
    dialog.start_page.setValue(2)
    assert dialog.btn_apply.isEnabled()
    dialog.btn_apply.click()
    assert not dialog.isVisible(), dialog.message.text()
    applied = tab.get_state()
    assert applied[1] == ("Местный", "Фон", "Отметка", "Отметка")
    assert [p.page for p in applied[0]] == [0, 1, 1, 3]
    assert editor.checkpoint()
    tab.btn_undo.click()
    assert tab.get_state() == before and editor.checkpoint()
    with pymupdf.open(editor.draft.pdf) as doc:
        assert doc[1].get_pixmap().pixel(90, 90) == (255, 255, 255)
    tab.btn_redo.click()
    assert tab.get_state() == applied
    editor.reject()

    output = tmp_path / "Готово.pdf"
    reopened = DraftEditor(None, Draft.load(editor.draft.folder))
    with patch("app.ui.draft_editor.ask_save", return_value=str(output)):
        reopened.btn_export.click()
    reopened.reject()
    app.processEvents()
    assert target.read_bytes() == original
    with pymupdf.open(output) as doc:
        assert tuple(p.get_text().strip() for p in doc) == target_labels
        assert doc[0].get_pixmap().pixel(165, 165) == (0, 128, 0)
        page = doc[1].get_pixmap()
        assert page.pixel(60, 60) == (255, 0, 0)
        assert page.pixel(90, 90) == (0, 0, 255)
        assert doc[2].get_pixmap().pixel(90, 90) == (255, 255, 255)
        assert doc[3].get_pixmap().pixel(30, 130) == (0, 0, 255)


if __name__ == "__main__":
    _save_in_first_process(Path(sys.argv[1]))
