import pymupdf as pdf
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from e2e_lib import wait_until


def test_sort_compact_keeps_export_and_editable_column_visible(win, tmp_path):
    tab = win.sort
    win.show_screen(tab)
    assert not tab.btn_save.isVisible()
    path = str(tmp_path / ("Страницы с длинным именем " * 4 + ".pdf"))
    with pdf.open() as doc:
        for _ in range(5):
            doc.new_page()
        doc.save(path)
    tab.open(path)
    tab.header.show_offer(6)
    screen = win.tabs.widget(win.tabs.currentIndex())
    viewport = screen.viewport()
    for width, height in ((500, 504), (560, 504), (685, 499), (745, 560), (780, 660)):
        win.resize(width, height)
        QTest.qWait(40)
        assert tab.panel_tabs.isVisible()
        tab.advanced.set_expanded(True)
        for index in (0, 1):
            tab.panel_tabs.setCurrentIndex(index)
            QTest.qWait(20)
            assert screen.horizontalScrollBar().maximum() == screen.verticalScrollBar().maximum() == 0
            assert tab.work_scroll.horizontalScrollBar().maximum() == 0
            for button in (tab.btn_save, tab.btn_csv):
                assert button.isVisible() and button.isEnabled()
                assert viewport.rect().contains(QRect(button.mapTo(viewport, QPoint()), button.size()))
            if index == 0:
                assert tab.table.isVisible() and not tab.view.isVisible()
                assert tab.table.horizontalScrollBar().maximum() == 0
                row = tab.table.visualItemRect(tab.table.item(tab.table.currentRow(), 1))
                assert 0 <= row.left() < row.right() < tab.table.viewport().width()
            else:
                assert tab.view.isVisible() and not tab.table.isVisible()
        tab.advanced.set_expanded(False)
    win.activateWindow()
    QApplication.processEvents()
    tab.btn_next.click()
    assert tab.table.isVisible() and tab.table.hasFocus()
    item = tab.table.currentItem()
    assert item.column() == 1
    tab.table.editItem(item)
    entry = next(child for child in tab.table.findChildren(QLineEdit) if child.isVisible())
    QTest.keyClicks(entry, "123")
    QTest.keyClick(entry, Qt.Key_Return)
    assert wait_until(QApplication.instance(), lambda: "123" in tab.values_by_page(), timeout=3)
    win.resize(1440, 800)
    QTest.qWait(40)
    if viewport.width() >= 990:
        assert not tab.panel_tabs.isVisible()
        assert tab.view.isVisible() and tab.table.isVisible()
