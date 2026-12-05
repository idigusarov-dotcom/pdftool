"""Замена содержимого слоя и добавление надписи без открытого PDF."""
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from app.core import stamp_sets, stamps
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.ui.stamp_library import TextStampDialog
from e2e_lib import app, wait_until


def test_replace_logo_and_add_text_without_document(win, tmp_path, monkeypatch):
    tab = win.stamps
    win.show_screen(tab)
    page_size = (200, 160)
    old_logo = to_png_bytes(Image.new("RGB", (40, 20), "red"))
    blue_logo = to_png_bytes(Image.new("RGB", (8, 24), "blue"))
    stamps.save_stamp("Вертикальный логотип", blue_logo)
    old = stamps.StampPlacement(2, NRect(.4, .25, .8, .5), old_logo)
    saved = stamp_sets.save_set("Макет", [old], ["Первый логотип"], {2: page_size})
    tab.btn_sets.click()
    dialog = tab.sets_dialog
    dialog.btn_edit.click()
    editor = dialog.editor
    assert tab.doc is None and wait_until(app, editor.isVisible, timeout=3)

    editor.action_replace.trigger()
    picker = editor.picker
    QTest.keyClick(picker, Qt.Key_Escape)
    assert editor.placements[0] == old
    editor.action_replace.trigger()
    picker = editor.picker
    picker.activateWindow()
    picker.library.list.setFocus()
    assert wait_until(app, picker.library.list.hasFocus, timeout=3)
    QTest.keyClick(picker.library.list, Qt.Key_Return)
    assert wait_until(app, lambda: not picker.isVisible(), timeout=3)
    changed = editor.placements[0]
    assert changed.png == blue_logo and changed.page == old.page
    assert (changed.rect.x0, changed.rect.y0) == (.4, .25)
    physical = changed.rect.to_points(pymupdf.Rect(0, 0, *page_size))
    assert physical.height == pytest.approx(40) and physical.width / physical.height == pytest.approx(1 / 3)

    def write_text(form):
        form.text.setPlainText("Проверено")
        form.save_stamp()
        return form.result()

    monkeypatch.setattr(TextStampDialog, "exec", write_text)
    editor.action_add.trigger()
    picker = editor.picker
    picker.library.text_button.click()
    note = picker.library.current_stamp()
    assert note.name == "Проверено"
    text_png = note.path.read_bytes()
    picker.choose_button.click()
    assert not picker.isVisible() and len(editor.placements) == 2
    assert stamp_sets.load_set(saved.id).placements == (old,)
    editor.btn_save.click()
    assert not editor.isVisible()
    contents = stamp_sets.load_set(saved.id)
    assert contents.names == ("Вертикальный логотип", "Проверено")
    assert [pl.png for pl in contents.placements] == [blue_logo, text_png]

    source, result = tmp_path / "Новый лист.pdf", tmp_path / "Результат.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=200, height=160)
        pdf.save(source)
    stamps.apply_stamps(source, result, contents.for_document({0: page_size}, first_page=0))
    with pymupdf.open(result) as pdf:
        rendered = pdf[0].get_pixmap()
        assert rendered.pixel(87, 60) == (0, 0, 255)
        assert rendered.pixel(110, 60) == (255, 255, 255)
    dialog.btn_close.click()
