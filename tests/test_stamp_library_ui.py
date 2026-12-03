import io

import pymupdf
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QColorDialog, QDialog, QInputDialog, QMessageBox

from app.core import stamps
from app.ui.stamp_library import StampLibrary, TextStampDialog
from e2e_lib import wait_until


def test_multiline_text_stamp_matches_its_preview_and_can_be_reused(win, tmp_path, monkeypatch):
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "library"))
    dlg = TextStampDialog(win)
    dlg.resize(365, 320)
    dlg.open()
    dlg.text.setPlainText("Проверено\n21.04")
    dlg.name.setText("Отметка")
    dlg.fonts.setCurrentFont(QFont("Inter"))
    dlg.size_field.setValue(42)
    monkeypatch.setattr(QColorDialog, "getColor", lambda *_: QColor("#c42d48"))
    dlg.color_button.click()
    assert wait_until(QApplication.instance(), lambda: dlg.save_button.isEnabled(), timeout=3)
    preview = dlg.preview.image
    assert not preview.isNull()
    dlg.save_button.click()
    assert dlg.result() == QDialog.Accepted and dlg.stamp.name == "Отметка"
    stored = QImage(str(dlg.stamp.path)).convertToFormat(preview.format())
    assert stored == preview
    with Image.open(dlg.stamp.path) as im:
        rgb = im.convert("RGBA")
        assert rgb.getchannel("A").getextrema() == (0, 255)
        assert any(color == (196, 45, 72, 255) for _, color in rgb.getcolors(rgb.width * rgb.height))
    library = StampLibrary(win)
    assert library.current_stamp().id == dlg.stamp.id and not library.list.item(0).icon().isNull()


def test_import_rename_and_remove_keep_selected_stamp_in_sync(win, tmp_path, monkeypatch):
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "library"))
    path = tmp_path / "Отметка.png"
    image = Image.new("RGBA", (60, 30), (20, 30, 140, 180))
    image.save(path)
    lib = StampLibrary(win)
    selected = []
    lib.chosen.connect(lambda png, name: selected.append((png, name)))
    first = lib.import_image(path)
    assert first.id == lib.current_stamp().id
    with Image.open(io.BytesIO(selected[-1][0])) as pix:
        assert pix.size == image.size and pix.getpixel((0, 0)) == (20, 30, 140, 180)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("Вторая отметка", True))
    second = lib.import_image(path)
    assert first.id != second.id and lib.current_stamp().id == second.id
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("Для отчёта", True))
    lib.rename()
    assert lib.current_stamp().id == second.id and selected[-1][1] == "Для отчёта"
    lib.refresh()
    assert lib.current_stamp().id == second.id
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.No)
    lib.remove()
    assert len(stamps.list_stamps()) == 2 and lib.current_stamp().id == second.id
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    lib.remove()
    assert lib.current_stamp().id == first.id
    lib.remove()
    assert lib.current_stamp() is None and selected[-1] == (b"", "") and not lib.more.isEnabled()


def test_cancel_or_duplicate_text_stamp_keeps_previous_image(win, tmp_path, monkeypatch):
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "library"))
    dlg = TextStampDialog(win)
    dlg.open()
    dlg.text.setPlainText("Оригинал")
    dlg.name.setText("Отметка")
    dlg.save_stamp()
    old = dlg.stamp.path.read_bytes()
    duplicate = TextStampDialog(win)
    duplicate.open()
    duplicate.text.setPlainText("Изменение")
    duplicate.name.setText("Отметка")
    duplicate.save_stamp()
    assert duplicate.isVisible() and "уже есть" in duplicate.message.text()
    QTest.keyClick(duplicate.name, Qt.Key_Escape)
    assert dlg.stamp.path.read_bytes() == old and len(stamps.list_stamps()) == 1


def test_library_thumbnail_and_filter_follow_selected_row(win, tmp_path, monkeypatch):
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "library"))
    image = Image.new("RGBA", (36, 16))
    image.paste("white", (10, 4, 26, 12))
    buf = io.BytesIO()
    image.save(buf, "PNG")
    for ix in range(8):
        stamps.save_stamp(f"Архив {ix + 1}", buf.getvalue())
    library = StampLibrary(win)
    library.resize(370, 280)
    library.show()
    app = QApplication.instance()
    assert wait_until(app, lambda: library.search.isVisible() and library.list.viewport().width() > 200, timeout=3)
    library.list.setCurrentRow(0)
    library.list.setFocus()
    QTest.keyClick(library.list, Qt.Key_Down)
    assert library.current_stamp().id == library.list.item(1).data(Qt.UserRole)
    library.search.setText("хИв 5")
    assert library.current_stamp().name == "Архив 5"
    item = library.list.currentItem()
    rect = library.list.visualItemRect(item)
    assert rect.height() >= 60 and rect.width() >= library.list.viewport().width() - 12
    assert sum(not library.list.item(i).isHidden() for i in range(library.list.count())) == 1
    icon = item.icon().pixmap(library.list.iconSize(), 1.0, QIcon.Selected).toImage()
    colors = {icon.pixelColor(x, y).name() for x in range(22) for y in range(4)}
    assert {"#e9ecef", "#b8bfc6"} <= colors
    assert icon.pixelColor(icon.width() // 2, icon.height() // 2).name() == "#ffffff"
    library.search.setText("нет такого")
    assert library.current_stamp() is None and not library.more.isEnabled() and library.message.text()
    path = tmp_path / "Проверено.png"
    path.write_bytes(buf.getvalue())
    library.import_image(path)
    assert not library.search.text() and library.current_stamp().name == "Проверено"
    library.close()


def test_picker_confirms_focused_stamp_with_enter_or_double_click(win, tmp_path, monkeypatch):
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "library"))
    path = tmp_path / "лист.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(path)
    for name, color in (("Первый", "blue"), ("Второй", "green")):
        buf = io.BytesIO()
        Image.new("RGBA", (24, 12), color).save(buf, "PNG")
        stamps.save_stamp(name, buf.getvalue())
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(str(path))
    win.refresh_workspaces()
    app = QApplication.instance()
    box = tab.library.list
    for row, key in ((1, Qt.Key_Return), (0, None), (1, Qt.Key_Enter)):
        tab.open_library()
        tab.library_dialog.activateWindow()
        box.setFocus()
        assert wait_until(app, box.hasFocus, timeout=3)
        item = box.item(row)
        pos = box.visualItemRect(item).center()
        QTest.mouseClick(box.viewport(), Qt.LeftButton, pos=pos)
        if key is None:
            QTest.mouseDClick(box.viewport(), Qt.LeftButton, pos=pos)
        else:
            QTest.keyClick(box, key)
        assert wait_until(app, lambda: not tab.library_dialog.isVisible(), timeout=3)
        assert tab.has_pending and tab._pending[0] == item.text()
        tab.btn_remove.click()
