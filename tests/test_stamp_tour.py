"""Обучение штампам ведёт по доступным действиям; полное описание остаётся в справке."""
import pymupdf
from PIL import Image
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from e2e_lib import wait_until

from app.core.ink import to_png_bytes
from app.ui.infra import settings


def walk(win, button, expected_targets):
    QTest.mouseClick(button, Qt.LeftButton)
    tour = win.tour
    assert tour is not None and [step.target for step in tour.steps] == expected_targets
    titles = []
    for index, target in enumerate(expected_targets):
        QTest.qWait(15)
        assert tour.i == index
        titles.append(tour.title.text())
        if target is not None:
            assert target.isEnabled() and target.isVisible() and not tour.target_rect().isEmpty()
        assert tour.rect().contains(QRect(tour.b_next.mapTo(tour, QPoint()), tour.b_next.size()))
        QTest.mouseClick(tour.b_next, Qt.LeftButton)
    assert win.tour is None
    return titles


def test_stamp_tour_on_first_visit_selection_and_placed_stamp(win, tmp_path):
    saved = settings()
    saved.setValue("tour/fragment", True)
    win.resize(500, 504)
    if not win.more_tools.isChecked():
        QTest.mouseClick(win.more_tools, Qt.LeftButton)
    QTest.mouseClick(win.nav["stamps"], Qt.LeftButton)
    tab = win.stamps
    assert wait_until(QApplication.instance(), tab.header.offer.isVisible, timeout=3)
    basic = [None, tab.dz, None, tab.btn_library, tab.btn_sets]
    assert tab.header.offer.isVisible() and saved.value("tour/stamps", False, type=bool)
    walk(win, tab.header.offer_show, basic)

    path = tmp_path / "Для печати.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(path)
    assert tab.open(str(path))
    walk(win, tab.header.help, basic)
    tab.choose_stamp(to_png_bytes(Image.new("RGBA", (60, 20), "blue")), "Проверено")
    assert tab.view.box is not None
    walk(win, tab.header.help, basic + [tab.view, tab.where, tab.btn_place])
    QTest.mouseClick(tab.btn_place, Qt.LeftButton)
    placed = walk(win, tab.header.help, basic + [tab.view, tab.btn_place, tab.btn_save])
    assert "Ещё копия" in placed and "Поставить" not in placed

    QTest.mouseClick(win.nav["help"], Qt.LeftButton)
    help_text = win.helppage.text.toPlainText().split("Штампы\n")[-1].split("Общее\n")[0]
    assert "Место и размер" in help_text and "Поставить" in help_text and "Запишите результат" in help_text
    assert "Наборы штампов" in help_text
    assert "Сохраните штамп" in win.helppage.text.toPlainText()
    QTest.mouseClick(win.nav["fragment"], Qt.LeftButton)
    win.offer_tour("fragment")
    assert not win.fragment.header.offer.isVisible() and saved.value("tour/fragment", False, type=bool)
    QTest.mouseClick(win.nav["stamps"], Qt.LeftButton)
    win.offer_tour("stamps")
    assert not tab.header.offer.isVisible()
