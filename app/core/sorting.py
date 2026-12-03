"""Сортировка страниц по номеру или текстовой метке."""
from __future__ import annotations

import csv
import re
from collections import Counter
from typing import Optional

import pymupdf

from .pages import rebuild

_NUM = r"(\d+(?:[-/]\d+)*(?:-?[а-яёa-z])?)(?!\w)"
_APT_RE = re.compile(r"\bкв(?:артир[аыеу])?[.:]?\s*(?:№|N)?[\s_]*" + _NUM, re.IGNORECASE)
# общий вид: «№ 12», «No. 12», «Номер: 12» — если более точного шаблона на странице нет
_NUM_RE = re.compile(r"(?:№|\bNo\.?|\bномер\b[:.]?)\s*" + _NUM, re.IGNORECASE)


def guess_apartment(page: pymupdf.Page) -> Optional[str]:
    """Номер страницы из текстового слоя (если он есть). Сканы без текста → None."""
    text = page.get_text("text") or ""
    m = _APT_RE.search(text) or _NUM_RE.search(text)
    return m.group(1) if m else None


def guess_all(doc: pymupdf.Document) -> list[Optional[str]]:
    return [guess_apartment(p) for p in doc]


def apt_key(value: str | None):
    """Ключ сортировки: числа по возрастанию, «12а» после 12, пустые — в конец."""
    v = (value or "").strip().casefold()
    parts = []
    for part in re.findall(r"\d+|\D+", v):
        if part.isdecimal():
            digits = "".join(str(int(ch)) for ch in part).lstrip("0") or "0"
            parts.append((0, len(digits), digits))
        else:
            parts.append((1, part))
    return tuple(parts) or ((2, ""),)


def duplicates(values: list[Optional[str]]) -> set[str]:
    names = [v.strip() for v in values if v and v.strip()]
    counts = Counter(apt_key(v) for v in names)
    return {v for v in names if counts[apt_key(v)] > 1}


def sorted_order(values: list[Optional[str]], descending=False) -> list[int]:
    filled = [i for i, v in enumerate(values) if v and v.strip()]
    empty = [i for i, v in enumerate(values) if not v or not v.strip()]
    return sorted(filled, key=lambda i: apt_key(values[i]), reverse=descending) + empty


def export_sorted(src_path: str, values: list[Optional[str]], out_path: str, descending=False,
                  rotations: dict | None = None) -> list[int]:
    order = sorted_order(values, descending)
    rebuild(src_path, order, rotations or {}, out_path)
    return order


_SAFE_SIGNED = re.compile(r"[+-][0-9 ()\-.,]*")


def csv_cell(value: str) -> str:
    """Защита от формул при открытии CSV в Excel/LibreOffice: перед опасным началом ставится «'».

    Опасно всё, что начинается с «=», «@», табуляции или перевода строки. «+» и «-» опасны, только если
    дальше идёт что-то кроме цифр, пробелов, скобок, дефисов, точек и запятых: без букв и знаков «|», «!»,
    «"» нельзя ни вызвать функцию, ни обратиться к другой программе. Поэтому «-5», «+3,5», «+7 (999) 123-45-67»
    остаются как есть, а «-2+3+cmd|' /C calc'!A0» или «+SUM(A1)» получают «'».
    """
    if not value:
        return value
    if value[0] in "=@\t\r\n":
        return "'" + value
    if value[0] in "+-" and not _SAFE_SIGNED.fullmatch(value):
        return "'" + value
    return value


def export_csv(values: list[Optional[str]], out_path: str, descending=False) -> None:
    dup = duplicates(values)
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["№ п/п", "Номер / метка", "Исходная страница", "Повтор"])
        for n, i in enumerate(sorted_order(values, descending), 1):
            v = (values[i] or "").strip()
            w.writerow([n, csv_cell(v), i + 1, "да" if v in dup else ""])
