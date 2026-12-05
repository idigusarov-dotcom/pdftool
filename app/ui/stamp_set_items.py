"""Выбор отдельного оттиска из сохранённой расстановки."""
from PySide6.QtCore import QBuffer, QIODevice, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from ..core import stamp_sets
from ..core.pdfutil import Cancelled, PdfError, human_error
from .stamp_library import _Preview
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
        row = self.list.currentRow()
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
            for index, record in enumerate(records):
                self.sets.addItem(record.name, record)
                if previous and record.id == previous.id:
                    self.sets.setCurrentIndex(index)
        current = self.sets.currentData()
        self._set_changed(preferred_row=row if current and current == previous else 0)

    def _set_changed(self, *_, preferred_row=0):
        record = self.sets.currentData()
        self.sets.setEnabled(record is not None)
        self.sets.setToolTip(record.name if record else "")
        with QSignalBlocker(self.search):
            self.search.clear()
        error = ""
        with QSignalBlocker(self.list):
            self.list.clear()
            if record:
                try:
                    items = stamp_sets.list_set_items(record.id, expected_revision=record.revision)
                    for name, page in items:
                        title = f"{name} · стр. {page + 1}"
                        item = QListWidgetItem(title, self.list)
                        item.setSizeHint(QSize(1, max(32, self.list.fontMetrics().height() + 12)))
                        item.setToolTip(title)
                    self.list.setCurrentRow(max(0, min(preferred_row, len(items) - 1)))
                except (OSError, PdfError) as exc:
                    error = human_error(exc)
        self.search.setVisible(self.list.count() >= 8)
        self._selected()
        if error:
            self.message.setText(error)

    def _filter(self, value):
        query = value.strip().casefold()
        first = -1
        with QSignalBlocker(self.list):
            for row in range(self.list.count()):
                item = self.list.item(row)
                item.setHidden(query not in item.text().casefold())
                if first < 0 and not item.isHidden():
                    first = row
            current = self.list.currentItem()
            if current is None or current.isHidden():
                self.list.setCurrentRow(first)
        self._selected()

    def _selected(self, *_):
        self.preview.image = QImage()
        self.preview.hide()
        self.btn_preview.setEnabled(self.list.currentRow() >= 0)
        if self.sets.currentData() is None:
            hint = "Пока нет сохранённых наборов. Их можно создать на экране «Штампы» через «Наборы…»."
        elif self.list.currentRow() < 0:
            hint = "Штампов с таким названием не найдено."
        else:
            hint = ""
        self.message.setText(hint)
        self.selectionChanged.emit()

    def selected_png(self):
        record = self.sets.currentData()
        row = self.list.currentRow()
        if record is None or row < 0:
            return None
        try:
            with progress_window(self, "Открываем штамп…") as job:
                result = job.run(stamp_sets.load_set, record.id, expected_revision=record.revision, indices=(row,))
        except Cancelled:
            return None
        except stamp_sets.StampSetConflict:
            self.refresh()
            self.message.setText("Набор изменён или удалён. Список обновлён.")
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
