import pymupdf
from PIL import Image
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core import stamp_sets, stamps
from app.core.drafts import Draft
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.ui.draft_editor import DraftEditor
from app.ui.stamp_sets_dialog import StampSetsDialog
from e2e_lib import app, wait_until


def draft_with_pages(folder):
    source = folder / "Три страницы.pdf"
    with pymupdf.open() as pdf:
        for i in range(3):
            pdf.new_page(width=240, height=320).insert_text((20, 32), f"Form {i + 1}")
        pdf.save(source)
    return Draft.create(folder / "drafts", str(source))


def test_draft_stamp_shortcut_preserves_original_tool_on_cancel_and_edits_on_use(win, tmp_path, monkeypatch):
    png = to_png_bytes(Image.new("RGB", (18, 12), "blue"))
    stamps.save_stamp("Вырезка", png)
    draft = draft_with_pages(tmp_path)
    editor = DraftEditor(win, draft)
    editor.resize(440, 400)
    editor.open()
    editor.activateWindow()
    original = editor.tab
    original.grid.setCurrentRow(1)
    original.rotate(90)
    original.grid.setFocus()
    assert wait_until(app, original.grid.hasFocus, timeout=3)
    for widget in (editor.btn_stamps, editor.tools, editor.btn_checkpoint, editor.btn_export):
        assert widget.isVisible() and editor.rect().contains(QRect(widget.mapTo(editor, QPoint()), widget.size()))
    assert editor.width() <= 440
    QTest.keyClick(original.grid, Qt.Key_I, Qt.ControlModifier | Qt.ShiftModifier)
    assert wait_until(app, lambda: editor.stamp_picker is not None and editor.stamp_picker.isVisible(), timeout=3)
    editor.stamp_picker.reject()
    assert editor.tab is original and original.is_dirty() and draft.revision == Draft.load(draft.folder).revision
    editor.btn_stamps.click()
    assert editor.stamp_picker.isVisible()
    with monkeypatch.context() as failed:
        failed.setattr(editor, "checkpoint", lambda: False)
        editor.stamp_picker.choose_button.click()
    assert editor.tab is original and original.is_dirty() and editor.stamp_picker.isVisible()
    editor.stamp_picker.choose_button.click()
    assert editor.key == "stamps" and editor.tab.number == 1
    assert editor.tab.repeat.isChecked() and editor.tab.view.box is not None
    saved = Draft.load(draft.folder)
    assert saved.page == 1 and saved.tool == "stamps"
    with pymupdf.open(saved.pdf) as pdf:
        assert pdf[1].rotation == 90
    current = editor.tab
    current.view.set_nrect(NRect(.2, .2, .5, .4), current.view.box.pixmap)
    current.btn_place.click()
    editor.btn_stamps.click()
    editor.stamp_picker.reject()
    assert editor.tab is current and current.number == 1 and len(current.placements) == 1
    editor.reject()
    with pymupdf.open(Draft.load(draft.folder).pdf) as pdf:
        assert pdf[1].get_pixmap().pixel(100, 70) == (0, 0, 255)


def test_draft_applies_set_at_current_page_only_after_confirmation(win, tmp_path):
    image = to_png_bytes(Image.new("RGB", (18, 12), "blue"))
    for name in ("А", "Б"):
        stamp_sets.save_set(name, [stamps.StampPlacement(0, NRect(.2, .2, .4, .4), image)],
                            ["Логотип"], {0: (240, 320)})
    editor = DraftEditor(win, draft_with_pages(tmp_path))
    editor.open()
    original = editor.tab
    original.grid.setCurrentRow(2)
    original.rotate(180)

    def open_manager(accept):
        result = []
        timer = QTimer()

        def finish():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, StampSetsDialog):
                timer.stop()
                dialog.list.setCurrentRow(1)
                result.append(dialog.start_page.value())
                if accept:
                    dialog.btn_apply.click()
                if dialog.isVisible():
                    dialog.reject()

        timer.timeout.connect(finish)
        timer.start(10)
        try:
            editor.open_stamp_sets()
        finally:
            timer.stop()
        assert result == [3]

    open_manager(False)
    assert editor.tab is original and original.grid.currentRow() == 2 and original.undo_stack.canUndo()
    open_manager(True)
    assert editor.key == "stamps" and [item.page for item in editor.tab.placements] == [2]
    with pymupdf.open(editor.draft.pdf) as doc:
        assert doc[2].rotation == 180
        assert doc[2].get_pixmap().pixel(70, 96) == (0, 0, 255)
        assert doc[1].get_pixmap().pixel(70, 96) == (255, 255, 255)
    editor.reject()
