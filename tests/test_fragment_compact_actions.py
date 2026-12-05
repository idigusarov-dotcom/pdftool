"""Действия переноса остаются на экране при первом запуске и коротком окне."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest

from e2e_lib import app, wait_until


def test_transfer_actions_stay_visible_with_first_run_tour(win, tmp_path):
    tab = win.fragment
    win.show_screen(tab)
    assert not tab.footer.isVisible()
    path = str(tmp_path / "Длинное имя документа с чертежами и пояснительными подписями.pdf")
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(path)
    tab.open_src(path)
    tab.open_dst(path)
    tab.header.show_offer(9)
    viewport = win.tabs.widget(win.tabs.currentIndex()).viewport()
    buttons = (tab.btn_undo, tab.btn_redo, tab.btn_review, tab.btn_save)
    horizontal = tab.body_scroll.horizontalScrollBar()

    def button_bounds(button):
        return QRect(button.mapTo(viewport, QPoint()), button.size())

    def controls_fit():
        return horizontal.maximum() == 0 and all(
            button.isVisible() and viewport.rect().contains(button_bounds(button)) for button in buttons)

    for width in (685, 560, 500):
        win.resize(width, 504)
        assert wait_until(app, lambda: tab.page_tabs.isTabVisible(2) and tab.header.offer.isVisible(),
                          timeout=5), (width, tab.page_tabs.isTabVisible(2), tab.header.offer.isVisible())
        for index in (0, 1, 2):
            tab.page_tabs.setCurrentIndex(index)
            assert wait_until(app, controls_fit, timeout=5), (
                width, index, horizontal.maximum(), viewport.rect(),
                [(button.text(), button.isVisible(), button_bounds(button)) for button in buttons])
            scroll = tab.body_scroll.verticalScrollBar()
            scroll.setValue(0)
            top = tab.footer.mapTo(viewport, QPoint())
            scroll.setValue(scroll.maximum())
            assert tab.footer.mapTo(viewport, QPoint()) == top
            for button in buttons:
                assert button.isVisible() and viewport.rect().contains(button.mapTo(viewport, QPoint()))
                assert viewport.rect().contains(button.mapTo(viewport, button.rect().bottomRight()))


def test_wide_pane_widths_survive_compact_mode(win, tmp_path):
    from app.ui.tab_fragment import SIDE_BY_SIDE_WIDTH

    doc_path = str(tmp_path / "страницы.pdf")
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(doc_path)
    tab = win.fragment
    win.show_screen(tab)
    tab.open_src(doc_path)
    tab.open_dst(doc_path)
    win.resize(1440, 780)
    QTest.qWait(80)
    if tab.width() < SIDE_BY_SIDE_WIDTH:
        pytest.skip("Оконная система ограничила ширину экрана: две колонки не помещаются")
    split = tab.split
    initial = split.sizes()
    handle = split.handle(1)
    center = handle.rect().center()
    QTest.mousePress(handle, Qt.LeftButton, pos=center)
    QTest.mouseMove(handle, center + QPoint(100, 0), delay=10)
    QTest.mouseRelease(handle, Qt.LeftButton, pos=center + QPoint(100, 0))
    custom = split.sizes()
    assert custom != initial
    win.resize(800, 700)
    QTest.qWait(80)
    assert tab.page_tabs.isVisible()
    win.resize(1440, 780)
    QTest.qWait(80)
    assert all(abs(a - b) <= 2 for a, b in zip(split.sizes(), custom))
