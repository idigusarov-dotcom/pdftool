"""Пакетный перенос подписей: несколько пар «акты + расписки» за один проход."""
from __future__ import annotations

import os
import sys
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Callable, Optional, Sequence

from . import signatures as sig
from . import templates as tp
from .intake import ensure_pdf_path, opened_from
from .logsetup import log
from .pdfutil import NRect, PdfError, open_pdf, windows_name_problem


class Cancelled(Exception):
    pass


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


def path_key(path: str):
    """Замечаем ссылки на один файл и совпадающие будущие имена результатов."""
    try:
        st = os.stat(path)
        if st.st_ino:
            return st.st_dev, st.st_ino
    except OSError:
        pass
    name = os.path.normcase(os.path.realpath(os.path.abspath(path)))
    if sys.platform == "darwin":
        name = unicodedata.normalize("NFD", name).casefold()
    return name


def check_items(items: Sequence[BatchItem], *, check_files=True, pair_numbers=None) -> list[str]:
    """Ошибки до запуска: совпадающие выходные файлы, выход = вход, нет файлов."""
    errs = []
    inputs = {path_key(path) for it in items for p in (it.acts_path, it.receipts_path) for path in (p, opened_from(p))}
    seen = {}
    for index, it in enumerate(items):
        k = pair_numbers[index] if pair_numbers is not None else index + 1
        if check_files:
            for path in (it.acts_path, it.receipts_path):
                try:
                    open_pdf(path).close()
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
        o = path_key(it.out_path)
        if o in inputs:
            errs.append(f"Пара {k}: результат нельзя записать поверх исходного файла ({it.out_path})")
        if o in seen:
            errs.append(f"Пары {seen[o]} и {k}: одинаковое имя результата ({it.out_path})")
        seen.setdefault(o, k)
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
              progress: Callable[[int, int], bool | None] | None = None, *, pair_numbers=None, on_result=None) -> list[dict]:
    """Обрабатывает пары по очереди. progress(сделано, всего) может вернуть False — отмена.
    Возвращает итог по каждой паре: status ok/error/cancelled/skipped, placed, blank, empty_ink, error."""
    errs = check_items(items, check_files=False, pair_numbers=pair_numbers)
    if errs:
        raise ValueError("\n".join(errs))
    sizes = []
    for it in items:
        try:
            if it.receipts_path.lower().endswith(".pdf"):
                with open_pdf(it.receipts_path) as r:
                    sizes.append(len(r))
            else:
                sizes.append(1)    # восстановленная пара Office будет переведена перед её обработкой
        except PdfError:
            sizes.append(1)
    total, base = sum(sizes), 0
    results: list[dict] = []
    cancelled = False
    for k, it in enumerate(items):
        res = {"pair": k, "out": it.out_path, "status": "ok", "placed": 0, "blank": [], "empty_ink": [], "error": ""}
        if cancelled:
            res["status"] = "skipped"
            results.append(res)
            continue

        def prog(i, n, base=base):
            if progress and progress(base + (sizes[k] * i // max(n, 1)), total) is False:
                raise Cancelled()

        try:
            prog(0, 0)
            ready = replace(it, acts_path=ensure_pdf_path(it.acts_path), receipts_path=ensure_pdf_path(it.receipts_path))
            job = build_job(ready, temps)
            rep = sig.apply_transfer(job, it.out_path, progress=prog)
            res.update(placed=len(rep["placed"]), blank=rep["blank"], empty_ink=rep["empty_ink"])
        except Cancelled:
            cancelled = True
            res["status"] = "cancelled"
        except Exception as e:  # noqa: BLE001 — ошибка одной пары не останавливает остальные
            log.exception("Пакет: пара %d", k + 1)
            res["status"], res["error"] = "error", str(e)
        results.append(res)
        if on_result is not None:
            on_result(res)
        base += sizes[k]
    if progress and not cancelled:
        progress(total, total)
    return results
