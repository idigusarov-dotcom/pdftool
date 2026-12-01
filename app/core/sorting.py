"""Сортировка страниц по номеру или текстовой метке."""
from __future__ import annotations

import csv
import os
import tempfile
from contextlib import suppress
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


def export_sorted(src_path: str, values: list[Optional[str]], out_path: str, descending=False) -> list[int]:
    order = sorted_order(values, descending)
    rebuild(src_path, order, {}, out_path)
    return order


def export_csv(values: list[Optional[str]], out_path: str, descending=False) -> None:
    dup = duplicates(values)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=os.path.dirname(os.path.abspath(out_path)),
                                         prefix="~pdftool.", suffix=".tmp", delete=False,
                                         newline="", encoding="utf-8-sig") as f:
            temp_path = f.name
            w = csv.writer(f, delimiter=";")
            w.writerow(["№ п/п", "Номер / метка", "Исходная страница", "Повтор"])
            for n, i in enumerate(sorted_order(values, descending), 1):
                v = (values[i] or "").strip()
                w.writerow([n, v, i + 1, "да" if v in dup else ""])
        os.replace(temp_path, out_path)
    finally:
        if temp_path is not None:
            with suppress(FileNotFoundError):
                os.unlink(temp_path)
