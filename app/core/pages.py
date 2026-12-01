"""Операции со страницами: объединение, разделение, поворот, удаление, порядок."""
from __future__ import annotations

import os
import re

import pymupdf

from .logsetup import log
from .pdfutil import PdfError, save_doc, open_pdf

META_KEYS = ("title", "author", "subject", "keywords", "creator")


def _insert(out: pymupdf.Document, src: pymupdf.Document, name: str, **kw) -> None:
    """insert_pdf с понятной ошибкой, если страницы файла не читаются (PDF повреждён)."""
    try:
        out.insert_pdf(src, **kw)
    except Exception as e:  # noqa: BLE001
        raise PdfError(f"Не удалось взять страницы из «{name}»: PDF повреждён. Пересохраните файл "
                       "(например, «Печать → PDF») и попробуйте снова.") from e


def _copy_pages(out, src, name, order):
    """Копируем диапазон целиком, чтобы MuPDF перенёс ссылки между страницами."""
    if not order or min(order) < 0 or max(order) >= len(src):
        raise PdfError("Выберите страницы в пределах документа.")
    first, last = min(order), max(order)
    _insert(out, src, name, from_page=first, to_page=last)
    if order != list(range(first, last + 1)):
        out.select([i - first for i in order])


def _carry_over(out, src, order, offset: int = 0, toc: list | None = None,
                meta: bool = True, files: bool = True) -> None:
    """insert_pdf переносит только страницы. Остальное, что пользователь ждёт увидеть в новом файле, —
    закладки (оглавление), свойства документа и вложенные файлы — переносим сами.
    order — какие страницы источника (по порядку) стали страницами offset, offset+1, …;
    toc — общий список закладок, куда дописать (для объединения нескольких файлов).
    Ошибки здесь не должны срывать сохранение: страницы важнее, поэтому только пишем в лог."""
    try:
        new_index = {}
        for k, i in enumerate(order):
            new_index.setdefault(i, offset + k)
        target = [] if toc is None else toc
        for lvl, title, page, *_ in src.get_toc(simple=True):
            if page - 1 in new_index:
                target.append([lvl, title, new_index[page - 1] + 1])
        if toc is None:
            _set_toc(out, target)
    except Exception:  # noqa: BLE001
        log.warning("Закладки не перенесены", exc_info=True)
    if meta:
        try:
            md = {k: v for k, v in (src.metadata or {}).items() if k in META_KEYS and v}
            if md:
                out.set_metadata({**(out.metadata or {}), **md})
        except Exception:  # noqa: BLE001
            log.warning("Свойства документа не перенесены", exc_info=True)
    if files:
        try:
            have = {_emb_name(n) for n in out.embfile_names()}
            for raw in src.embfile_names():
                info = src.embfile_info(raw)
                name = _emb_name(raw)
                new, k = name, 2
                while new in have:
                    new, k = f"{name} ({k})", k + 1
                out.embfile_add(new, src.embfile_get(raw), filename=_emb_name(info.get("filename") or raw),
                                ufilename=_emb_name(info.get("ufilename") or raw),
                                desc=info.get("description") or "")
                have.add(new)
        except Exception:  # noqa: BLE001
            log.warning("Вложенные файлы не перенесены", exc_info=True)


def _emb_name(name: str) -> str:
    """PyMuPDF отдаёт русские имена вложений как UTF-8, прочитанный по-латински («Ð²Ð»…»);
    если сохранить так обратно — имя испортится ещё раз. Возвращаем исходный текст."""
    try:
        return name.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def _set_toc(out, toc: list) -> None:
    """Уровни после выбора страниц могут «прыгать» (2 после 0) — MuPDF такое не примет, выравниваем."""
    fixed, prev = [], 0
    for lvl, title, page in toc:
        lvl = max(1, min(int(lvl), prev + 1))
        fixed.append([lvl, title, page])
        prev = lvl
    if fixed:
        out.set_toc(fixed)


def merge(paths: list[str], out_path: str, progress=None) -> int:
    """progress(i, n) — по файлам; может бросить Cancelled (тогда ничего не сохраняется)."""
    out = pymupdf.open()
    toc: list = []
    try:
        for k, p in enumerate(paths):
            if progress:
                progress(k, len(paths))
            with open_pdf(p) as d:
                start = len(out)
                _insert(out, d, os.path.basename(p))
                _carry_over(out, d, list(range(len(d))), offset=start, toc=toc, meta=False)
        try:
            _set_toc(out, toc)
        except Exception:  # noqa: BLE001
            log.warning("Закладки не перенесены", exc_info=True)
        n = len(out)
        if progress:
            progress(len(paths), len(paths))
        save_doc(out, out_path, inputs=paths)
    finally:
        out.close()
    return n


def parse_ranges(text: str, n_pages: int) -> list[list[int]]:
    """«1-3, 5, 7-9» → [[0,1,2],[4],[6,7,8]] (каждая группа — отдельный файл)."""
    groups = []
    for part in re.split(r"[;,]", text):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*[-–—−]\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
        elif part.isdigit():
            a = b = int(part)
        else:
            raise ValueError(f"Не понимаю диапазон: «{part}»")
        if not (1 <= a <= n_pages and 1 <= b <= n_pages):
            raise ValueError(f"Страницы {part} вне документа (всего {n_pages})")
        step = 1 if b >= a else -1
        groups.append(list(range(a - 1, b - 1 + step, step)))
    if not groups:
        raise ValueError("Не указаны страницы")
    return groups


def split(path: str, groups: list[list[int]], out_dir: str, progress=None, *, order=None, rotations=None) -> list[str]:
    src = open_pdf(path)
    base = os.path.splitext(os.path.basename(path))[0]
    outs = []
    try:
        for k, g in enumerate(groups):
            if progress:
                progress(k, len(groups))
            out = pymupdf.open()
            try:
                if order is not None and any(i < 0 or i >= len(order) for i in g):
                    raise PdfError("Выберите страницы в пределах документа.")
                originals = [order[i] for i in g] if order is not None else g
                _copy_pages(out, src, os.path.basename(path), originals)
                _carry_over(out, src, originals, files=False)
                for page_index, source_index in enumerate(originals):
                    angle = (rotations or {}).get(source_index, 0)
                    if angle:
                        page = out[page_index]
                        page.set_rotation((page.rotation + angle) % 360)
                name = f"{base}_стр{g[0] + 1}" + (f"-{g[-1] + 1}" if len(g) > 1 else "") + ".pdf"
                op = os.path.join(out_dir, name)
                k2 = 2
                while os.path.exists(op):
                    op = os.path.join(out_dir, name[:-4] + f"_{k2}.pdf")
                    k2 += 1
                save_doc(out, op, inputs=(path,))
            finally:
                out.close()
            outs.append(op)
    finally:
        src.close()
    return outs


def split_every_page(path: str, out_dir: str, progress=None) -> list[str]:
    with open_pdf(path) as d:
        n = len(d)
    return split(path, [[i] for i in range(n)], out_dir, progress=progress)


def rebuild(path: str, order: list[int], rotations: dict[int, int], out_path: str, progress=None) -> int:
    """Новый файл: страницы в порядке `order` (удалённые просто не указаны), с поворотами."""
    with open_pdf(path) as src, pymupdf.open() as doc:
        if progress:
            progress(0, len(order))
        _copy_pages(doc, src, os.path.basename(path), order)
        _carry_over(doc, src, order)
        for k, i in enumerate(order):
            if progress and k % 10 == 0:
                progress(k, len(order))
            rot = rotations.get(i, 0) % 360
            if rot:
                p = doc[k]
                p.set_rotation((p.rotation + rot) % 360)
        if progress:
            progress(len(order), len(order))
        save_doc(doc, out_path, inputs=(path,))
        return len(doc)
