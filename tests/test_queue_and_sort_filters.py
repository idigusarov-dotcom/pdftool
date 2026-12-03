"""Проверка фильтров ревизии страниц и продолжения очереди после перезапуска."""
import pymupdf
from PySide6.QtCore import Qt

from app.core.batch import ReviewedSettings
from app.core.pdfutil import NRect
from app.ui.tab_batch import BatchTab
from e2e_lib import app, wait_until


def pdf(path, count=1):
    with pymupdf.open() as doc:
        for i in range(count):
            doc.new_page().insert_text((20, 40), f"Page {i + 1}")
        doc.save(path)
    return str(path)


def test_sort_filters_overlap_and_keep_all_pages_in_export(win, tmp_path):
    tab = win.sort
    tab.open(pdf(tmp_path / "source.pdf", 5))
    tab.set_values(["1", "2", "02", "3", None])
    tab.unsure = {1, 3}
    tab.refresh_marks()

    def visible():
        return [tab.table.item(r, 0).data(Qt.UserRole) for r in range(5) if not tab.table.isRowHidden(r)]

    combo = tab.issue_filter
    assert [combo.itemText(i) for i in range(4)] == ["Все страницы (5)", "Пропуски (1)", "Повторы (2)", "Неуверенные (2)"]
    combo.setCurrentIndex(combo.findData("duplicate"))
    assert visible() == [1, 2]
    combo.setCurrentIndex(combo.findData("unsure"))
    assert visible() == [1, 3]
    tab.btn_confirm.click()
    assert visible() == [3]
    assert tab.table.currentRow() == 3 and tab.btn_confirm.isEnabled()
    tab.btn_confirm.click()
    assert visible() == [] and not tab.btn_confirm.isEnabled() and not tab.btn_rot.isEnabled()
    out = str(tmp_path / "sorted.pdf")
    tab.save(out)
    with pymupdf.open(out) as result:
        assert len(result) == 5
    combo.setCurrentIndex(combo.findData("missing"))
    assert visible() == [4] and tab.btn_rot.isEnabled()


def test_restore_queue_keeps_failures_settings_and_completed_outputs(win, tmp_path):
    original = pdf(tmp_path / "input.pdf")
    missing = pdf(tmp_path / "unavailable.pdf")
    first = tmp_path / "first.pdf"
    second = tmp_path / "second.pdf"
    tab = win.batch
    tab.add_pair(missing, original, out=str(first))
    tab.add_pair(original, original, out=str(second))
    rect = NRect(.1, .2, .5, .6)
    tab.items[0].dst_overrides = {0: rect}
    tab.items[0].mapping = [0]
    tab.items[0].reviewed_settings = ReviewedSettings(rect, rect, "black", .45, True)
    tab.commit("проверить пару")
    (tmp_path / "unavailable.pdf").unlink()
    tab.run_all()
    assert wait_until(app, lambda: not tab.running)
    tab._summary.close()
    assert [r["status"] for r in tab.last_results] == ["error", "ok"]
    first_pass = second.stat().st_mtime_ns

    restarted = BatchTab()
    assert restarted.items == tab.items
    assert restarted.remaining_rows() == [0] and restarted.status[0].startswith("ошибка")
    assert restarted.table.currentRow() == 0
    pdf(tmp_path / "unavailable.pdf")
    restarted.run_remaining()
    assert wait_until(app, lambda: not restarted.running)
    restarted._summary.close()
    assert all(r["status"] == "ok" for r in restarted.last_results)
    assert first.is_file() and second.stat().st_mtime_ns == first_pass
    second.unlink()
    reopened = BatchTab()
    assert reopened.remaining_rows() == [1] and "перемещён" in reopened.status[1]


def test_restored_queue_uses_originals_of_converted_documents(win, tmp_path):
    from app.core import intake
    from PIL import Image

    picture = tmp_path / "picture.png"
    Image.new("RGB", (36, 36), "white").save(picture)
    src = intake.ensure_pdf_path(str(picture))
    dest = pdf(tmp_path / "doc.pdf")
    out = tmp_path / "out.pdf"
    win.batch.add_pair(src, dest, out=str(out))
    restarted = BatchTab()
    assert restarted.items[0].acts_path == str(picture)
    restarted.run_remaining()
    assert wait_until(app, lambda: not restarted.running)
    restarted._summary.close()
    assert restarted.last_results[0]["status"] == "ok" and out.exists()


def test_undo_removal_restores_verified_result_and_rechecks_files(win, tmp_path):
    source = pdf(tmp_path / "source.pdf")
    output = str(tmp_path / "placed.pdf")
    tab = win.batch
    win.show_screen(tab)
    tab.add_pair(source, source, out=output)
    tab.run_remaining()
    assert wait_until(app, lambda: not tab.running)
    tab._summary.close()
    tab.remove_pair()
    assert not tab.items
    tab.undo_stack.undo()
    assert tab.remaining_rows() == [] and tab.last_results[0]["out"] == output

    win.show_screen(win.pages)
    other = tmp_path / "updated.pdf"
    pdf(other, 2)
    other.replace(source)
    win.show_screen(tab)
    app.processEvents()
    assert tab.remaining_rows() == [0] and tab.btn_retry.isVisible()
    assert "изменился исходный" in tab.status[0]
    from app.ui import batch_queue
    assert batch_queue.load()[1][0]["status"] == "error"


def test_changes_during_manual_review_cannot_validate_another_version(win, tmp_path):
    import os

    source = pdf(tmp_path / "source.pdf", 2)
    target = pdf(tmp_path / "target.pdf")
    tab = win.batch
    win.show_screen(tab)
    tab.add_pair(source, target, out=str(tmp_path / "placed.pdf"))
    tab.review()
    win.show_screen(tab)
    stat = os.stat(source)
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    tab.take_mapping()
    assert tab.items[0].mapping is None and tab.items[0].checked_inputs is None
    assert any("изменились во время проверки" in msg for _, msg in win.toasts_seen)
    tab.review()
    win.show_screen(tab)
    tab.take_mapping()
    assert tab.items[0].mapping is not None and tab.items[0].checked_inputs is not None
