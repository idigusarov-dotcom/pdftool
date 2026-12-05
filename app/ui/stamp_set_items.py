"""Выбор отдельного оттиска из сохранённой расстановки."""
from collections import Counter

from PySide6.QtCore import QBuffer, QIODevice, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from ..core import stamp_sets
from ..core.pdfutil import Cancelled, PdfError, human_error
from .stamp_library import _Preview, _search_key
from .widgets import progress_window


class StampSetItems(QWidget):
    selectionChanged = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        heading = QHBoxLayout()
        label = QLabel("Набор")
        self.sets = QComboBox()
        self.sets.setAccessibleName("Сохранённый набор штампов")
        self.sets.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        label.setBuddy(self.sets)
        heading.addWidget(label)
        heading.addWidget(self.sets, 1)
        layout.addLayout(heading)
        self.search = QLineEdit()
        self.search.setAccessibleName("Поиск штампа в выбранном наборе")
        self.search.setPlaceholderText("Найти штамп в наборе")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setAccessibleName("Штампы выбранного набора")
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setMinimumHeight(60)
        layout.addWidget(self.list, 1)
        self.preview = _Preview()
        self.preview.setAccessibleName("Предпросмотр выбранного штампа из набора")
        self.preview.hide()
        layout.addWidget(self.preview)
        self.btn_preview = QPushButton("Предпросмотр", clicked=self.show_preview)
        self.btn_preview.setAutoDefault(False)
        layout.addWidget(self.btn_preview, 0, Qt.AlignLeft)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.PlainText)
        layout.addWidget(self.message)
        self.sets.currentIndexChanged.connect(self._set_changed)
        self.list.currentRowChanged.connect(self._selected)
        self.search.textChanged.connect(self._filter)

    def refresh(self):
        previous = self.sets.currentData()
        item = self.list.currentItem()
        position = item.data(Qt.UserRole) if item else None
        query = self.search.text()
        choose_first = self.sets.count() == 0
        try:
            records = stamp_sets.list_sets()
        except (OSError, PdfError) as exc:
            with QSignalBlocker(self.sets):
                self.sets.clear()
            self._set_changed()
            self.message.setText(human_error(exc))
            return
        with QSignalBlocker(self.sets):
            self.sets.clear()
            preferred = 0 if choose_first and records else -1
            for index, record in enumerate(records):
                self.sets.addItem(record.name, record)
                if previous and record.id == previous.id:
                    preferred = index
            self.sets.setCurrentIndex(preferred)
        current = self.sets.currentData()
        if previous is not None and current is not None:
            self._set_changed(position=position if previous.revision == current.revision else None, query=query)
            if previous.revision != current.revision:
                self.message.setText("Набор изменён. Выберите нужный штамп заново.")
        else:
            self._set_changed()
            if previous is not None:
                self.message.setText("Набор удалён. Выберите другой набор.")

    def _set_changed(self, index_in_combo=None, *, position=0, query=""):
        record = self.sets.currentData()
        self.sets.setEnabled(self.sets.count() > 0)
        self.sets.setToolTip(record.name if record else "")
        with QSignalBlocker(self.search):
            self.search.setText(query)
        error = ""
        conflict = False
        with QSignalBlocker(self.list):
            self.list.clear()
            if record:
                try:
                    items = stamp_sets.list_set_items(record.id, expected_revision=record.revision)
                    repeats = Counter(items)
                    selected = None
                    for index, (name, page) in enumerate(items):
                        title = f"{name} · стр. {page + 1}"
                        if repeats[name, page] > 1:
                            title += f" · слой {index + 1}"
                        item = QListWidgetItem(title, self.list)
                        item.setData(Qt.UserRole, index)
                        item.setSizeHint(QSize(1, max(32, self.list.fontMetrics().height() + 12)))
                        item.setToolTip(title)
                        if index == position:
                            selected = item
                    self.list.setCurrentItem(selected)
                except stamp_sets.StampSetConflict as exc:
                    conflict = True
                    error = human_error(exc)
                except (OSError, PdfError) as exc:
                    error = human_error(exc)
        if conflict and index_in_combo is not None:
            self.refresh()
            return
        self.search.setVisible(self.list.count() >= 8 or bool(query))
        self._filter(query, pick_first=position is not None)
        if error:
            self.message.setText(error)

    def _filter(self, value, *, pick_first=True):
        query = _search_key(value)
        first = -1
        with QSignalBlocker(self.list):
            for row in range(self.list.count()):
                item = self.list.item(row)
                item.setHidden(query not in _search_key(item.text()))
                if first < 0 and not item.isHidden():
                    first = row
            current = self.list.currentItem()
            if current is None or current.isHidden():
                self.list.setCurrentRow(first if pick_first else -1)
        self._selected()

    def _selected(self, *_):
        self.preview.image = QImage()
        self.preview.hide()
        self.btn_preview.setEnabled(self.list.currentRow() >= 0)
        if self.sets.count() == 0:
            hint = "Пока нет сохранённых наборов. Их можно создать на экране «Штампы» через «Наборы…»."
        elif self.sets.currentData() is None:
            hint = "Выберите набор штампов."
        elif self.list.currentRow() < 0 and not self.search.text().strip():
            hint = "Выберите штамп из списка."
        elif self.list.currentRow() < 0:
            hint = "Штампов с таким названием не найдено."
        else:
            hint = ""
        self.message.setText(hint)
        self.selectionChanged.emit()

    def selected_png(self):
        record = self.sets.currentData()
        item = self.list.currentItem()
        if record is None or item is None or item.isHidden():
            return None
        index = item.data(Qt.UserRole)
        try:
            with progress_window(self, "Открываем штамп…") as job:
                result = job.run(stamp_sets.load_set, record.id, expected_revision=record.revision, indices=(index,))
        except Cancelled:
            return None
        except stamp_sets.StampSetConflict:
            self.refresh()
            return None
        except (OSError, PdfError) as exc:
            self.message.setText(human_error(exc))
            return None
        return result.placements[0].png, result.names[0]

    def show_preview(self):
        selected = self.selected_png()
        if selected is None:
            return
        data = QBuffer()
        data.setData(selected[0])
        data.open(QIODevice.ReadOnly)
        reader = QImageReader(data, b"PNG")
        size = reader.size()
        if size.isValid() and max(size.width(), size.height()) > 512:
            reader.setScaledSize(size.scaled(512, 512, Qt.KeepAspectRatio))
        self.preview.image = reader.read()
        self.preview.setVisible(not self.preview.image.isNull())
        self.message.setText("Не удалось показать изображение штампа." if self.preview.image.isNull() else "")
        self.preview.update()
