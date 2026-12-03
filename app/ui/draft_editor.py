"""Последовательная работа несколькими инструментами с одной локальной копией документа."""
from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import QLockFile, QSignalBlocker, QStandardPaths, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea,
                               QVBoxLayout)

from ..core import fragment, pages, textedit
from ..core.drafts import Draft, TOOLS
from ..core.intake import opened_from
from ..core.pdfutil import Cancelled, PdfError, safe_output_path
from .tab_fragment import FragmentTab
from .tab_pages import PagesTab
from .tab_text import TextTab
from .widgets import ask_open_pdf, ask_save, error, open_document, progress_window

LABELS = ("Страницы", "Текст", "Вырезать и перенести")


class DraftEditor(QDialog):
    def __init__(self, parent, draft):
        super().__init__(parent)
        self.lock = QLockFile(str(draft.folder / "editor.lock"))
        self.lock.setStaleLockTime(0)
        if not self.lock.tryLock(0):
            raise PdfError("Этот черновик уже открыт в другом окне.")
        try:
            self.draft = Draft.load(draft.folder)
            self.draft.prune()
        except Exception:
            self.lock.unlock()
            raise
        self.tab = None
        self.setWindowTitle(f"Черновик — {Path(draft.original).name}")
        self.resize(parent.size())
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.tools = QComboBox()
        self.tools.addItems(LABELS)
        self.tools.setAccessibleName("Инструмент черновика")
        row.addWidget(self.tools)
        self.status = QLabel()
        self.status.setWordWrap(True)
        row.addWidget(self.status, 1)
        export = QPushButton("Экспорт PDF…", clicked=self.export)
        row.addWidget(export)
        layout.addLayout(row)
        self.scroll = QScrollArea(widgetResizable=True)
        layout.addWidget(self.scroll, 1)
        try:
            self._open_tool(self.draft.tool, self.draft.page)
        except Exception:
            self.lock.unlock()
            raise
        self.tools.currentIndexChanged.connect(self.switch)
        QShortcut(QKeySequence.Save, self, activated=self.checkpoint)
        QShortcut(QKeySequence.Undo, self, activated=lambda: self.tab.undo_stack.undo())
        QShortcut(QKeySequence.Redo, self, activated=lambda: self.tab.undo_stack.redo())
        export.setAutoDefault(False)

    def _open_tool(self, key, page):
        path = self.draft.pdf
        if key == "pages":
            tab = PagesTab()
            tab.open(path)
            tab.modes.hide()
            tab.btn_text.hide()
            tab.btn_extract.hide()
            tab.split_box.hide()
            tab.dz.hide()
            tab.grid.setCurrentRow(min(page, tab.grid.count() - 1))
        elif key == "text":
            tab = TextTab()
            tab.open(path, page)
            tab.dz.hide()
        else:
            tab = FragmentTab()
            tab.open_dst(path)
            tab.dz_dst.hide()
            tab.btn_review.hide()
            tab.sp_dst.setValue(page + 1)
        if getattr(tab, "dst" if key == "fragment" else "doc") is None:
            tab.deleteLater()
            raise PdfError("Не удалось открыть страницу черновика.")
        tab.header.hide()
        tab.btn_save.hide()
        self._release_tab()
        self.tab, self.key, self.base = tab, key, path
        with QSignalBlocker(self.tools):
            self.tools.setCurrentIndex(TOOLS.index(key))
        self.scroll.setWidget(tab)
        self.signature = self._state()[0]
        self.status.setText("Черновик сохраняется при смене инструмента и закрытии.")
        tab.undo_stack.indexChanged.connect(lambda: self.status.setText("Правки в черновике"))
        self.draft.prune((path,))

    def _release_tab(self):
        if self.tab is None:
            return
        tab = self.scroll.takeWidget()
        loader = getattr(tab, "loader", None)
        if loader:
            loader.stop()
            tab.loader = None
        for timer_name in ("_timer", "thumb_timer"):
            timer = getattr(tab, timer_name, None)
            if timer:
                timer.stop()
        for attr in ("doc", "src", "dst"):
            doc = getattr(tab, attr, None)
            if doc is not None:
                doc.close()
                setattr(tab, attr, None)
        tab.hide()
        tab.deleteLater()
        self.tab = None

    def _state(self):
        tab = self.tab
        base = self.base
        if self.key == "pages":
            order, rotations = tab.state()
            if not order:
                raise PdfError("В черновике должна остаться хотя бы одна страница.")
            def render(out, progress):
                pages.rebuild(base, order, rotations, out, progress)
            return (order, rotations), max(0, tab.grid.currentRow()), render
        if self.key == "text":
            edits, layout, stamp = tuple(tab.edits), tab.page_layout, tab.stamp
            def render(out, progress):
                textedit.save(base, out, edits, stamp, layout, progress)
            return (edits, layout), tab.number, render
        placements = tab.all_placements()
        def render(out, progress):
            progress(0, 1)
            if placements:
                fragment.apply(base, placements, out).close()
            else:
                shutil.copyfile(base, out)
            progress(1, 1)
        return placements, tab.sp_dst.value() - 1, render

    def checkpoint(self):
        try:
            state, page, render = self._state()
            if state == self.signature:
                self.draft = self.draft.checkpoint(self.key, page)
            else:
                with progress_window(self, "Сохраняем черновик…") as job:
                    sources = [opened_from(p.src_path) for p in state] if self.key == "fragment" else []
                    def write(progress):
                        return self.draft.checkpoint(self.key, page, lambda out: render(out, progress), sources)
                    self.draft = job.run(write)
                self.signature = state
            self.draft.prune((self.base,))
            self.status.setText("Черновик сохранён на этом компьютере")
            return True
        except Cancelled:
            return False
        except Exception as exc:
            error(self, str(exc))
            return False

    def switch(self, index):
        old = TOOLS.index(self.key)
        if self.checkpoint():
            try:
                self._open_tool(TOOLS[index], self.draft.page)
                return
            except Exception as exc:
                error(self, str(exc))
        with QSignalBlocker(self.tools):
            self.tools.setCurrentIndex(old)

    def export(self):
        out = ask_save(self, safe_output_path(self.draft.original, "готово"))
        if out and self.checkpoint():
            try:
                with progress_window(self, "Экспортируем PDF…") as job:
                    job.run(self.draft.export, out)
                self.status.setText(f"PDF сохранён: {out}")
            except Cancelled:
                return
            except Exception as exc:
                error(self, str(exc))

    def done(self, result):
        if self.tab is not None and not self.checkpoint():
            if QMessageBox.question(self, "Закрыть черновик?", "Последние правки не записаны. "
                    "Закрыть окно и оставить предыдущую сохранённую версию?",
                    QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Discard:
                return
        self._release_tab()
        self.lock.unlock()
        super().done(result)


class DraftLibrary(QDialog):
    def __init__(self, parent, root=None):
        super().__init__(parent)
        self.root = root or Path(QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation)) / "PdfTool" / "drafts"
        self.setWindowTitle("Локальные черновики")
        self.resize(550, 340)
        layout = QVBoxLayout(self)
        hint = QLabel("Переносите фрагменты, правьте текст и переставляйте страницы в одном документе. "
                      "К работе можно вернуться после закрытия приложения.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.list = QListWidget()
        self.list.setAccessibleName("Сохранённые черновики")
        layout.addWidget(self.list)
        buttons = QDialogButtonBox()
        buttons.addButton("Создать из файла…", QDialogButtonBox.ActionRole).clicked.connect(self.create)
        self.resume = buttons.addButton("Продолжить", QDialogButtonBox.AcceptRole)
        self.resume.clicked.connect(self.open_selected)
        self.remove = buttons.addButton("Удалить…", QDialogButtonBox.DestructiveRole)
        self.remove.clicked.connect(self.delete_selected)
        buttons.addButton(QDialogButtonBox.Close).clicked.connect(self.reject)
        self.list.currentRowChanged.connect(self._selection)
        self.list.itemDoubleClicked.connect(self.open_selected)
        layout.addWidget(buttons)
        self.reload()

    def _selection(self, row):
        for button in (self.resume, self.remove):
            button.setEnabled(row >= 0)

    def reload(self):
        from datetime import datetime
        self.list.clear()
        drafts = []
        for manifest in self.root.glob("*/draft.json"):
            try:
                draft = Draft.load(manifest.parent)
                drafts.append((manifest.stat().st_mtime, draft))
            except (PdfError, OSError):
                continue
        for stamp, draft in sorted(drafts, key=lambda row: row[0], reverse=True):
            modified = datetime.fromtimestamp(stamp)
            item = QListWidgetItem(f"{Path(draft.original).name} · {modified:%d.%m.%Y %H:%M}")
            item.setData(Qt.UserRole, str(draft.folder))
            item.setToolTip(draft.original)
            self.list.addItem(item)
        self.list.setCurrentRow(0)
        self._selection(self.list.currentRow())

    def create(self):
        source = ask_open_pdf(self, "Документ для локального черновика")
        if not source:
            return
        try:
            path, doc = open_document(self, source)
            if doc is None:
                return
            doc.close()
            with progress_window(self, "Создаём черновик…") as job:
                draft = job.run(Draft.create, self.root, path, source)
            self.edit(draft)
        except Cancelled:
            return
        except Exception as exc:
            error(self, str(exc))

    def edit(self, draft):
        dialog = DraftEditor(self, draft)
        dialog.resize(self.parentWidget().size())
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
            self.reload()

    def open_selected(self, *_):
        item = self.list.currentItem()
        if item:
            try:
                self.edit(Draft.load(Path(item.data(Qt.UserRole))))
            except Exception as exc:
                error(self, str(exc))

    def delete_selected(self):
        item = self.list.currentItem()
        if item is None:
            return
        folder = Path(item.data(Qt.UserRole))
        lock = QLockFile(str(folder / "editor.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            return error(self, "Закройте окно этого черновика перед удалением.")
        try:
            if QMessageBox.question(self, "Удалить локальный черновик?", item.text(),
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                # После удаления манифеста черновик больше нельзя открыть в другом окне.
                (folder / "draft.json").unlink()
                for path in folder.glob("*.pdf"):
                    path.unlink()
        except OSError as exc:
            error(self, str(exc))
        finally:
            lock.unlock()
        if not (folder / "draft.json").exists():
            try:
                folder.rmdir()
            except OSError:
                pass
        self.reload()
