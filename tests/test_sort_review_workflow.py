import csv
import os

import pymupdf as pdf
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from e2e_lib import wait_until


def write_pages(path, prefix="Page", count=6):
    with pdf.open() as doc:
        for i in range(count):
            page = doc.new_page(width=200, height=140)
            page.insert_text((20, 45), f"{prefix} {i}")
        doc.save(path)
    return str(path)


def current_page(tab):
    return tab.table.item(tab.table.currentRow(), 0).data(Qt.UserRole)


def edit_label(tab):
    tab.window().activateWindow()
    QApplication.processEvents()
    tab.table.setFocus()
    tab.table.editItem(tab.table.currentItem())
    return next(e for e in tab.table.findChildren(QLineEdit) if e.isVisible())


def test_fix_duplicate_undo_reselects_changed_page_and_exports_all(win, tmp_path):
    tab = win.sort
    win.show_screen(tab)
    tab.open(write_pages(tmp_path / "source.pdf"))
    tab.set_values(["1", "01", "5", "05", "8", "08"])
    tab.unsure.add(1)
    tab.refresh_marks()
    tab.commit("OCR")
    tab.issue_filter.setCurrentIndex(tab.issue_filter.findData("duplicate"))
    tab.btn_next.click()
    assert current_page(tab) == 1
    note = tab.table.item(tab.table.currentRow(), 2).text()
    assert "ПОВТОР" in note and "неуверенно" in note
    entry = edit_label(tab)
    entry.selectAll()
    QTest.keyClicks(entry, "7")
    QTest.keyClick(entry, Qt.Key_Return)
    assert tab.values_by_page()[1] == "7"
    # The next issue follows the original position, even though the corrected page now sorts after 5.
    assert current_page(tab) == 2 and tab.unsure == set()
    tab.undo_stack.undo()
    assert current_page(tab) == 1 and tab.values_by_page()[1] == "01" and tab.unsure == {1}
    tab.undo_stack.redo()
    assert current_page(tab) == 2 and tab.values_by_page()[1] == "7"
    assert "все страницы (6)" in tab.stat.text()
    out, listing = tmp_path / "sorted.pdf", tmp_path / "sorted.csv"
    tab.save(str(out))
    assert tab.step_index() == 3 and not tab.is_dirty()
    tab.save_csv(str(listing))
    with pdf.open(out) as doc:
        assert [p.get_text().strip() for p in doc] == [f"Page {p}" for p in (0, 2, 3, 1, 4, 5)]
    with listing.open(encoding="utf-8-sig", newline="") as stream:
        assert [int(row[2]) - 1 for row in list(csv.reader(stream, delimiter=";"))[1:]] == [0, 2, 3, 1, 4, 5]


def test_tab_and_shift_tab_continue_editing_visible_labels(win, tmp_path):
    tab = win.sort
    win.show_screen(tab)
    tab.open(write_pages(tmp_path / "empty.pdf", count=4))
    tab.set_values([None, "9", None, None])
    tab.issue_filter.setCurrentIndex(tab.issue_filter.findData("missing"))
    entry = edit_label(tab)
    QTest.keyClicks(entry, "12")
    QTest.keyClick(entry, Qt.Key_Tab)
    assert current_page(tab) == 2 and tab.table.currentColumn() == 1
    entry = QApplication.focusWidget()
    assert isinstance(entry, QLineEdit) and entry.isVisible()
    QTest.keyClick(entry, Qt.Key_Backtab)
    assert current_page(tab) == 3 and isinstance(QApplication.focusWidget(), QLineEdit)
    QTest.keyClicks(QApplication.focusWidget(), "10")
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Return)
    assert wait_until(QApplication.instance(), lambda: tab.values_by_page() == ["12", "9", None, "10"], timeout=3)


def test_empty_filter_stays_readable_after_zoom_and_confirmation_can_be_undone(win, tmp_path, monkeypatch):
    from app.ui import tab_sort

    tab = win.sort
    win.show_screen(tab)
    rendered = []
    render = tab_sort.page_pixmap

    def traced(doc, page, dpi):
        rendered.append(page)
        return render(doc, page, dpi)

    monkeypatch.setattr(tab_sort, "page_pixmap", traced)
    tab.open(write_pages(tmp_path / "page.pdf", count=3))
    tab.set_values(["1", "2", "3"])
    tab.unsure.update([0, 2])
    tab.refresh_marks()
    tab.commit("OCR")
    tab.issue_filter.setCurrentIndex(tab.issue_filter.findData("unsure"))
    tab.table.setCurrentCell(0, 2)
    tab.table.setCurrentCell(0, 1)
    assert rendered == [0]
    tab.view.zoom(3)
    tab.view.centerOn(tab.view.scene().sceneRect().bottomRight())
    tab.btn_confirm.click()
    assert current_page(tab) == 2
    tab.undo_stack.undo()
    assert current_page(tab) == 0
    tab.undo_stack.redo()
    tab.btn_confirm.click()
    if tab.panel_tabs.isVisible():
        tab.panel_tabs.setCurrentIndex(1)
    QApplication.processEvents()
    assert tab.table.currentRow() == -1 and tab.view.page_item is None
    assert tab.empty_hint.isVisible() and tab.preview_stack.contentsRect().contains(tab.empty_hint.geometry())
    assert not tab.btn_confirm.isEnabled() and not tab.btn_next.isEnabled()


def test_same_length_replaced_source_never_supplies_pages_or_ocr_to_old_labels(win, tmp_path, monkeypatch):
    from app.core import numbers

    tab = win.sort
    win.show_screen(tab)
    path = tmp_path / "source.pdf"
    tab.open(write_pages(path, count=3))
    tab.set_values(["3", "2", None])
    out, listing = tmp_path / "last.pdf", tmp_path / "last.csv"
    tab.save(str(out))
    tab.save_csv(str(listing))
    previous = out.read_bytes(), listing.read_bytes()
    write_pages(tmp_path / "different.pdf", prefix="Different document", count=3)
    path.write_bytes((tmp_path / "different.pdf").read_bytes())
    requested = []
    monkeypatch.setattr(numbers, "read_document", lambda *a, **k: requested.append(a))
    tab.save(str(out))
    tab.save_csv(str(listing))
    tab.recognize()
    assert tab._reading is None and not requested
    assert all("изменился" in message for _, message in win.toasts_seen[-3:])
    assert (out.read_bytes(), listing.read_bytes()) == previous
    assert tab.values_by_page() == ["3", "2", None]


def test_file_changed_while_ocr_runs_keeps_current_values(win, tmp_path, monkeypatch):
    from app.core import numbers
    from app.core.digits import DigitResult

    tab = win.sort
    win.show_screen(tab)
    tab.open(write_pages(tmp_path / "source.pdf", count=2))

    def recognize(path, *_, **kwargs):
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        return [DigitResult("8", .98, 1)] * len(kwargs["pages"])

    monkeypatch.setattr(numbers, "read_document", recognize)
    tab.recognize()
    assert wait_until(QApplication.instance(), lambda: tab._reading is None)
    assert tab.values_by_page() == [None, None]
    assert "изменился" in win.toasts_seen[-1][1]


def test_reopening_same_path_ignores_old_thumbnail_results(win, tmp_path):
    from PySide6.QtGui import QImage

    tab = win.sort
    win.show_screen(tab)
    path = write_pages(tmp_path / "source.pdf", count=2)
    tab.open(path)
    old_loader = tab.loader
    tab.open(path)
    old_loader.ready.emit(path, 0, QImage(1, 1, QImage.Format_RGB32))
    assert 0 not in tab._raw_thumbs
    assert wait_until(QApplication.instance(), lambda: 0 in tab._raw_thumbs, timeout=5)
    assert tab._raw_thumbs[0].width() > 1
