"""Последовательная работа несколькими инструментами с одной локальной копией документа."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QLockFile, QSignalBlocker, QSize, QStandardPaths, Qt, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QBoxLayout, QComboBox, QDialog, QHBoxLayout, QLabel, QLayout, QListView,
                               QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea,
                               QStackedWidget, QVBoxLayout)

from ..core import fragment, pages, stamps, textedit
from ..core.drafts import Draft, DraftSyncError, TOOLS
from ..core.intake import opened_from
from ..core.pdfutil import Cancelled, PdfError, check_output_path, safe_output_path
from .export_formats import RESULT_FILTER, RESULT_HINT
from .stamp_access import stamp_access_button
from .stamp_library import StampPickerDialog
from .stamp_sets_dialog import StampSetsDialog
from .tab_fragment import FragmentTab
from .tab_pages import PagesTab
from .tab_text import TextTab
from .chrome import ElideLabel
from .widgets import ask_open_pdf, ask_save, error, open_document, progress_window

LABELS = ("Страницы", "Текст", "Вырезать и перенести", "Штампы")


class _Status(ElideLabel):
    def setText(self, text):
        super().setText(text)
        self.setToolTip(text)


class DraftEditor(QDialog):
    def __init__(self, parent, draft):
        super().__init__(parent)
        self.lock = QLockFile(str(draft.folder / "editor.lock"))
        self.lock.setStaleLockTime(0)
        if not self.lock.tryLock(0):
            raise PdfError("Этот черновик уже открыт в другом окне.")
        self.destroyed.connect(self.lock.unlock)
        try:
            self.draft = Draft.load(draft.folder)
        except Exception:
            self.lock.unlock()
            raise
        self.tab = None
        self._pending_sync = None
        self.stamp_picker = None
        self.setWindowTitle(f"Черновик — {Path(draft.original).name}")
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SetNoConstraint)
        self.controls = QHBoxLayout()
        tool_actions = QHBoxLayout()
        self.tools = QComboBox()
        self.tools.addItems(LABELS)
        self.tools.setAccessibleName("Инструмент черновика")
        tool_actions.addWidget(self.tools, 1)
        self.btn_stamps = stamp_access_button(self, self.open_stamp_library, self.open_stamp_sets)
        tool_actions.addWidget(self.btn_stamps)
        self.controls.addLayout(tool_actions, 1)
        actions = QHBoxLayout()
        self.btn_checkpoint = QPushButton("Сохранить черновик", clicked=self.checkpoint)
        self.btn_checkpoint.setToolTip("Записать изменения в локальную библиотеку черновиков")
        self.btn_export = QPushButton("Экспорт…", clicked=self.export)
        self.btn_export.setToolTip("Сохранить копию с правками из всех инструментов. " + RESULT_HINT)
        self.btn_export.setProperty("kind", "primary")
        for button in (self.btn_checkpoint, self.btn_export):
            button.setAutoDefault(False)
            actions.addWidget(button)
        self.controls.addLayout(actions)
        layout.addLayout(self.controls)
        self.setMinimumSize(max(actions.minimumSize().width(), tool_actions.minimumSize().width()) + 24, 210)
        self.scroll = QScrollArea(widgetResizable=True)
        layout.addWidget(self.scroll, 1)
        footer = QHBoxLayout()
        self.status = _Status()
        self.status.setTextFormat(Qt.PlainText)
        footer.addWidget(self.status, 1)
        self.close_button = QPushButton("В библиотеку" if isinstance(parent, DraftLibrary) else "Закрыть")
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self.reject)
        footer.addWidget(self.close_button)
        layout.addLayout(footer)
        host = parent.parentWidget() if isinstance(parent, DraftLibrary) and parent.parentWidget() else parent
        screen = self.screen() if host is None else host.screen()
        preferred = host.size() if host else QSize(900, 650)
        self.resize(preferred.boundedTo(screen.availableGeometry().size() - QSize(20, 56)))
        try:
            self._open_tool(self.draft.tool, self.draft.page)
        except Exception:
            self.lock.unlock()
            raise
        self.tools.currentIndexChanged.connect(self.switch)
        try:
            self.draft.prune((self.base,))
        except (PdfError, OSError) as exc:
            self.status.setText(f"Черновик открыт. Не удалось очистить прежние версии: {exc}")
        QShortcut(QKeySequence.Save, self, activated=self.checkpoint)
        QShortcut(QKeySequence("Ctrl+Shift+I"), self, activated=self.open_stamp_library)
        QShortcut(QKeySequence.Undo, self, activated=lambda: self.tab.undo_stack.undo())
        QShortcut(QKeySequence.Redo, self, activated=lambda: self.tab.undo_stack.redo())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "controls"):
            width = self.contentsRect().width() - 2 * self.layout().contentsMargins().left()
            needed = sum(self.controls.itemAt(i).minimumSize().width() for i in range(self.controls.count()))
            self.controls.setDirection(QBoxLayout.TopToBottom if width < needed + self.controls.spacing()
                                       else QBoxLayout.LeftToRight)

    def _open_tool(self, key, page):
        tab, path, signature = self._prepare_tool(key, page)
        self._install_tool(tab, key, path, signature)

    def _prepare_tool(self, key, page):
        from .tab_stamps import StampsTab

        path = self.draft.pdf
        classes = {"pages": PagesTab, "text": TextTab, "fragment": FragmentTab}
        tab = StampsTab(draft_mode=True) if key == "stamps" else classes[key](fixed_document=True)
        try:
            hidden = [tab.header, tab.btn_save]
            if key == "pages":
                tab.open(path)
                hidden.extend((tab.modes, tab.btn_text, tab.btn_extract, tab.split_box, tab.dz))
                tab.grid.setCurrentRow(min(page, tab.grid.count() - 1))
            elif key == "fragment":
                tab.check_fragment_export = self.draft.check_export
                tab.open_dst(path)
                hidden.extend((tab.dz_dst, tab.btn_review))
                tab.sp_dst.setValue(page + 1)
            else:
                tab.open(path, page)
                hidden.append(tab.dz)
            if getattr(tab, "dst" if key == "fragment" else "doc") is None:
                raise PdfError("Не удалось открыть страницу черновика.")
            for widget in hidden:
                widget.setEnabled(False)
                widget.hide()
            signature = self._state(tab, key, path)[0]
        except Exception:
            self._release_tab(tab)
            raise
        return tab, path, signature

    def _install_tool(self, tab, key, path, signature):
        self._release_tab()
        self.tab, self.key, self.base, self.signature = tab, key, path, signature
        with QSignalBlocker(self.tools):
            self.tools.setCurrentIndex(TOOLS.index(key))
        self.scroll.setWidget(tab)
        self.status.setText("Черновик сохраняется при смене инструмента и закрытии.")
        tab.undo_stack.indexChanged.connect(self._tab_changed)
        tab.destroyed.connect(lambda: DraftEditor._close_files(tab))

    def open_stamp_library(self):
        if self.stamp_picker is None:
            self.stamp_picker = StampPickerDialog(self, self._choose_stamp, action="Вставить в черновик")
        self.stamp_picker.open()

    def _choose_stamp(self, png, name):
        def place(tab):
            tab.choose_stamp(png, name, repeat=True)
            return True

        if not self._use_stamp_tool(place):
            raise PdfError("Не удалось сохранить текущие правки. Штамп можно выбрать повторно.")

    def open_stamp_sets(self):
        if self.key == "stamps":
            dialog = StampSetsDialog(self.tab, parent=self, start_page=self.tab.number + 1)
        else:
            if self.key == "pages":
                count, page = self.tab.grid.count(), self.tab.grid.currentRow()
            elif self.key == "fragment":
                count, page = len(self.tab.dst), self.tab.sp_dst.value() - 1
            else:
                count, page = len(self.tab.doc), self.tab.number
            dialog = StampSetsDialog(parent=self, page_count=count, start_page=page + 1)
        try:
            dialog.refresh()
            if dialog.exec() == QDialog.Accepted and dialog.selection is not None:
                contents, first_page = dialog.selection

                def place(tab):
                    tab.apply_stamp_set(contents, first_page)
                    return True

                self._use_stamp_tool(place)
        except (OSError, PdfError) as exc:
            error(self, str(exc))
        finally:
            dialog.deleteLater()

    def _use_stamp_tool(self, select):
        if self.key == "stamps":
            return select(self.tab)
        if not self.checkpoint():
            return False
        tab, path, signature = self._prepare_tool("stamps", self.draft.page)
        try:
            if not select(tab):
                return False
            self._install_tool(tab, "stamps", path, signature)
        finally:
            if self.tab is not tab:
                self._release_tab(tab)
        self.checkpoint()
        return True

    @Slot(int)
    def _tab_changed(self, _index):
        if self.tab is not None and self.sender() is self.tab.undo_stack:
            self.status.setText("Правки в черновике")

    @staticmethod
    def _close_files(tab):
        loader = getattr(tab, "loader", None)
        if loader is not None:
            loader.stop()
            tab.loader = None
        for attr in ("doc", "src", "dst"):
            doc = getattr(tab, attr, None)
            if doc is not None:
                if not doc.is_closed:
                    doc.close()
                setattr(tab, attr, None)

    def _release_tab(self, tab=None):
        if tab is None:
            if self.tab is None:
                return
            self.removeEventFilter(self.tab)
            self.tab = None
            tab = self.scroll.takeWidget()
            tab.undo_stack.indexChanged.disconnect(self._tab_changed)
        tab.hide()
        for dialog in tab.findChildren(QDialog):
            dialog.reject()
        for timer_name in ("_timer", "thumb_timer"):
            timer = getattr(tab, timer_name, None)
            if timer:
                timer.stop()
        if hasattr(tab, "close_document"):
            tab.close_document()
        self._close_files(tab)
        tab.deleteLater()

    def _state(self, tab=None, key=None, base=None):
        tab = self.tab if tab is None else tab
        key = self.key if key is None else key
        base = self.base if base is None else base
        if key == "pages":
            order, rotations = tab.state()
            if not order:
                raise PdfError("В черновике должна остаться хотя бы одна страница.")
            def render(out, progress):
                pages.rebuild(base, order, rotations, out, progress)
            return (order, rotations), max(0, tab.grid.currentRow()), render, ()
        if key == "text":
            edits, layout, stamp = tuple(tab.edits), tab.page_layout, tab.stamp
            def render(out, progress):
                textedit.save(base, out, edits, stamp, layout, progress)
            return (edits, layout), tab.number, render, ()
        if key == "stamps":
            placements = tuple(tab.placements)
            def render(out, progress):
                stamps.apply_stamps(base, out, placements, progress=progress)
            return placements, tab.number, render, ()
        placements = tab.all_placements()
        def render(out, progress):
            fragment.apply(base, placements, out, progress=progress).close()
        # После замены донора рамки и путь могут совпасть, а содержимое оттиска — уже другое.
        signature = tuple((p, p.png()) for p in placements)
        return signature, tab.sp_dst.value() - 1, render, tuple(opened_from(p.src_path) for p in placements)

    def checkpoint(self, *, for_export=False):
        try:
            if self._pending_sync is not None:
                published, signature = self._pending_sync
                published.confirm()
                self.draft, self.signature = published, signature
                self._pending_sync = None
            state, page, render, sources = self._state()
            if for_export and self.key == "fragment" and not state and self.tab._cur_empty():
                raise PdfError("В выделенной области нет видимого фрагмента. Измените рамку "
                               "или выберите другой режим вырезания перед экспортом.")
            if state == self.signature:
                self.draft = self.draft.checkpoint(self.key, page)
            else:
                with progress_window(self, "Сохраняем черновик…") as job:
                    def write(progress):
                        return self.draft.checkpoint(self.key, page, lambda out: render(out, progress), sources)
                    self.draft = job.run(write)
                self.signature = state
            self.draft.prune((self.base,))
            if self.key == "fragment":
                self.tab.check_fragment_export = self.draft.check_export
            self.tab.mark_saved()
            if self.key == "stamps" and self.tab.has_pending:
                self.status.setText("Черновик сохранён. Нажмите «Поставить», чтобы добавить штамп из предпросмотра.")
            else:
                self.status.setText("Черновик сохранён на этом компьютере")
            return True
        except DraftSyncError as exc:
            self._pending_sync = (exc.draft, state)
            self.status.setText("Диск не подтвердил сохранение. Можно повторить.")
            error(self, str(exc))
            return False
        except Cancelled:
            self.status.setText("Сохранение отменено. Правки остались в открытом окне.")
            return False
        except Exception as exc:
            error(self, str(exc))
            return False

    def switch(self, index):
        old = TOOLS.index(self.key)
        if self.checkpoint():
            try:
                self._open_tool(TOOLS[index], self.draft.page)
            except Exception as exc:
                error(self, str(exc))
            else:
                # Инструмент и страница для следующего запуска меняются лишь после успешного открытия.
                self.checkpoint()
                return
        with QSignalBlocker(self.tools):
            self.tools.setCurrentIndex(old)

    def export(self):
        if self.key == "stamps" and self.tab.has_pending:
            error(self, "На странице виден предпросмотр штампа. Нажмите «Поставить» "
                        "или снимите предпросмотр перед экспортом.")
            return
        out = ask_save(self, safe_output_path(self.draft.original, "готово"), RESULT_FILTER)
        if out and self.checkpoint(for_export=True):
            try:
                if self.key == "fragment":
                    check_output_path(out, self.tab.export_inputs())
                with progress_window(self, "Экспортируем документ…") as job:
                    job.run(self.draft.export, out)
                self.status.setText(f"Сохранён файл {out}")
            except Cancelled:
                self.status.setText("Экспорт отменён. Черновик сохранён.")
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
        self.root = Path(root) if root is not None else Path(QStandardPaths.writableLocation(
            QStandardPaths.GenericDataLocation)) / "PdfTool" / "drafts"
        self.setWindowTitle("Локальные черновики")
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SetNoConstraint)
        self.list = QListWidget()
        self.list.setAccessibleName("Сохранённые черновики")
        self.list.setResizeMode(QListView.Adjust)
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.empty = QLabel("Пока нет черновиков. Нажмите «Создать из файла…», чтобы начать работу "
                            "с локальной копией документа.")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.list)
        self.stack.addWidget(self.empty)
        layout.addWidget(self.stack, 1)
        self.detail = _Status()
        self.detail.setTextFormat(Qt.PlainText)
        layout.addWidget(self.detail)
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        layout.addWidget(self.warning)
        self.buttons = QHBoxLayout()
        primary = QHBoxLayout()
        self.new_button = QPushButton("Создать из файла…", clicked=self.create)
        primary.addWidget(self.new_button)
        self.resume = QPushButton("Продолжить")
        self.resume.setProperty("kind", "primary")
        self.resume.clicked.connect(self.open_selected)
        primary.addWidget(self.resume)
        self.buttons.addLayout(primary)
        secondary = QHBoxLayout()
        secondary.addStretch()
        self.remove = QPushButton("Удалить…", clicked=self.delete_selected)
        secondary.addWidget(self.remove)
        self.close_button = QPushButton("Закрыть", clicked=self.reject)
        secondary.addWidget(self.close_button)
        self.buttons.addLayout(secondary)
        self.list.currentRowChanged.connect(self._selection)
        self.list.itemDoubleClicked.connect(self.open_selected)
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QShortcut(QKeySequence(key), self.list, context=Qt.WidgetShortcut, activated=self.open_selected)
        layout.addLayout(self.buttons)
        self.setMinimumSize(max(primary.minimumSize().width(), secondary.minimumSize().width()) + 24, 210)
        available = (parent.screen() if parent is not None else self.screen()).availableGeometry().size()
        self.resize(QSize(580, 360).boundedTo(available - QSize(20, 56)))
        self.reload()
        (self.list if self.list.count() else self.new_button).setFocus()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "buttons"):
            width = event.size().width() - 2 * self.layout().contentsMargins().left()
            needed = sum(self.buttons.itemAt(i).minimumSize().width() for i in range(self.buttons.count()))
            self.buttons.setDirection(QBoxLayout.TopToBottom if width < needed + self.buttons.spacing()
                                      else QBoxLayout.LeftToRight)

    def _selection(self, row):
        item = self.list.item(row) if row >= 0 else None
        self.resume.setEnabled(item is not None)
        self.remove.setEnabled(item is not None)
        self.detail.setVisible(item is not None)
        self.detail.setText(item.data(Qt.UserRole + 1) if item else "")

    def reload(self, preferred=None):
        old_row = self.list.currentRow()
        item = self.list.currentItem()
        selected = str(preferred) if preferred is not None else (item.data(Qt.UserRole) if item else "")
        drafts = []
        skipped = 0
        try:
            for folder in self.root.iterdir():
                if folder.is_symlink() or not folder.is_dir():
                    continue
                try:
                    stamp = (folder / "draft.json").stat().st_mtime
                    modified = datetime.fromtimestamp(stamp).strftime("%d.%m.%Y %H:%M")
                    drafts.append((stamp, Draft.load(folder), modified))
                except FileNotFoundError:
                    continue
                except (OSError, PdfError, ValueError, OverflowError):
                    skipped += 1
        except FileNotFoundError:
            pass
        except OSError as exc:
            self.warning.setText(f"Не удалось прочитать папку черновиков: {exc.strerror or exc}")
            self.warning.show()
            self.empty.setText("Папка черновиков недоступна.")
            self.stack.setCurrentWidget(self.list if self.list.count() else self.empty)
            self._selection(old_row)
            return
        drafts.sort(key=lambda entry: (-entry[0], str(entry[1].folder)))
        row = min(max(old_row, 0), len(drafts) - 1)
        with QSignalBlocker(self.list):
            self.list.clear()
            for i, (_, draft, modified) in enumerate(drafts):
                item = QListWidgetItem(Path(draft.original).name)
                item.setSizeHint(QSize(1, self.list.fontMetrics().height() + 12))
                item.setData(Qt.UserRole, str(draft.folder))
                detail = f"Изменён {modified} · {LABELS[TOOLS.index(draft.tool)]} · стр. {draft.page + 1}"
                item.setData(Qt.UserRole + 1, detail)
                item.setToolTip(f"{draft.original}\n{detail}")
                self.list.addItem(item)
                if str(draft.folder) == selected:
                    row = i
            self.list.setCurrentRow(row)
        self.empty.setText("Нет доступных черновиков." if skipped else
                           "Пока нет черновиков. Нажмите «Создать из файла…», чтобы начать работу "
                           "с локальной копией документа.")
        self.warning.setText(f"Не удалось прочитать черновиков: {skipped}." if skipped else "")
        self.warning.setVisible(bool(skipped))
        self.stack.setCurrentWidget(self.list if drafts else self.empty)
        self._selection(row)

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
        try:
            dialog = DraftEditor(self, draft)
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
        finally:
            self.reload(draft.folder)

    def open_selected(self, *_):
        item = self.list.currentItem()
        if item:
            try:
                self.edit(Draft.load(Path(item.data(Qt.UserRole))))
            except Exception as exc:
                error(self, str(exc))
                self.reload()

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
            draft = Draft.load(folder)
            answer = QMessageBox.question(self, "Удалить локальный черновик?",
                                          f"Удалить локальную копию «{Path(draft.original).name}»?",
                                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
            draft.delete()
        except (PdfError, OSError) as exc:
            error(self, str(exc))
        finally:
            lock.unlock()
        if not (folder / "draft.json").exists():
            try:
                folder.rmdir()
            except OSError:
                pass
        self.reload()
