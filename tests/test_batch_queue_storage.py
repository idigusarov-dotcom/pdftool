"""Восстановление очереди старых версий и проверка файлов перед продолжением."""
import json
import os

import pymupdf
import pytest
from PySide6.QtCore import QSettings

from app.core import batch
from app.core.batch import BatchItem
from app.ui import batch_queue as queue


@pytest.fixture
def prefs(tmp_path, monkeypatch):
    path = str(tmp_path / "queue.ini")
    monkeypatch.setattr(queue, "settings", lambda: QSettings(path, QSettings.IniFormat))
    return queue.settings()


@pytest.fixture
def row(tmp_path):
    paths = [tmp_path / (name + ".pdf") for name in ("source", "target", "output")]
    for path in paths:
        path.write_bytes(b"sample")
    return queue.pack_items([BatchItem(*(str(path) for path in paths))])[0]


def _ok(row, index=0):
    return dict(pair=index, out=row["out_path"], status="ok", placed=1, **queue.completed_stamps(row))


def test_legacy_queue_tracks_subsequent_replacements_with_the_same_size_and_date(prefs, row, tmp_path):
    old_result = dict(pair=0, out=row["out_path"], status="ok", placed=1,
                      output_stamp=queue.file_stamp(row["out_path"])[-2:])
    prefs.setValue(queue._KEY, json.dumps({"items": [row], "results": [old_result]}))
    prefs.sync()
    _, completed, notice = queue.load_with_notice()
    assert not notice and completed[0]["status"] == "ok"
    assert json.loads(prefs.value(queue._KEY))["version"] == 2
    for field in ("receipts_path", "out_path"):
        path = row[field]
        previous = tmp_path / "previous"
        os.rename(path, previous)
        with open(path, "wb") as stream:
            stream.write(b"change")
        stat = previous.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        _, changed, _ = queue.load_with_notice()
        assert changed[0]["status"] == "error"
        assert ("исходный" if field == "receipts_path" else "Готовый") in changed[0]["error"]
        os.replace(previous, path)
        assert queue.refresh_result(row, changed[0])["status"] == "ok"


def test_temporarily_unavailable_original_recovers_after_restart(prefs, row, tmp_path):
    original = _ok(row)
    assert queue.store([row], [original])
    moved = tmp_path / "moved.pdf"
    os.rename(row["acts_path"], moved)
    _, stale = queue.load()
    assert "Не найден исходный файл" in stale[0]["error"]
    assert queue.store([row], stale)
    os.rename(moved, row["acts_path"])
    _, completed = queue.load()
    assert completed[0]["status"] == "ok" and not completed[0]["error"]
    job_error = dict(original, status="error", error="Повреждён исходный PDF")
    assert queue.refresh_result(row, job_error) == job_error


def test_salvages_intact_rows_and_keeps_raw_queue_before_replacing(prefs, row):
    bad = dict(row, mapping=["invalid page"])
    raw = json.dumps({"version": 2, "items": [bad, row, row],
                      "results": [_ok(row, 1), dict(_ok(row, 2), empty_ink={"invalid": 5})]})
    prefs.setValue(queue._KEY, raw)
    prefs.sync()
    items, results, notice = queue.load_with_notice()
    assert len(items) == 2 and len(results) == 1
    assert results[0]["pair"] == 0 and results[0]["status"] == "ok" and notice
    assert queue.store(queue.pack_items(items), results)
    prefs.sync()
    backups = [key for key in prefs.allKeys() if key.startswith(queue._RECOVERY + "/")]
    assert len(backups) == 1 and prefs.value(backups[0]) == raw
    assert len(queue.load()[0]) == 2


def test_damaged_and_future_data_are_preserved_before_first_write(prefs, row, monkeypatch):
    raw = "{"
    prefs.setValue(queue._KEY, raw)
    prefs.sync()
    with monkeypatch.context() as patch:
        patch.setattr(queue, "_backup", lambda *_: False)
        assert not queue.store([row], []) and prefs.value(queue._KEY) == raw
    assert queue.store([row], [])
    assert raw in [prefs.value(key) for key in prefs.allKeys()]

    future = json.dumps({"version": 99, "items": [row], "results": [], "new": {"settings": 1}})
    prefs.setValue(queue._KEY, future)
    prefs.sync()
    assert not queue.store([], [])
    assert prefs.value(queue._KEY) == future
    items, results, notice = queue.load_with_notice()
    assert items == results == [] and "версией" in notice


def test_changed_reviewed_inputs_stop_only_their_pair_before_conversion(prefs, tmp_path, monkeypatch):
    source, target, original_out, next_out = (str(tmp_path / name) for name in
                                              ("source.pdf", "target.pdf", "reviewed.pdf", "next.pdf"))
    with pymupdf.open() as doc:
        page = doc.new_page()
        doc.save(source)
        page.insert_text((30, 50), "Target")
        doc.save(target)
    reviewed = BatchItem(source, target, original_out, mapping=[0])
    unreviewed = BatchItem(source, target, next_out)
    legacy = queue.pack_items([reviewed, unreviewed])
    for record in legacy:
        record.pop("checked_inputs")
    prefs.setValue(queue._KEY, json.dumps({"items": legacy, "results": []}))
    prefs.sync()
    items, _ = queue.load()
    assert items[0].checked_inputs == batch.review_inputs(reviewed)
    assert items[1].checked_inputs is None
    with pymupdf.open() as doc:
        doc.new_page().insert_text((20, 40), "Different source")
        doc.save(source)
    resumed, _ = queue.load()
    assert batch.review_outdated(resumed[0]) and not batch.review_outdated(resumed[1])
    converted = []
    real_convert = batch.ensure_pdf_path

    def convert(path):
        converted.append(path)
        return real_convert(path)

    monkeypatch.setattr(batch, "ensure_pdf_path", convert)
    result, other = batch.run_batch(resumed)
    assert result["status"] == "error" and "после проверки" in result["error"]
    assert not os.path.exists(original_out)
    assert other["status"] == "ok" and os.path.isfile(next_out)
    assert converted == [source, target]
    resumed[0].checked_inputs = batch.review_inputs(resumed[0])
    assert batch.run_batch(resumed[:1])[0]["status"] == "ok"
