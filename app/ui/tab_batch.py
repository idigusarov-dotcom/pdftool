"""Экран «Много файлов»: перенос областей для нескольких пар PDF за один раз и сжатие пачки PDF."""
from __future__ import annotations

import copy
import os
import re
from dataclasses import replace

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
                               QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout,
                               QWidget)

from ..core import batch, compress
from ..core import templates as tp
from ..core.intake import OPEN_FILTER, file_label, is_supported, opened_from
from ..core.pdfutil import Cancelled, PdfError, open_pdf, safe_output_path
from . import batch_queue, style
from .infra import UndoMixin, last_dir, remember_dir, run_task
from .templbar import NONE
from .chrome import DropZone, ScreenHeader
from .widgets import ask_open_pdf, big_button, error, info, open_folder, prepare_document, progress_window

HELP = ("Пакетный режим: добавьте несколько пар (PDF-источник + PDF назначения), выберите для каждой шаблон страниц "
        "и имя результата. Сопоставление по умолчанию — по порядку страниц; чтобы проверить и исправить его, "
        "нажмите «Проверить пару», поправьте таблицу и вернитесь — «Применить проверку». "
        "Затем «Обработать все». Исходные файлы никогда не перезаписываются.")
C_N, C_ACTS, C_REC, C_TPL, C_OUT, C_MAP, C_STAT = range(7)


class _QueueTable(QTableWidget):
    """При смене высоты оставляет выбранную пару видимой целиком."""

    def __init__(self):
        super().__init__(0, 7)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._position_timer = QTimer(self, singleShot=True, interval=0)
        self._position_timer.timeout.connect(self._reveal_row)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Диапазон прокрутки Qt уточняет после раскладки заголовка и полос.
        self._position_timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._position_timer.start()

    def _reveal_row(self):
        row = self.currentRow()
        if row < 0:
            return
        top = self.rowViewportPosition(row)
        bottom = top + self.rowHeight(row)
        vertical = self.verticalScrollBar()
        if top < 0:
            vertical.setValue(vertical.value() + top)
        elif bottom > self.viewport().height():
            vertical.setValue(vertical.value() + bottom - self.viewport().height())


class _MiddleElide(QStyledItemDelegate):
    """Путь результата сокращается посередине: «/Users/…/Отчёт_с_переносом.pdf» — имя файла видно."""

    def paint(self, painter, option, index):
        from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionViewItem
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = opt.fontMetrics.elidedText(opt.text, Qt.ElideMiddle, max(20, opt.rect.width() - 12))
        w = opt.widget
        (w.style() if w else QApplication.style()).drawControl(QStyle.CE_ItemViewItem, opt, painter, w)


def pair_order(first, second):
    def role(path):
        name = os.path.splitext(file_label(path))[0].casefold()
        if re.search(r"(?:^|[^а-яё])(?:акт(?:ы|ов|а)?|источник)(?:$|[^а-яё])", name):
            return "acts"
        if re.search(r"(?:^|[^а-яё])(?:расписк[аиу]?|назначение)(?:$|[^а-яё])", name):
            return "receipts"
        return None

    left, right = role(first), role(second)
    if left != right and (right == "acts" or left == "receipts"):
        return second, first
    return first, second


class PairFilesDialog(QDialog):
    """В очереди соседние строки образуют пару. Роли видны до добавления в пакет."""
    def __init__(self, parent, paths):
        super().__init__(parent)
        self.setWindowTitle("Собрать пары файлов")
        self.resize(600, 380)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("В каждой паре первым идёт источник, вторым — назначение."))
        self.files = QListWidget()
        self.files.setAccessibleName("Файлы в порядке обработки")
        self.files.setDragDropMode(QAbstractItemView.InternalMove)
        layout.addWidget(self.files, 1)
        row = QHBoxLayout()
        row.addWidget(big_button("Добавить PDF…", self.choose, icon_name="plus"))
        self.up = big_button("Выше", lambda: self.move(-1), icon_name="chevron-up")
        self.down = big_button("Ниже", lambda: self.move(1), icon_name="chevron-down")
        self.remove = big_button("Убрать", self.remove_current, icon_name="x")
        for button in (self.up, self.down, self.remove):
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok = buttons.button(QDialogButtonBox.Ok)
        self.ok.setProperty("kind", "primary")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.files.currentRowChanged.connect(self.refresh)
        self.files.model().rowsMoved.connect(self.refresh)
        initial = list(paths)
        for i in range(0, len(initial) - 1, 2):
            initial[i:i+2] = pair_order(*initial[i:i+2])
        self.append_files(initial)

    def append_files(self, paths):
        for path in paths:
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, max(30, self.files.fontMetrics().height() + 10)))
            item.setData(Qt.UserRole, path)
            item.setToolTip(opened_from(path))
            self.files.addItem(item)
        if self.files.count() and self.files.currentRow() < 0:
            self.files.setCurrentRow(0)
        self.refresh()

    def choose(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Добавить файлы в пары", last_dir(), OPEN_FILTER)
        if paths:
            remember_dir(paths[0])
            ready = []
            for path in paths:
                try:
                    ready.append(prepare_document(self, path))
                except Cancelled:
                    return
                except PdfError as exc:
                    error(self, str(exc))
            self.append_files(ready)

    def move(self, step):
        row = self.files.currentRow()
        if 0 <= row + step < self.files.count() and row >= 0:
            item = self.files.takeItem(row)
            self.files.insertItem(row + step, item)
            self.files.setCurrentRow(row + step)
            self.refresh()

    def remove_current(self):
        self.files.takeItem(self.files.currentRow())
        self.refresh()

    def refresh(self, *_):
        n = self.files.count()
        for i in range(n):
            item = self.files.item(i)
            role = "Назначение" if i % 2 else "Источник"
            item.setText(f"{i // 2 + 1}. {role}  ·  {file_label(item.data(Qt.UserRole))}")
        self.note.setText("Для последней пары нужен второй PDF." if n % 2 else f"Полных пар: {n // 2}")
        self.ok.setText(f"Добавить в пакет ({n // 2})")
        self.ok.setEnabled(n > 0 and n % 2 == 0)
        row = self.files.currentRow()
        self.up.setEnabled(row > 0)
        self.down.setEnabled(0 <= row < n - 1)
        self.remove.setEnabled(row >= 0)

    def pairs(self):
        paths = [self.files.item(i).data(Qt.UserRole) for i in range(self.files.count())]
        return list(zip(paths[::2], paths[1::2]))


class BatchTab(QWidget, UndoMixin):
    processingFinished = Signal()
    _pairFinished = Signal(object, bool)
    closing_after_batch = False

    def __init__(self, sign_tab=None, show_sign=None):
        super().__init__()
        self.init_undo()
        self.sign = sign_tab
        self.show_sign = show_sign or (lambda: None)
        self.items: list[batch.BatchItem] = []
        self.status: list[str] = []
        self._review_item = None
        self._review_inputs = None
        self.task = None
        self.last_results: list[dict] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 16)
        lay.setSpacing(12)
        self.header = ScreenHeader("Пакетная обработка",
                                   "Перенесите области сразу для нескольких пар PDF или сожмите много файлов за один раз.",
                                   ["Добавьте пары файлов", "Проверьте пары страниц", "Обработайте все"])
        lay.addWidget(self.header)
        top = QHBoxLayout()
        self.btn_add = big_button("➕ Добавить пару…", self.add_pair, primary=False)
        top.addWidget(self.btn_add)
        self.btn_import = big_button("Добавить несколько…", self.import_files, icon_name="files",
                                     tip="Выбрать PDF и проверить состав каждой пары")
        top.addWidget(self.btn_import)
        self.btn_remove = big_button("✖ Убрать", self.remove_pair, ghost=True)
        top.addWidget(self.btn_remove)
        top.addStretch()
        self.btn_compress = big_button("Сжать несколько PDF…", self.compress_files, icon_name="file-down",
                                       tip="Сжать PDF независимо друг от друга и сохранить копии рядом с исходными файлами")
        top.addWidget(self.btn_compress)
        lay.addLayout(top)
        extra = QHBoxLayout()
        extra.addStretch()
        self.btn_stamp_set = big_button("Поставить набор штампов…", self.stamp_set_files, icon_name="stamp",
                                        tip="Применить сохранённый набор штампов к нескольким PDF и сохранить копии рядом с исходными")
        extra.addWidget(self.btn_stamp_set)
        lay.addLayout(extra)
        actions = QHBoxLayout()
        self.queue_label = QLabel()
        self.queue_label.setObjectName("Muted")
        self.queue_label.setWordWrap(True)
        actions.addWidget(self.queue_label, 1)
        self.btn_review = big_button("Проверить пару", self.review, icon_name="eye",
                                     tip="Открыть выбранную пару на экране «Перенос областей», чтобы проверить пары страниц")
        actions.addWidget(self.btn_review)
        self.btn_take = big_button("Применить проверку", lambda: self.take_mapping(), icon_name="check",
                                   tip="Взять сопоставление, рамки и настройки с экрана «Перенос областей»")
        actions.addWidget(self.btn_take)
        self.table = _QueueTable()
        # При открытой подсказке или полосе прогресса уменьшается высота
        # таблицы, чтобы кнопки управления оставались на экране.
        self.table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.table.setMinimumHeight(78)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setTextElideMode(Qt.ElideMiddle)     # длинный путь: видно и начало, и имя файла
        self.table.setItemDelegateForColumn(C_OUT, _MiddleElide(self.table))
        self.table.setHorizontalHeaderLabels(["№", "Источник", "Назначение", "Шаблон", "Результат", "Сопоставление", "Итог"])
        for c, w in ((C_N, 36), (C_ACTS, 150), (C_REC, 150), (C_TPL, 170), (C_OUT, 210), (C_MAP, 115)):
            self.table.setColumnWidth(c, w)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().hide()
        self.table.itemChanged.connect(self.item_edited)
        self.dz = DropZone("Добавить пару", "Перетащите файлы сюда. Для нескольких пар можно проверить роли и порядок.",
                           icon_name="files")
        self.dz.clicked.connect(self.add_pair)
        self.dz.files.connect(self.accept_files)
        lay.addWidget(self.dz)
        lay.addLayout(actions)
        lay.addWidget(self.table, 1)
        progress = QHBoxLayout()
        self.bar = QProgressBar()
        self.bar.setFormat("%p%")
        progress.addWidget(self.bar, 1)
        self.btn_cancel = big_button("Отмена", None, icon_name="x", tip="Остановить обработку (готовые файлы останутся)")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel)
        progress.addWidget(self.btn_cancel)
        lay.addLayout(progress)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.btn_folder = big_button("📂 Папка результата", self.open_folder)
        bottom.addWidget(self.btn_folder)
        self.btn_retry = big_button("Обработать оставшиеся", self.run_remaining, icon_name="refresh-ccw",
                                    tip="Обработать новые, отменённые и ошибочные пары")
        bottom.addWidget(self.btn_retry)
        self.btn_run = big_button("▶ Обработать все", self.run_all, primary=True)
        bottom.addWidget(self.btn_run)
        lay.addLayout(bottom)
        self._compact = None
        self._short = None
        self._update_layout(self.width(), self.height())
        self._filling = False
        self.queue_notice = ""
        self._queue_saved = True
        try:
            self.items, self.last_results, self.queue_notice = batch_queue.load_with_notice()
            self.status = [""] * len(self.items)
            for result in self.last_results:
                self.status[result["pair"]] = self.describe(result)
            if self.items:
                self.fill()
                remaining = self.remaining_rows()
                self.table.setCurrentCell(remaining[0] if remaining else 0, C_ACTS)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            self.items, self.last_results, self.status = [], [], []
            self.queue_notice = "Сохранённую очередь не удалось прочитать. Добавьте пары заново."
        self.reset_undo()
        self._pairFinished.connect(self._display_checkpoint, Qt.QueuedConnection)
        self.table.currentCellChanged.connect(self.sync_actions)
        self.sync_actions()

    def _display_checkpoint(self, result, saved):
        if self.running:
            row = result["pair"]
            self.last_results.append(result)
            self.status[row] = self.describe(result)
            self._show_status(row)
            self._queue_saved = saved
            self.queue_notice = "" if saved else "Не удалось сохранить очередь на этом компьютере."
            self.sync_actions()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_files()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and self.isVisible() and self.isActiveWindow():
            self._refresh_files()

    def _refresh_files(self):
        if self.running or not getattr(self, "last_results", None):
            return
        records = batch_queue.pack_items(self.items)
        checked = [batch_queue.refresh_result(records[r["pair"]], r) for r in self.last_results]
        if checked != self.last_results:
            self._set_results(checked)
            self.fill()
            self._save_queue()

    def _set_results(self, results):
        self.last_results = sorted(results, key=lambda r: r["pair"])
        self.status = [""] * len(self.items)
        for result in self.last_results:
            self.status[result["pair"]] = self.describe(result)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_layout(event.size().width(), self.window().height())

    def _update_layout(self, width, height):
        compact = width < 870
        short = height < 680
        if compact != self._compact:
            self._compact = compact
            for button, full, brief in (
                (self.btn_add, "Добавить пару…", "Пара…"),
                (self.btn_import, "Добавить несколько…", "Несколько пар…"),
                (self.btn_compress, "Сжать несколько PDF…", "Сжать PDF…"),
                (self.btn_remove, "Убрать", ""),
                (self.btn_folder, "Папка результата", ""),
                (self.btn_retry, "Обработать оставшиеся", "Продолжить"),
            ):
                button.setText(brief if compact else full)
                button.setAccessibleName(full)
            # При возобновлении очереди рядом с каждой парой сразу виден её итог.
            header = self.table.horizontalHeader()
            header.setStretchLastSection(False)
            header.moveSection(header.visualIndex(C_STAT), 1 if compact else header.count() - 1)
            widths = (32, 132, 132, 145, 180, 112, 137) if compact else (36, 150, 150, 170, 210, 115, 145)
            for column, pixels in enumerate(widths):
                self.table.setColumnWidth(column, pixels)
            header.setStretchLastSection(not compact)
        if short != self._short:
            self._short = short
            margins = (12, 8, 12, 8) if short else (24, 18, 24, 16)
            self.layout().setContentsMargins(*margins)
            self.layout().setSpacing(4 if short else 12)
            self.header.sub.setVisible(not short)
            self.header.steps.setVisible(not short)
            self.dz.s.setVisible(not short)
            self.dz.layout().setContentsMargins(14, 3 if short else 10, 14, 3 if short else 10)

    # ---------- шаги, подсказка, перетаскивание ----------
    def step_index(self) -> int:
        if not self.items:
            return 0
        if len(self.last_results) == len(self.items) and all(r["status"] == "ok" for r in self.last_results):
            return 3
        return 2 if any(i.mapping is not None for i in self.items) else 1

    # ---------- пока идёт обработка, список пар менять нельзя ----------
    running = False
    BUSY_MSG = "Идёт обработка пакета. Дождитесь окончания или нажмите «Отмена»."

    def _busy(self) -> bool:
        if self.running:
            error(self, self.BUSY_MSG)
        return self.running

    def _set_running(self, on: bool):
        self.running = on
        self.header.state_changed.emit()
        self.table.setEnabled(not on)
        self.dz.setEnabled(not on)
        self.btn_cancel.setEnabled(on)
        self.sync_actions()

    def remaining_rows(self):
        finished = {r["pair"] for r in self.last_results if r["status"] == "ok"}
        return [i for i in range(len(self.items)) if i not in finished]

    def sync_actions(self, *_):
        ready = not self.running
        selected = 0 <= self.table.currentRow() < len(self.items)
        self.btn_add.setEnabled(ready)
        self.btn_import.setEnabled(ready)
        self.btn_compress.setEnabled(ready)
        self.btn_remove.setEnabled(ready and selected)
        self.btn_review.setEnabled(ready and selected and self.sign is not None)
        self.btn_take.setEnabled(ready and selected and self.items[self.table.currentRow()] is self._review_item)
        self.btn_run.setEnabled(ready and bool(self.items))
        self.btn_retry.setVisible(bool(self.last_results and self.remaining_rows()))
        self.btn_retry.setEnabled(ready)
        self.btn_folder.setEnabled(any(r["status"] == "ok" for r in self.last_results))
        completed = sum(r["status"] == "ok" for r in self.last_results)
        self.queue_label.setText(f"Пар в очереди: {len(self.items)} · Файлов создано: {completed}"
                                 if self.items else "Добавьте пары: PDF-источник и PDF назначения.")
        if self.queue_notice:
            self.queue_label.setText(self.queue_notice)
        self.bar.setVisible(self.running)
        self.btn_cancel.setVisible(self.running)

    def invalidate_result(self, row):
        self.last_results = [r for r in self.last_results if r["pair"] != row]
        self.status[row] = ""

    def readable(self, paths: list[str]) -> list[str]:
        """Файлы, которые открываются. Word, Excel, презентация и картинка сначала становятся PDF."""
        ok, bad = [], []
        for p in paths:
            try:
                pdf_path = prepare_document(self, p)
                open_pdf(pdf_path).close()
                ok.append(pdf_path)
            except Cancelled:
                return []
            except PdfError as e:
                bad.append(str(e))
        if bad:
            error(self, ("Не добавлен:\n" if len(bad) == 1 else f"Не добавлено файлов: {len(bad)}\n") + "\n".join(bad[:3]))
        return ok

    def accept_files(self, paths: list[str]):
        if self._busy():
            return
        pdfs = [p for p in paths if is_supported(p)]
        if not pdfs:
            return
        n = len(pdfs)
        pdfs = self.readable(pdfs)
        if not pdfs or (n == 2 and len(pdfs) != 2):
            return
        if len(pdfs) == 2:
            a, r = pair_order(*pdfs)
            self.add_pair(a, r)
            info(self, f"Пара добавлена: источник — {os.path.basename(a)}, назначение — {os.path.basename(r)}.")
        else:
            self.import_files(pdfs)

    def import_files(self, paths=None):
        if self._busy():
            return
        if not paths:
            paths, _ = QFileDialog.getOpenFileNames(self, "Файлы для пакетной обработки", last_dir(), OPEN_FILTER)
        if not paths:
            return
        remember_dir(paths[0])
        paths = self.readable(list(paths))
        if not paths:
            return
        dlg = PairFilesDialog(self, paths)
        if dlg.exec() == QDialog.Accepted:
            for acts, receipts in dlg.pairs():
                self.append_pair(acts, receipts)
            self.fill()
            self.table.setCurrentCell(len(self.items) - 1, C_ACTS)
            self.commit("добавить несколько пар")
        dlg.deleteLater()

    def compress_files(self):
        if self._busy():
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "Файлы для пакетного сжатия", last_dir(), OPEN_FILTER)
        if not paths:
            return
        remember_dir(paths[0])
        paths = self.readable(paths)
        if not paths:
            return
        levels = {level.title: key for key, level in compress.LEVELS.items()}
        title, ok = QInputDialog.getItem(self, "Сжать несколько PDF",
                                        f"Файлов: {len(paths)}. Копии сохранятся рядом с оригиналами.\nСтепень сжатия",
                                        list(levels), list(levels.values()).index(compress.DEFAULT_LEVEL), False)
        if not ok:
            return
        estimates = []
        over = 0
        for path in paths:
            try:
                report = compress.estimate(path, levels[title])
            except Exception as exc:  # noqa: BLE001
                estimates.append(f"{file_label(path)}: не удалось оценить ({exc})")
                continue
            fit = "влезает в 25 МБ" if report["fits_mail"] else "больше 25 МБ"
            if not report["fits_mail"]:
                over += 1
            estimates.append(f"{file_label(path)}: {compress.human_size(report['before'])} → "
                             f"{compress.human_size(report['after'])}, {fit}")
        note = "Ожидаемый размер копий:\n" + "\n".join(estimates)
        if over:
            note += f"\n\nПосле сжатия {over} файл(ов) всё ещё больше 25 МБ."
        if QMessageBox.question(self, "Сжать несколько PDF", note + "\n\nПродолжить?",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) != QMessageBox.Yes:
            return
        with progress_window(self, "Сжимаю PDF. Обработано файлов") as prog:
            results = prog.run(compress.compress_many, paths, levels[title])
        dlg = QDialog(self)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.setWindowTitle("Результаты сжатия")
        dlg.resize(680, 370)
        layout = QVBoxLayout(dlg)
        saved = [out for _, out, _ in results if out]
        layout.addWidget(QLabel(f"Создано сжатых копий: {len(saved)} из {len(results)}"))
        report = QTextEdit()
        report.setReadOnly(True)
        report.setPlainText("\n\n".join(f"{path}\n{status}" + (f"\n→ {out}" if out else "")
                                        for path, out, status in results))
        layout.addWidget(report)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText("Закрыть")
        buttons.rejected.connect(dlg.reject)
        if saved and len({os.path.dirname(p) for p in saved}) == 1:
            folder = buttons.addButton("Открыть папку", QDialogButtonBox.ActionRole)
            folder.clicked.connect(lambda: open_folder(saved[0]))
        layout.addWidget(buttons)
        dlg.open()

    def stamp_set_files(self):
        if self._busy():
            return
        from ..core import stamp_sets
        sets = stamp_sets.list_sets()
        if not sets:
            return error(self, "Сначала сохраните набор штампов на экране «Штампы».")
        paths, _ = QFileDialog.getOpenFileNames(self, "PDF для набора штампов", last_dir(), OPEN_FILTER)
        if not paths:
            return
        remember_dir(paths[0])
        paths = self.readable(paths)
        if not paths:
            return
        names = [item.name for item in sets]
        title, ok = QInputDialog.getItem(self, "Поставить набор штампов",
                                        f"Файлов: {len(paths)}. Копии сохранятся рядом с оригиналами.\nНабор",
                                        names, 0, False)
        if not ok:
            return
        chosen = next(item for item in sets if item.name == title)
        page, ok = QInputDialog.getInt(self, "Первая страница набора",
                                       "На какую страницу поставить начало набора?", 1, 1, 9999)
        if not ok:
            return
        with progress_window(self, "Ставлю набор штампов. Обработано файлов") as prog:
            results = prog.run(stamp_sets.apply_set_many, paths, chosen.id, page - 1)
        dlg = QDialog(self)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.setWindowTitle("Результаты набора штампов")
        dlg.resize(680, 370)
        layout = QVBoxLayout(dlg)
        saved = [out for _, out, _ in results if out]
        layout.addWidget(QLabel(f"Создано копий: {len(saved)} из {len(results)}"))
        report = QTextEdit()
        report.setReadOnly(True)
        report.setPlainText("\n\n".join(f"{path}\n{status}" + (f"\n→ {out}" if out else "")
                                        for path, out, status in results))
        layout.addWidget(report)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText("Закрыть")
        buttons.rejected.connect(dlg.reject)
        if saved and len({os.path.dirname(p) for p in saved}) == 1:
            folder = buttons.addButton("Открыть папку", QDialogButtonBox.ActionRole)
            folder.clicked.connect(lambda: open_folder(saved[0]))
        layout.addWidget(buttons)
        dlg.open()

    def tour_steps(self):
        from .tour import Step
        return [
            Step(None, "Много файлов сразу", "Здесь две задачи: перенос областей сразу для нескольких пар PDF и "
                 "сжатие пачки PDF. Исходные файлы не меняются."),
            Step(self.btn_compress, "Сжать несколько PDF", "Выберите файлы и степень сжатия. Копии появятся рядом "
                 "с исходными, в конце откроется отчёт."),
            Step(self.btn_add, "1. Добавьте пару", "Выберите сначала PDF-источник, потом PDF назначения. "
                 "Можно перетащить оба файла на плашку ниже."),
            Step(self.btn_import, "Несколько пар сразу", "Выберите все PDF и расставьте их попарно: источник, "
                 "затем назначение."),
            Step(self.table, "Список пар", "Каждая строка — одна пара. Шаблон страниц выбирается в столбце "
                 "«Шаблон», имя результата меняется двойным щелчком."),
            Step(self.btn_review, "2. Проверьте пару", "Без проверки страницы сопоставляются по порядку. Нажмите — "
                 "пара откроется на экране «Перенос областей». Поправьте там пары и рамки, вернитесь и нажмите "
                 "«Применить проверку»."),
            Step(self.btn_run, "3. Обработайте все", "Файлы создаются по очереди, остановить можно кнопкой "
                 "«Отмена». В конце — итог по каждой паре и кнопка «Папка результата»."),
        ]

    # ---------- Ctrl+Z ----------
    def _save_queue(self):
        self._queue_saved = batch_queue.store(batch_queue.pack_items(self.items), self.last_results)
        self.queue_notice = "" if self._queue_saved else "Не удалось сохранить очередь на этом компьютере."
        self.sync_actions()

    def commit(self, text="изменение"):
        super().commit(text)
        self._save_queue()

    def is_dirty(self):
        return not self._queue_saved

    def get_state(self):
        return {"items": copy.deepcopy(self.items), "results": copy.deepcopy(self.last_results)}

    def set_state(self, st):
        # Задание могло завершиться после создания снимка соседней строки.
        old_items, old_results = self.items, self.last_results
        self.items = copy.deepcopy(st["items"])
        restored = {r["pair"]: r for r in st["results"]}
        self._review_item = None
        for res in old_results:
            old = old_items[res["pair"]]
            if old in self.items:
                row = self.items.index(old)
                restored[row] = dict(res, pair=row)
        records = batch_queue.pack_items(self.items)
        self._set_results(batch_queue.refresh_result(records[row], res) for row, res in restored.items())
        self.fill()
        self._save_queue()

    # ---------- таблица ----------
    def _ro(self, text, tip=""):
        it = QTableWidgetItem(text)
        it.setFlags(it.flags() & ~Qt.ItemIsEditable)
        it.setToolTip(tip or text)
        return it

    def fill(self):
        self._filling = True
        names = [t.name for t in tp.load_all()]
        self.table.setRowCount(len(self.items))
        for r, it in enumerate(self.items):
            self.table.setItem(r, C_N, self._ro(str(r + 1)))
            self.table.setItem(r, C_ACTS, self._ro(file_label(it.acts_path), opened_from(it.acts_path)))
            self.table.setItem(r, C_REC, self._ro(file_label(it.receipts_path), opened_from(it.receipts_path)))
            cb = self.table.cellWidget(r, C_TPL)
            if not isinstance(cb, QComboBox):   # виджеты не пересоздаём — только обновляем список
                cb = QComboBox()
                cb.currentTextChanged.connect(lambda txt, c=cb: self.template_changed(self._row_of(c), txt))
                self.table.setCellWidget(r, C_TPL, cb)
            cb.blockSignals(True)
            cb.clear()
            cb.addItem(NONE)
            cb.addItems(names)
            if it.template and it.template not in names:
                cb.addItem(it.template)
            cb.setCurrentIndex(max(0, cb.findText(it.template or NONE)))
            cb.blockSignals(False)
            out = QTableWidgetItem(it.out_path)
            out.setToolTip(it.out_path or "Двойной щелчок — выбрать имя результата")
            self.table.setItem(r, C_OUT, out)
            self.table.setItem(r, C_MAP, self._ro("по порядку" if it.mapping is None else "проверено ✓"))
            self._show_status(r)
        self._filling = False
        self.sync_actions()

    def _show_status(self, row):
        st = self.status[row]
        cell = self._ro(st or "В очереди")
        if st.startswith("готово") and "без переноса" not in st:
            cell.setBackground(style.mark("#c8e6c9"))
        elif st:
            warn = st.startswith("готово") or st.startswith("проверьте")
            cell.setBackground(style.mark("#ffe082") if warn else style.mark("#ffcdd2"))
        self.table.setItem(row, C_STAT, cell)

    def refresh_templates(self):
        self.fill()

    def _unique_out(self, path: str) -> str:
        taken = {batch.path_key(i.out_path) for i in self.items}
        base, ext = os.path.splitext(path)
        k, p = 2, path
        while batch.path_key(p) in taken or os.path.exists(p):
            p = f"{base}_{k}{ext}"
            k += 1
        return p

    def add_pair(self, acts: str = "", receipts: str = "", template: str | None = None, out: str = ""):
        if self._busy():
            return
        acts = acts or ask_open_pdf(self, "Пара: файл-источник")
        if not acts:
            return
        receipts = receipts or ask_open_pdf(self, "Пара: файл назначения")
        if not receipts:
            return
        opened = self.readable([acts, receipts])
        if len(opened) != 2:
            return
        self.append_pair(opened[0], opened[1], template, out)
        self.fill()
        self.table.setCurrentCell(len(self.items) - 1, C_ACTS)
        self.commit("пара добавлена")

    def append_pair(self, acts, receipts, template=None, out=""):
        out = out or self._unique_out(safe_output_path(receipts, "с_переносом"))
        self.items.append(batch.BatchItem(opened_from(acts), opened_from(receipts), out, template=template))
        self.status.append("")

    def remove_pair(self):
        if self._busy():
            return
        r = self.table.currentRow()
        if 0 <= r < len(self.items):
            if self._review_item is self.items[r]:
                self._review_item = None
            self.last_results = [dict(res, pair=res["pair"] - (res["pair"] > r))
                                 for res in self.last_results if res["pair"] != r]
            del self.items[r]
            del self.status[r]
            self.fill()
            self.commit("пара убрана")

    def _row_of(self, cb) -> int:
        for r in range(self.table.rowCount()):
            if self.table.cellWidget(r, C_TPL) is cb:
                return r
        return -1

    def template_changed(self, row, txt):
        if self._filling or self.running or not (0 <= row < len(self.items)):
            return
        self.items[row].template = None if txt == NONE else txt
        # Рамки прошлой проверки относятся к прежнему бланку. Иначе они перекрывают рамки нового.
        self.items[row].reviewed_settings = None
        self.items[row].src_overrides = {}
        self.items[row].dst_overrides = {}
        self.invalidate_result(row)
        self.fill()
        self.commit("шаблон пары")

    def item_edited(self, item):
        if self._filling or self.running or item.column() != C_OUT:
            return
        path = item.text().strip()
        if self.items[item.row()].out_path == path:
            return
        self.items[item.row()].out_path = path
        self.invalidate_result(item.row())
        self.fill()
        self.commit("имя результата")

    # ---------- проверка сопоставления ----------
    def review(self):
        r = self.table.currentRow()
        if not (0 <= r < len(self.items)) or self.sign is None:
            return error(self, "Выберите пару в таблице.")
        it = self.items[r]
        inputs = batch.review_inputs(it)
        outdated = batch.review_outdated(it)
        if not self.sign.load_pair(it.acts_path, it.receipts_path, it.template,
                                   None if outdated else it.mapping, None if outdated else it.src_overrides,
                                   None if outdated else it.dst_overrides, None if outdated else it.reviewed_settings):
            return   # причина уже показана уведомлением
        self._review_item = it
        self._review_inputs = inputs
        self.sync_actions()
        self.show_sign()
        if outdated:
            info(self.sign, "Файлы пары изменились. Проверьте сопоставление и рамки на новых страницах.")

    def take_mapping(self, row: int | None = None):
        if self._busy():
            return
        r = row if row is not None else self.table.currentRow()
        if not (0 <= r < len(self.items)) or self.sign is None:
            return error(self, "Выберите пару в таблице.")
        st = self.sign.export_pair()
        it = self.items[r]
        if (it is not self._review_item or not st
                or batch.path_key(opened_from(st["acts"])) != batch.path_key(opened_from(it.acts_path))
                or batch.path_key(opened_from(st["receipts"])) != batch.path_key(opened_from(it.receipts_path))):
            return error(self, "На экране «Перенос областей» открыта другая пара файлов. "
                               "Нажмите «Проверить пару» для этой пары.")
        if self._review_inputs != batch.review_inputs(it):
            return error(self, "Файлы изменились во время проверки. Нажмите «Проверить пару» и откройте их заново.")
        reviewed = replace(it, mapping=st["mapping"], src_overrides=st["src_overrides"],
                           dst_overrides=st["dst_overrides"], reviewed_settings=st["reviewed_settings"],
                           template=st["template"], checked_inputs=self._review_inputs)
        if it == reviewed:
            return
        self.items[r] = self._review_item = reviewed
        self.invalidate_result(r)
        self.fill()
        self.commit("сопоставление из вкладки")

    # ---------- обработка ----------
    def run_all(self, wait: bool = False):
        self.run_rows(list(range(len(self.items))))

    def run_remaining(self):
        self._refresh_files()
        rows = self.remaining_rows()
        if self.items and not rows:
            return info(self, "Все пары уже обработаны.")
        self.run_rows(rows)

    def run_rows(self, rows):
        if self.running:
            return
        if not rows:
            return error(self, "Нет пар для обработки.")
        # Проверяем конфликты путей со всей очередью, включая уже завершённые пары.
        errs = batch.check_items(self.items, rows=rows, check_files=False)
        if errs:
            return error(self, "Нельзя начать:\n" + "\n".join(errs))
        existing = [self.items[row].out_path for row in rows if os.path.isfile(self.items[row].out_path)]
        if existing:
            box = QMessageBox(QMessageBox.Question, "Заменить готовые файлы?",
                              f"Уже существуют файлы результата ({len(existing)}). Заменить их?",
                              QMessageBox.Yes | QMessageBox.Cancel, self)
            box.setDetailedText("\n".join(existing))
            box.button(QMessageBox.Yes).setText("Заменить")
            box.button(QMessageBox.Cancel).setText("Отмена")
            box.setDefaultButton(QMessageBox.Cancel)
            if box.exec() != QMessageBox.Yes:
                return
        items = copy.deepcopy(self.items)
        temps = tp.load_all()
        records = batch_queue.pack_items(self.items)
        selected = set(rows)
        retained = {r["pair"]: r for r in self.last_results if r["pair"] not in selected}
        self._set_results(retained.values())
        self._set_running(True)
        self.bar.setValue(0)
        self.fill()
        self._save_queue()

        def checkpoint(result):
            # Вызывается рабочим потоком после записи PDF, даже при закрытии окна.
            row = result["pair"]
            if result["status"] == "ok":
                result.update(batch_queue.completed_stamps(records[row], result["input_stamps"]))
                result = batch_queue.refresh_result(records[row], result)
            retained[row] = result
            if result["status"] != "skipped":   # пропущенные уже записаны как ожидающие
                saved = batch_queue.store(records, list(retained.values()))
                self._pairFinished.emit(result, saved)

        def finish(message=""):
            self.task = None
            self._set_results(retained.values())
            self._set_running(False)
            self.fill()
            self._save_queue()
            self._last_state = self.get_state()
            if not self.closing_after_batch:
                if message:
                    error(self, "Пакет остановлен: " + message)
                else:
                    self.show_summary(self.last_results)
            self.processingFinished.emit()

        self.task = run_task(lambda prog: batch.run_batch(items, temps, prog, rows=rows, on_result=checkpoint),
                             lambda _: finish(), finish,
                             lambda i, n: self.bar.setValue(int(100 * i / max(n, 1))))

    def cancel(self):
        if self.task:
            self.task.cancelled = True
            self.btn_cancel.setEnabled(False)

    @staticmethod
    def describe(res) -> str:
        if res["status"] == "error":
            from ..core.pdfutil import human_error
            return "ошибка: " + human_error(res["error"]).replace("\n", " ")
        if res["status"] == "cancelled":
            return "отменено (файл не создан)"
        if res["status"] == "skipped":
            return "не обработано (отмена)"
        if not res["placed"]:
            # файл создан, но перенесённых областей в нём нет — это не «готово», а повод проверить рамки
            if res["empty_ink"]:
                return f"проверьте рамки: перенесено 0 (пустая рамка на {len(res['empty_ink'])} стр.)"
            return "проверьте сопоставление: перенесено 0 (все страницы — «не переносить»)"
        s = f"готово: перенесено {res['placed']}"
        if res["blank"]:
            s += f", пустых {len(res['blank'])}"
        if res["empty_ink"]:
            s += ", без переноса (пустая рамка): стр. " + ", ".join(str(i + 1) for i in res["empty_ink"])
        return s

    def summary_text(self, results) -> str:
        lines = []
        for res in results:
            it = self.items[res["pair"]] if res["pair"] < len(self.items) else None
            name = os.path.basename(it.receipts_path) if it else "?"
            lines.append(f"Пара {res['pair'] + 1} ({name}): {self.describe(res)}")
            if res["status"] == "ok":
                lines.append(f"    → {res['out']}")
        ok = sum(r["status"] == "ok" for r in results)
        head = f"Обработано пар: {ok} из {len(results)}"
        zero = [r["pair"] + 1 for r in results if r["status"] == "ok" and not r["placed"]]
        if zero:
            head += (f"\n\n⚠ Ничего не перенесено: пары {', '.join(map(str, zero))}. Скорее всего красная рамка "
                     "(откуда брать область) не попала на нужное место в источнике. Выделите пару и нажмите "
                     "«Проверить пару», поправьте рамку и обработайте снова.")
        return head + "\n\n" + "\n".join(lines)

    def show_summary(self, results):
        dlg = QDialog(self)
        dlg.setWindowTitle("Итог пакетной обработки")
        dlg.resize(760, 420)
        v = QVBoxLayout(dlg)
        zero = [r["pair"] + 1 for r in results if r["status"] == "ok" and not r["placed"]]
        self._summary_warn = None
        if zero:
            w = QLabel(f"Проверьте рамки: в {'паре' if len(zero) == 1 else 'парах'} {', '.join(map(str, zero))} "
                       "не перенесено ни одной области.")
            w.setObjectName("WarnBanner")
            w.setWordWrap(True)
            v.addWidget(w)
            self._summary_warn = w
        te = QTextEdit()
        te.setReadOnly(True)
        te.setPlainText(self.summary_text(results))
        v.addWidget(te)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.button(QDialogButtonBox.Close).setText("Закрыть")
        b = bb.addButton("📂 Открыть папку результатов", QDialogButtonBox.ActionRole)
        b.setEnabled(any(r["status"] == "ok" for r in results))
        b.clicked.connect(self.open_folder)
        bb.rejected.connect(dlg.reject)
        v.addWidget(bb)
        self._summary = dlg
        dlg.open()

    def open_folder(self):
        self._refresh_files()
        completed = {r["pair"]: r["out"] for r in self.last_results if r["status"] == "ok"}
        if not completed:
            return
        path = completed.get(self.table.currentRow()) or next(iter(completed.values()))
        d = os.path.dirname(os.path.abspath(path))
        remember_dir(d)
        QDesktopServices.openUrl(QUrl.fromLocalFile(d))
