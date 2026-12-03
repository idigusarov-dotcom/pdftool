"""Сортировка страниц по номеру или текстовой метке."""
from __future__ import annotations

import csv
import os
import re
import tempfile
import unicodedata
from bisect import bisect_right
from collections import Counter
from typing import Optional

import pymupdf

from .intake import opened_from
from .pdfutil import PdfError, check_output_path, file_stamp, open_pdf, staged_pdf

_NUM = r"(\d+(?:[-/]\d+)*(?:-?[а-яёa-z])?)(?!\w)"
_APT_RE = re.compile(r"\bкв(?:артир[аыеу])?[.:]?\s*(?:№|N)?[\s_]*" + _NUM, re.IGNORECASE)
# общий вид: «№ 12», «No. 12», «Номер: 12» — если более точного шаблона на странице нет
_NUM_RE = re.compile(r"(?:№|\bNo\.?|\bномер\b[:.]?)\s*" + _NUM, re.IGNORECASE)


def guess_apartment(page: pymupdf.Page) -> Optional[str]:
    """Номер страницы из текстового слоя (если он есть). Сканы без текста → None."""
    text = unicodedata.normalize("NFC", page.get_text("text") or "")
    m = _APT_RE.search(text) or _NUM_RE.search(text)
    return m.group(1) if m else None


def guess_all(doc: pymupdf.Document) -> list[Optional[str]]:
    return [guess_apartment(p) for p in doc]


def apt_key(value: str | None):
    """Ключ сортировки: числа по возрастанию, «12а» после 12, пустые — в конец."""
    v = unicodedata.normalize("NFC", (value or "").strip()).casefold()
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


def page_issues(values, unsure=()) -> dict[str, set[int]]:
    labels = [(v or "").strip() for v in values]
    dup = duplicates(labels)
    return {
        "missing": {i for i, label in enumerate(labels) if not label},
        "duplicate": {i for i, label in enumerate(labels) if label in dup},
        "unsure": set(unsure).intersection(range(len(labels))),
    }


def check_source(path, expected_stamp):
    if expected_stamp is None:
        return
    try:
        if file_stamp(path) == expected_stamp:
            return
    except OSError:
        pass
    raise PdfError("Исходный файл изменился или был перемещён. Откройте его заново и проверьте порядок страниц.")


def _reorder_pages(doc, order):
    if order == list(range(len(doc))):
        return
    # select строит поддокумент, очищая каталог от AcroForm, вложений, слоёв и XMP.
    # Здесь остаются ВСЕ страницы с прежними ссылками на объекты, меняется только дерево страниц.
    catalog = doc.pdf_catalog()
    original = doc.xref_object(catalog)
    rules = sorted(doc.get_page_labels(), key=lambda rule: rule["startpage"])
    doc.select(order)
    pages_ref = doc.xref_get_key(doc.pdf_catalog(), "Pages")[1]
    doc.update_object(doc.pdf_catalog(), original)
    doc.xref_set_key(doc.pdf_catalog(), "Pages", pages_ref)

    if rules:
        starts = [rule["startpage"] for rule in rules]
        reordered = []
        for new, old in enumerate(order):
            index = bisect_right(starts, old) - 1
            rule = rules[index] if index >= 0 else {"startpage": 0, "style": "D"}
            style, prefix = rule.get("style", ""), rule.get("prefix", "")
            number = rule.get("firstpagenum", 1) + old - rule["startpage"]
            if reordered:
                prev = reordered[-1]
                if (style == prev["style"] and prefix == prev["prefix"]
                        and (not style or number == prev["firstpagenum"] + new - prev["startpage"])):
                    continue
            reordered.append(dict(startpage=new, style=style, prefix=prefix, firstpagenum=number))
        doc.set_page_labels(reordered)


def export_sorted(src_path: str, values: list[Optional[str]], out_path: str, descending=False,
                  rotations: dict | None = None, *, expected_stamp=None) -> list[int]:
    check_source(src_path, expected_stamp)
    order = sorted_order(values, descending)
    with open_pdf(src_path) as doc:
        if len(values) != len(doc):
            raise PdfError("Число страниц PDF не совпадает с таблицей. Откройте исходный файл заново.")
        for page, degrees in (rotations or {}).items():
            if degrees % 360:
                p = doc[page]
                p.set_rotation((p.rotation + degrees) % 360)
        _reorder_pages(doc, order)
        with staged_pdf(doc, os.fspath(out_path), inputs=(src_path, opened_from(src_path))) as tmp:
            check_source(src_path, expected_stamp)
            os.replace(tmp, out_path)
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


def export_csv(values: list[Optional[str]], out_path: str, descending=False, *, unsure=(),
               source_path=None, expected_stamp=None) -> None:
    if source_path is not None:
        check_output_path(os.fspath(out_path), (source_path, opened_from(source_path)))
        check_source(source_path, expected_stamp)
    issues = page_issues(values, unsure)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=os.path.dirname(os.path.abspath(out_path)), newline="",
                                         encoding="utf-8-sig", prefix="~pdftool.", suffix=".tmp", delete=False) as f:
            tmp = f.name
            w = csv.writer(f, delimiter=";")
            w.writerow(["№ п/п", "Номер / метка", "Исходная страница", "Повтор", "Без номера", "Неуверенная метка"])
            for n, i in enumerate(sorted_order(values, descending), 1):
                label = (values[i] or "").strip()
                w.writerow([n, csv_cell(label), i + 1, "да" if i in issues["duplicate"] else "",
                            "да" if i in issues["missing"] else "", "да" if i in issues["unsure"] else ""])
        if source_path is not None:
            check_source(source_path, expected_stamp)
        os.replace(tmp, out_path)
    finally:
        if tmp is not None and os.path.exists(tmp):
            os.unlink(tmp)
