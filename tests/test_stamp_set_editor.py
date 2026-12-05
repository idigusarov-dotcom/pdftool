"""Правки сохранённой расстановки, клавиатура и результат в экспортированном PDF."""
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractScrollArea, QInputDialog

from app.core import stamp_sets, stamps
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.core.stamps import StampPlacement
from e2e_lib import app, shot, wait_until


@pytest.fixture
def library(win):
    tab = win.stamps
    win.show_screen(tab)
    red = to_png_bytes(Image.new("RGB", (40, 40), "red"))
    blue = to_png_bytes(Image.new("RGB", (40, 40), "blue"))
    saved = stamp_sets.save_set("Исходный набор", (
        StampPlacement(1, NRect(.40, .40, .70, .70), red),
        StampPlacement(0, NRect(.65, .70, .85, .90), blue),
    ), ("Фон", "Метка"), {0: (200, 200), 1: (200, 200)})
    tab.btn_sets.click()
    dialog = tab.sets_dialog
    assert wait_until(app, dialog.isVisible, timeout=3)
    assert dialog.current_set().id == saved.id
    return tab, dialog, saved.id


def open_editor(dialog):
    dialog.btn_edit.click()
    editor = dialog.editor
    assert wait_until(app, editor.isVisible, timeout=3)
    return editor


def replace_text(field, value):
    field.setFocus()
    QTest.keySequence(field, QKeySequence(QKeySequence.SelectAll))
    QTest.keyClicks(field, value)
    QTest.keyClick(field, Qt.Key_Tab)


def test_edited_variant_exports_new_coordinates_page_and_z_order(library, tmp_path, monkeypatch):
    tab, dialog, original_id = library
    original = stamp_sets.load_set(original_id)
    editor = open_editor(dialog)
    editor.list.setCurrentRow(1)
    preview = editor.preview
    paper = preview.paper()
    start = QPointF(paper.left() + .75 * paper.width(), paper.top() + .80 * paper.height()).toPoint()
    end = QPointF(paper.left() + .55 * paper.width(), paper.top() + .50 * paper.height()).toPoint()
    QTest.mousePress(preview, Qt.LeftButton, pos=start)
    QTest.mouseMove(preview, end)
    QTest.mouseRelease(preview, Qt.LeftButton, pos=end)
    assert editor.left.value() == pytest.approx(45, abs=1.5)
    assert editor.top.value() == pytest.approx(40, abs=1.5)
    replace_text(editor.stamp_name, "Control")
    editor.page.setValue(2)
    editor.keep_ratio.setChecked(False)
    editor.left.setValue(25)
    editor.top.setValue(30)
    editor.width_percent.setValue(30)
    editor.height_percent.setValue(25)
    editor.btn_duplicate.click()
    assert editor.list.count() == 3
    editor.btn_remove.click()
    assert editor.list.count() == 2
    editor.list.setCurrentRow(1)
    editor.btn_up.click()
    assert editor.list.currentRow() == 0
    shot(editor, "stamp-set-editor-overlapping-stamps")
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Вариант", True))
    editor.btn_save_as.click()
    assert not editor.isVisible()
    variant = dialog.current_set()
    assert variant.name == "Вариант" and variant.id != original_id and dialog.list.count() == 2
    assert stamp_sets.load_set(original_id) == original
    assert stamp_sets.load_set(variant.id).names == ("Control", "Фон")

    editor = open_editor(dialog)
    replace_text(editor.name, "Production")
    editor.btn_save.click()
    assert not editor.isVisible() and dialog.current_set().id == variant.id
    assert dialog.current_set().name == "Production"
    dialog.btn_close.click()

    target = tmp_path / "Получатель.pdf"
    result = tmp_path / "С новыми отметками.pdf"
    with pymupdf.open() as pdf:
        for label in ("Cover", "Review", "Summary"):
            pdf.new_page(width=200, height=200).insert_text((10, 15), label)
        pdf.save(target)
    original_pdf = target.read_bytes()
    assert tab.open(str(target))
    tab.btn_sets.click()
    assert dialog.current_set().id == variant.id
    dialog.start_page.setValue(2)
    dialog.btn_apply.click()
    assert not dialog.isVisible() and len(tab.placements) == 2
    monkeypatch.setattr("app.ui.tab_stamps.ask_save", lambda *args: str(result))
    tab.btn_save.click()
    assert target.read_bytes() == original_pdf
    with pymupdf.open(result) as pdf:
        assert [p.get_text().strip() for p in pdf] == ["Cover", "Review", "Summary"]
        assert pdf[0].get_pixmap().pixel(150, 160) == (255, 255, 255)
        page = pdf[1].get_pixmap()
        assert page.pixel(60, 70) == (0, 0, 255)
        assert page.pixel(90, 90) == (255, 0, 0)  # красный слой выше синего после перестановки
        assert page.pixel(125, 125) == (255, 0, 0)
        assert page.pixel(70, 114) == (255, 255, 255)
        assert page.pixel(113, 64) == (255, 255, 255)
        assert pdf[2].get_pixmap().pixel(60, 70) == (255, 255, 255)


def test_assemble_empty_set_without_pdf(library):
    tab, dialog, original_id = library
    green = to_png_bytes(Image.new("RGB", (36, 16), "green"))
    stamps.save_stamp("Новый логотип", green)
    assert tab.doc is None
    dialog.action_new.trigger()
    editor = dialog.editor
    assert wait_until(app, editor.isVisible, timeout=3)
    assert editor.list.count() == 0 and not editor.btn_save.isEnabled()
    replace_text(editor.name, "Branding")

    def pick():
        editor.action_add.trigger()
        picker = editor.picker
        assert wait_until(app, picker.isVisible, timeout=3)
        choices = picker.library.list
        item, = choices.findItems("Новый логотип", Qt.MatchExactly)
        choices.scrollToItem(item)
        point = choices.visualItemRect(item).center()
        QTest.mouseClick(choices.viewport(), Qt.LeftButton, pos=point)
        picker.choose_button.setFocus()
        QTest.keyClick(picker.choose_button, Qt.Key_Space)
        assert wait_until(app, lambda: not picker.isVisible(), timeout=3)

    pick()
    assert editor.list.count() == 1
    editor.btn_remove.click()
    assert editor.list.count() == 0 and not editor.btn_save.isEnabled()
    pick()
    editor.left.setValue(19)
    editor.top.setValue(36)
    editor.btn_save.click()
    assert not editor.isVisible() and dialog.current_set().id != original_id
    assert dialog.current_set().name == "Branding"
    saved = stamp_sets.load_set(dialog.current_set().id)
    item, = saved.placements
    assert item.png == green and item.page == 0
    assert (item.rect.x0, item.rect.y0) == pytest.approx((.19, .36))
    dialog.btn_close.click()


def visible_control(dialog, control):
    rect = QRect(control.mapTo(dialog, QPoint()), control.size())
    if not control.isVisible() or not dialog.rect().contains(rect):
        return False
    ancestor = control.parentWidget()
    while ancestor is not dialog:
        if isinstance(ancestor, QAbstractScrollArea):
            viewport = ancestor.viewport()
            if not QRect(viewport.mapTo(dialog, QPoint()), viewport.size()).contains(rect):
                return False
        ancestor = ancestor.parentWidget()
    return True


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_compact_keyboard_navigation_and_escape_discard(win, library, theme):
    tab, dialog, original_id = library
    original = stamp_sets.load_set(original_id)
    win.set_theme_mode(theme)
    win.resize(460, 430)
    editor = open_editor(dialog)
    editor.resize(460, 430)
    editor.activateWindow()
    editor.list.setFocus()
    QTest.keyClick(editor.list, Qt.Key_Down)
    assert editor.list.currentRow() == 1
    replace_text(editor.stamp_name, "Temporary")
    replace_text(editor.name, "Unsaved")
    assert editor.btn_save.isEnabled()
    assert editor.width() <= 460 and editor.height() <= 430
    buttons = (editor.btn_cancel, editor.btn_save, editor.btn_save_as)
    assert wait_until(app, lambda: all(visible_control(editor, b) for b in buttons), timeout=3)
    shot(editor, "stamp-set-editor-compact-" + theme)
    wanted = {editor.name, editor.list, editor.stamp_name, editor.page, editor.left, editor.top,
              editor.width_percent, editor.keep_ratio, editor.btn_duplicate, editor.btn_remove, *buttons}
    editor.name.setFocus()
    for _ in range(60):
        focus = app.focusWidget()
        assert focus is not None and editor.isAncestorOf(focus)
        for control in tuple(wanted):
            if control is focus or control.isAncestorOf(focus):
                assert wait_until(app, lambda: visible_control(editor, control), timeout=1), control
                wanted.remove(control)
        if not wanted:
            break
        QTest.keyClick(focus, Qt.Key_Tab)
        app.processEvents()
    assert not wanted, [w.accessibleName() or type(w).__name__ for w in wanted]
    QTest.keyClick(app.focusWidget(), Qt.Key_Escape)
    assert not editor.isVisible() and dialog.isVisible()
    assert dialog.current_set().name == "Исходный набор" and stamp_sets.load_set(original_id) == original
    assert not tab.placements
    dialog.btn_close.click()
