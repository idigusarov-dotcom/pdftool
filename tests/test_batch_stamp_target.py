"""Независимая копия выбранной пары для общей библиотеки штампов."""
from dataclasses import replace
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from app.core import batch, stamps, templates
from app.core.ink import to_png_bytes
from app.core.pdfutil import Cancelled, NRect, PdfError
from app.ui import batch_queue
from app.ui.batch_stamp_target import for_batch


def document(path, title, *, ink=False):
    with pymupdf.open() as pdf:
        for i in range(2):
            page = pdf.new_page(width=200, height=200)
            page.insert_text((12, 16), f"{title} {i + 1}")
            if ink:
                page.draw_line((22, 43), (62, 47 + i * 18), width=3, color=(0, 0, 1))
        pdf.save(path)
    return str(path)


@pytest.fixture
def queue(win, tmp_path):
    tab = win.batch
    win.show_screen(tab)
    old = document(tmp_path / "Другая строка.pdf", "Other")
    acts = document(tmp_path / "Источник.pdf", "Donor", ink=True)
    rec = document(tmp_path / "Назначение.pdf", "Destination")
    template = templates.Template("Мои поля", NRect(.08, .15, .40, .40), NRect(.55, .50, .90, .75))
    templates.save(template)
    item = batch.BatchItem(acts, rec, str(tmp_path / "Выдача.pdf"), template=template.name,
                           mapping=[1, None], auto_detect=False)
    tab.items = [batch.BatchItem(old, old, str(tmp_path / "Другая выдача.pdf")), item]
    tab.status = ["", ""]
    tab.fill()
    tab.table.selectRow(1)
    return tab, item


def completed(tab, item):
    result, = batch.run_batch([item], templates.load_all())
    assert result["status"] == "ok" and result["placed"] == 1
    record, = batch_queue.pack_items([item])
    result.update(pair=1, **batch_queue.completed_stamps(record))
    tab._set_results([result])


def test_ready_pair_protects_whole_queue_and_rechecks_files(queue, tmp_path, monkeypatch):
    tab, item = queue
    completed(tab, item)
    before = tab.get_state()
    protected = {p for pair in tab.items for p in (pair.acts_path, pair.receipts_path, pair.out_path)}
    original = Path(item.out_path).read_bytes()
    monkeypatch.setattr(batch, "run_batch", lambda *args, **kwargs: pytest.fail("Готовая пара рассчитана повторно"))
    target = for_batch(tab)
    assert target.direct_path == item.out_path
    assert protected <= set(target.inputs)
    for path in protected:
        with pytest.raises(PdfError, match="поверх исходного файла"):
            target.write(path)
    copied = tmp_path / "Отдельная копия.pdf"
    target.write(copied)
    assert copied.read_bytes() == original and tab.get_state() == before
    document(tmp_path / "Новый источник.pdf", "Changed")
    (tmp_path / "Новый источник.pdf").replace(item.acts_path)
    with pytest.raises(PdfError, match="изменился"):
        target.write(tmp_path / "Устаревшая копия.pdf")
    assert not (tmp_path / "Устаревшая копия.pdf").exists()


@pytest.mark.parametrize("stale", [False, True], ids=["pending", "stale"])
def test_selected_pair_reproduces_batch_and_leaves_result_and_queue_alone(queue, tmp_path, stale):
    tab, item = queue
    if stale:
        completed(tab, item)
        document(tmp_path / "Подмена.pdf", "Unrelated")
        (tmp_path / "Подмена.pdf").replace(item.out_path)
    expected = tmp_path / "Штатная обработка.pdf"
    reference, = batch.run_batch([replace(item, out_path=str(expected))], templates.load_all())
    assert reference["placed"] == 1 and reference["blank"] == [1]
    before = tab.get_state(), list(tab.status)
    previous = Path(item.out_path).read_bytes() if stale else None
    target = for_batch(tab)
    assert target.direct_path is None and target.source == item.out_path
    tab.table.selectRow(0)
    out = tmp_path / "Результат для штампов.pdf"
    target.write(out)
    with pymupdf.open(out) as rendered, pymupdf.open(expected) as known, pymupdf.open(item.receipts_path) as plain:
        assert [p.get_text().strip() for p in rendered] == ["Destination 1", "Destination 2"]
        assert all(rendered[i].get_pixmap().samples == known[i].get_pixmap().samples for i in range(2))
        assert rendered[0].get_pixmap().samples != plain[0].get_pixmap().samples
    assert (tab.get_state(), tab.status) == before
    assert (Path(item.out_path).read_bytes() if Path(item.out_path).exists() else None) == previous


def test_cancel_removes_snapshot_and_preserves_pair(queue, tmp_path):
    tab, item = queue
    target = for_batch(tab)
    before = tab.get_state()
    partial = tmp_path / "Отменено.pdf"
    with pytest.raises(Cancelled):
        target.write(partial, lambda done, total: total == 0)
    assert not partial.exists() and not Path(item.out_path).exists() and tab.get_state() == before
    tab.table.clearSelection()
    assert for_batch(tab) is None
    tab.running = True
    try:
        with pytest.raises(PdfError, match="пакетной обработки"):
            for_batch(tab)
    finally:
        tab.running = False


def test_toolbar_exports_stamped_pair_as_separate_file(win, queue, tmp_path, monkeypatch):
    tab, item = queue
    before = tab.get_state()
    stamps.save_stamp("Отметка", to_png_bytes(Image.new("RGB", (20, 20), "red")))
    win.btn_stamps.click()
    win.stamp_picker.choose_button.click()
    dialog = win.stamp_placement
    assert dialog is not None and dialog.isVisible()
    assert not dialog.btn_apply.isVisible() and Path(item.out_path).name in dialog.windowTitle()
    working_copy = Path(dialog.tab.path)
    dialog.tab.spin.setValue(2)
    dialog.tab.view.set_nrect(NRect(.1, .1, .3, .3), dialog.tab.view.box.pixmap)
    dialog.tab.btn_place.click()
    assert dialog.btn_export.isEnabled()
    assert not dialog.export_copy(item.out_path) and not Path(item.out_path).exists()
    assert not dialog.export_copy(tab.items[0].out_path) and not Path(tab.items[0].out_path).exists()
    separate = tmp_path / "Независимая копия.pdf"
    monkeypatch.setattr("app.ui.stamp_placement.ask_save", lambda *args: str(separate))
    dialog.btn_export.click()
    dialog.btn_cancel.click()
    assert not working_copy.exists() and tab.get_state() == before and not Path(item.out_path).exists()
    with pymupdf.open(separate) as pdf, pymupdf.open(item.receipts_path) as plain:
        assert pdf[1].get_pixmap().pixel(40, 40) == (255, 0, 0)
        assert plain[1].get_pixmap().pixel(40, 40) == (255, 255, 255)
        assert pdf[0].get_pixmap().samples != plain[0].get_pixmap().samples
