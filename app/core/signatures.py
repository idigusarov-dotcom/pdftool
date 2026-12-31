"""Перенос подписей и расшифровок из актов в расписки."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np
import pymupdf

from .ink import extract_ink, has_ink, has_real_ink, to_png_bytes  # noqa: F401  (has_ink — для старых вызовов)
from .pdfutil import NRect, PdfError, check_output_path, check_page, insert_png, open_pdf, render_page, save_doc

# Значения по умолчанию подобраны по реальным актам/распискам (Кржижановского 5/1)
DEFAULT_SRC_RECT = NRect(0.139, 0.770, 0.701, 0.840)   # блок «В чем и расписываемся» в акте
DEFAULT_DST_RECT = NRect(0.381, 0.593, 0.831, 0.650)   # строка «Собственник кв. №» в расписке
DEFAULT_SRC_RECT2 = NRect(0.139, 0.700, 0.420, 0.768)  # вторая область, например печать
DEFAULT_DST_RECT2 = NRect(0.381, 0.652, 0.620, 0.720)


@dataclass
class TransferJob:
    acts_path: str
    receipts_path: str
    # mapping[i] = номер страницы акта (0-based) для расписки i, или None — оставить пустой
    mapping: list[Optional[int]]
    src_rect: NRect = field(default_factory=lambda: DEFAULT_SRC_RECT)
    dst_rect: NRect = field(default_factory=lambda: DEFAULT_DST_RECT)
    src_overrides: dict[int, NRect] = field(default_factory=dict)   # по странице акта
    dst_overrides: dict[int, NRect] = field(default_factory=dict)   # по странице расписки
    src_rect2: Optional[NRect] = None   # вторая область, например печать рядом с подписью
    dst_rect2: Optional[NRect] = None
    src_overrides2: dict[int, NRect] = field(default_factory=dict)
    dst_overrides2: dict[int, NRect] = field(default_factory=dict)
    angle: float = 0.0                  # наклон первой области на странице назначения
    angle2: float = 0.0
    dpi: int = 200
    uniform_color: bool = True  # единый синий/чёрный; в экране «Подписи» галочка «Сохранить настоящий цвет» снимает это
    trim_left: bool = True   # прижать подпись к левому краю целевой области
    ink_mode: str = "blue"   # blue / black / any
    sensitivity: float = 0.5
    remove_form: bool = True  # чёрная ручка: убирать печатный текст бланка (общий у всех актов)
    _form: dict = field(default_factory=dict, repr=False, compare=False)


def trim_x(rgba: np.ndarray, pad: int = 4) -> tuple[np.ndarray, float, float]:
    """Обрезает пустые поля слева/справа. Возвращает (картинка, доля_слева, доля_ширины)."""
    cols = np.where((rgba[..., 3] > 38).any(0))[0]
    w = rgba.shape[1]
    if cols.size == 0:
        return rgba, 0.0, 1.0
    l, r = max(0, cols[0] - pad), min(w, cols[-1] + pad + 1)
    return rgba[:, l:r], l / w, (r - l) / w


def _place(page: pymupdf.Page, rgba: np.ndarray, src_pts: pymupdf.Rect, dst: pymupdf.Rect, trim: bool,
           angle: float = 0) -> None:
    """Масштаб берётся по всей исходной области; при trim подпись прижимается влево."""
    full = fit_rect(src_pts.width, src_pts.height, dst)
    if trim:
        rgba, _, frac_w = trim_x(rgba)
        full = pymupdf.Rect(full.x0, full.y0, full.x0 + full.width * frac_w, full.y1)
    insert_png(page, full, to_png_bytes(rgba), angle=angle)


def guess_mapping(n_receipts: int, n_acts: int) -> list[Optional[int]]:
    """Без OCR: по порядку. Пользователь исправляет в таблице."""
    return [i if i < n_acts else None for i in range(n_receipts)]


def _crop(acts: pymupdf.Document, act_index: int, rect: NRect, dpi: int) -> np.ndarray:
    img = render_page(acts, act_index, dpi)
    h, w = img.shape[:2]
    x0, y0, x1, y1 = rect.to_pixels(w, h)
    return img[y0:y1, x0:x1]


def cut_signature(acts: pymupdf.Document, act_index: int, rect: NRect, dpi: int = 200,
                  uniform_color: bool = True, mode: str = "blue", sensitivity: float = 0.5,
                  exclude: np.ndarray | None = None) -> np.ndarray:
    return extract_ink(_crop(acts, act_index, rect, dpi), uniform=uniform_color, mode=mode,
                       sensitivity=sensitivity, exclude=exclude)


FORM_PAD = 0.03   # бланк ищем в рамке с запасом: печать, обрезанная краем рамки, иначе не совмещается


def _padded(acts: pymupdf.Document, a: int, rect: NRect, dpi: int):
    """(кусок с запасом, срез рамки внутри него, сама рамка)."""
    img = render_page(acts, a, dpi)
    h, w = img.shape[:2]
    x0, y0, x1, y1 = rect.to_pixels(w, h)
    p = NRect(max(0.0, rect.x0 - FORM_PAD), max(0.0, rect.y0 - FORM_PAD),
              min(1.0, rect.x1 + FORM_PAD), min(1.0, rect.y1 + FORM_PAD))
    px0, py0, px1, py1 = p.to_pixels(w, h)
    px0, py0, px1, py1 = min(px0, x0), min(py0, y0), max(px1, x1), max(py1, y1)
    return img[py0:py1, px0:px1], (slice(y0 - py0, y1 - py0), slice(x0 - px0, x1 - px0)), img[y0:y1, x0:x1]


def _form_ref(job: "TransferJob", acts: pymupdf.Document):
    """Бланк по актам задачи (до 12 страниц с общей рамкой); считается один раз на задачу."""
    from . import formmask
    key = (job.src_rect, job.dpi, len(acts))
    if job._form.get("key") != key:
        pages = sorted({m for m in job.mapping if m is not None and 0 <= m < len(acts)
                        and m not in job.src_overrides}) or list(range(len(acts)))
        if len(pages) > formmask.MAX_PAGES:
            pages = [pages[int(i)] for i in np.linspace(0, len(pages) - 1, formmask.MAX_PAGES)]
        job._form = {"key": key,
                     "ref": formmask.FormRef([_padded(acts, p, job.src_rect, job.dpi)[0] for p in pages],
                                             dpi=job.dpi)}
    return job._form["ref"]


def _regions(job: "TransferJob"):
    """Пары рамок задания: первая всегда, вторая — если включена."""
    yield 1, job.src_rect, job.dst_rect, job.src_overrides, job.dst_overrides, job.angle
    if job.src_rect2 is not None and job.dst_rect2 is not None:
        yield 2, job.src_rect2, job.dst_rect2, job.src_overrides2, job.dst_overrides2, job.angle2


def _cut_dpi(job: "TransferJob", acts: pymupdf.Document, a: int, src: NRect, dpi: int,
             default_src: NRect | None = None) -> np.ndarray:
    exclude = None
    shared = job.src_rect if default_src is None else default_src
    if (job.remove_form and job.ink_mode in ("black", "any") and src == shared
            and shared == job.src_rect and len(acts) >= 3):
        ref = _form_ref(job, acts)
        if ref.ok:
            big, inner, crop = _padded(acts, a, src, dpi)
            m = ref.mask(big)
            exclude = None if m is None else m[inner]
    if exclude is None:
        crop = _crop(acts, a, src, dpi)
    if crop.shape[0] < 2 or crop.shape[1] < 2:
        # рамку утащили за край страницы или она нулевая — чернил там нет (а не IndexError из numpy)
        return np.zeros((1, 1, 4), np.uint8)
    return extract_ink(crop, uniform=job.uniform_color, mode=job.ink_mode, sensitivity=job.sensitivity,
                       exclude=exclude)


def preview_cut(job: "TransferJob", acts: pymupdf.Document, a: int, src: NRect, dpi: int = 110) -> np.ndarray:
    return _cut_dpi(job, acts, a, src, dpi)


def _cut(job: "TransferJob", acts: pymupdf.Document, a: int, src: NRect) -> np.ndarray:
    return _cut_dpi(job, acts, a, src, job.dpi)

def fit_rect(src_w: float, src_h: float, target: pymupdf.Rect) -> pymupdf.Rect:
    """Вписывает картинку с сохранением пропорций: по левому краю, по центру по вертикали."""
    s = min(target.width / src_w, target.height / src_h)
    w, h = src_w * s, src_h * s
    y0 = target.y0 + (target.height - h) / 2
    return pymupdf.Rect(target.x0, y0, target.x0 + w, y0 + h)


def _act_index(job: TransferJob, i: int, n_acts: int) -> Optional[int]:
    a = job.mapping[i] if i < len(job.mapping) else None
    if a is not None and not (0 <= a < n_acts):
        raise PdfError(f"Страница назначения {i + 1}: в источнике нет страницы {a + 1} (в нём {n_acts} стр.). "
                       "Проверьте пары страниц.")
    return a


def apply_transfer(job: TransferJob, out_path: str,
                   progress: Callable[[int, int], None] | None = None) -> dict:
    """Создаёт новый PDF расписок с подписями. Возвращает отчёт."""
    check_output_path(out_path, (job.acts_path, job.receipts_path))
    acts = open_pdf(job.acts_path)
    rec = open_pdf(job.receipts_path)
    try:
        report = {"placed": [], "blank": [], "empty_ink": []}
        for i, page in enumerate(rec):
            if progress:
                progress(i, len(rec))
            a = _act_index(job, i, len(acts))
            if a is None:
                report["blank"].append(i)
                continue
            placed_any = False
            empty = True
            for _n, src_default, dst_default, src_ov, dst_ov, angle in _regions(job):
                src = src_ov.get(a, src_default)
                rgba = _cut_dpi(job, acts, a, src, job.dpi, src_default)
                if not has_real_ink(rgba, job.dpi):
                    continue
                empty = False
                dst = dst_ov.get(i, dst_default).to_points(page.rect)
                _place(page, rgba, src.to_points(acts[a].rect), dst, job.trim_left, angle)
                placed_any = True
            if empty:
                report["empty_ink"].append(i)
                continue
            if placed_any:
                report["placed"].append((i, a))
        if progress:
            progress(len(rec), len(rec))
        save_doc(rec, out_path, inputs=(job.acts_path, job.receipts_path))
    finally:
        rec.close()
        acts.close()
    return report


def preview_page(job: TransferJob, receipt_index: int, dpi: int = 100) -> np.ndarray:
    """Растр одной расписки с подписью (без сохранения файла)."""
    acts = open_pdf(job.acts_path)
    rec = open_pdf(job.receipts_path)
    try:
        check_page(rec, receipt_index, job.receipts_path)
        page = rec[receipt_index]
        a = _act_index(job, receipt_index, len(acts))
        if a is not None:
            for _n, src_default, dst_default, src_ov, dst_ov, angle in _regions(job):
                src = src_ov.get(a, src_default)
                rgba = _cut_dpi(job, acts, a, src, job.dpi, src_default)
                if has_real_ink(rgba, job.dpi):
                    dst = dst_ov.get(receipt_index, dst_default).to_points(page.rect)
                    _place(page, rgba, src.to_points(acts[a].rect), dst, job.trim_left, angle)
        return render_page(rec, receipt_index, dpi)
    finally:
        rec.close()
        acts.close()
