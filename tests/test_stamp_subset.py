import pymupdf
from PIL import Image
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from app.core import stamp_sets
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.core.stamps import StampPlacement
from app.ui.stamp_subset_dialog import StampSubsetDialog
from e2e_lib import app, shot


def choose(dialog, included, *, cancel=False):
    assertions = []

    def select():
        picker = QApplication.activeModalWidget()
        try:
            assert isinstance(picker, StampSubsetDialog)
            picker.resize(360, 300)
            app.processEvents()
            for widget in (picker.list, picker.btn_all, picker.btn_none, picker.btn_done):
                assert picker.rect().contains(QRect(widget.mapTo(picker, QPoint()), widget.size()))
            picker.btn_none.click()
            for number, row in enumerate(included):
                picker.list.setCurrentRow(row)
                if number == 0:
                    center = picker.list.visualItemRect(picker.list.item(row)).center()
                    QTest.mouseClick(picker.list.viewport(), Qt.LeftButton, pos=center)
                else:
                    QTest.keyClick(picker.list, Qt.Key_Space)
            shot(picker, "stamp-subset")
        except Exception as exc:
            assertions.append(exc)
        finally:
            if isinstance(picker, QDialog):
                if cancel or assertions:
                    picker.reject()
                else:
                    picker.accept()

    QTimer.singleShot(0, select)
    dialog.btn_subset.click()
    if assertions:
        raise assertions[0]


def test_choose_individual_stamps_for_a_shorter_pdf(win, tmp_path):
    ink = to_png_bytes(Image.new("RGB", (18, 12), "blue"))
    names = ("Титул", "Логотип", "Подпись", "Второй слой", "Приложение")
    placements = [StampPlacement(p, NRect(.2, .2, .5, .4), ink) for p in (0, 2, 4, 2, 8)]
    sizes = {p.page: (240, 320) for p in placements}
    saved = stamp_sets.save_set("Бланк", placements, names, sizes)
    path = tmp_path / "Короткий документ.pdf"
    with pymupdf.open() as pdf:
        for _ in range(4):
            pdf.new_page(width=240, height=320)
        pdf.save(path)
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(str(path))
    tab.btn_sets.click()
    dialog = tab.sets_dialog
    assert not dialog.btn_apply.isEnabled() and dialog.btn_subset.isEnabled()
    choose(dialog, [1], cancel=True)
    assert not dialog.btn_apply.isEnabled()
    choose(dialog, [])
    assert not dialog.btn_apply.isEnabled() and "хотя бы один" in dialog.detail.text()
    choose(dialog, [1, 2, 3])
    assert dialog.btn_apply.isEnabled() and dialog.start_page.maximum() == 2
    dialog.start_page.setValue(2)
    assert "3 из 5" in dialog.detail.text() and "2, 4" in dialog.detail.text()
    dialog.btn_apply.click()
    assert [p.page for p in tab.placements] == [1, 3, 1]
    assert tab.get_state()[1] == ("Логотип", "Подпись", "Второй слой")
    assert stamp_sets.load_set(saved.id).names == names
    tab.btn_undo.click()
    assert not tab.placements

    tab.btn_sets.click()
    assert not dialog.btn_apply.isEnabled()  # Состав относится только к одной вставке.
    choose(dialog, [0])
    stamp_sets.update_set(saved.id, saved.name, placements[1:], names[1:], sizes,
                          expected_revision=saved.revision)
    dialog.btn_apply.click()
    assert dialog.isVisible() and "заново" in dialog.message.text()
    assert not tab.placements
    assert not dialog.btn_apply.isEnabled()
    dialog.btn_close.click()
