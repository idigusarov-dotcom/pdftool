"""Пакетный перенос подписей: несколько пар «акты + расписки» за один проход."""
from __future__ import annotations

import os
import stat
import sys
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Callable, Optional, Sequence

import pymupdf as pdf

from . import signatures as sig
from . import templates as tp
from .intake import ensure_pdf_path, opened_from
from .logsetup import log
from .pdfutil import Cancelled, NRect, PdfError, open_pdf, windows_name_problem


@dataclass(frozen=True)
class ReviewedSettings:
    src_rect: NRect
    dst_rect: NRect
    ink_mode: str
    sensitivity: float
    uniform_color: bool

    @classmethod
    def from_job(cls, job):
        return cls(job.src_rect, job.dst_rect, job.ink_mode, job.sensitivity, job.uniform_color)

    def apply(self, job):
        job.src_rect, job.dst_rect = self.src_rect, self.dst_rect
        job.ink_mode, job.sensitivity = self.ink_mode, self.sensitivity
        job.uniform_color = self.uniform_color


@dataclass
class BatchItem:
    acts_path: str
    receipts_path: str
    out_path: str
    template: Optional[str] = None            # имя шаблона
    mapping: Optional[list] = None            # None — по порядку (или как исправлено во вкладке)
    src_overrides: dict = field(default_factory=dict)
    dst_overrides: dict = field(default_factory=dict)
    auto_detect: bool = True                  # определять бланк каждой страницы по шаблонам
    reviewed_settings: ReviewedSettings | None = None
    checked_inputs: list[list[int] | None] | None = None  # версии двух оригиналов при ручной проверке


def file_stamp(path: str) -> list[int] | None:
    try:
        st = os.stat(path)
        if stat.S_ISREG(st.st_mode):
            return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]
    except (OSError, ValueError):
        pass
    return None


def review_inputs(item: BatchItem) -> list[list[int] | None]:
    return [file_stamp(opened_from(path)) for path in (item.acts_path, item.receipts_path)]


def review_outdated(item: BatchItem) -> bool:
    return item.checked_inputs is not None and review_inputs(item) != item.checked_inputs


def path_key(path: str):
    """Замечаем ссылки на один файл и совпадающие будущие имена результатов."""
    try:
        st = os.stat(path)
        if st.st_ino:
            return st.st_dev, st.st_ino
    except ValueError:
        # Повреждённая строка пути в сохранённой паре не может совпасть с настоящим файлом.
        return os.fspath(path)
    except OSError:
        pass
    name = os.path.normcase(os.path.realpath(os.path.abspath(path)))
    if sys.platform == "darwin":
        name = unicodedata.normalize("NFD", name).casefold()
    return name


def _selected_rows(items, rows):
    if rows is None:
        return range(len(items))
    selected = tuple(rows)
    if any(type(r) is not int or not 0 <= r < len(items) for r in selected):
        raise ValueError("Выбранной пары больше нет в очереди.")
    if len(set(selected)) != len(selected):
        raise ValueError("Одна и та же пара выбрана несколько раз.")
    return selected


def check_items(items: Sequence[BatchItem], *, check_files=True, pair_numbers=None, rows=None) -> list[str]:
    """Проверить выбранные пары; пути входов и результатов защищены во всей очереди."""
    selected = _selected_rows(items, rows)
    numbers = range(1, len(items) + 1) if pair_numbers is None else pair_numbers
    errs = []
    inputs = {path_key(path) for it in items for p in (it.acts_path, it.receipts_path) if p
              for path in (p, opened_from(p))}
    output_groups = {}
    for row, item in enumerate(items):
        if (item.out_path or "").strip():
            output_groups.setdefault(path_key(item.out_path), []).append(row)
    for index in selected:
        it = items[index]
        k = numbers[index]
        if any("\0" in (p or "") for p in (it.acts_path, it.receipts_path, it.out_path)):
            errs.append(f"Пара {k}: путь к файлу содержит недопустимый символ")
            continue
        if check_files:
            for path in (it.acts_path, it.receipts_path):
                try:
                    open_pdf(ensure_pdf_path(path)).close()
                except PdfError as e:
                    errs.append(f"Пара {k}: {e}")
        if not (it.out_path or "").strip():
            errs.append(f"Пара {k}: не указано имя результата")
            continue
        if sys.platform == "win32":
            bad = windows_name_problem(os.path.basename(it.out_path))
            if bad:
                errs.append(f"Пара {k}: {bad}")
                continue
        if not os.path.isdir(os.path.dirname(os.path.abspath(it.out_path))):
            errs.append(f"Пара {k}: нет папки для результата ({it.out_path})")
        elif os.path.isdir(it.out_path):
            errs.append(f"Пара {k}: вместо имени файла результата указана папка ({it.out_path})")
        o = path_key(it.out_path)
        if o in inputs:
            errs.append(f"Пара {k}: результат нельзя записать поверх исходного файла ({it.out_path})")
        # Один конфликт отражаем один раз, даже если выбраны обе пары.
        for other in output_groups.pop(o, ()):
            if other != index:
                first, second = sorted((numbers[other], k))
                errs.append(f"Пары {first} и {second}: одинаковое имя результата ({it.out_path})")
    return errs


def build_job(it: BatchItem, temps: Sequence[tp.Template]) -> sig.TransferJob:
    with open_pdf(it.acts_path) as a, open_pdf(it.receipts_path) as r:
        n_a, n_r = len(a), len(r)
    mapping = list(it.mapping) if it.mapping is not None else sig.guess_mapping(n_r, n_a)
    mapping = (mapping + [None] * n_r)[:n_r]
    job = sig.TransferJob(it.acts_path, it.receipts_path, mapping)
    t = next((x for x in temps if x.name == it.template), None) if it.template else None
    if it.template and t is None and it.reviewed_settings is None:
        raise PdfError(f"Шаблон «{it.template}» не найден. Выберите другой шаблон для этой пары.")
    if t is not None:
        job.src_rect = t.src_rect or job.src_rect
        job.dst_rect = t.dst_rect or job.dst_rect
        job.ink_mode, job.sensitivity = t.ink_mode, t.sensitivity
        job.uniform_color = not t.keep_colors
    job.src_overrides = {int(k): v for k, v in it.src_overrides.items()}
    job.dst_overrides = {int(k): v for k, v in it.dst_overrides.items()}
    if it.reviewed_settings is not None:
        it.reviewed_settings.apply(job)
    elif it.auto_detect and temps:
        tp.apply_detected_frames(job, temps)
    return job


def run_batch(items: Sequence[BatchItem], temps: Sequence[tp.Template] = (),
              progress: Callable[[int, int], bool | None] | None = None, *, pair_numbers=None, on_result=None,
              rows=None) -> list[dict]:
    """Обрабатывает пары по очереди. progress(сделано, всего) может вернуть False — отмена.
    В результате и on_result поле pair — индекс пары в исходной очереди."""
    selected = _selected_rows(items, rows)
    errs = check_items(items, check_files=False, pair_numbers=pair_numbers, rows=selected)
    if errs:
        raise ValueError("\n".join(errs))
    sizes = {}
    if progress is not None:
        for row in selected:
            path = items[row].receipts_path
            if path in sizes:
                continue
            sizes[path] = 1  # восстановленные пары Office будут преобразованы перед обработкой
            if path.lower().endswith(".pdf"):
                try:
                    # Для шкалы достаточно числа страниц. Проверка содержимого — при обработке пары.
                    with pdf.open(path) as doc:
                        sizes[path] = max(1, len(doc))
                except (OSError, RuntimeError, ValueError):
                    pass
    total = sum(sizes.get(items[r].receipts_path, 1) for r in selected)
    base = 0
    results: list[dict] = []
    cancelled = False
    for k in selected:
        it = items[k]
        weight = sizes.get(it.receipts_path, 1)
        res = {"pair": k, "out": it.out_path, "status": "ok", "placed": 0, "blank": [], "empty_ink": [], "error": ""}
        if cancelled:
            res["status"] = "skipped"
            results.append(res)
            if on_result is not None:
                on_result(res)
            continue

        def prog(i, n):
            if progress and progress(base + (weight * i // max(n, 1)), total) is False:
                raise Cancelled()

        try:
            prog(0, 0)
            input_versions = review_inputs(it)
            if it.checked_inputs is not None and input_versions != it.checked_inputs:
                raise PdfError("Изменились файлы после проверки пары. Проверьте рамки и сопоставление страниц заново.")
            acts = ensure_pdf_path(it.acts_path)
            prog(0, 0)
            ready = replace(it, acts_path=acts, receipts_path=ensure_pdf_path(it.receipts_path))
            prog(0, 0)
            job = build_job(ready, temps)
            rep = sig.apply_transfer(job, it.out_path, progress=prog)
            res.update(placed=len(rep["placed"]), blank=rep["blank"], empty_ink=rep["empty_ink"],
                       input_stamps=input_versions)
        except Cancelled:
            cancelled = True
            res["status"] = "cancelled"
        except Exception as e:  # noqa: BLE001 — ошибка одной пары не останавливает остальные
            log.exception("Пакет: пара %d", pair_numbers[k] if pair_numbers is not None else k + 1)
            res["status"], res["error"] = "error", str(e)
        results.append(res)
        if on_result is not None:
            on_result(res)
        base += weight
    if progress and not cancelled:
        progress(total, total)
    return results
