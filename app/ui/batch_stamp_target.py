"""Отдельная копия результата выбранной пары для общей расстановки штампов."""
from copy import deepcopy
from dataclasses import replace

from ..core import batch, templates
from ..core.intake import file_label, opened_from
from ..core.pdfutil import Cancelled, PdfError
from . import batch_queue
from .stamp_target import StampTarget, make_target


def for_batch(tab) -> StampTarget | None:
    if tab.running:
        raise PdfError("Дождитесь окончания пакетной обработки или отмените её, затем откройте штампы.")
    row = tab.table.currentRow()
    if not 0 <= row < len(tab.items) or not tab.table.selectionModel().isSelected(tab.table.currentIndex()):
        return None

    item = deepcopy(tab.items[row])
    protected = [path for it in tab.items for path in (it.acts_path, it.receipts_path, it.out_path)]
    previous = next((r for r in tab.last_results if r["pair"] == row), None)
    if previous:
        record, = batch_queue.pack_items([item])
        checked = batch_queue.refresh_result(record, previous)
        if checked["status"] == "ok":
            files = [(record["out_path"], tuple(checked["output_stamp"]))]
            for role, stamp in zip(("acts_path", "receipts_path"), checked["input_stamps"]):
                files.append((record[role], tuple(stamp)))
            return make_target("batch", files, 0, extra=protected)

    files = []
    for path in dict.fromkeys((item.receipts_path, item.acts_path,
                               opened_from(item.receipts_path), opened_from(item.acts_path))):
        stamp = batch.file_stamp(path)
        if stamp is None:
            raise PdfError(f"Файл пары «{file_label(path)}» недоступен. Проверьте путь в очереди.")
        files.append((path, tuple(stamp)))
    saved_templates = templates.load_all()

    def render(out, progress):
        try:
            result, = batch.run_batch([replace(item, out_path=out)], saved_templates, progress, pair_numbers=[row + 1])
        except ValueError as exc:
            raise PdfError(str(exc)) from exc
        if result["status"] == "cancelled":
            raise Cancelled()
        if result["status"] != "ok":
            raise PdfError(result["error"])

    return make_target("batch", files, 0, extra=protected, source=item.out_path or item.receipts_path, render=render)
