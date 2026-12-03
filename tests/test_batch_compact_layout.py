"""Возобновление пакета и доступность управления на небольшом экране."""
import pymupdf
from PySide6.QtCore import QPoint, QRect

from app.main import MainWindow
from app.ui.tab_batch import C_ACTS, C_STAT
from e2e_lib import app, wait_until


def test_restored_queue_actions_fit_and_process_only_remaining(win, tmp_path):
    source = str(tmp_path / ("исходный документ с длинным именем " * 2 + ".pdf"))
    with pymupdf.open() as doc:
        doc.new_page().insert_text((15, 60), "Input")
        doc.save(source)
    outputs = [tmp_path / f"результат_{i + 1}.pdf" for i in range(12)]
    for path in outputs:
        win.batch.add_pair(source, source, out=str(path))
    done_count = len(outputs) - 1
    win.batch.run_rows(list(range(done_count)))
    assert wait_until(app, lambda: not win.batch.running)
    win.batch._summary.close()
    saved_stamps = [path.stat().st_mtime_ns for path in outputs[:done_count]]
    restarted = MainWindow()
    tab = restarted.batch
    restarted.show()
    restarted.show_screen(tab)
    try:
        assert tab.remaining_rows() == [done_count] and tab.table.currentRow() == done_count
        assert wait_until(app, tab.header.offer.isVisible, timeout=5)
        for width, height in ((800, 600), (685, 499), (560, 504), (1366, 800), (560, 504)):
            restarted.resize(width, height)
            area = restarted.tabs.widget(restarted.tabs.currentIndex())
            for running in (False, True):
                tab._set_running(running)
                viewport = area.viewport()
                controls = (tab.btn_cancel, tab.bar) if running else (tab.btn_retry, tab.btn_folder, tab.btn_run)
                def controls_fit():
                    return (area.horizontalScrollBar().maximum() == 0 and area.verticalScrollBar().maximum() == 0
                            and all(widget.isVisible() and viewport.rect().contains(
                                QRect(widget.mapTo(viewport, QPoint()), widget.size())) for widget in controls))
                assert wait_until(app, controls_fit, timeout=5), (viewport.size(), tab.size(), running)
                if width <= 800:
                    def selected_pair_fits():
                        table_area = tab.table.viewport().rect()
                        for column in (C_ACTS, C_STAT):
                            rect = tab.table.visualItemRect(tab.table.item(done_count, column))
                            if rect.isEmpty() or not table_area.contains(rect):
                                return False
                        return True
                    assert wait_until(app, selected_pair_fits, timeout=5), (
                        tab.table.viewport().size(), tab.table.visualItemRect(tab.table.item(done_count, C_ACTS)),
                        width, height, running)
        tab._set_running(False)
        tab.btn_retry.click()
        assert wait_until(app, lambda: not tab.running)
        assert outputs[-1].is_file() and [path.stat().st_mtime_ns for path in outputs[:done_count]] == saved_stamps
        tab._summary.close()
    finally:
        tab._set_running(False)
        restarted.close()
