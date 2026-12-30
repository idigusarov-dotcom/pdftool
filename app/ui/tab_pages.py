"""Вкладка «Страницы»: объединение, разделение, поворот, удаление, порядок."""
from __future__ import annotations

import os
import tempfile

from PySide6.QtCore import QEvent, QItemSelectionModel, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QKeySequence, QPixmap, QShortcut, QTransform
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QTabBar, QVBoxLayout, QWidget)

from ..core import pages
from ..core.intake import OPEN_FILTER, file_label, opened_from
from ..core.logsetup import log
from ..core.pdfutil import Cancelled, safe_output_path
from .infra import UndoMixin, last_dir, remember_dir
from . import stamp_output
from .preview import open_preview
from .thumbs import ThumbLoader, page_pixmap, placeholder_icon, visible_rows
from .chrome import Collapsible, DropZone, FileStartPanel, ScreenHeader
from .widgets import open_document, open_folder, ask_open_pdf, ask_save, big_button, error, info, progress_window


class PagesTab(QWidget, UndoMixin):
    edit_text = Signal(str, int, object)

    def __init__(self, *, fixed_document=False):
        super().__init__()
        self.fixed_document = fixed_document
        self.init_undo()
        self.loader = None
        self._pix: dict[int, QPixmap] = {}
        self._placeholder = placeholder_icon(110, 150)
        self.doc = None
        self.path = ""
        self._foreign = {}          # id → (pdf path, page, caption)
        self._foreign_docs = {}
        self._next_foreign = 1_000_000
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 18, 24, 16)
        outer.setSpacing(12)
        self.header = ScreenHeader("Страницы", "Поворачивайте и переставляйте страницы, извлекайте листы или объединяйте документы. "
                                   "Word, Excel, PowerPoint и картинки открываются как PDF.",
                                   ["Откройте файл", "Внесите изменения", "Сохраните результат"])
        outer.addWidget(self.header)
        self.modes = QTabBar()
        self.modes.setExpanding(False)
        self.modes.setDrawBase(False)
        self.modes.setAccessibleName("Работа со страницами")
        self.modes.addTab("Один PDF")
        self.modes.addTab("Объединить файлы")
        outer.addWidget(self.modes, 0, Qt.AlignLeft)
        workspace = QVBoxLayout()
        outer.addLayout(workspace, 1)
        self.start_one = FileStartPanel("Откройте документ", "Перетащите PDF, Word, Excel, презентацию или картинку",
                                        "Выбрать файл…", self.open)
        self.start_one.files.connect(self.accept_files)
        workspace.addWidget(self.start_one)
        self.start_merge = FileStartPanel("Объедините документы",
                                          "Перетащите сюда PDF, Word, Excel или презентации",
                                          "Выбрать файлы…", self.add_files)
        self.start_merge.files.connect(self.add_files)
        workspace.addWidget(self.start_merge)
        self._baseline = {"pages": [], "merge": []}
        self._changed = {"pages": False, "merge": False}
        self._exported = set()

        # --- объединение ---
        g = QGroupBox("Объединить несколько PDF")
        v = QVBoxLayout(g)
        self.dz_merge = DropZone("Файлы для объединения", "Перетащите сюда несколько файлов или нажмите",
                                 icon_name="files")
        self.dz_merge.clicked.connect(self.add_files)
        self.dz_merge.files.connect(self.add_files)
        v.addWidget(self.dz_merge)
        hint = QLabel("Порядок файлов меняйте перетаскиванием в списке.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.merge_list = QListWidget()
        self.merge_list.setDragDropMode(QAbstractItemView.InternalMove)
        self.merge_list.setObjectName("MergeFiles")
        self.merge_list.setTextElideMode(Qt.ElideMiddle)
        self.merge_list.model().rowsMoved.connect(lambda *_: self.commit("порядок файлов"))
        v.addWidget(self.merge_list, 1)
        row = QHBoxLayout()
        row.addWidget(big_button("➕ Добавить…", self.add_files))
        self.btn_remove_file = big_button("➖ Убрать", self.remove_file)
        row.addWidget(self.btn_remove_file)
        v.addLayout(row)
        self.btn_merge = big_button("Объединить и сохранить…", self.do_merge, primary=True, icon_name="combine",
                                    tip="Склеить файлы списка в один новый PDF")
        v.addWidget(self.btn_merge)
        self.card_merge = g
        workspace.addWidget(g)

        # --- редактор страниц ---
        g2 = QGroupBox("Страницы одного PDF")
        v2 = QVBoxLayout(g2)
        top = QHBoxLayout()
        self.dz = DropZone("Документ для правки", "Перетащите сюда файл или нажмите")
        self.dz.clicked.connect(self.open)
        self.dz.files.connect(self.accept_files)
        top.addWidget(self.dz, 1)
        v2.addLayout(top)
        hint2 = QLabel("Двойной щелчок — просмотр. Shift — диапазон, Ctrl — отдельные страницы.")
        hint2.setObjectName("Muted")
        hint2.setWordWrap(True)
        v2.addWidget(hint2)
        self.grid = QListWidget()
        self.grid.setObjectName("PageThumbnails")
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(110, 150))
        self.grid.setGridSize(QSize(130, 185))
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setMovement(QListWidget.Snap)
        self.grid.setDragDropMode(QAbstractItemView.InternalMove)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.model().rowsMoved.connect(lambda *_: self.commit("порядок страниц"))
        self.grid.verticalScrollBar().valueChanged.connect(self.request_thumbs)
        self.grid.viewport().installEventFilter(self)
        v2.addWidget(self.grid, 1)
        selection = QHBoxLayout()
        self.selection_count = QLabel()
        self.selection_count.setObjectName("Muted")
        selection.addWidget(self.selection_count, 1)
        self.btn_preview = big_button("Просмотр", lambda: self.preview(), icon_name="eye",
                                      tip="Открыть страницу крупно (Enter или двойной щелчок)")
        self.btn_extract = big_button("Извлечь…", lambda: self.save(selected_only=True), icon_name="download",
                                      tip="Сохранить выделенные страницы в один PDF с текущими поворотами")
        self.btn_text = big_button("Изменить текст", self.open_text, icon_name="pencil",
                                   tip="Редактировать текст с текущим порядком и поворотами страниц")
        selection.addWidget(self.btn_text)
        selection.addWidget(self.btn_preview)
        selection.addWidget(self.btn_extract)
        v2.addLayout(selection)
        self.grid.itemDoubleClicked.connect(lambda item: self.preview(self.grid.row(item)))
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QShortcut(QKeySequence(key), self.grid, context=Qt.WidgetShortcut, activated=self.preview)
        ops = QHBoxLayout()
        self.btn_rot = big_button("Вправо", lambda: self.rotate(90), icon_name="rotate-cw",
                                  tip="Повернуть выделенные страницы по часовой стрелке")
        ops.addWidget(self.btn_rot)
        self.btn_left = big_button("Влево", lambda: self.rotate(-90), icon_name="rotate-ccw",
                                   tip="Повернуть выделенные страницы против часовой стрелки")
        ops.addWidget(self.btn_left)
        self.btn_del = big_button("Удалить", self.delete, icon_name="trash-2",
                                  tip="Удалить выделенные страницы (в новом файле)")
        ops.addWidget(self.btn_del)
        self.btn_insert = big_button("Вставить из файла…", self.insert_from_file, icon_name="file-plus",
                                     tip="Добавить выбранные страницы другого PDF, Word, Excel или картинки")
        ops.addWidget(self.btn_insert)
        ops.addStretch()
        self.btn_save = big_button("Сохранить PDF…", self.save, primary=True, icon_name="save",
                                   tip="Сохранить изменённые страницы в новый файл. Исходный не меняется")
        ops.addWidget(self.btn_save)
        v2.addLayout(ops)
        sp = QHBoxLayout()
        sp.addWidget(QLabel("Части:"))
        self.ed_ranges = QLineEdit()
        self.ed_ranges.setPlaceholderText("например 1-3, 4-6, 7")
        sp.addWidget(self.ed_ranges)
        self.ed_ranges.setToolTip("Номера страниц для каждой части через запятую")
        self.btn_split = big_button("✂ По диапазонам…", self.split_ranges)
        sp.addWidget(self.btn_split)
        self.btn_split_every = big_button("Каждая отдельно…", self.split_every, icon_name="scissors",
                                          tip="Сохранить каждую страницу отдельно, с текущим порядком и поворотами")
        sp.addWidget(self.btn_split_every)
        # Разделение нужно редко — свёрнуто, чтобы после открытия файла было меньше кнопок.
        self.split_box = Collapsible("Разделить файл на части")
        self.split_box.add(sp)
        v2.addWidget(self.split_box)
        self.card_pages = g2
        workspace.addWidget(g2)
        self.modes.currentChanged.connect(self.update_workspace)
        for widget, remove in ((self.grid, self.delete), (self.merge_list, self.remove_file)):
            for key in (Qt.Key_Delete, Qt.Key_Backspace):
                QShortcut(QKeySequence(key), widget, context=Qt.WidgetShortcut, activated=remove)
        self.grid.itemSelectionChanged.connect(self._update_page_actions)
        self.merge_list.itemSelectionChanged.connect(self._update_merge_actions)
        self.ed_ranges.textChanged.connect(self._update_split_action)
        self._update_page_actions()
        self._update_merge_actions()
        self.reset_undo()
        self.undo_stack.indexChanged.connect(self.sync_saved_state)
        self.header.state_changed.connect(self._update_merge_actions)

    def update_workspace(self):
        if self.modes.currentIndex() == 1:
            panel = self.card_merge if self.merge_list.count() else self.start_merge
        else:
            panel = self.card_pages if self.doc is not None else self.start_one
        for candidate in (self.start_one, self.start_merge, self.card_pages, self.card_merge):
            candidate.setVisible(candidate is panel)
        self.header.steps.set_done(self.step_index())

    def open_text(self):
        item = self.grid.currentItem() or self.grid.item(0)
        if item is not None:
            order, rotations = self.state()
            layout = tuple((i, rotations[i]) for i in order)
            if order == list(range(len(self.doc))) and not any(rotations.values()):
                layout = None
            self.edit_text.emit(self.path, self.grid.row(item), layout)

    def _update_split_action(self):
        self.btn_split.setEnabled(self.doc is not None and bool(self.ed_ranges.text().strip()))

    def _update_page_actions(self):
        total = self.grid.count()
        selected = len(self.grid.selectedIndexes())
        self.selection_count.setText(f"Выбрано {selected} из {total}" if total else "Страниц нет")
        self.btn_save.setEnabled(total > 0)
        self.btn_preview.setEnabled(total > 0)
        self.btn_text.setEnabled(total > 0)
        for button in (self.btn_rot, self.btn_left, self.btn_del, self.btn_extract):
            button.setEnabled(selected > 0)
        self.btn_insert.setEnabled(self.doc is not None)
        self.ed_ranges.setEnabled(self.doc is not None)
        self.btn_split_every.setEnabled(self.doc is not None)
        self._update_split_action()

    def _update_merge_actions(self):
        count = self.merge_list.count()
        single = count == 1 and stamp_output.has_stamp_output(self, "merge")
        label = "Объединить и сохранить…"
        if single:
            label = "Сохранить PDF со штампами…" if stamp_output.count_for_screen(self, "merge") else "Сохранить PDF без штампов…"
        self.btn_merge.setText(label)
        self.btn_merge.setEnabled(count >= 2 or single)
        self.btn_remove_file.setEnabled(bool(self.merge_list.selectedItems()))
        self.update_workspace()

    # ---------- шаги, подсказка, перетаскивание ----------
    def sync_saved_state(self):
        state = self.get_state()
        for key in self._baseline:
            self._changed[key] = state[key] != self._baseline[key] or stamp_output.is_dirty(self, key)
        if any(self._changed.values()):
            if self.undo_stack.isClean():
                self.undo_stack.resetClean()
        elif not self.undo_stack.isClean():
            self.mark_saved()

    def saved_work(self, key):
        stamp_output.mark_saved(self, key)
        self._baseline[key] = self.get_state()[key]
        self._exported.add(key)
        self.sync_saved_state()
        if key == "merge":
            self._update_merge_actions()

    def step_index(self) -> int:
        if (self.modes.currentIndex() == 1 and not self.merge_list.count()
                or self.modes.currentIndex() == 0 and self.doc is None):
            return 0
        key = "merge" if self.modes.currentIndex() else "pages"
        if self._changed[key]:
            return 2
        return 3 if key in self._exported else 1

    def accept_files(self, paths: list[str]):
        if self.fixed_document:
            return
        if len(paths) > 1:
            self.add_files(paths)
        else:
            self.open(paths[0])

    def tour_steps(self):
        from .tour import Step
        return [
            Step(None, "Страницы", "Здесь меняют страницы одного PDF или собирают несколько PDF в один. "
                 "Исходные файлы не меняются."),
            Step(self.modes, "Что делаем", "«Один PDF» — повернуть, удалить, переставить или разделить страницы. "
                 "«Объединить файлы» — собрать несколько PDF в один. Работа в другом режиме сохраняется."),
            Step(self.start_one.button, "Открыть документ", "Выберите файл или перетащите его в окно. "
                 "Не-PDF программа сначала переводит в PDF."),
            Step(self.start_merge.button, "Добавить документы", "Выберите несколько файлов для объединения."),
            Step(self.merge_list, "Порядок файлов", "Файлы склеятся сверху вниз, порядок меняется перетаскиванием. "
                 "Затем нажмите «Объединить и сохранить»."),
            Step(self.dz, "Правка одного PDF", "Откройте файл, страницы которого нужно изменить."),
            Step(self.grid, "Страницы", "Щёлкните страницу, чтобы выделить (Ctrl — несколько). "
                 "Перетащите, чтобы поменять порядок."),
            Step(self.btn_rot, "Действия со страницами", "Повернуть, удалить или извлечь выделенные страницы. "
                 "«Изменить текст» откроет страницу в текстовом редакторе."),
            Step(self.ed_ranges, "Разделить файл", "Впишите части, например «1-3, 4-6», и нажмите «По диапазонам». "
                 "Или «Каждая отдельно» — каждая страница станет отдельным файлом.",
                 prepare=lambda: self.split_box.set_expanded(True)),
            Step(self.btn_save, "Сохраните", "Новый PDF со всеми изменениями. Ctrl + Z отменяет последнее действие."),
        ]

    # --- объединение ---
    def add_files(self, paths=None):
        if self.fixed_document:
            return
        if not paths:
            paths, _ = QFileDialog.getOpenFileNames(self, "Файлы для объединения", last_dir(), OPEN_FILTER)
            if paths:
                remember_dir(paths[0])
        added = 0
        for p in paths or []:
            pdf_path, doc = open_document(self, p)   # пароль, битый, пустой — сразу понятное сообщение
            if doc is None:
                continue
            self._add_merge_item(pdf_path, doc.source_stamp, len(doc))
            doc.close()
            added += 1
        if added:
            self.modes.setCurrentIndex(1)
            self._update_merge_actions()
            self.commit("добавить файлы")

    def _add_merge_item(self, p, stamp, count):
        it = QListWidgetItem(file_label(p))
        it.setData(Qt.UserRole, p)
        it.setData(Qt.UserRole + 1, (stamp, count))
        it.setToolTip(opened_from(p))
        self.merge_list.addItem(it)

    def remove_file(self):
        for it in self.merge_list.selectedItems():
            self.merge_list.takeItem(self.merge_list.row(it))
        self._update_merge_actions()
        self.commit("убрать файл")

    # ---------- Ctrl+Z ----------
    def merge_sources(self):
        result = []
        for i in range(self.merge_list.count()):
            item = self.merge_list.item(i)
            stamp, count = item.data(Qt.UserRole + 1)
            result.append((item.data(Qt.UserRole), stamp, count))
        return result

    def get_state(self):
        merge = self.merge_sources()
        pg = [(self.grid.item(i).data(Qt.UserRole), self.grid.item(i).data(Qt.UserRole + 1))
              for i in range(self.grid.count())]
        return dict(merge=merge, pages=pg)

    def set_state(self, st):
        current = self.get_state()
        if current["pages"] != st["pages"]:
            self.modes.setCurrentIndex(0)
        elif current["merge"] != st["merge"]:
            self.modes.setCurrentIndex(1)
        self.merge_list.clear()
        for path, stamp, count in st["merge"]:
            self._add_merge_item(path, stamp, count)
        self._update_merge_actions()
        selected = {item.data(Qt.UserRole) for item in self.grid.selectedItems()}
        current = self.grid.currentItem()
        current_id = current.data(Qt.UserRole) if current is not None else None
        with QSignalBlocker(self.grid):
            self.grid.clear()
            for i, rot in st["pages"]:
                item = self._add_page_item(i, rot)
                if i in selected:
                    item.setSelected(True)
                if i == current_id:
                    self.grid.setCurrentItem(item, QItemSelectionModel.NoUpdate)
        self._update_page_actions()
        QTimer.singleShot(0, self, self.request_thumbs)

    def _icon(self, i, rot):
        pm = self._pix.get(i)
        if pm is None:
            return self._placeholder
        pixmap = pm.transformed(QTransform().rotate(rot)) if rot else pm
        icon = QIcon(pixmap)
        icon.addPixmap(pixmap, QIcon.Selected)
        return icon

    def _add_page_item(self, i, rot=0):
        if i in self._foreign:
            caption = self._foreign[i][2]
        else:
            caption = f"стр. {i + 1}"
        it = QListWidgetItem(self._icon(i, rot), caption)
        it.setData(Qt.UserRole, i)
        it.setData(Qt.UserRole + 1, rot)
        it.setSizeHint(self.grid.gridSize() - QSize(6, 6))
        self.grid.addItem(it)
        return it

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Show, QEvent.Resize) and obj is self.grid.viewport():
            QTimer.singleShot(0, self, self.request_thumbs)
        return super().eventFilter(obj, event)

    def request_thumbs(self, *_):
        if self.loader and self.grid.count():
            self.loader.request([i for r in visible_rows(self.grid)
                                 if (i := self.grid.item(r).data(Qt.UserRole)) not in self._foreign])

    def thumb_ready(self, path, i, img):
        if path != self.path:
            return
        self._pix[i] = QPixmap.fromImage(img)
        for r in range(self.grid.count()):
            it = self.grid.item(r)
            if it.data(Qt.UserRole) == i:
                it.setIcon(self._icon(i, it.data(Qt.UserRole + 1)))

    def do_merge(self, out: str = ""):
        paths = [self.merge_list.item(i).data(Qt.UserRole) for i in range(self.merge_list.count())]
        single = len(paths) == 1 and stamp_output.has_stamp_output(self, "merge")
        if len(paths) < 2 and not single:
            return error(self, "Добавьте хотя бы два файла.")
        suffix = stamp_output.stamp_suffix(self, "merge") if single else "объединённый"
        out = out or ask_save(self, safe_output_path(paths[0], suffix))
        if out:
            try:
                with progress_window(self, "Сохраняю PDF…" if single else "Объединяю файлы…") as prog:
                    if single:
                        stamp_output.write(self, out, source=paths[0], mode="merge", run=prog.run)
                        n = self.merge_sources()[0][2]
                    else:
                        n = stamp_output.write(self, out, lambda path: prog.run(pages.merge, paths, path),
                                               inputs=paths, mode="merge", run=prog.run)
                self.saved_work("merge")
                info(self, f"Сохранён {os.path.basename(out)}, страниц: {n}.",
                     action=("Открыть папку", lambda: open_folder(out)))
            except Cancelled:
                info(self, "Отменено — новый файл не создан.")
            except Exception as e:  # noqa: BLE001
                log.exception("Страницы")
                error(self, str(e))

    # --- страницы ---
    def confirm_replacement(self):
        if not self._changed["pages"]:
            return True
        box = QMessageBox(QMessageBox.Question, "Открыть другой PDF?",
                          f"Сохранить изменения страниц в «{file_label(self.path)}»?",
                          QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, self)
        box.button(QMessageBox.Save).setText("Сохранить копию…")
        box.button(QMessageBox.Discard).setText("Пропустить")
        box.button(QMessageBox.Cancel).setText("Отмена")
        box.setDefaultButton(QMessageBox.Save)
        answer = box.exec()
        if answer == QMessageBox.Save:
            self.save()
            return not self._changed["pages"]
        return answer == QMessageBox.Discard

    def open(self, path: str = ""):
        if self.fixed_document and self.doc is not None:
            return
        path = path or ask_open_pdf(self)
        if not path:
            return
        path, doc = open_document(self, path)
        if doc is None:
            return
        if not self.confirm_replacement():
            doc.close()
            return
        if self.doc is not None:
            self.doc.close()
        self._close_foreign()
        stamp_output.reset(self, "pages")
        self.path, self.doc = path, doc
        self.modes.setCurrentIndex(0)
        self.update_workspace()
        self._exported.discard("pages")
        self.dz.set_loaded(f"{file_label(path)} · {len(self.doc)} стр.")
        self.grid.clear()
        self._pix = {}
        if self.loader:
            self.loader.stop()
        self.loader = ThumbLoader(path, 25)
        self.loader.ready.connect(self.thumb_ready)
        for i in range(len(self.doc)):
            self._add_page_item(i)
        self._update_page_actions()
        QTimer.singleShot(0, self, self.request_thumbs)
        self._baseline["pages"] = self.get_state()["pages"]
        self.reset_undo()
        self.sync_saved_state()

    def rotate(self, deg):
        for it in self.grid.selectedItems():
            rot = (it.data(Qt.UserRole + 1) + deg) % 360
            it.setData(Qt.UserRole + 1, rot)
            it.setIcon(self._icon(it.data(Qt.UserRole), rot))
        self.commit("поворот")

    def delete(self):
        with QSignalBlocker(self.grid):
            for it in self.grid.selectedItems():
                self.grid.takeItem(self.grid.row(it))
        self._update_page_actions()
        self.commit("удаление")

    def state(self):
        items = [self.grid.item(i) for i in range(self.grid.count())]
        return [it.data(Qt.UserRole) for it in items], {it.data(Qt.UserRole): it.data(Qt.UserRole + 1) for it in items}

    def _close_foreign(self):
        for doc in self._foreign_docs.values():
            try:
                doc.close()
            except Exception:  # noqa: BLE001
                pass
        self._foreign, self._foreign_docs, self._next_foreign = {}, {}, 1_000_000

    def _page_source(self, page_id):
        if page_id in self._foreign:
            path, index, _caption = self._foreign[page_id]
            return path, index
        return self.path, page_id

    def insert_from_file(self):
        if self.doc is None:
            return error(self, "Сначала откройте документ.")
        path = ask_open_pdf(self, "Файл, из которого взять страницы")
        if not path:
            return
        path, doc = open_document(self, path)
        if doc is None:
            return
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QListWidget, QListWidgetItem, QVBoxLayout
        dlg = QDialog(self)
        dlg.setWindowTitle("Какие страницы вставить")
        dlg.resize(420, 480)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("Отметьте страницы. Они встанут после выделенной или в конец списка."))
        listing = QListWidget()
        listing.setSelectionMode(QAbstractItemView.ExtendedSelection)
        for i in range(len(doc)):
            item = QListWidgetItem(f"стр. {i + 1}")
            item.setData(Qt.UserRole, i)
            item.setSelected(True)
            listing.addItem(item)
        lay.addWidget(listing, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Вставить")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        if dlg.exec() != QDialog.Accepted:
            doc.close()
            return
        chosen = sorted(item.data(Qt.UserRole) for item in listing.selectedItems())
        if not chosen:
            doc.close()
            return error(self, "Выберите хотя бы одну страницу.")
        self._foreign_docs[path] = doc
        insert_at = self.grid.currentRow() + 1 if self.grid.currentRow() >= 0 else self.grid.count()
        for offset, index in enumerate(chosen):
            page_id = self._next_foreign
            self._next_foreign += 1
            caption = f"{file_label(path)} · {index + 1}"
            self._foreign[page_id] = (path, index, caption)
            self._pix[page_id] = page_pixmap(doc, index, 25)
            item = self._add_page_item(page_id)
            self.grid.takeItem(self.grid.row(item))
            self.grid.insertItem(insert_at + offset, item)
        self._update_page_actions()
        self.commit("вставить страницы")

    def preview(self, row=None):
        if not self.grid.count():
            return
        doc = self.doc
        order, rotations = self.state()
        name = file_label(self.path)

        def render(index):
            original = order[index]
            src_path, src_page = self._page_source(original)
            src_doc = self._foreign_docs.get(src_path, doc) if original in self._foreign else doc
            pixmap = page_pixmap(src_doc, src_page, dpi=130)
            rotation = rotations[original]
            if rotation:
                pixmap = pixmap.transformed(QTransform().rotate(rotation))
            label = self._foreign[original][2] if original in self._foreign else f"исходная страница {original + 1}"
            return pixmap, f"{name} · {label}"

        start = max(0, self.grid.currentRow()) if row is None else row
        layout = tuple((page, rotations[page]) for page in order)
        open_preview(self, "Просмотр страниц", "PagesPreview", "Страница", len(order), render, start,
                     stamp_page_offset=0, stamp_layout=layout)

    def save(self, out: str = "", *, selected_only: bool = False):
        if not self.doc:
            return error(self, "Сначала откройте документ.")
        order, rot = self.state()
        selected_pages = None
        if selected_only:
            selected = {item.data(Qt.UserRole) for item in self.grid.selectedItems()}
            selected_pages = [i for i, original in enumerate(order) if original in selected]
            order = [i for i in order if i in selected]
            if not order:
                return error(self, "Выберите страницы для извлечения.")
        if not order:
            return error(self, "Не осталось ни одной страницы.")
        out = out or ask_save(self, safe_output_path(self.path, "выделенные" if selected_only else "изменён"))
        if out:
            try:
                with progress_window(self, "Сохраняю страницы…") as prog:
                    if any(i in self._foreign for i in order):
                        specs = [(*self._page_source(i), rot.get(i, 0)) for i in order]
                        n = stamp_output.write(self, out, lambda path: prog.run(pages.assemble, specs, path),
                                               inputs=tuple(dict.fromkeys(p for p, *_ in specs)),
                                               mode="pages", selected_pages=selected_pages, run=prog.run)
                    else:
                        n = stamp_output.write(self, out, lambda path: prog.run(pages.rebuild, self.path, order, rot, path),
                                               inputs=(self.path,), mode="pages", selected_pages=selected_pages, run=prog.run)
                if not selected_only:
                    self.saved_work("pages")
                info(self, f"Готово! Сохранено страниц: {n}. Файл: {os.path.basename(out)}",
                     action=("Открыть папку", lambda: open_folder(out)))
            except Cancelled:
                info(self, "Отменено — новый файл не создан.")
            except Exception as e:  # noqa: BLE001
                log.exception("Страницы")
                error(self, str(e))

    def _out_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Папка для файлов", os.path.dirname(self.path))
        remember_dir(d)
        return d

    def _split_current(self, groups, out_dir: str, title: str):
        """groups — номера в текущем списке (после удаления и перестановки), не в исходном файле."""
        order, rot = self.state()
        mapped = [[order[i] for i in group] for group in groups]
        try:
            from .stamp_target import for_screen
            target = for_screen(self, mode="pages")
            target.check_files()
            with progress_window(self, title) as prog:
                mixed = any(i in self._foreign for i in order)
                if mixed or stamp_output.count_for_screen(self, mode="pages"):
                    with tempfile.TemporaryDirectory(dir=out_dir) as folder:
                        snapshot = os.path.join(folder, "document.pdf")
                        writer = None
                        if mixed:
                            specs = [(*self._page_source(i), rot.get(i, 0)) for i in order]
                            def writer(path, specs=specs):
                                return prog.run(pages.assemble, specs, path)
                        elif order != list(range(len(self.doc))) or any(rot.values()):
                            def writer(path):
                                return prog.run(pages.rebuild, self.path, order, rot, path)
                        stamp_output.write(self, snapshot, writer, source=self.path, mode="pages", run=prog.run)
                        outs = prog.run(pages.split, snapshot, groups, out_dir, original=self.path,
                                        page_labels=order, before_publish=target.check_files)
                else:
                    outs = prog.run(pages.split, self.path, mapped, out_dir, rotations=rot,
                                    before_publish=target.check_files)
        except Cancelled:
            return info(self, "Остановлено. Уже созданные части остались в папке.")
        except Exception as e:  # noqa: BLE001
            log.exception("Разделение")
            return error(self, str(e))
        self._exported.add("pages")
        self.header.state_changed.emit()
        info(self, f"Готово! Создано файлов: {len(outs)}", action=("Открыть папку", lambda: open_folder(out_dir)))

    def split_ranges(self, out_dir: str = ""):
        if not self.doc:
            return error(self, "Сначала откройте документ.")
        order, _ = self.state()
        if not order:
            return error(self, "Не осталось ни одной страницы.")
        try:
            groups = pages.parse_ranges(self.ed_ranges.text(), len(order))
        except ValueError as e:
            return error(self, str(e))
        out_dir = out_dir or self._out_dir()
        if out_dir:
            self._split_current(groups, out_dir, "Разделяю файл…")

    def split_every(self, out_dir: str = ""):
        if not self.doc:
            return error(self, "Сначала откройте документ.")
        order, _ = self.state()
        if not order:
            return error(self, "Не осталось ни одной страницы.")
        out_dir = out_dir or self._out_dir()
        if out_dir:
            self._split_current([[i] for i in range(len(order))], out_dir, "Сохраняю каждую страницу отдельно…")
