"""Снимок текущего результата инструмента для размещения штампов на отдельной копии PDF."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from functools import lru_cache, partial
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from ..core import compress, fragment, imageinsert, pages, signatures, textedit
from ..core.drafts import copy_pdf
from ..core.intake import file_label, opened_from
from ..core.pdfutil import Cancelled, PdfError, check_output_path, file_stamp


@dataclass(frozen=True)
class StampTarget:
    source: str
    page: int
    inputs: tuple[str, ...]
    context: tuple
    layout: tuple
    files: tuple
    _render: Callable | None = field(default=None, repr=False, compare=False)

    @property
    def direct_path(self):
        if self._render is not None:
            return None
        self.check_files()
        return self.files[0][0]

    def write(self, out, progress=None):
        """Создать снимок в свободном пути. При сбое или отмене убрать неполную копию."""
        out = os.fspath(out)
        check_output_path(out, self.inputs)
        self.check_files()
        try:
            with open(out, "xb"):
                pass
        except FileExistsError as exc:
            raise PdfError("Для рабочей копии нужен новый файл.") from exc

        def tick(done, total):
            if progress is not None and progress(done, total) is False:
                raise Cancelled()

        try:
            tick(0, 0)
            if self._render is None:
                copy_pdf(self.files[0][0], out, tick)
            else:
                self._render(out, tick)
            self.check_files()
            tick(1, 1)
        except Exception:
            if os.path.exists(out):
                os.unlink(out)
            raise

    def check_files(self):
        for path, expected in self.files:
            try:
                if file_stamp(path) == expected:
                    continue
            except OSError:
                pass
            raise PdfError(f"Файл «{file_label(path)}» изменился или был перемещён. Откройте его заново.")


def make_target(kind, files, page, layout=(), extra=(), *, source=None, render=None):
    """Проверяемые входные PDF, путь для имени результата и, при необходимости, функция записи."""
    files = tuple((os.fspath(path), stamp) for path, stamp in files)
    source = os.fspath(source or files[0][0])
    inputs = []
    for path in dict.fromkeys((*[p for p, _ in files], *extra)):
        if path:
            for name in (path, opened_from(path)):
                inputs.extend((os.path.abspath(name), os.path.realpath(name)))
    keys = [(os.path.normcase(os.path.realpath(p)), stamp) for p, stamp in files]
    context = (kind, tuple(sorted(keys))) if kind == "merge" else (kind, *keys[0])
    return StampTarget(opened_from(source), max(0, page), tuple(dict.fromkeys(inputs)), context, layout, files, render)


def from_pdf(path, page=0):
    """Источник для сценария с явно выбранным PDF или готовым результатом пакетной обработки."""
    path = os.fspath(path)
    return make_target("pdf", [(path, file_stamp(path))], page)


@lru_cache(maxsize=2)
def _identity_layout(count):
    return tuple((i, 0) for i in range(count))


def text_layout(tab):
    return tuple(tab.page_layout) if tab.page_layout is not None else _identity_layout(len(tab.doc) if tab.doc else 0)


def _describe(tab, mode):
    # Эти классы также вызывают key_for_screen при сохранении; отложенные импорты не создают цикла.
    from .tab_compress import CompressTab
    from .tab_fragment import FragmentTab
    from .tab_image import ImageTab
    from .tab_pages import PagesTab
    from .tab_sign import SignTab
    from .tab_sort import SortTab
    from .tab_text import TextTab

    if isinstance(tab, PagesTab):
        if mode == "merge" or (mode is None and tab.modes.currentIndex() == 1):
            rows = tab.merge_sources()
            if not rows:
                return None
            files = [(path, stamp) for path, stamp, _ in rows]
            row = max(0, tab.merge_list.currentRow())
            return make_target("merge", files, sum(n for _, _, n in rows[:row]), tuple(rows))
        if tab.doc is not None:
            order, rotations = tab.state()
            layout = tuple((i, rotations[i]) for i in order)
            return make_target("pages", [(tab.path, tab.doc.source_stamp)], tab.grid.currentRow(), layout)
    elif isinstance(tab, TextTab) and tab.doc is not None:
        return make_target("text", [(tab.path, tab.stamp)], tab.number, text_layout(tab))
    elif isinstance(tab, ImageTab) and tab.doc is not None:
        return make_target("image", [(tab.path, tab.doc.source_stamp)], tab.spin.value() - 1, extra=(tab.img_path,))
    elif isinstance(tab, FragmentTab) and tab.dst is not None:
        donors = [tab.src_path, *(pl.src_path for pl in tab.placed)]
        return make_target("fragment", [(tab.dst_path, tab.dst.source_stamp)], tab.sp_dst.value() - 1, extra=donors)
    elif isinstance(tab, SignTab) and tab.rec is not None:
        files = [(tab.rec_path, tab.rec.source_stamp)]
        if tab.acts is not None:
            files.append((tab.acts_path, tab.acts.source_stamp))
        return make_target("sign", files, tab.table.currentRow())
    elif isinstance(tab, SortTab) and tab.doc is not None:
        layout = tab.export_layout()
        item = tab.table.item(tab.table.currentRow(), 0)
        page = tab.output_page(item.data(Qt.UserRole), layout) if item is not None else 0
        return make_target("sort", [(tab.path, tab.stamp)], page, layout)
    elif isinstance(tab, CompressTab) and tab.path:
        return make_target("compress", [(tab.path, tab.source_stamp)], tab.page_spin.value() - 1)
    return None


def key_for_screen(tab, *, mode=None, verify=False):
    target = _describe(tab, mode)
    if target and verify:
        target.check_files()
    return (target.context, target.layout) if target else None


def open_pages_in_text(pages_tab, text_tab, path, page, layout):
    """Перенести принятую расстановку вместе со страницами, сохранив собственные правки редактора."""
    from . import stamp_output

    source = _describe(pages_tab, "pages")
    previous_transfer = source and getattr(text_tab, "_pages_stamp_source", None) == source.context
    if not previous_transfer and not stamp_output.count_for_screen(pages_tab, mode="pages"):
        return text_tab.open(path, page, layout)
    source.check_files()
    if stamp_output.changed_target(pages_tab, source):
        raise PdfError("Порядок страниц изменился. Проверьте расстановку штампов на экране «Страницы».")
    placements, names = stamp_output.current(pages_tab, source)
    current = _describe(text_tab, None)
    if (current and current.context[1:] == source.context[1:] and (previous_transfer or stamp_output.count_for_screen(text_tab))
            and (current.layout != source.layout or stamp_output.current(text_tab, current) != (placements, names))):
        question = ("Перенести штампы с экрана «Страницы» в редактор текста?" if placements else
                    "На экране «Страницы» все штампы сняты. Убрать их и в редакторе текста?")
        answer = QMessageBox.question(pages_tab, "Перенести штампы в редактор текста?",
            question + " Выберите «Нет», чтобы оставить текущую расстановку редактора.",
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.No)
        if answer == QMessageBox.Cancel:
            return False
        if answer == QMessageBox.No:
            original = source.layout[page][0]
            row = next((i for i, (n, _) in enumerate(current.layout) if n == original), text_tab.number)
            text_tab.page_num.setValue(row + 1)
            return True
    if not text_tab.open(path, page, layout):
        return False
    destination = _describe(text_tab, None)
    if destination.context[1:] != source.context[1:] or destination.layout != source.layout:
        raise PdfError("Файл изменился во время перехода. Откройте его заново.")
    stamp_output.accept(text_tab, destination, placements, names)
    text_tab._pages_stamp_source = source.context
    return True


def for_screen(tab, *, mode=None):
    """Снять настройки на потоке Qt; write() работает в фоне без обращения к виджетам."""
    target = _describe(tab, mode)
    if target is None:
        return None
    source = target.files[0][0]
    kind = target.context[0]
    render = None
    if kind == "merge" and len(target.files) > 1:
        render = partial(pages.merge, [path for path, _ in target.files])
    elif kind in ("pages", "sort"):
        if not target.layout:
            raise PdfError("В документе не осталось страниц для размещения штампов.")
        if kind == "sort" and tab._reading is not None:
            raise PdfError("Дождитесь окончания распознавания или отмените его, затем откройте штампы.")
        order = [i for i, _ in target.layout]
        rotations = dict(target.layout)
        if order != list(range(len(tab.doc))) or any(rotations.values()):
            render = partial(pages.rebuild, source, order, rotations)
    elif kind == "text" and (tab.edits or tab.page_layout):
        edits, stamp, layout = tuple(tab.edits), tab.stamp, tab.page_layout

        def render(out, progress):
            textedit.save(source, out, edits, stamp, layout, progress)

    elif kind == "image" and tab.img_path:
        rect = tab.view.get_nrect()
        if tab.img is None or rect is None:
            raise PdfError("Проверьте изображение и его положение на странице.")
        render = partial(imageinsert.insert_image, source, tab.img, rect, tab.target_pages())
    elif kind == "fragment":
        placed = [replace(pl, _png=pl.png()) for pl in tab.all_placements()]
        if not placed and tab._cur_empty():
            raise PdfError("В выделенной области не найден фрагмент. Проверьте рамку и режим вырезания.")
        if placed:
            def render(out, progress):
                fragment.apply(source, placed, out, progress).close()

    elif kind == "sign" and tab.job is not None:
        if tab._recog is not None:
            raise PdfError("Дождитесь окончания распознавания или отмените его, затем откройте штампы.")
        job = tab.job
        snapshot = replace(job, mapping=list(job.mapping), src_overrides=dict(job.src_overrides),
                           dst_overrides=dict(job.dst_overrides), _form={})
        render = partial(signatures.apply_transfer, snapshot)
    elif kind == "compress" and tab.has_images:
        level = tab.level()

        def render(out, progress):
            report = compress.compress(source, out, level, progress, only_if_smaller=True)
            if not report["saved"]:
                copy_pdf(source, out, progress)

    return replace(target, _render=render)
