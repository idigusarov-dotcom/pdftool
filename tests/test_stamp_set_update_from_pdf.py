"""Обновление выбранного набора после правок непосредственно на странице PDF."""
import pymupdf
from PIL import Image
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from app.core import stamp_sets, stamps
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect


def test_update_from_working_pdf_respects_confirmation_and_conflicts(win, tmp_path, monkeypatch):
    pdf = tmp_path / "Договор.pdf"
    with pymupdf.open() as document:
        for _ in range(2):
            document.new_page(width=200, height=200)
        document.save(pdf)
    original = pdf.read_bytes()
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(str(pdf))
    red, grey, blue = (to_png_bytes(Image.new("RGBA", (30, 30), color)) for color in ("red", "grey", "blue"))
    rect = NRect(.1, .1, .3, .3)
    old = (stamps.StampPlacement(0, rect, red), stamps.StampPlacement(0, NRect(.4, .4, .6, .6), grey))
    saved = stamp_sets.save_set("Набор <А>", old, ("Подпись", "Устаревший"), {0: (200, 200)})
    tab.btn_sets.click()
    dialog = tab.sets_dialog
    assert dialog.action_update in dialog.btn_more.menu().actions()
    assert not dialog.action_update.isEnabled()
    dialog.btn_apply.click()

    tab.view.set_nrect(NRect(.5, .2, .7, .4), tab.view.box.pixmap)
    tab.list.activated.emit(2)
    tab.btn_remove.click()
    stamp = stamps.save_stamp("Новый", blue)
    tab.spin.setValue(2)
    tab.open_library()
    assert tab.library.current_stamp().id == stamp.id
    tab.choose_button.click()
    tab.btn_sets.click()
    assert tab.has_pending and not dialog.action_update.isEnabled()
    dialog.btn_close.click()
    tab.view.set_nrect(NRect(.6, .6, .8, .8), tab.view.box.pixmap)
    tab.btn_place.click()
    working, names = tab.get_state()
    assert names == ("Подпись", "Новый") and working[0].rect != old[0].rect
    assert [pl.page for pl in working] == [0, 1]

    tab.btn_sets.click()
    responses = []
    open_confirmation = QMessageBox.exec

    def answer(box):
        assert saved.name in box.text() and "штамп" in box.informativeText()
        assert box.defaultButton().text() == "Отмена"
        text = responses.pop()
        button = next(button for button in box.buttons() if button.text() == text)
        QTimer.singleShot(0, button.click)
        return open_confirmation(box)

    monkeypatch.setattr(QMessageBox, "exec", answer)
    responses.append("Отмена")
    dialog.action_update.trigger()
    assert not responses and stamp_sets.load_set(saved.id).placements == old
    external = stamp_sets.update_set(saved.id, saved.name, old[:1], ("Другая правка",),
                                     {0: (200, 200)}, expected_revision=saved.revision)
    responses.append("Заменить расстановку")
    dialog.action_update.trigger()
    assert not responses and dialog.current_set().revision == external.revision
    assert dialog.message.text() and stamp_sets.load_set(saved.id).names == ("Другая правка",)
    assert tab.get_state() == (working, names)
    responses.append("Заменить расстановку")
    dialog.action_update.trigger()
    assert not responses and dialog.current_set().revision == external.revision + 1
    updated = stamp_sets.load_set(saved.id)
    assert (updated.placements, updated.names) == (working, names)
    assert dialog.list.count() == 1 and dialog.current_set().name == saved.name
    assert pdf.read_bytes() == original
