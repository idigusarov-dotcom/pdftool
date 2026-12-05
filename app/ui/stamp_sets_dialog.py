"""Сохранение и повторное размещение наборов штампов в рабочем документе."""
from PySide6.QtCore import QSignalBlocker, QSize, Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem,
                               QMessageBox, QSizePolicy, QSpinBox, QStackedWidget, QVBoxLayout)

from ..core import stamp_sets
from ..core.pdfutil import Cancelled, PdfError, human_error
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
    def __init__(self, tab):
        super().__init__(tab)
        self.tab = tab
        self.setWindowTitle("Наборы штампов")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        row = QHBoxLayout()
        self.btn_save = big_button("Сохранить набор…", self.save_current, icon_name="save",
                                   tip="Сохранить все поставленные в этом документе штампы и их расположение")
        row.addWidget(self.btn_save)
        row.addStretch(1)
        self.btn_delete = big_button("", self.remove_selected, icon_name="trash-2",
                                     tip="Удалить выбранный набор из библиотеки")
        row.addWidget(self.btn_delete)
        outer.addLayout(row)
        self.list = QListWidget()
        self.list.setAccessibleName("Сохранённые наборы штампов")
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self._selection)
        self.empty = QLabel("Пока нет сохранённых наборов. Расставьте штампы в PDF и нажмите «Сохранить набор…».")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.list)
        self.stack.addWidget(self.empty)
        outer.addWidget(self.stack, 1)

        positions = QHBoxLayout()
        label = QLabel("Стартовая страница")
        self.start_page = QSpinBox()
        self.start_page.setRange(1, 1)
        self.start_page.setAccessibleName(label.text())
        self.start_page.setToolTip("Страница документа для первого штампа набора")
        self.start_page.valueChanged.connect(self._details)
        label.setBuddy(self.start_page)
        positions.addWidget(label)
        positions.addWidget(self.start_page)
        positions.addStretch()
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
        for button in (self.btn_save, self.btn_delete, self.btn_close):
            button.setAutoDefault(False)
        self.btn_apply.setDefault(True)
        actions.addWidget(self.btn_close)
        actions.addWidget(self.btn_apply)
        outer.addLayout(actions)
        self.list.itemDoubleClicked.connect(lambda _: self.btn_apply.click())
        self.list.currentRowChanged.connect(lambda _: self._notice())
        self.resize(QSize(500, 400).boundedTo(tab.screen().availableSize() - QSize(20, 54)))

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
        pages = len(self.tab.doc) if self.tab.doc is not None else 0
        last_start = pages - (saved.last_page - saved.first_page) if saved else 0
        with QSignalBlocker(self.start_page):
            self.start_page.setRange(1, max(1, last_start))
            self.start_page.setValue(saved.first_page + 1 if saved and saved.first_page < last_start
                                     else self.tab.number + 1)
        self.start_page.setEnabled(last_start > 0 and not self.tab.has_pending)
        self.btn_apply.setEnabled(self.start_page.isEnabled())
        self.btn_delete.setEnabled(saved is not None)
        self.btn_save.setEnabled(bool(self.tab.placements) and not self.tab.has_pending)
        self.btn_save.setToolTip("Сначала поставьте в документе хотя бы один штамп."
                                 if not self.tab.placements else "Сохранить все поставленные штампы и их расположение")
        self._details()

    def _details(self, *_):
        saved = self.current_set()
        pages = len(self.tab.doc) if self.tab.doc is not None else 0
        detail = tip = ""
        if self.tab.has_pending:
            detail = "Чтобы работать с набором, нажмите «Поставить» или снимите предпросмотр штампа."
        elif not pages:
            detail = "Для сохранения или применения набора откройте PDF на экране «Штампы»."
        elif saved:
            needed = saved.last_page - saved.first_page + 1
            if pages < needed:
                detail = f"Для всего набора нужно страниц: {needed}. В документе: {pages}."
            else:
                offset = self.start_page.value() - saved.first_page
                groups = _ranges([page + offset for page in saved.pages])
                prefix = f"Добавится штампов: {saved.count}. Страницы: "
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

    def apply_selected(self):
        saved = self.current_set()
        if saved is None or not self.btn_apply.isEnabled():
            return
        document = self.tab.doc
        try:
            with progress_window(self, "Открываем набор штампов…") as job:
                contents = job.run(stamp_sets.load_set, saved.id)
            if self.tab.doc is not document:
                self.refresh()
                raise PdfError("Документ изменился. Проверьте стартовую страницу и примените набор ещё раз.")
            self.tab.apply_stamp_set(contents, self.start_page.value() - 1)
        except Cancelled:
            return
        except (OSError, PdfError) as exc:
            self._notice(human_error(exc))
            return
        self.accept()

    def remove_selected(self):
        saved = self.current_set()
        if saved is None:
            return
        question = f"Удалить набор «{saved.name}» из библиотеки?"
        if QMessageBox.question(self, "Удалить набор", question,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            stamp_sets.remove_set(saved.id)
        except (OSError, PdfError) as exc:
            self._notice(human_error(exc))
            return
        self.refresh()
