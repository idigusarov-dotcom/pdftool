"""Локальная очередь пакета. В настройках хранятся пути к оригиналам и итоги пар."""
from __future__ import annotations

import json
import os
from dataclasses import asdict

from PySide6.QtCore import QSettings

from ..core.batch import BatchItem, ReviewedSettings
from ..core.intake import opened_from
from ..core.pdfutil import NRect
from .infra import settings


_KEY = "batch/queue-v1"


def pack_items(items):
    records = []
    for item in items:
        record = asdict(item)
        record["acts_path"] = os.path.abspath(opened_from(item.acts_path))
        record["receipts_path"] = os.path.abspath(opened_from(item.receipts_path))
        if item.out_path:
            record["out_path"] = os.path.abspath(item.out_path)
        records.append(record)
    return records


def store(records, results):
    prefs = settings()
    if records:
        prefs.setValue(_KEY, json.dumps({"items": records, "results": results}, ensure_ascii=False))
    else:
        prefs.remove(_KEY)
    prefs.sync()
    return prefs.status() == QSettings.NoError


def _item(record):
    item = BatchItem(**record)
    if not all(isinstance(p, str) for p in (item.acts_path, item.receipts_path, item.out_path)):
        raise ValueError("Повреждены пути пары")
    if item.mapping is not None and (not isinstance(item.mapping, list) or
                                     not all(p is None or type(p) is int and p >= 0 for p in item.mapping)):
        raise ValueError("Повреждено сопоставление страниц")
    for field in ("src_overrides", "dst_overrides"):
        rects = {int(k): NRect(**value) for k, value in getattr(item, field).items()}
        setattr(item, field, rects)
    if item.reviewed_settings is not None:
        reviewed = dict(item.reviewed_settings)
        for field in ("src_rect", "dst_rect"):
            reviewed[field] = NRect(**reviewed[field])
        item.reviewed_settings = ReviewedSettings(**reviewed)
    return item


def file_stamp(path):
    try:
        stat = os.stat(path)
        return [stat.st_size, stat.st_mtime_ns]
    except OSError:
        return None


def load():
    raw = settings().value(_KEY)
    if not raw:
        return [], []
    saved = json.loads(raw)
    items = [_item(record) for record in saved["items"]]
    results = []
    for result in saved["results"]:
        row = result["pair"]
        if type(row) is not int or not 0 <= row < len(items):
            raise ValueError("Повреждён номер пары")
        result["out"] = items[row].out_path
        if result["status"] not in ("ok", "error", "skipped", "cancelled"):
            raise ValueError("Повреждён статус пары")
        if result["status"] == "ok":
            stamp = file_stamp(result["out"])
            if stamp is None or stamp != result.get("output_stamp"):
                result.update(status="error", error="Готовый файл перемещён или изменён. Проверьте путь результата.")
        results.append(result)
    return items, results
