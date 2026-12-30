"""Операции со страницами: объединение, разделение, поворот, удаление, порядок."""
from __future__ import annotations

import errno
import os
import re
import sys
from bisect import bisect_right

import pymupdf

from .logsetup import log
from .intake import file_label, opened_from
from .pdfutil import Cancelled, PdfError, open_pdf, save_doc, staged_pdf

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
                # Название и автор — из первого файла. Иначе склейка остаётся без свойств,
                # хотя закладки и вложения переносятся.
                _carry_over(out, d, list(range(len(d))), offset=start, toc=toc, meta=(k == 0))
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


def _publish_part(tmp, destination):
    """Опубликовать целый временный PDF, только если имя свободно."""
    if os.name == "nt":
        os.rename(tmp, destination)  # в Windows rename отказывает, если имя занято
        return
    try:
        os.link(tmp, destination)  # staged_pdf удалит временное имя
        return
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS,
                             errno.EINVAL, errno.EMLINK):
            raise
        # FAT и часть сетевых томов поддерживают эксклюзивный rename, но не жёсткие ссылки.
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        src, dst = os.fsencode(tmp), os.fsencode(destination)
        if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
            result = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
        elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
            result = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
        else:
            raise
        if result != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), destination) from exc


def split(path: str, groups: list[list[int]], out_dir: str, progress=None,
          rotations: dict[int, int] | None = None, *, original=None, page_labels=None, before_publish=None) -> list[str]:
    src = open_pdf(path)
    original = original or path
    base = os.path.splitext(file_label(original))[0]
    outs = []
    try:
        for k, g in enumerate(groups):
            if progress and progress(k, len(groups)) is False:
                raise Cancelled()
            out = pymupdf.open()
            try:
                _copy_pages(out, src, file_label(path), g)
                _carry_over(out, src, g, files=False)
                if rotations:
                    for n, i in enumerate(g):
                        rot = rotations.get(i, 0) % 360
                        if rot:
                            p = out[n]
                            p.set_rotation((p.rotation + rot) % 360)
                first, last = (g[0], g[-1]) if page_labels is None else (page_labels[g[0]], page_labels[g[-1]])
                name = f"{base}_стр{first + 1}" + (f"-{last + 1}" if len(g) > 1 else "") + ".pdf"
                op = os.path.join(out_dir, name)
                k2 = 2
                while os.path.lexists(op):
                    op = os.path.join(out_dir, name[:-4] + f"_{k2}.pdf")
                    k2 += 1
                with staged_pdf(out, op, inputs=(path, original, opened_from(original))) as tmp:
                    while True:
                        if progress and progress(k + 1, len(groups)) is False:
                            raise Cancelled()
                        if before_publish is not None:
                            before_publish()
                        try:
                            _publish_part(tmp, op)
                            break
                        except FileExistsError:
                            op = os.path.join(out_dir, name[:-4] + f"_{k2}.pdf")
                            k2 += 1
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


def _prune_calculation_order(doc):
    """Убрать из очереди вычислений ссылки на поля удалённых страниц."""
    catalog = doc.pdf_catalog()
    kind, ref = doc.xref_get_key(catalog, "AcroForm")
    form, prefix = (int(ref.split()[0]), "") if kind == "xref" else (catalog, "AcroForm/")

    def array(xref, key):
        kind, value = doc.xref_get_key(xref, key)
        if kind == "xref":
            return doc.xref_object(int(value.split()[0]))
        return value if kind == "array" else ""

    order = array(form, prefix + "CO")
    if order:
        reference = re.compile(r"(\d+)\s+\d+\s+R\b")
        live = set()
        todo = reference.findall(array(form, prefix + "Fields"))
        while todo:
            current = todo.pop()
            if current not in live:
                live.add(current)
                todo.extend(reference.findall(array(int(current), "Kids")))
        kept = [m[0] for m in reference.finditer(order) if m[1] in live]
        doc.xref_set_key(form, prefix + "CO", "[" + " ".join(kept) + "]")


def _selected_toc(doc, positions):
    """Сохранить назначения и оформление, поднять детей удалённой закладки к ближайшему родителю."""
    result, levels = [], []
    for level, title, number, dest in doc.get_toc(simple=False):
        del levels[level - 1:]
        parent = levels[-1] if levels else 0
        if number > 0 and number - 1 not in positions:
            levels.append(parent)
            continue
        if number > 0:
            number = positions[number - 1] + 1
            if dest["kind"] == pymupdf.LINK_GOTO:
                dest = dict(dest, page=number - 1)
        levels.append(parent + 1)
        result.append([parent + 1, title, number, dest])
    return result


def reorder_pages(doc, order):
    """Переставить или извлечь страницы с сохранением форм, закладок, вложений и меток листов."""
    count = len(doc)
    order = list(order)
    if order == list(range(count)):
        return
    if not order or min(order) < 0 or max(order) >= count:
        raise PdfError("Выберите страницы в пределах документа.")
    catalog = doc.pdf_catalog()
    rules = sorted(doc.get_page_labels(), key=lambda rule: rule["startpage"])
    removed = sorted(set(range(count)).difference(order))
    if removed:
        # Виджет удалённого листа иначе останется доступен через AcroForm/Fields.
        if doc.is_form_pdf:
            for i in removed:
                page = doc[i]
                for widget in list(page.widgets() or ()):
                    page.delete_widget(widget)
            _prune_calculation_order(doc)
        positions = {}
        for new, old in enumerate(order):
            positions.setdefault(old, new)
        toc = _selected_toc(doc, positions)
        # select фильтрует дерево страниц, структуру, ссылки и именные назначения.
        # Восстанавливаем отдельно записи каталога, не указывающие на удалённые листы.
        keys = ("AcroForm", "Names/EmbeddedFiles", "AF", "Collection", "Metadata", "Lang",
                "OCProperties", "OutputIntents", "ViewerPreferences", "PageMode", "PageLayout")
        saved = {key: doc.xref_get_key(catalog, key) for key in keys}
    else:
        original = doc.xref_object(catalog)
    doc.select(order)
    catalog = doc.pdf_catalog()
    if removed:
        for key, (kind, value) in saved.items():
            if kind != "null":
                doc.xref_set_key(catalog, key, pymupdf.get_pdf_str(value) if kind == "string" else value)
        # select теряет ветку целиком, если удалена страница родительской закладки.
        if doc.get_toc() != [row[:3] for row in toc]:
            doc.set_toc(toc)
    else:
        pages_ref = doc.xref_get_key(catalog, "Pages")[1]
        doc.update_object(catalog, original)
        doc.xref_set_key(catalog, "Pages", pages_ref)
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


def assemble(specs: list[tuple[str, int, int]], out_path: str, progress=None) -> int:
    """Новый файл из страниц разных документов.

    specs — список (путь, номер страницы с 0, дополнительный поворот). Исходные файлы не меняются.
    """
    if not specs:
        raise PdfError("Не осталось ни одной страницы.")
    opened: dict[str, pymupdf.Document] = {}
    out = pymupdf.open()
    try:
        toc: list = []
        first_meta = True
        for k, (path, index, rotation) in enumerate(specs):
            if progress and k % 10 == 0:
                progress(k, len(specs))
            if path not in opened:
                opened[path] = open_pdf(path)
            src = opened[path]
            if not 0 <= index < len(src):
                raise PdfError(f"В файле «{os.path.basename(path)}» нет страницы {index + 1}.")
            start = len(out)
            _insert(out, src, os.path.basename(path), from_page=index, to_page=index)
            _carry_over(out, src, [index], offset=start, toc=toc, meta=first_meta, files=first_meta)
            first_meta = False
            rot = int(rotation or 0) % 360
            if rot:
                page = out[start]
                page.set_rotation((page.rotation + rot) % 360)
        try:
            _set_toc(out, toc)
        except Exception:  # noqa: BLE001
            log.warning("Закладки не перенесены", exc_info=True)
        if progress:
            progress(len(specs), len(specs))
        inputs = tuple(dict.fromkeys(path for path, *_ in specs))
        save_doc(out, out_path, inputs=inputs)
        return len(out)
    finally:
        out.close()
        for doc in opened.values():
            doc.close()


def rebuild(path: str, order: list[int], rotations: dict[int, int], out_path: str, progress=None) -> int:
    """Новый файл: страницы в порядке `order` (удалённые просто не указаны), с поворотами."""
    with open_pdf(path) as doc:
        if progress:
            progress(0, len(order))
        reorder_pages(doc, order)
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
