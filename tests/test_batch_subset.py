"""Выбор и продолжение части пакетной очереди на дисковых PDF."""
import os

import pymupdf as pdf
import pytest

from app.core import batch


@pytest.fixture
def queue(tmp_path):
    source = str(tmp_path / "source.pdf")
    target = str(tmp_path / "target.pdf")
    for path in (source, target):
        with pdf.open() as doc:
            doc.new_page().insert_text((20, 40), "Original")
            doc.save(path)
    return [batch.BatchItem(source, target, str(tmp_path / f"result-{r}.pdf"), mapping=[None])
            for r in range(4)]


def test_subset_ignores_unselected_errors_and_reports_actual_rows(queue, tmp_path):
    queue[0].acts_path = "old\0name.pdf"
    queue[0].out_path = str(tmp_path / "no-folder" / "old-result.pdf")
    queue[3].acts_path = str(tmp_path / "missing.pdf")
    assert batch.check_items(queue, rows=[2, 1]) == []
    events = []

    def checkpoint(result):
        if result["status"] == "ok":
            with pdf.open(result["out"]) as written:
                assert written[0].get_text().strip() == "Original"
        events.append((result["pair"], result["status"]))

    done = batch.run_batch(queue, rows=[2, 3, 1], on_result=checkpoint)
    assert events == [(2, "ok"), (3, "error"), (1, "ok")]
    assert events == [(r["pair"], r["status"]) for r in done]
    assert "missing.pdf" in done[1]["error"]
    assert done[0]["blank"] == [0] and done[0]["placed"] == 0
    assert not os.path.exists(queue[3].out_path)


def test_selected_output_protects_inactive_source_and_inactive_output(queue, tmp_path):
    queue[0].acts_path = str(tmp_path / "inactive-source.pdf")
    with pdf.open() as doc:
        doc.new_page()
        doc.save(queue[0].acts_path)
    shared = tmp_path / "shared.pdf"
    os.link(queue[0].acts_path, shared)
    queue[3].out_path = str(shared)
    with pytest.raises(ValueError, match="Пара 4: результат нельзя записать поверх исходного"):
        batch.run_batch(queue, rows=[3])
    queue[3].out_path = queue[1].out_path
    with pytest.raises(ValueError, match="Пары 2 и 4: одинаковое имя"):
        batch.run_batch(queue, rows=[3])
    assert batch.check_items(queue, rows=[0]) == []


def test_cancel_after_success_checkpoints_every_selected_row(queue):
    with pdf.open() as doc:
        doc.new_page().insert_text((20, 40), "Previous result")
        doc.save(queue[1].out_path)
    first_saved = False
    events = []

    def checkpoint(result):
        nonlocal first_saved
        events.append((result["pair"], result["status"]))
        if result["status"] == "ok":
            assert os.path.isfile(result["out"])
            first_saved = True

    done = batch.run_batch(queue, rows=[3, 1, 0], on_result=checkpoint, progress=lambda *_: not first_saved)
    assert events == [(3, "ok"), (1, "cancelled"), (0, "skipped")]
    assert events == [(r["pair"], r["status"]) for r in done]
    assert not os.path.exists(queue[0].out_path) and not os.path.exists(queue[2].out_path)
    with pdf.open(queue[1].out_path) as saved:
        assert saved[0].get_text().strip() == "Previous result"
