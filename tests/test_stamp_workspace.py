"""Штамп виден в том же месте после записи PDF, смены страниц, правки и отмены."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core import stamps
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.ui.tab_stamps import StampsTab


@pytest.fixture
def pane(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "library"))
    monkeypatch.setattr("app.ui.tab_stamps.info", lambda *args, **kwargs: None)
    tab = StampsTab()
    tab.resize(540, 450)
    tab.show()
    app.processEvents()
    yield tab
    tab.close_document()
    tab.close()
    tab.deleteLater()
    app.processEvents()


def pdf(path):
    with pymupdf.open() as doc:
        doc.new_page(width=200, height=300)
        doc.new_page(width=200, height=300).set_rotation(90)
        doc.new_page(width=180, height=280)
        doc.save(path)
    return str(path)


def png(color):
    return to_png_bytes(Image.new("RGBA", (80, 40), color))


def test_place_range_move_layer_undo_and_export(pane, tmp_path):
    path = pdf(tmp_path / "назначение.pdf")
    source_bytes = (tmp_path / "назначение.pdf").read_bytes()
    red, blue = png("red"), png("blue")
    assert pane.open(path)
    pane.choose_stamp(red, "Согласовано")
    box = NRect(.1, .1, .5, .24)
    pane.view.set_nrect(box, pane.view.box.pixmap)
    pane.where.setCurrentIndex(pane.where.findData("range"))
    pane.range.setText("1–2, 2")
    pane.btn_place.click()
    assert [s.page for s in pane.placements] == [0, 1]
    first, rotated = pane.placements
    assert (rotated.rect.x1 - rotated.rect.x0) * 300 == pytest.approx((first.rect.x1 - first.rect.x0) * 200)
    pane.choose_stamp(blue, "Проверено")
    pane.where.setCurrentIndex(pane.where.findData("current"))
    pane.view.set_nrect(box, pane.view.box.pixmap)
    pane.btn_place.click()
    moved = NRect(.12, .12, .22, .16)
    pane.view.set_nrect(moved, pane.view.box.pixmap)
    assert pane.placements[-1].rect == moved
    pane.btn_remove.click()
    assert len(pane.placements) == 2
    pane.btn_undo.click()
    assert len(pane.placements) == 3 and pane.placements[-1].rect == moved
    pane.undo_stack.redo()
    pane.undo_stack.undo()

    out = str(tmp_path / "результат.pdf")
    assert pane.save(out) and not pane.is_dirty()
    with pymupdf.open(out) as saved:
        assert len(saved) == 3
        assert saved[0].get_pixmap().pixel(28, 40) == (0, 0, 255)
        assert saved[0].get_pixmap().pixel(75, 45) == (255, 0, 0)
        assert saved[1].get_pixmap().pixel(55, 35) == (255, 0, 0)
        assert saved[2].get_pixmap().pixel(25, 35) == (255, 255, 255)
    assert (tmp_path / "назначение.pdf").read_bytes() == source_bytes


def test_library_drop_duplicate_and_invalid_pages(pane, tmp_path, monkeypatch):
    source = pdf(tmp_path / "новый.pdf")
    picture = tmp_path / "Зелёная метка.png"
    picture.write_bytes(png("green"))
    pane.accept_files([str(picture), source])
    assert pane.doc is not None and pane.list.currentText().startswith("Предпросмотр")
    assert len(stamps.list_stamps()) == 1 and not pane.placements and not pane.is_dirty()
    pane.where.setCurrentIndex(pane.where.findData("range"))
    pane.range.setText("4")
    messages = []
    monkeypatch.setattr("app.ui.tab_stamps.error", lambda _, text: messages.append(text))
    pane.btn_place.click()
    assert messages and not pane.placements
    pane.range.setText("2")
    pane.btn_place.click()
    assert pane.number == 1 and len(pane.placements) == 1
    pane.btn_place.click()   # Ещё копия
    assert len(pane.placements) == 1
    pane.btn_place.click()
    assert len(pane.placements) == 2
    item = stamps.list_stamps()[0]
    stamps.remove_stamp(item.id)
    pane.hide()
    pane.show()
    pane.open_library()
    assert pane.library.current_stamp() is None and not pane.choose_button.isEnabled()
    assert len(pane.placements) == 2
    pane.library_dialog.reject()


def test_stamp_controls_fit_compact_and_draft_state(pane, tmp_path):
    assert pane.open(pdf(tmp_path / "страницы.pdf"))
    pane.choose_stamp(png("red"), "длинное имя " * 8)
    pane.where.setCurrentIndex(pane.where.findData("all"))
    pane.btn_place.click()
    assert len(pane.placements) == 3
    for width, height in ((450, 430), (560, 430), (820, 600)):
        pane.resize(width, height)
        QApplication.processEvents()
        assert pane.width() <= width and pane.height() <= height
        for button in (pane.btn_save, pane.btn_place, pane.btn_remove, pane.btn_library):
            assert pane.rect().contains(QRect(button.mapTo(pane, QPoint()), button.size()))
    draft = StampsTab(draft_mode=True)
    try:
        assert draft.open(pane.path, 2) and draft.number == 2
        assert draft.btn_save.isHidden() and draft.dz.isHidden()
        draft.choose_stamp(png("blue"), "Метка")
        draft.btn_place.click()
        assert draft.get_state()[0] == tuple(draft.placements) and draft.is_dirty()
    finally:
        draft.close_document()
        draft.deleteLater()


def test_select_stamp_on_page_nudge_and_cancel_preview(pane, tmp_path):
    assert pane.open(pdf(tmp_path / "лист.pdf"))
    positions = (NRect(.1, .1, .4, .25), NRect(.65, .65, .9, .77))
    for color, pos in zip(("red", "blue"), positions):
        pane.choose_stamp(png(color), color)
        pane.view.set_nrect(pos, pane.view.box.pixmap)
        pane.place()
    width, height = pane.view._size()
    first = pane.view.mapFromScene(QPointF(.2 * width, .15 * height))
    QTest.mouseClick(pane.view.viewport(), Qt.LeftButton, pos=first)
    assert pane.list.currentIndex() == 1
    before = pane.placements[0].rect
    QTest.keyClick(pane.view, Qt.Key_Right, Qt.ShiftModifier)
    assert pane.placements[0].rect.x0 == pytest.approx(before.x0 + 10 / width)
    assert pane.placements[1].rect == positions[1]
    pane.undo_stack.undo()
    assert pane.placements[0].rect == before

    pane.choose_stamp(png("green"), "Третий")
    assert pane.has_pending and not pane.btn_save.isEnabled()
    QTest.mouseClick(pane.view.viewport(), Qt.LeftButton, pos=first)
    assert pane.view.get_nrect().x1 < .5
    pane.btn_remove.click()
    assert not pane.has_pending and pane.btn_save.isEnabled() and len(pane.placements) == 2


def test_cancel_mixed_drop_preserves_current_document_and_library(pane, tmp_path, monkeypatch):
    assert pane.open(pdf(tmp_path / "первый.pdf"))
    pane.choose_stamp(png("red"), "Исправлено")
    pane.place()
    picture = tmp_path / "не импортировать.png"
    picture.write_bytes(png("blue"))
    replacement = pdf(tmp_path / "второй.pdf")
    monkeypatch.setattr("app.ui.tab_stamps.confirm_discard", lambda *args: False)
    pane.accept_files([str(picture), replacement])
    assert pane.path.endswith("первый.pdf") and not pane.has_pending and len(pane.placements) == 1
    assert stamps.list_stamps() == []


def test_export_refuses_changed_document_and_keeps_prior_output(pane, tmp_path, monkeypatch):
    original = tmp_path / "исходный.pdf"
    result = tmp_path / "выданный.pdf"
    assert pane.open(pdf(original))
    pane.choose_stamp(png("green"), "Подписан")
    pane.place()
    result.write_bytes(b"Existing output")
    previous = original.read_bytes()
    stat = original.stat()
    os.utime(original, ns=(stat.st_atime_ns, stat.st_mtime_ns + 3_000_000_000))
    messages = []
    monkeypatch.setattr("app.ui.tab_stamps.error", lambda _, text: messages.append(text))
    assert not pane.save(str(result)) and pane.is_dirty()
    assert messages and "заново" in messages[0].lower()
    assert original.read_bytes() == previous and result.read_bytes() == b"Existing output"
