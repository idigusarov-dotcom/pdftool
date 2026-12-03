"""Подсказка открывает нужные вкладки переноса в узком окне и возвращает исходную."""
import pymupdf
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest


@pytest.mark.parametrize("finish_early", [True, False])
def test_fragment_tour_opens_panes_and_restores_initial_tab(win, tmp_path, finish_early):
    screen = win.fragment
    win.resize(745, 660)
    win.show_screen(screen)
    QTest.qWait(20)
    empty = win.start_tour()
    assert [s.target for s in empty.steps] == [None, screen.dz_src, screen.dz_dst]
    empty.close_tour()
    path = tmp_path / "страницы.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(path)
    screen.open_src(str(path))
    screen.open_dst(str(path))
    win.refresh_workspaces()
    QTest.qWait(20)
    assert screen.page_tabs.isTabVisible(2)
    screen.page_tabs.setCurrentIndex(1 if finish_early else 0)
    before = screen.page_tabs.currentIndex()
    tour = win.start_tour()
    assert len(tour.steps) == 10
    assert any(step.target is screen.btn_stamp for step in tour.steps)
    for step in tour.steps:
        QTest.qWait(20)
        if step.target is not None:
            assert step.target.isVisible() and not tour.target_rect().isEmpty()
        if step.target is screen.cb_mode and finish_early:
            assert screen.page_tabs.currentIndex() == 2
            tour.back()
            assert screen.page_tabs.currentIndex() == 0
            QTest.keyClick(tour, Qt.Key_Escape)
            break
        tour.next()
    assert win.tour is None and screen.page_tabs.currentIndex() == before


def test_resize_during_fragment_tour_reveals_current_step(win, tmp_path):
    screen = win.fragment
    win.show_screen(screen)
    path = tmp_path / "файл.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(path)
    screen.open_src(str(path))
    win.refresh_workspaces()
    QTest.qWait(20)
    tour = win.start_tour()
    tour.go(next(i for i, st in enumerate(tour.steps) if st.target is screen.cb_mode))
    win.resize(745, 660)
    QTest.qWait(50)
    assert screen.cb_mode.isVisible() and not tour.target_rect().isEmpty()
    tour.close_tour()
