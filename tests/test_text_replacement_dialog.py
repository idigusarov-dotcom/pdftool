import pymupdf as pdf
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog

from app.core import textedit
from app.ui.tab_text import EditDialog


@pytest.fixture
def text_tab(win, tmp_path):
    source = tmp_path / "source.pdf"
    with pdf.open() as doc:
        page = doc.new_page(width=250, height=200)
        page.insert_text((20, 30), "Old", fontsize=12, color=(0, 0, 1))
        page.insert_text((90, 30), "Keep", fontsize=12, color=(1, 0, 0))
        page.insert_text((20, 80), "First line", fontsize=10, color=(0, 0, 1))
        page.insert_text((20, 96), "Second line", fontsize=11, fontname="cour", color=(1, 0, 0))
        page.insert_text((20, 120), "Tiny", fontsize=.75)
        doc.save(source)
    tab = win.text
    win.show_screen(tab)
    assert tab.open(str(source))
    return tab


def test_unmodified_paragraph_keeps_all_original_formatting(text_tab):
    tab = text_tab
    tab.mode.setCurrentIndex(tab.mode.findData("block"))
    before = tab.doc[0].get_pixmap().samples
    dlg = EditDialog(tab, textedit.Target((15, 65, 125, 105)))
    dlg.show()
    assert dlg.input.toPlainText() == "First line\nSecond line"
    dlg.input.setPlainText("Something new")
    dlg.refresh_preview()
    assert tab.view.preview_item is not None
    dlg.input.setPlainText(dlg.original_value)
    dlg.refresh_preview()
    assert tab.view.preview_item is None
    dlg.apply_button.click()
    assert dlg.result() == QDialog.Accepted
    assert tab.doc[0].get_pixmap().samples == before
    assert not tab.edits and tab.source is None


def test_enter_validates_latest_input_before_applying(text_tab):
    tab = text_tab
    dlg = EditDialog(tab, tab.view.targets[0])
    dlg.show()
    dlg.input.setPlainText("A replacement long enough to write over Keep")
    QTest.keyClick(dlg.input, Qt.Key_Return)
    assert not dlg.apply_button.isEnabled() and dlg.fit_button.isEnabled()
    assert tab.source is None and not tab.edits
    assert "исходный участок" in dlg.font_hint.text()
    brush = tab.view.highlight.brush().color()
    assert brush.red() > brush.blue()
    dlg.input.setPlainText("New")
    QTest.keyClick(dlg.input, Qt.Key_Return)
    assert dlg.result() == QDialog.Accepted and len(tab.edits) == 1
    assert "New" in tab.doc[0].get_text() and "Keep" in tab.doc[0].get_text()


def test_replacement_uses_displayed_size_for_subpoint_original(text_tab):
    tab = text_tab
    target = next(t for t in tab.view.targets if t.text == "Tiny")
    dlg = EditDialog(tab, target)
    dlg.show()
    assert target.size == .75 and dlg.size.value() == 1
    dlg.input.setPlainText("X")
    QTest.keyClick(dlg.input, Qt.Key_Return)
    assert dlg.result() == QDialog.Accepted
    span = next(t for t in textedit.spans(tab.doc[0]) if t.text == "X")
    assert span.size == dlg.size.value()


def test_first_edit_can_fit_an_oversized_font(text_tab):
    tab = text_tab
    dlg = EditDialog(tab, tab.view.targets[0])
    dlg.show()
    dlg.size.setValue(400)
    dlg.refresh_preview()
    assert dlg.fit_button.isEnabled()
    dlg.fit_button.click()
    assert dlg.apply_button.isEnabled() and 1 <= dlg.size.value() < 400
    dlg.reject()


def test_rotated_scaled_page_selects_text_where_it_is_rendered(win, tmp_path):
    path = tmp_path / "scaled.pdf"
    with pdf.open() as doc:
        page = doc.new_page(width=210, height=150)
        page.insert_text((36, 85), "Visible", fontsize=12)
        page.set_cropbox(pdf.Rect(10, 10, 200, 140))
        doc.xref_set_key(page.xref, "UserUnit", "2")
        page.set_rotation(90)
        doc.save(path)
    tab = win.text
    win.show_screen(tab)
    assert tab.open(str(path))
    view = tab.view
    target = view.targets[0]
    # Locate ink in the rendered (rotated and scaled) page, independently of selection transforms.
    pix = view.page.get_pixmap(colorspace=pdf.csGRAY)
    ink = [(i % pix.width, i // pix.width) for i, pixel in enumerate(pix.samples) if pixel < 120]
    x = sum(p[0] for p in ink) / len(ink)
    y = sum(p[1] for p in ink) / len(ink)
    w, h = view._size()
    point = QPointF(x * w / pix.width, y * h / pix.height)
    assert view.scene_rect(target.rect).contains(point)
    selected = []
    view.picked.disconnect(tab.edit)
    view.picked.connect(selected.append)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.mapFromScene(point))
    assert selected == [target]
