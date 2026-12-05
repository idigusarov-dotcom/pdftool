"""Выбор, создание и организация локальных штампов."""
from pathlib import Path
import unicodedata

from PySide6.QtCore import QBuffer, QIODevice, QPoint, QPointF, QRect, QRectF, QSize, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QIcon, QImage, QImageReader, QKeySequence,
                           QPainter, QPixmap, QShortcut)
from PySide6.QtWidgets import (QColorDialog, QDialog, QDialogButtonBox, QFileDialog, QFontComboBox, QFormLayout, QFrame,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
                               QTabWidget, QToolButton, QVBoxLayout, QWidget)

from ..core import stamps
from ..core.intake import IMAGE_FILTER
from ..core.pdfutil import NRect, PdfError, human_error
from . import style
from .infra import last_dir, remember_dir


def _search_key(text):
    return unicodedata.normalize("NFC", text.strip()).casefold()


def text_image(text, font, color):
    """Набор в нативном шрифте Qt. Прозрачные поля охватывают курсив и выносные знаки."""
    if not text.strip():
        return QImage()
    metrics = QFontMetricsF(font)
    lines = text.split("\n")
    bounds = QRectF()
    for row, line in enumerate(lines):
        if line.strip():
            bounds |= metrics.boundingRect(line).translated(0, row * metrics.lineSpacing())
    area = bounds.adjusted(-2, -2, 2, 2).toAlignedRect()
    if area.width() * area.height() > 24_000_000:
        raise PdfError("Штамп больше 24 мегапикселей. Уменьшите текст или размер шрифта.")
    image = QImage(area.size(), QImage.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise PdfError("Не удалось создать изображение штампа.")
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.TextAntialiasing)
    painter.setFont(font)
    painter.setPen(color)
    painter.translate(-area.left(), -area.top())
    for row, line in enumerate(lines):
        painter.drawText(QPointF(0, row * metrics.lineSpacing()), line)
    painter.end()
    return image


def _checkerboard():
    tile = QPixmap(16, 16)
    tile.fill(QColor("#e9ecef"))
    painter = QPainter(tile)
    for xy in (0, 8):
        painter.fillRect(xy, xy, 8, 8, QColor("#b8bfc6"))
    painter.end()
    return QBrush(tile)


def _paint_stamp(painter, area, image, paper):
    painter.fillRect(area, paper)
    if not image.isNull():
        room = area.adjusted(6, 4, -6, -4)
        size = image.size().scaled(room.size(), Qt.KeepAspectRatio)
        box = QRectF(0, 0, size.width(), size.height())
        box.moveCenter(QRectF(room).center())
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(box, image)


class _Preview(QWidget):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("Предпросмотр текстового штампа")
        self.setMinimumHeight(76)
        self.image = QImage()
        self.paper = _checkerboard()

    def paintEvent(self, _):
        painter = QPainter(self)
        _paint_stamp(painter, self.rect(), self.image, self.paper)
        painter.end()


class TextStampDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Текстовый штамп")
        self.stamp = None
        self.color = QColor("#173978")
        outer = QVBoxLayout(self)
        scroll = QScrollArea(widgetResizable=True)
        scroll.setFrameShape(QFrame.NoFrame)
        fields = QWidget()
        form = QFormLayout(fields)
        form.setContentsMargins(0, 0, 6, 0)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.text = QPlainTextEdit()
        self.text.setAccessibleName("Текст штампа")
        self.text.setPlaceholderText("Введите текст штампа")
        self.text.setTabChangesFocus(True)
        self.text.setFixedHeight(self.text.fontMetrics().lineSpacing() * 3 + 18)
        form.addRow("Текст", self.text)
        self.name = QLineEdit()
        self.name.setMaxLength(120)
        self.name.setAccessibleName("Название штампа в библиотеке")
        self.name.setPlaceholderText("По первой строке текста")
        form.addRow("Название", self.name)
        self.fonts = QFontComboBox()
        self.fonts.setCurrentFont(QFont("Inter"))
        self.fonts.setAccessibleName("Шрифт штампа")
        self.fonts.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        form.addRow("Шрифт", self.fonts)
        self.size_field = QSpinBox()
        self.size_field.setRange(8, 256)
        self.size_field.setValue(72)
        self.size_field.setSuffix(" пикс.")
        self.size_field.setAccessibleName("Размер шрифта в изображении")
        form.addRow("Размер", self.size_field)
        self.color_button = QPushButton(clicked=self.choose_color)
        self.color_button.setAccessibleName("Цвет текста штампа")
        form.addRow("Цвет", self.color_button)
        scroll.setWidget(fields)
        outer.addWidget(scroll, 1)
        self.preview = _Preview()
        outer.addWidget(self.preview)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.PlainText)
        outer.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save_button = buttons.button(QDialogButtonBox.Save)
        self.save_button.setText("Добавить в библиотеку")
        self.save_button.setProperty("kind", "primary")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.save_stamp)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self.timer = QTimer(self, singleShot=True, interval=100, timeout=self.refresh_preview)
        self.text.textChanged.connect(self._text_changed)
        self.fonts.currentFontChanged.connect(lambda _: self.timer.start())
        self.size_field.valueChanged.connect(lambda _: self.timer.start())
        self.refresh_preview()
        self.resize(QSize(480, 475).boundedTo(parent.screen().availableGeometry().size() - QSize(20, 52)))
        self.text.setFocus()

    def _text_changed(self):
        self.save_button.setEnabled(not self.text.document().isEmpty())
        self.timer.start()

    def choose_color(self):
        value = QColorDialog.getColor(self.color, self, "Цвет текста штампа")
        if value.isValid():
            self.color = value
            self.refresh_preview()

    def refresh_preview(self):
        self.timer.stop()
        chip = QPixmap(18, 18)
        chip.fill(self.color)
        self.color_button.setIcon(QIcon(chip))
        self.color_button.setText(self.color.name())
        font = self.fonts.currentFont()
        font.setPixelSize(self.size_field.value())
        try:
            self.preview.image = text_image(self.text.toPlainText(), font, self.color)
            self.message.clear()
        except PdfError as exc:
            self.preview.image = QImage()
            self.message.setText(str(exc))
        self.preview.update()
        self.save_button.setEnabled(not self.preview.image.isNull())

    def save_stamp(self):
        if self.timer.isActive():
            self.refresh_preview()
        if self.preview.image.isNull():
            return
        name = self.name.text().strip() or self.text.toPlainText().strip().split("\n", 1)[0][:120]
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        try:
            if not self.preview.image.save(buffer, "PNG"):
                raise PdfError("Не удалось записать изображение штампа.")
            self.stamp = stamps.save_stamp(name, bytes(buffer.data()))
        except (PdfError, OSError) as exc:
            self.message.setText(human_error(exc))
            self.name.setFocus()
            return
        self.accept()


class StampLibrary(QWidget):
    chosen = Signal(bytes, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._stamps = {}
        self._icons = {}
        self._paper = _checkerboard()
        self._chosen_stamp = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Найти штамп по названию")
        self.search.setAccessibleName("Поиск в библиотеке штампов")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setAccessibleName("Сохранённые штампы")
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setIconSize(QSize(112, 48))
        self.list.setSpacing(2)
        self.list.setMinimumHeight(60)
        layout.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.image_button = QPushButton("Из файла…", clicked=self.choose_image)
        self.image_button.setAccessibleName("Добавить штамп из изображения")
        self.text_button = QPushButton("Из текста…", clicked=self.create_text)
        self.text_button.setAccessibleName("Создать текстовый штамп")
        row.addWidget(self.image_button)
        row.addWidget(self.text_button)
        self.more = QToolButton()
        self.more.setIcon(style.icon("ellipsis"))
        self.more.setAccessibleName("Действия с выбранным штампом")
        self.more.setToolTip(self.more.accessibleName())
        self.more.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.more)
        menu.addAction("Переименовать…", self.rename)
        menu.addAction("Удалить…", self.remove)
        self.more.setMenu(menu)
        row.addWidget(self.more)
        layout.addLayout(row)
        self.message = QLabel()
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.list.currentRowChanged.connect(self._select)
        self.search.textChanged.connect(lambda: self._filter())
        self.refresh()

    def current_stamp(self):
        item = self.list.currentItem()
        return self._stamps.get(item.data(Qt.UserRole)) if item else None

    def refresh(self, preferred=None, *, choose_neighbor=False):
        current = self.current_stamp()
        was_empty = self.list.count() == 0
        selected = preferred or (current.id if current else None)
        try:
            items = stamps.list_stamps()
        except (PdfError, OSError) as exc:
            with QSignalBlocker(self.list):
                self.list.clear()
            self._stamps.clear()
            self._select()
            self.message.setText(human_error(exc))
            return
        self._stamps = {item.id: item for item in items}
        changed = (current is not None and preferred is None and not choose_neighbor
                   and self._stamps.get(current.id) != current)
        if preferred in self._stamps and _search_key(self.search.text()) not in _search_key(self._stamps[preferred].name):
            with QSignalBlocker(self.search):
                self.search.clear()
        self.search.setVisible(len(items) >= 8 or bool(self.search.text()))
        self._icons = {uid: icon for uid, icon in self._icons.items() if uid in self._stamps}
        row = min(max(self.list.currentRow(), 0), len(items) - 1) if was_empty or choose_neighbor else -1
        with QSignalBlocker(self.list):
            self.list.clear()
            preferred_item = None
            for stamp in items:
                if stamp.id not in self._icons:
                    reader = QImageReader(str(stamp.path))
                    size = self.list.iconSize()
                    if reader.size().isValid():
                        reader.setScaledSize(reader.size().scaled(size * 2, Qt.KeepAspectRatio))
                    preview = QPixmap(size * 2)
                    preview.setDevicePixelRatio(2)
                    painter = QPainter(preview)
                    _paint_stamp(painter, QRect(QPoint(), size), reader.read(), self._paper)
                    painter.end()
                    icon = QIcon(preview)
                    icon.addPixmap(preview, QIcon.Selected)
                    self._icons[stamp.id] = icon
                item = QListWidgetItem(self._icons[stamp.id], stamp.name)
                item.setSizeHint(QSize(1, max(self.list.iconSize().height(), self.list.fontMetrics().height()) + 12))
                item.setData(Qt.UserRole, stamp.id)
                item.setToolTip(stamp.name)
                self.list.addItem(item)
                if stamp.id == selected and not changed:
                    preferred_item = item
            if preferred_item is None:
                self.list.setCurrentRow(row)
            else:
                self.list.setCurrentItem(preferred_item)
        self._chosen_stamp = None
        self._filter(pick_first=self.list.currentRow() >= 0)
        if changed:
            self.message.setText("Штамп переименован. Выберите его заново." if current.id in self._stamps
                                 else "Штамп удалён. Выберите другой штамп.")

    def _filter(self, *, pick_first=True):
        text = _search_key(self.search.text())
        first = None
        with QSignalBlocker(self.list):
            for row in range(self.list.count()):
                item = self.list.item(row)
                item.setHidden(text not in _search_key(item.text()))
                if first is None and not item.isHidden():
                    first = item
            current = self.list.currentItem()
            if current is None or current.isHidden():
                if first is None or not pick_first:
                    self.list.setCurrentRow(-1)
                else:
                    self.list.setCurrentItem(first)
        self._select()

    def _select(self, *_):
        stamp = self.current_stamp()
        self.more.setEnabled(stamp is not None)
        if stamp:
            if self._chosen_stamp == stamp:
                return
            try:
                data = stamp.path.read_bytes()
            except OSError as exc:
                self.message.setText(human_error(exc))
            else:
                self.message.clear()
                self._chosen_stamp = stamp
                self.chosen.emit(data, stamp.name)
                return
        else:
            if not self.list.count():
                self.message.setText("Добавьте изображение или создайте текстовый штамп.")
            else:
                self.message.setText("Штампов с таким названием не найдено." if self.search.text().strip()
                                     else "Выберите штамп из списка.")
        self._chosen_stamp = None
        self.chosen.emit(b"", "")

    def selected_png(self):
        selected = self.current_stamp()
        if selected is None:
            return None
        try:
            current, png = stamps.load_stamp(selected.id)
        except (PdfError, OSError) as exc:
            self.refresh()
            if selected.id in self._stamps:
                self.message.setText(human_error(exc))
            return None
        if selected != current:
            self.refresh()
            return None
        return png, current.name

    def choose_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "Изображение для штампа", last_dir(), IMAGE_FILTER)
        if path:
            remember_dir(path)
            self.import_image(path)

    def import_image(self, path, name=None):
        name = name or Path(path).stem
        try:
            if any(s.name.casefold() == name.strip().casefold() for s in stamps.list_stamps()):
                name, accepted = QInputDialog.getText(self, "Название штампа", "Это название занято. Введите другое:",
                                                      QLineEdit.Normal, name)
                if not accepted:
                    return None
            stamp = stamps.import_stamp(path, name)
        except (PdfError, OSError, ValueError) as exc:
            self.message.setText(human_error(exc))
            return None
        self.refresh(stamp.id)
        return stamp

    def create_text(self):
        dialog = TextStampDialog(self)
        try:
            if dialog.exec() == QDialog.Accepted:
                self.refresh(dialog.stamp.id)
        finally:
            dialog.deleteLater()

    def rename(self):
        stamp = self.current_stamp()
        if stamp:
            name, accepted = QInputDialog.getText(self, "Переименовать штамп", "Название:", QLineEdit.Normal, stamp.name)
            if accepted:
                try:
                    stamps.rename_stamp(stamp.id, name)
                except (PdfError, OSError) as exc:
                    self.message.setText(human_error(exc))
                    return
                self.refresh(stamp.id)

    def remove(self):
        stamp = self.current_stamp()
        if stamp and QMessageBox.question(self, "Удалить из библиотеки?", f"Удалить штамп «{stamp.name}»?",
                                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            try:
                stamps.remove_stamp(stamp.id)
            except (PdfError, OSError) as exc:
                self.message.setText(human_error(exc))
                return
            self.refresh(choose_neighbor=True)


class StampPickerDialog(QDialog):
    """Библиотека с явным подтверждением выбора для документа или редактора набора."""
    def __init__(self, parent, on_choose, *, action="Выбрать штамп"):
        super().__init__(parent)
        from .stamp_set_items import StampSetItems
        self.setWindowTitle("Библиотека штампов")
        self.on_choose = on_choose
        layout = QVBoxLayout(self)
        self.sources = QTabWidget()
        self.sources.setAccessibleName("Источник штампа")
        self.library = StampLibrary(self)
        self.set_items = StampSetItems(self)
        self.sources.addTab(self.library, "Штампы")
        self.sources.addTab(self.set_items, "Из наборов")
        layout.addWidget(self.sources, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.choose_button = buttons.button(QDialogButtonBox.Ok)
        self.choose_button.setText(action)
        self._single_ready = self.library.current_stamp() is not None
        self.choose_button.setEnabled(self._single_ready)
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._choose)
        self.library.chosen.connect(self._single_selected)
        self.set_items.selectionChanged.connect(self._sync_choice)
        self.sources.currentChanged.connect(self._refresh_source)
        for box in (self.library.list, self.set_items.list):
            box.itemDoubleClicked.connect(lambda _: self.choose_button.click())
            for key in (Qt.Key_Return, Qt.Key_Enter):
                QShortcut(QKeySequence(key), box, context=Qt.WidgetShortcut, activated=self.choose_button.click)
        layout.addWidget(buttons)
        self.resize(QSize(600, 500).boundedTo(parent.screen().availableSize() - QSize(20, 60)))

    def open(self):
        self._refresh_source()
        super().open()

    def _single_selected(self, data, _):
        self._single_ready = bool(data)
        self._sync_choice()

    def _sync_choice(self):
        enabled = (self.set_items.list.currentRow() >= 0 if self.sources.currentWidget() is self.set_items
                   else self._single_ready)
        self.choose_button.setEnabled(enabled)

    def _refresh_source(self, *_):
        self.sources.currentWidget().refresh()
        self._sync_choice()

    def _choose(self):
        source = self.sources.currentWidget()
        try:
            choice = source.selected_png()
            if choice is None:
                return
            self.on_choose(*choice)
        except (OSError, PdfError) as exc:
            source.message.setText(human_error(exc))
            return
        self.accept()


def fitted_stamp_rect(png, page_size, bounds=None):
    """Вписать штамп в рамку на листе без изменения пропорций и левого верхнего угла."""
    if bounds is None:
        bounds = NRect(.1, .1, .4, .4)
    data = QBuffer()
    data.setData(png)
    data.open(QIODevice.ReadOnly)
    size = QImageReader(data, b"PNG").size()
    if size.isEmpty():
        raise PdfError("Не удалось определить размер изображения штампа.")
    width, height = page_size
    scale = min((bounds.x1 - bounds.x0) * width / size.width(),
                (bounds.y1 - bounds.y0) * height / size.height())
    return NRect(bounds.x0, bounds.y0, min(bounds.x1, bounds.x0 + size.width() * scale / width),
                 min(bounds.y1, bounds.y0 + size.height() * scale / height))
