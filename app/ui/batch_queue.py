"""Локальная очередь пакета. В настройках хранятся оригиналы файлов и итоги пар."""
from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import asdict

from PySide6.QtCore import QSettings

from ..core.batch import BatchItem, ReviewedSettings, file_stamp, review_inputs
from ..core.ink import INK_MODES
from ..core.intake import opened_from
from ..core.pdfutil import NRect
from .infra import settings


_KEY = "batch/queue-v1"  # постоянный адрес, версия формата — внутри значения
_VERSION = 2
_RECOVERY = "batch/queue-recovery"
_last_written = None


def pack_items(items):
    records = []
    for item in items:
        record = asdict(item)
        for key in ("acts_path", "receipts_path"):
            record[key] = os.path.abspath(opened_from(record[key])) if record[key] else ""
        if item.out_path:
            record["out_path"] = os.path.abspath(item.out_path)
        records.append(record)
    return records


def input_stamps(record):
    return [file_stamp(record[key]) for key in ("acts_path", "receipts_path")]


def completed_stamps(record, inputs=None):
    return {"input_stamps": input_stamps(record) if inputs is None else inputs,
            "output_stamp": file_stamp(record["out_path"])}


def refresh_result(record, result):
    result = dict(result)
    if result["status"] != "ok" and not result.get("verification_error"):
        return result
    out = record["out_path"]
    stamp = file_stamp(out)
    expected = result.get("output_stamp")
    if not stamp or not expected or list(expected) not in (stamp, stamp[-2:]):
        # В очередях версии 1 записывались размер и время, без тома и идентификатора файла.
        message = "Готовый файл перемещён или изменён. Проверьте путь результата."
    else:
        current = input_stamps(record)
        known = result.get("input_stamps")
        if None in current:
            key = ("acts_path", "receipts_path")[current.index(None)]
            message = "Не найден исходный файл: " + record[key]
        elif known is not None and current != known:
            key = "acts_path" if current[0] != known[0] else "receipts_path"
            message = "После обработки изменился исходный файл: " + record[key]
        else:
            # При первом чтении старой очереди начинаем отслеживать и исходники, и замену файла.
            result.update(status="ok", error="", input_stamps=current, output_stamp=stamp)
            result.pop("verification_error", None)
            return result
    result.update(status="error", error=message, verification_error=True)
    return result


def _rect(data):
    rect = NRect(**data)
    if not all(type(v) in (float, int) and math.isfinite(v) for v in (rect.x0, rect.x1, rect.y0, rect.y1)):
        raise ValueError("Повреждены координаты рамки")
    return rect


def _check_input_stamps(inputs):
    if inputs is None:
        return
    if not isinstance(inputs, list) or len(inputs) != 2 or any(
        mark is not None and (not isinstance(mark, list) or len(mark) != 4 or
                              not all(type(v) is int for v in mark)) for mark in inputs
    ):
        raise ValueError("Повреждены метки исходных файлов")


def _item(record):
    item = BatchItem(**record)
    if not all(isinstance(p, str) and "\x00" not in p for p in (item.acts_path, item.receipts_path, item.out_path)):
        raise ValueError("Повреждены пути пары")
    if not item.acts_path or not item.receipts_path:
        raise ValueError("Нет исходных файлов пары")
    if type(item.auto_detect) is not bool or item.template is not None and not isinstance(item.template, str):
        raise ValueError("Повреждены настройки шаблона")
    if item.mapping is not None and (not isinstance(item.mapping, list) or
                                     not all(p is None or type(p) is int and p >= 0 for p in item.mapping)):
        raise ValueError("Повреждено сопоставление страниц")
    for field in ("src_overrides", "dst_overrides"):
        rects = {int(k): _rect(value) for k, value in getattr(item, field).items()}
        if any(k < 0 for k in rects):
            raise ValueError("Повреждены номера страниц с рамками")
        setattr(item, field, rects)
    if item.reviewed_settings is not None:
        reviewed = dict(item.reviewed_settings)
        for field in ("src_rect", "dst_rect"):
            reviewed[field] = _rect(reviewed[field])
        parsed = ReviewedSettings(**reviewed)
        if (parsed.ink_mode not in INK_MODES or type(parsed.uniform_color) is not bool
                or type(parsed.sensitivity) not in (float, int) or not 0 <= parsed.sensitivity <= 1):
            raise ValueError("Повреждены параметры переноса")
        item.reviewed_settings = parsed
    _check_input_stamps(item.checked_inputs)
    if ("checked_inputs" not in record and (item.reviewed_settings is not None or item.mapping is not None
                                            or item.src_overrides or item.dst_overrides)):
        item.checked_inputs = review_inputs(item)
    return item


class _NewerVersion(ValueError):
    pass


def _result(saved, row, item):
    status = saved["status"]
    if status not in ("ok", "error", "skipped", "cancelled"):
        raise ValueError("Повреждён статус пары")
    result = dict(saved, pair=row)
    if status == "ok" or result.get("verification_error"):
        if os.path.normcase(os.path.abspath(saved["out"])) != os.path.normcase(os.path.abspath(item.out_path)):
            raise ValueError("Итог относится к другому выходному файлу")
    result["out"] = item.out_path
    for field in ("blank", "empty_ink"):
        numbers = result.setdefault(field, [])
        if not isinstance(numbers, list) or any(type(p) is not int or p < 0 for p in numbers):
            raise ValueError("Повреждены номера страниц результата")
    if type(result.setdefault("placed", 0)) is not int or result["placed"] < 0:
        raise ValueError("Повреждено число вставок")
    if not isinstance(result.setdefault("error", ""), str):
        raise ValueError("Повреждено описание итога")
    if "verification_error" in result and type(result["verification_error"]) is not bool:
        raise ValueError("Повреждён статус проверки файлов")
    stamp = result.get("output_stamp")
    if stamp is not None and (not isinstance(stamp, list) or len(stamp) not in (2, 4)
                              or not all(type(v) is int for v in stamp)):
        raise ValueError("Повреждена метка результата")
    _check_input_stamps(result.get("input_stamps"))
    return result


def _decode(raw):
    saved = json.loads(raw)
    version = saved.get("version", 1)
    if type(version) is int and version > _VERSION:
        raise _NewerVersion("Очередь записана другой версией PdfTool.")
    if not isinstance(saved["items"], list):
        raise ValueError("Повреждён список пар")
    items, rows, results = [], {}, {}
    damaged = int(type(version) is not int or version not in (1, _VERSION))
    for pos, record in enumerate(saved["items"]):
        try:
            item = _item(record)
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
            damaged += 1
        else:
            rows[pos] = len(items)
            items.append(item)
    reports = saved.get("results")
    if not isinstance(reports, list):
        reports = []
        damaged += 1
    seen = set()
    for entry in reports:
        try:
            old = entry["pair"]
            if type(old) is not int or old not in rows:
                raise ValueError("Неизвестный номер пары")
            row = rows[old]
            if row in seen:
                results.pop(row, None)
                raise ValueError("У пары несколько итогов")
            seen.add(row)
            results[row] = _result(entry, row, items[row])
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
            damaged += 1
    return version, items, [results[r] for r in sorted(results)], damaged


def _backup(prefs, raw):
    data = raw if isinstance(raw, str) else repr(raw)
    digest = hashlib.sha256(data.encode("utf-8", "surrogatepass")).hexdigest()
    prefs.setValue(f"{_RECOVERY}/{digest}", raw)
    prefs.sync()
    return prefs.status() == QSettings.NoError


def store(records, results):
    global _last_written
    prefs = settings()
    old = prefs.value(_KEY)
    if prefs.status() != QSettings.NoError:
        return False
    # Обычный checkpoint только обновляет наш предыдущий снимок. Перед первой
    # перезаписью чужого/повреждённого значения оставляем его полную отдельную копию.
    if old is not None and old != _last_written:
        try:
            damaged = _decode(old)[3]
        except _NewerVersion:
            _backup(prefs, old)
            return False
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
            damaged = True
        if damaged and not _backup(prefs, old):
            return False
    try:
        raw = json.dumps({"version": _VERSION, "items": records, "results": results},
                         ensure_ascii=False, allow_nan=False) if records else None
    except (TypeError, ValueError, OverflowError, RecursionError):
        return False
    if raw is None:
        prefs.remove(_KEY)
    else:
        prefs.setValue(_KEY, raw)
    prefs.sync()
    if prefs.status() != QSettings.NoError:
        return False
    _last_written = raw
    return True


def load_with_notice():
    prefs = settings()
    raw = prefs.value(_KEY)
    if raw is None:
        return [], [], "" if prefs.status() == QSettings.NoError else "Не удалось прочитать очередь из настроек."
    try:
        version, items, results, damaged = _decode(raw)
    except _NewerVersion as exc:
        _backup(prefs, raw)
        return [], [], f"{exc} Она сохранена. Откройте её в совместимой версии."
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        version, items, results, damaged = 1, [], [], 1
    records = pack_items(items)
    results = [refresh_result(records[r["pair"]], r) for r in results]
    if damaged:
        protected = _backup(prefs, raw)
        note = "Сохранена полная резервная копия." if protected else "Не удалось записать резервную копию."
        return items, results, f"Восстановлено пар: {len(items)}. Повреждено записей: {damaged}. {note}"
    if version != _VERSION and not store(records, results):
        return items, results, "Очередь открыта. Не удалось сохранить метки файлов для продолжения."
    return items, results, ""


def load():
    items, results, _ = load_with_notice()
    return items, results
