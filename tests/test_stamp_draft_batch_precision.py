"""Общая библиотека сохраняет черновик после подтверждения и защищает файлы очереди."""
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core import stamp_sets, stamps
from app.core.drafts import Draft
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.ui.draft_editor import DraftEditor
from app.ui.stamp_sets_dialog import StampSetsDialog


def open_sets(editor, *, apply=False):
    seen = []
    timer = QTimer()

    def finish():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, StampSetsDialog):
            timer.stop()
            seen.append((dialog.start_page.value(), dialog.start_page.maximum()))
            if apply:
                dialog.btn_apply.click()
            if dialog.isVisible():
                dialog.btn_close.click()

    timer.timeout.connect(finish)
    timer.start(10)
    try:
        editor.open_stamp_sets()
    finally:
        timer.stop()
    return seen


def test_cancel_stamp_sets_leaves_unsaved_draft_and_revision_intact(win, tmp_path, monkeypatch):
    source = tmp_path / "Две страницы.pdf"
    with pymupdf.open() as pdf:
        for label in ("First", "Second"):
            pdf.new_page(width=240, height=320).insert_text((20, 32), label)
        pdf.save(source)
    original = source.read_bytes()
    draft = Draft.create(tmp_path / "Черновики", str(source))
    editor = DraftEditor(win, draft)
    editor.open()
    tab = editor.tab
    tab.grid.setCurrentRow(1)
    tab.rotate(90)
    assert tab.is_dirty()
    revision = (draft.folder / "draft.json").read_bytes()
    state, index = tab.state(), tab.undo_stack.index()

    assert open_sets(editor)
    assert (draft.folder / "draft.json").read_bytes() == revision
    assert tab is editor.tab and tab.is_dirty() and tab.state() == state and tab.undo_stack.index() == index
    monkeypatch.setattr("app.ui.draft_editor.ask_save", lambda *args: "")
    editor.btn_export.click()
    assert editor.draft == draft and (draft.folder / "draft.json").read_bytes() == revision
    assert tab.is_dirty() and tab.undo_stack.index() == index
    tab.undo_stack.undo()
    editor.btn_checkpoint.click()
    editor.close_button.click()
    assert source.read_bytes() == original
    with pymupdf.open(Draft.load(draft.folder).pdf) as result:
        assert result[1].rotation == 0


def test_set_applies_after_page_deletion_and_can_be_undone_after_checkpoint(win, tmp_path, monkeypatch):
    source = tmp_path / "Три страницы.pdf"
    with pymupdf.open() as pdf:
        for label in ("First", "Second", "Third"):
            pdf.new_page(width=200, height=200).insert_text((10, 20), label)
        pdf.save(source)
    original = source.read_bytes()
    image = to_png_bytes(Image.new("RGB", (20, 20), "red"))
    stamp_sets.save_set("Набор", [stamps.StampPlacement(0, NRect(.4, .4, .6, .6), image)], ["Отметка"], {0: (200, 200)})
    draft = Draft.create(tmp_path / "Черновики", str(source))
    editor = DraftEditor(win, draft)
    editor.open()
    editor.tab.grid.setCurrentRow(1)
    editor.tab.delete()
    editor.tab.grid.setCurrentRow(1)
    assert open_sets(editor, apply=True) == [(2, 2)]
    assert editor.key == "stamps" and editor.tab.undo_stack.canUndo()
    editor.tab.btn_undo.click()
    editor.btn_checkpoint.click()
    with pymupdf.open(editor.draft.pdf) as pdf:
        assert [p.get_text().strip() for p in pdf] == ["First", "Third"]
        assert pdf[1].get_pixmap().pixel(100, 100) == (255, 255, 255)
    editor.tab.btn_redo.click()
    editor.close_button.click()
    reopened = DraftEditor(win, Draft.load(draft.folder))
    copy = tmp_path / "Экспорт.pdf"
    monkeypatch.setattr("app.ui.draft_editor.ask_save", lambda *args: str(copy))
    reopened.btn_export.click()
    reopened.close_button.click()
    with pymupdf.open(copy) as pdf:
        assert [p.get_text().strip() for p in pdf] == ["First", "Third"]
        assert pdf[0].get_pixmap().pixel(100, 100) == (255, 255, 255)
        assert pdf[1].get_pixmap().pixel(100, 100) == (255, 0, 0)
    assert source.read_bytes() == original


@pytest.mark.parametrize("pick_first", [True, False], ids=["pick-before-document", "open-in-dialog"])
def test_unselected_queue_still_protects_files_on_stamp_export(win, tmp_path, monkeypatch, pick_first):
    source, destination, standalone = [tmp_path / f"{name}.pdf" for name in ("Source", "Destination", "Standalone")]
    for path in (source, destination, standalone):
        with pymupdf.open() as pdf:
            pdf.new_page(width=200, height=200).insert_text((10, 20), path.stem)
            pdf.save(path)
    original = {p: p.read_bytes() for p in (source, destination, standalone)}
    planned = tmp_path / "Планируемый результат.pdf"
    tab = win.batch
    win.show_screen(tab)
    tab.add_pair(str(source), str(destination), out=str(planned))
    center = tab.table.visualItemRect(tab.table.currentItem()).center()
    QTest.mouseClick(tab.table.viewport(), Qt.LeftButton, Qt.ControlModifier, center)
    assert not tab.table.selectedIndexes()
    queue = tab.get_state()
    stamps.save_stamp("Штамп", to_png_bytes(Image.new("RGB", (20, 20), "red")))
    if pick_first:
        monkeypatch.setattr("app.ui.widgets.ask_open_pdf", lambda *args: str(standalone))
        win.btn_stamps.click()
        win.stamp_picker.choose_button.click()
        dialog = win.stamp_placement
    else:
        win.btn_stamps.menu().actions()[-1].trigger()
        dialog = win.stamp_placement
        assert dialog.tab.open(str(standalone))
        dialog.tab.btn_library.click()
        dialog.tab.choose_button.click()
    dialog.tab.view.set_nrect(NRect(.1, .1, .3, .3), dialog.tab.view.box.pixmap)
    dialog.tab.btn_place.click()
    for protected in (source, destination, standalone, planned):
        assert not dialog.export_copy(str(protected))
    assert not planned.exists() and all(path.read_bytes() == value for path, value in original.items())
    exported = tmp_path / "Копия со штампом.pdf"
    monkeypatch.setattr("app.ui.stamp_placement.ask_save", lambda *args: str(exported))
    dialog.btn_export.click()
    dialog.btn_cancel.click()
    assert tab.get_state() == queue
    with pymupdf.open(exported) as pdf:
        assert pdf[0].get_text().strip() == "Standalone" and pdf[0].get_pixmap().pixel(40, 40) == (255, 0, 0)
