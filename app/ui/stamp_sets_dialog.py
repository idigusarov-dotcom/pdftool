"""Сохранение и повторное размещение наборов штампов в рабочем документе."""
from PySide6.QtCore import QSignalBlocker, QSize, Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QSizePolicy, QSpinBox, QStackedWidget, QVBoxLayout, QWidget)

from ..core import stamp_sets
from ..core.pdfutil import Cancelled, PdfError, human_error
from .stamp_subset_dialog import StampSubsetDialog
from .widgets import big_button, progress_window


def _ranges(numbers):
    """Короткая запись отсортированных номеров страниц, например 1–3, 7."""
    groups = []
    start = end = numbers[0]
    for n in numbers[1:]:
        if n != end + 1:
            groups.append(str(start) if start == end else f"{start}–{end}")
            start = n
        end = n
    groups.append(str(start) if start == end else f"{start}–{end}")
    return groups


class StampSetsDialog(QDialog):
    def __init__(self, tab=None, *, parent=None, start_page=None, page_count=0):
        super().__init__(parent if parent is not None else tab)
        self.tab = tab
        self._selection_page_count = page_count
        self.selection = None          # без вкладки вызывающий применяет выбор после подтверждения
        self.preferred_start = start_page
        self.setWindowTitle("Наборы штампов")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        row = QHBoxLayout()
        self.btn_save = big_button("Сохранить набор…", self.save_current, icon_name="save",
                                   tip="Сохранить все поставленные в этом документе штампы и их расположение")
        row.addWidget(self.btn_save)
        self.editor = None
        self.btn_edit = big_button("Изменить…", self.open_editor, tip="Изменить название, штампы и их расположение")
        self.btn_edit.setAutoDefault(False)
        row.addWidget(self.btn_edit)
        row.addStretch(1)
        self.btn_more = big_button("Ещё", tip="Создать, обновить или удалить набор штампов")
        menu = QMenu(self.btn_more)
        self.action_new = menu.addAction("Новый набор…", self.new_set)
        self.action_update = menu.addAction("Обновить из документа…", self.update_from_document)
        self.action_delete = menu.addAction("Удалить набор…", self.remove_selected)
        self.btn_more.setMenu(menu)
        row.addWidget(self.btn_more)
        outer.addLayout(row)
        self.list = QListWidget()
        self.list.setAccessibleName("Сохранённые наборы штампов")
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self._selection)
        self.empty = QWidget()
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.addStretch()
        hint = QLabel("Создайте первый набор из картинок и надписей или сохраните штампы, расставленные в PDF.")
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(hint)
        self.btn_create = big_button("Создать набор…", self.new_set)
        self.btn_create.setAutoDefault(False)
        empty_layout.addWidget(self.btn_create, alignment=Qt.AlignHCenter)
        empty_layout.addStretch()
        self.stack = QStackedWidget()
        self.stack.addWidget(self.list)
        self.stack.addWidget(self.empty)
        outer.addWidget(self.stack, 1)

        positions = QHBoxLayout()
        label = QLabel("Стартовая страница")
        self.start_page = QSpinBox()
        self.start_page.setRange(1, 1)
        self.start_page.setAccessibleName(label.text())
        self.start_page.setToolTip("Страница документа для первых выбранных штампов")
        self.start_page.valueChanged.connect(self._details)
        label.setBuddy(self.start_page)
        positions.addWidget(label)
        positions.addWidget(self.start_page)
        positions.addStretch()
        self.btn_subset = big_button("Состав…", self.choose_subset, tip="Выбрать отдельные штампы для этой вставки")
        self.btn_subset.setAutoDefault(False)
        positions.addWidget(self.btn_subset)
        outer.addLayout(positions)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(Qt.PlainText)
        outer.addWidget(self.detail)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.PlainText)
        self.message.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.message.hide()
        outer.addWidget(self.message)

        actions = QHBoxLayout()
        actions.addStretch()
        self.btn_close = big_button("Закрыть", self.reject)
        self.btn_apply = big_button("Применить набор", self.apply_selected, primary=True)
        for button in (self.btn_save, self.btn_more, self.btn_close):
            button.setAutoDefault(False)
        self.btn_apply.setDefault(True)
        actions.addWidget(self.btn_close)
        actions.addWidget(self.btn_apply)
        outer.addLayout(actions)
        self.list.itemDoubleClicked.connect(lambda _: self.btn_apply.click())
        self.list.currentRowChanged.connect(lambda _: self._notice())
        self.resize(QSize(500, 400).boundedTo(self.screen().availableSize() - QSize(20, 54)))

    @property
    def page_count(self):
        if self.tab is None:
            return self._selection_page_count
        return len(self.tab.doc) if self.tab.doc is not None else 0

    @property
    def has_pending(self):
        return self.tab is not None and self.tab.has_pending

    def current_set(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _notice(self, text=""):
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def refresh(self, preferred=None):
        previous = self.current_set()
        wanted = preferred or (previous.id if previous else None)
        index = max(0, self.list.currentRow())
        self._notice()
        try:
            sets = stamp_sets.list_sets()
        except (PdfError, OSError) as exc:
            sets = []
            self._notice(human_error(exc))
        with QSignalBlocker(self.list):
            self.list.clear()
            for row, saved in enumerate(sets):
                item = QListWidgetItem(saved.name)
                item.setData(Qt.UserRole, saved)
                item.setToolTip(saved.name)
                item.setSizeHint(QSize(0, max(32, self.list.fontMetrics().height() + 12)))
                self.list.addItem(item)
                if saved.id == wanted:
                    index = row
            self.list.setCurrentRow(min(index, len(sets) - 1))
        self.stack.setCurrentWidget(self.list if sets else self.empty)
        self._selection()

    def _selection(self, *_):
        saved = self.current_set()
        self._selected_rows = None
        self._source_pages = saved.pages if saved else ()
        self._set_start_range()
        self.btn_subset.setEnabled(saved is not None and self.page_count > 0 and not self.has_pending)
        self.btn_edit.setEnabled(saved is not None)
        self.action_delete.setEnabled(saved is not None)
        placed = self.tab is not None and bool(self.tab.placements)
        self.action_update.setEnabled(saved is not None and placed and not self.has_pending)
        self.btn_save.setEnabled(placed and not self.has_pending)
        self.btn_save.setToolTip("Сначала поставьте в документе хотя бы один штамп."
                                 if not placed else "Сохранить все поставленные штампы и их расположение")
        self._details()

    def _set_start_range(self, preferred=None):
        pages = self.page_count
        source = self._source_pages
        last_start = pages - (source[-1] - source[0]) if source else 0
        if preferred is None:
            preferred = self.preferred_start
        if preferred is None:
            current = self.tab.number + 1 if self.tab is not None else 1
            preferred = source[0] + 1 if source and source[0] < last_start else current
        with QSignalBlocker(self.start_page):
            self.start_page.setRange(1, max(1, last_start))
            self.start_page.setValue(preferred)
        self.start_page.setEnabled(last_start > 0 and not self.has_pending)
        self.btn_apply.setEnabled(self.start_page.isEnabled())

    def _refresh_changed_set(self, saved):
        self.refresh(saved.id)
        current = self.current_set()
        if current and current.id == saved.id:
            self._selected_rows = ()
            self._source_pages = ()
            self._set_start_range()
            self._details()
            self._notice("Набор изменился в другом окне. Проверьте новый состав и отметьте штампы заново.")
        else:
            self.list.setCurrentRow(-1)
            self._notice("Набор удалён в другом окне. Выберите другой набор.")

    def choose_subset(self):
        saved = self.current_set()
        if saved is None or not self.btn_subset.isEnabled():
            return
        try:
            items = stamp_sets.list_set_items(saved.id, expected_revision=saved.revision)
        except stamp_sets.StampSetConflict:
            self._refresh_changed_set(saved)
            return
        except (PdfError, OSError) as exc:
            self._notice(human_error(exc))
            return
        picker = StampSubsetDialog(self, items, self._selected_rows)
        accepted = picker.exec() == QDialog.Accepted
        if accepted:
            selected = picker.selected_rows()
            self._selected_rows = selected if len(selected) != len(items) else None
            self._source_pages = tuple(sorted({items[i][1] for i in selected}))
            self._set_start_range(self.start_page.value())
            self._notice()
            self._details()
        picker.deleteLater()

    def _details(self, *_):
        saved = self.current_set()
        pages = self.page_count
        detail = tip = ""
        if self.has_pending:
            detail = "Чтобы работать с набором, нажмите «Поставить» или снимите предпросмотр штампа."
        elif not pages:
            detail = "Чтобы применить набор, откройте PDF на экране «Штампы»."
        elif saved and not self._source_pages:
            detail = "Нажмите «Состав…» и отметьте хотя бы один штамп для вставки."
        elif saved:
            source = self._source_pages
            needed = source[-1] - source[0] + 1
            if pages < needed:
                detail = f"Для размещения нужно страниц: {needed}. В PDF: {pages}. Можно выбрать часть штампов."
            else:
                offset = self.start_page.value() - source[0]
                groups = _ranges([page + offset for page in source])
                count = str(saved.count) if self._selected_rows is None else f"{len(self._selected_rows)} из {saved.count}"
                prefix = f"Добавится штампов: {count}. Страницы: "
                tip = prefix + ", ".join(groups)
                detail = tip if len(groups) <= 8 else prefix + ", ".join(groups[:8]) + "…"
        self.detail.setText(detail)
        self.detail.setToolTip(tip or detail)
        self.detail.setVisible(bool(detail))

    def save_current(self):
        if not self.btn_save.isEnabled():
            return
        name, ok = QInputDialog.getText(self, "Сохранить набор", "Название набора")
        if not ok:
            return
        placements, names = self.tab.get_state()
        try:
            sizes = self.tab.stamp_page_sizes({pl.page for pl in placements})
            with progress_window(self, "Сохраняем набор штампов…") as job:
                saved = job.run(stamp_sets.save_set, name, placements, names, sizes)
        except Cancelled:
            return
        except (OSError, PdfError) as exc:
            self._notice(human_error(exc))
            return
        self.refresh(saved.id)
        self._notice("Набор сохранён.")

    def new_set(self):
        self._show_editor(None, None)

    def open_editor(self):
        saved = self.current_set()
        if saved is None:
            return
        try:
            with progress_window(self, "Открываем редактор набора…") as job:
                contents = job.run(stamp_sets.load_set, saved.id)
        except Cancelled:
            return
        except (OSError, PdfError) as exc:
            self._notice(human_error(exc))
            return
        self._show_editor(saved.id, contents)

    def _show_editor(self, uid, contents):
        from .stamp_set_editor import StampSetEditor
        self.editor = StampSetEditor(self, uid, contents)
        self.editor.finished.connect(self._editor_closed)
        self.editor.open()

    def _editor_closed(self, result):
        editor, self.editor = self.editor, None
        if result == QDialog.Accepted:
            self.refresh(editor.saved_id)
            self._notice("Набор сохранён.")
        editor.deleteLater()

    def apply_selected(self):
        saved = self.current_set()
        if saved is None or not self.btn_apply.isEnabled():
            return
        document = self.tab.doc if self.tab is not None else None
        try:
            with progress_window(self, "Открываем набор штампов…") as job:
                contents = job.run(stamp_sets.load_set, saved.id, expected_revision=saved.revision,
                                   indices=self._selected_rows)
            first = self.start_page.value() - 1
            if self.tab is None:
                self.selection = contents, first
            elif self.tab.doc is not document:
                self.refresh()
                raise PdfError("Документ изменился. Проверьте стартовую страницу и примените набор ещё раз.")
            else:
                self.tab.apply_stamp_set(contents, first)
        except Cancelled:
            return
        except stamp_sets.StampSetConflict:
            self._refresh_changed_set(saved)
            return
        except (OSError, PdfError) as exc:
            self._notice(human_error(exc))
            return
        self.accept()

    def update_from_document(self):
        saved = self.current_set()
        if saved is None or self.tab is None or self.tab.doc is None or self.has_pending or not self.tab.placements:
            return
        placements, names = self.tab.get_state()
        confirm = QMessageBox(QMessageBox.Question, "Обновление набора", "", parent=self)
        confirm.setTextFormat(Qt.PlainText)
        confirm.setText(f"Заменить расстановку в наборе «{saved.name}»?")
        confirm.setInformativeText(f"Все штампы выбранного набора ({saved.count}) будут заменены "
                                   f"штампами из открытого документа ({len(placements)}) и их расположением.")
        replace_button = confirm.addButton("Заменить расстановку", QMessageBox.AcceptRole)
        cancel = confirm.addButton("Отмена", QMessageBox.RejectRole)
        confirm.setDefaultButton(cancel)
        confirm.setEscapeButton(cancel)
        document = self.tab.doc
        confirm.exec()
        accepted = confirm.clickedButton() is replace_button
        confirm.deleteLater()
        if not accepted:
            return
        if self.tab.doc is not document or self.tab.has_pending or self.tab.get_state() != (placements, names):
            self._notice("Расстановка в документе изменилась. Проверьте её и повторите обновление.")
            return
        try:
            sizes = self.tab.stamp_page_sizes({pl.page for pl in placements})
            with progress_window(self, "Обновляем набор штампов…") as job:
                updated = job.run(stamp_sets.update_set, saved.id, saved.name, placements, names, sizes,
                                  expected_revision=saved.revision)
        except Cancelled:
            return
        except stamp_sets.StampSetConflict as exc:
            self.refresh(saved.id)
            self._notice(human_error(exc))
            return
        except (OSError, PdfError) as exc:
            self._notice(human_error(exc))
            return
        self.refresh(updated.id)
        self._notice("Набор обновлён из документа.")

    def remove_selected(self):
        saved = self.current_set()
        if saved is None:
            return
        question = f"Удалить набор «{saved.name}» из библиотеки?"
        if QMessageBox.question(self, "Удалить набор", question,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            stamp_sets.remove_set(saved.id, expected_revision=saved.revision)
        except stamp_sets.StampSetConflict as exc:
            self.refresh(saved.id)
            self._notice(human_error(exc))
            return
        except (OSError, PdfError) as exc:
            self._notice(human_error(exc))
            return
        self.refresh()
