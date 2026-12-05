"""Повторная вставка, смена фрагмента, отмена и экспорт уже поставленных оттисков."""
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest

from app.core import stamps
from app.core.drafts import Draft, TOOLS
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.ui.draft_editor import DraftEditor
from e2e_lib import app, shot, wait_until


def test_repeat_move_to_another_sheet_switch_stamp_and_export(win, tmp_path):
    source, result = tmp_path / "Исходник.pdf", tmp_path / "Оттиски.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=200, height=200)
        pdf.new_page(width=100, height=300).set_rotation(90)
        pdf.save(source)
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(str(source))
    tab.choose_stamp(to_png_bytes(Image.new("RGB", (30, 20), "red")), "Отметка")
    tab.repeat.click()
    tab.view.set_nrect(NRect(.1, .2, .4, .4), tab.view.box.pixmap)
    tab.view.setFocus()
    assert wait_until(app, tab.view.hasFocus, timeout=3)
    QTest.keyClick(tab.view, Qt.Key_Return)
    assert len(tab.placements) == 1 and tab.btn_save.isEnabled()
    tab.spin.setValue(2)
    preview = tab.view.get_nrect().to_points(tab.doc[1].rect)
    assert (preview.width, preview.height) == pytest.approx((60, 40))
    tab.view.set_nrect(NRect(.1, .2, .3, .6), tab.view.box.pixmap)
    tab.btn_place.click()
    assert [pl.page for pl in tab.placements] == [0, 1]
    tab.btn_undo.click()
    assert len(tab.placements) == 1 and tab.repeat.isChecked() and tab.view.box is not None
    tab.btn_redo.click()
    assert len(tab.placements) == 2
    blue = to_png_bytes(Image.new("RGB", (12, 12), "blue"))
    stamps.save_stamp("Другая печать", blue)
    tab.open_library()
    tab.choose_button.click()
    assert tab.repeat.isChecked() and tab._pending == ("Другая печать", blue)
    assert tab.has_pending and not tab.btn_save.isEnabled()
    tab.view.set_nrect(NRect(.6, .2, .7, .5), tab.view.box.pixmap)
    tab.btn_place.click()
    tab.view.set_nrect(NRect(.8, .2, .9, .5), tab.view.box.pixmap)
    assert not tab.has_pending and tab.save(str(result))
    with pymupdf.open(result) as pdf:
        assert pdf[0].get_pixmap().pixel(50, 60) == (255, 0, 0)
        image = pdf[1].get_pixmap()
        assert image.pixel(60, 40) == (255, 0, 0)
        assert image.pixel(195, 35) == (0, 0, 255)
        assert image.pixel(255, 35) == (255, 255, 255)
    win.activateWindow()
    tab.view.setFocus()
    assert wait_until(app, tab.view.hasFocus, timeout=3)
    QTest.keyClick(tab.view, Qt.Key_Escape)
    assert not tab.repeat.isChecked() and tab.view.box is None and len(tab.placements) == 3


def test_draft_exports_committed_copies_while_repeat_preview_is_visible(win, tmp_path, monkeypatch):
    source, out = tmp_path / "Основа.pdf", tmp_path / "Готово.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=200, height=200)
        pdf.save(source)
    draft = Draft.create(tmp_path / "Черновики", str(source))
    editor = DraftEditor(win, draft)
    try:
        editor.open()
        editor.tools.setCurrentIndex(TOOLS.index("stamps"))
        tab = editor.tab
        tab.choose_stamp(to_png_bytes(Image.new("RGB", (12, 12), "green")), "Готово", repeat=True)
        for offset in (.1, .4):
            tab.view.set_nrect(NRect(offset, .2, offset + .1, .3), tab.view.box.pixmap)
            tab.btn_place.click()
        tab.view.set_nrect(NRect(.8, .2, .9, .3), tab.view.box.pixmap)
        monkeypatch.setattr("app.ui.draft_editor.ask_save", lambda *args: str(out))
        editor.btn_export.click()
        assert not tab.has_pending and len(tab.placements) == 2
        with pymupdf.open(out) as pdf:
            image = pdf[0].get_pixmap()
            assert [image.pixel(x, 50) for x in (30, 90, 170)] == [(0, 128, 0), (0, 128, 0), (255, 255, 255)]
        editor.activateWindow()
        editor.btn_export.setFocus()
        assert wait_until(app, editor.btn_export.hasFocus, timeout=3)
        QTest.keyClick(editor.btn_export, Qt.Key_Escape)
        assert editor.isVisible() and not tab.repeat.isChecked() and len(tab.placements) == 2
    finally:
        editor.reject()


def test_repeat_and_range_fit_short_window(win, tmp_path):
    source = tmp_path / "Договор.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        pdf.save(source)
    win.resize(460, 430)
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(str(source))
    tab.choose_stamp(to_png_bytes(Image.new("RGB", (36, 20), "navy")), "Отметка", repeat=True)
    tab.where.setCurrentIndex(tab.where.findData("range"))
    tab.range.setText("1–2")
    viewport = tab.work_scroll.viewport()

    def controls_fit():
        tab.work_scroll.ensureWidgetVisible(tab.btn_place)
        if tab.work_scroll.horizontalScrollBar().maximum() > 0:
            return False
        return all(viewport.rect().contains(QRect(w.mapTo(viewport, QPoint()), w.size()))
                   for w in (tab.where, tab.range, tab.repeat, tab.btn_place))

    assert wait_until(app, controls_fit, timeout=3)
    shot(win, "stamp-repeat-range-compact")
    tab.btn_place.click()
    assert len(tab.placements) == 2 and tab.btn_save.isEnabled()
