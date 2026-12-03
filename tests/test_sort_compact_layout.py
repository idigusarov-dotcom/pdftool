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
    def layout_problem(index):
        if not tab.panel_tabs.isVisible() or tab.panel_tabs.currentIndex() != index:
            return "Панели ещё перестраиваются"
        scrolls = (screen.horizontalScrollBar().maximum(), screen.verticalScrollBar().maximum(),
                   tab.work_scroll.horizontalScrollBar().maximum())
        if any(scrolls):
            return f"Прокрутка окна по X/Y и рабочей области по X: {scrolls}"
        for button in (tab.btn_save, tab.btn_csv):
            if not (button.isVisible() and button.isEnabled()
                    and viewport.rect().contains(QRect(button.mapTo(viewport, QPoint()), button.size()))):
                return button.text()
        if index == 0:
            if not tab.table.isVisible() or tab.view.isVisible() or tab.table.horizontalScrollBar().maximum():
                return f"Таблица: видна={tab.table.isVisible()}, прокрутка X={tab.table.horizontalScrollBar().maximum()}"
            row = tab.table.visualItemRect(tab.table.item(tab.table.currentRow(), 1))
            if not 0 <= row.left() < row.right() < tab.table.viewport().width():
                return f"Колонка метки: {row}, ширина таблицы {tab.table.viewport().width()}"
            work = tab.work_scroll.viewport()
            if not work.rect().contains(tab.table.viewport().mapTo(work, row.center())):
                return f"Текст метки за краем рабочей области {work.size().toTuple()}"
        elif not tab.view.isVisible() or tab.table.isVisible():
            return "Переключение на просмотр PDF"
        return ""

    def geometry(width, height, index):
        rows = (("файл", tab.file_controls), ("порядок", tab.order_controls), ("зоны", tab.preview_controls),
                ("шаблоны", tab.template_controls), ("сохранение", tab.export_controls))
        sizes = {name: (row.minimumSize().width(), row.geometry().width()) for name, row in rows}
        return (f"{width}×{height}, окно {win.size().toTuple()}, панель {index}, экран {viewport.size().toTuple()}, "
                f"рабочая область {tab.work_scroll.viewport().size().toTuple()}, "
                f"содержимое {tab.work_scroll.widget().size().toTuple()}, ряды (мин., факт.) {sizes}")

    for width, height in ((460, 504), (470, 504), (500, 504), (560, 504), (685, 499), (745, 560), (780, 660)):
        win.resize(width, height)
        tab.advanced.set_expanded(True)
        for index in (0, 1):
            tab.panel_tabs.setCurrentIndex(index)
            assert wait_until(QApplication.instance(), lambda: not layout_problem(index), timeout=3), (
                layout_problem(index), geometry(width, height, index))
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
    QApplication.processEvents()
    if viewport.width() >= 990:
        assert wait_until(QApplication.instance(), lambda: not tab.panel_tabs.isVisible()
                          and tab.view.isVisible() and tab.table.isVisible(), timeout=3)
