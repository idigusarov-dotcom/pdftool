import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest

from app.core import stamps
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect, PdfError
from e2e_lib import app, shot, wait_until


def test_future_batch_output_is_protected_on_mac(tmp_path, monkeypatch):
    from app.core import pdfutil
    monkeypatch.setattr(pdfutil.sys, "platform", "darwin")
    with pytest.raises(pdfutil.PdfError, match="исходного файла"):
        pdfutil.check_output_path(str(tmp_path / "café.pdf"), [str(tmp_path / "CAFE\u0301.PDF")])


def test_toolbar_on_every_screen_at_small_size(win):
    win.resize(460, 430)
    screens = [win.home, win.helppage, *win.all_tabs()]
    for screen in screens:
        win.show_screen(screen)
        button = win.btn_stamps
        assert wait_until(app, lambda: button.isVisible() and win.rect().contains(
            QRect(button.mapTo(win, QPoint()), button.size())), timeout=3)
        QTest.mouseClick(button, Qt.LeftButton, pos=QPoint(9, button.height() // 2))
        assert win.stamp_picker.isVisible() and win.stamp_picker.sources.count() == 2
        win.stamp_picker.reject()
        assert win.current() is screen and win.stamp_placement is None


def test_pick_destination_and_export_independent_copy(win, tmp_path, monkeypatch):
    original = tmp_path / "Договор.pdf"
    out = tmp_path / "Копия.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=200, height=200)
        pdf.save(original)
    before = original.read_bytes()
    stamps.save_stamp("Отметка", to_png_bytes(Image.new("RGB", (20, 20), "red")))
    win.resize(460, 430)
    win.show_screen(win.home)
    monkeypatch.setattr("app.ui.widgets.ask_open_pdf", lambda *_: "")
    win.btn_stamps.click()
    win.stamp_picker.choose_button.click()
    assert win.stamp_placement is None and win.current() is win.home
    monkeypatch.setattr("app.ui.widgets.ask_open_pdf", lambda *_: str(original))
    win.stamp_action.trigger()
    win.stamp_picker.choose_button.click()
    dialog = win.stamp_placement
    assert dialog.isVisible() and not dialog.btn_apply.isVisible()
    dialog.tab.view.set_nrect(NRect(.1, .1, .3, .3), dialog.tab.view.box.pixmap)
    dialog.tab.btn_place.click()
    assert wait_until(app, lambda: dialog.rect().contains(
        QRect(dialog.btn_export.mapTo(dialog, QPoint()), dialog.btn_export.size())), timeout=3)
    shot(dialog, "global-stamp-placement-compact")
    assert not dialog.export_copy(str(original)) and original.read_bytes() == before
    out.write_bytes(before)
    with monkeypatch.context() as patch:
        calls = []

        def recheck(target):
            calls.append(target)
            if len(calls) == 2:
                raise PdfError("Документ изменился во время записи.")

        patch.setattr(type(dialog.target), "check_files", recheck)
        assert not dialog.export_copy(str(out)) and calls == [dialog.target, dialog.target]
        assert out.read_bytes() == before
    assert dialog.export_copy(str(out))
    dialog.reject()
    assert win.current() is win.home and win.stamp_placement is None
    with pymupdf.open(out) as pdf:
        assert pdf[0].get_pixmap().pixel(40, 40) == (255, 0, 0)


def test_sets_can_be_managed_before_opening_a_document(win):
    win.show_screen(win.helppage)
    win.btn_stamps.menu().actions()[1].trigger()
    dialog = win.stamp_placement
    assert dialog.isVisible() and dialog.tab.sets_dialog.isVisible()
    assert dialog.tab.sets_dialog.btn_create.isEnabled()
    dialog.tab.sets_dialog.reject()
    dialog.reject()
    assert win.current() is win.helppage
