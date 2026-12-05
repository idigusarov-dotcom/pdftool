"""Локальная правка многослойной расстановки штампов на образцах страниц."""
from dataclasses import replace

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImageReader, QPainter, QPen
from PySide6.QtWidgets import (QCheckBox, QDialog, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QListWidget, QMenu, QScrollArea,
                               QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from ..core import stamp_sets
from ..core.pdfutil import Cancelled, NRect, PdfError, human_error
from ..core.stamps import StampPlacement
from . import style
from .widgets import big_button, progress_window

_A4 = (595.28, 841.89)  # размеры исходного листа нового набора в пунктах PDF


class _PagePreview(QWidget):
    selected = Signal(int)
    moved = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Предпросмотр страницы с выбранным штампом")
        self.setToolTip("Выберите штамп или перетащите его по листу")
        self.setMinimumSize(86, 108)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.page_size = _A4
        self.layers = []
        self.images = {}
        self.current = -1
        self.drag_offset = None

    def show_page(self, placements, row, page_size):
        self.page_size = page_size
        self.current = row
        page = placements[row].page if row >= 0 else None
        self.layers = [(i, p) for i, p in enumerate(placements) if p.page == page]
        visible = {p.png for _, p in self.layers}
        self.images = {png: img for png, img in self.images.items() if png in visible}
        for png in visible - self.images.keys():
            data = QBuffer()
            data.setData(png)
            data.open(QIODevice.ReadOnly)
            reader = QImageReader(data, b"PNG")
            size = reader.size()
            if size.isValid() and max(size.width(), size.height()) > 384:
                reader.setScaledSize(size.scaled(384, 384, Qt.KeepAspectRatio))
            self.images[png] = reader.read()
        self.update()

    def paper(self):
        area = QRectF(self.rect()).adjusted(7, 7, -7, -7)
        w, h = self.page_size
        scale = min(area.width() / w, area.height() / h)
        paper = QRectF(0, 0, w * scale, h * scale)
        paper.moveCenter(area.center())
        return paper

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        colors = style.colors()
        painter.fillRect(self.rect(), QColor(colors["page"]))
        paper = self.paper()
        painter.setPen(QColor(colors["border_strong"]))
        painter.setBrush(Qt.white)
        painter.drawRect(paper)
        selected = None
        for row, item in self.layers:
            rect = item.rect
            dest = QRectF(paper.left() + rect.x0 * paper.width(), paper.top() + rect.y0 * paper.height(),
                          (rect.x1 - rect.x0) * paper.width(), (rect.y1 - rect.y0) * paper.height())
            painter.drawImage(dest, self.images[item.png])
            if row == self.current:
                selected = dest
        if selected is not None:
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor("#00788a"), 2, Qt.DashLine))
            painter.drawRect(selected)
        painter.end()

    def _point(self, event):
        paper = self.paper()
        return QPointF((event.position().x() - paper.x()) / paper.width(),
                       (event.position().y() - paper.y()) / paper.height())

    def mousePressEvent(self, event):
        self.drag_offset = None
        if event.button() == Qt.LeftButton:
            point = self._point(event)
            for i, item in reversed(self.layers):
                r = item.rect
                if r.x0 <= point.x() <= r.x1 and r.y0 <= point.y() <= r.y1:
                    self.selected.emit(i)
                    self.drag_offset = point - QPointF(r.x0, r.y0)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag_offset is not None and event.buttons() & Qt.LeftButton:
            point = self._point(event) - self.drag_offset
            self.moved.emit(point.x(), point.y())
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.drag_offset = None
        super().mouseReleaseEvent(event)


class StampSetEditor(QDialog):
    def __init__(self, parent, uid, contents):
        super().__init__(parent)
        self.setWindowTitle("Изменить набор штампов" if uid else "Новый набор штампов")
        self.uid, self.saved_id = uid, None
        self.revision = contents.revision if uid else None
        self.placements = list(contents.placements) if uid else []
        self.names = list(contents.names) if uid else []
        self.page_sizes = dict(contents.page_sizes) if uid else {0: _A4}
        self.picker = None

        outer = QVBoxLayout(self)
        scroll = QScrollArea(widgetResizable=True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(2, 0, 5, 0)
        self.name = QLineEdit(contents.name if uid else "")
        self.name.setAccessibleName("Название набора")
        self.name.setMaxLength(120)
        self.name.setPlaceholderText("Название набора")
        name_label = QLabel("Название набора")
        name_label.setBuddy(self.name)
        layout.addWidget(name_label)
        layout.addWidget(self.name)

        overview = QHBoxLayout()
        layers = QVBoxLayout()
        self.list = QListWidget()
        self.list.setAccessibleName("Штампы в порядке наложения")
        self.list.setToolTip("Штампы внизу списка печатаются поверх предыдущих")
        self.list.setMinimumSize(70, 72)
        self.list.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        layers.addWidget(self.list, 1)
        tools = QHBoxLayout()
        self.btn_tools = big_button("Действия")
        menu = QMenu(self.btn_tools)
        self.action_add = menu.addAction("Добавить штамп…", lambda: self._pick(False))
        self.action_replace = menu.addAction("Заменить штамп…", lambda: self._pick(True))
        self.btn_tools.setMenu(menu)
        tools.addWidget(self.btn_tools)
        self.btn_up = big_button("", lambda: self._move(-1), icon_name="chevron-up",
                                 tip="Переместить выше в списке, ближе к заднему плану")
        self.btn_down = big_button("", lambda: self._move(1), icon_name="chevron-down",
                                   tip="Переместить ниже в списке, ближе к переднему плану")
        self.btn_duplicate = big_button("", self._duplicate, icon_name="copy", tip="Дублировать выбранный штамп")
        self.btn_remove = big_button("", self._remove, icon_name="trash-2", tip="Убрать выбранный штамп из набора")
        for button in (self.btn_up, self.btn_down, self.btn_duplicate, self.btn_remove):
            button.setFixedWidth(max(31, button.iconSize().width() + 16))
            tools.addWidget(button)
        layers.addLayout(tools)
        overview.addLayout(layers, 1)
        self.preview = _PagePreview()
        self.preview.selected.connect(self.list.setCurrentRow)
        self.preview.moved.connect(self._position)
        overview.addWidget(self.preview, 1)
        layout.addLayout(overview, 1)

        fields = QWidget()
        grid = QGridLayout(fields)
        grid.setContentsMargins(0, 0, 0, 0)
        self.fields = fields
        self.stamp_name = QLineEdit()
        self.stamp_name.setMaxLength(120)
        self.page = QSpinBox()
        self.page.setRange(1, max(99999, max(self.page_sizes) + 1))
        self.page.setKeyboardTracking(False)
        measures = []
        for lower in (0., 0., .01, .01):
            field = QDoubleSpinBox()
            field.setRange(lower, 100.)
            field.setSuffix(" %")
            field.setDecimals(2)
            field.setSingleStep(.5)
            field.setKeyboardTracking(False)
            measures.append(field)
        self.left, self.top, self.width_percent, self.height_percent = measures
        for i, (title, field) in enumerate((("Название штампа", self.stamp_name), ("Страница", self.page),
                                           ("Слева", self.left), ("Сверху", self.top),
                                           ("Ширина", self.width_percent), ("Высота", self.height_percent))):
            label = QLabel(title)
            label.setBuddy(field)
            field.setAccessibleName(title)
            grid.addWidget(label, 2 * (i // 2), i % 2)
            grid.addWidget(field, 2 * (i // 2) + 1, i % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.keep_ratio = QCheckBox("Сохранять пропорции")
        self.keep_ratio.setChecked(True)
        grid.addWidget(self.keep_ratio, 6, 0, 1, 2)
        layout.addWidget(fields)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.PlainText)
        self.message.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.message.hide()
        outer.addWidget(self.message)
        footer = QHBoxLayout()
        self.btn_cancel = big_button("Отмена", self.reject)
        self.btn_save_as = big_button("Сохранить как…", lambda: self._save(True))
        self.btn_save = big_button("Сохранить", lambda: self._save(False), primary=True)
        self.btn_save_as.setVisible(bool(uid))
        footer.addWidget(self.btn_cancel)
        footer.addStretch()
        footer.addWidget(self.btn_save_as)
        footer.addWidget(self.btn_save)
        outer.addLayout(footer)
        for button in (self.btn_up, self.btn_down, self.btn_duplicate, self.btn_remove, self.btn_tools,
                       self.btn_cancel, self.btn_save_as, self.btn_save):
            button.setAutoDefault(False)
            button.setFocusPolicy(Qt.StrongFocus)
        self.list.currentRowChanged.connect(self._select)
        self.stamp_name.textChanged.connect(self._rename_stamp)
        self.page.valueChanged.connect(self._change_page)
        self.left.valueChanged.connect(lambda value: self._geometry("x", value))
        self.top.valueChanged.connect(lambda value: self._geometry("y", value))
        self.width_percent.valueChanged.connect(lambda value: self._geometry("w", value))
        self.height_percent.valueChanged.connect(lambda value: self._geometry("h", value))
        self._refresh_list(0)
        if not uid:
            self._notice("Откройте «Действия» и добавьте первый штамп.")
        self.resize(QSize(640, 590).boundedTo(parent.screen().availableSize() - QSize(20, 54)))

    def _notice(self, text):
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def _refresh_list(self, row):
        with QSignalBlocker(self.list):
            self.list.clear()
            for name, item in zip(self.names, self.placements):
                self.list.addItem(f"{name} · стр. {item.page + 1}")
            self.list.setCurrentRow(min(row, len(self.names) - 1))
        self._select(self.list.currentRow())

    def _select(self, row):
        active = row >= 0
        self.fields.setEnabled(active)
        self.action_replace.setEnabled(active)
        self.btn_duplicate.setEnabled(active)
        self.btn_remove.setEnabled(active)
        self.btn_up.setEnabled(row > 0)
        self.btn_down.setEnabled(active and row + 1 < len(self.names))
        self.btn_save.setEnabled(active)
        self.btn_save_as.setEnabled(active)
        with QSignalBlocker(self.stamp_name):
            self.stamp_name.setText(self.names[row] if active else "")
        with QSignalBlocker(self.page):
            self.page.setValue(self.placements[row].page + 1 if active else 1)
        self._sync_geometry()

    def _sync_geometry(self):
        row = self.list.currentRow()
        if row >= 0:
            rect = self.placements[row].rect
            for field, value in ((self.left, rect.x0), (self.top, rect.y0),
                                 (self.width_percent, rect.x1 - rect.x0), (self.height_percent, rect.y1 - rect.y0)):
                with QSignalBlocker(field):
                    field.setValue(100 * value)
        size = self.page_sizes[self.placements[row].page] if row >= 0 else _A4
        self.preview.show_page(self.placements, row, size)

    def _row_text(self, row):
        self.list.item(row).setText(f"{self.names[row]} · стр. {self.placements[row].page + 1}")

    def _rename_stamp(self, name):
        row = self.list.currentRow()
        if row >= 0:
            self.names[row] = name
            self._row_text(row)

    def _change_page(self, number):
        row = self.list.currentRow()
        if row < 0:
            return
        item = self.placements[row]
        source = self.page_sizes[item.page]
        destination = self.page_sizes.setdefault(number - 1, source)
        rect = stamp_sets.on_page(item.rect, source, destination)
        self.placements[row] = replace(item, page=number - 1, rect=rect)
        self._row_text(row)
        self._sync_geometry()

    def _position(self, x, y):
        row = self.list.currentRow()
        if row >= 0:
            r = self.placements[row].rect
            self._set_geometry(row, x, y, r.x1 - r.x0, r.y1 - r.y0)

    def _geometry(self, component, percent):
        row = self.list.currentRow()
        if row < 0:
            return
        r = self.placements[row].rect
        x, y, w, h = r.x0, r.y0, r.x1 - r.x0, r.y1 - r.y0
        value = percent / 100
        if component == "w":
            if self.keep_ratio.isChecked():
                h *= value / w
            w = value
        elif component == "h":
            if self.keep_ratio.isChecked():
                w *= value / h
            h = value
        elif component == "x":
            x = value
        else:
            y = value
        self._set_geometry(row, x, y, w, h)

    def _set_geometry(self, row, x, y, w, h):
        scale = max(1., w, h)
        w, h = w / scale, h / scale
        x, y = max(0., min(x, 1. - w)), max(0., min(y, 1. - h))
        self.placements[row] = replace(self.placements[row], rect=NRect(x, y, x + w, y + h))
        self._sync_geometry()

    def _move(self, step):
        row = self.list.currentRow()
        new = row + step
        if row >= 0 and 0 <= new < len(self.placements):
            for values in (self.placements, self.names):
                values.insert(new, values.pop(row))
            self._refresh_list(new)

    def _duplicate(self):
        row = self.list.currentRow()
        if row >= 0:
            self.placements.insert(row + 1, self.placements[row])
            self.names.insert(row + 1, self.names[row])
            self._refresh_list(row + 1)

    def _remove(self):
        row = self.list.currentRow()
        if row >= 0:
            self.placements.pop(row)
            self.names.pop(row)
            self._refresh_list(row)
            if not self.placements:
                self._notice("Чтобы сохранить набор, добавьте штамп через «Действия».")

    def _pick(self, replacing):
        from .stamp_library import StampPickerDialog
        if self.picker is not None:
            self.picker.deleteLater()
        callback = self.replace_stamp if replacing else self.insert_stamp
        action = "Заменить штамп" if replacing else "Добавить штамп"
        self.picker = StampPickerDialog(self, callback, action=action)
        self.picker.open()

    def insert_stamp(self, png, name):
        from .stamp_library import fitted_stamp_rect
        row = self.list.currentRow()
        page = self.placements[row].page if row >= 0 else min(self.page_sizes)
        rect = fitted_stamp_rect(png, self.page_sizes[page])
        self.placements.append(StampPlacement(page, rect, png))
        self.names.append(name)
        self._refresh_list(len(self.names) - 1)
        self._notice("")

    def replace_stamp(self, png, name):
        from .stamp_library import fitted_stamp_rect
        row = self.list.currentRow()
        if row >= 0:
            item = self.placements[row]
            rect = fitted_stamp_rect(png, self.page_sizes[item.page], item.rect)
            self.placements[row] = StampPlacement(item.page, rect, png)
            self.names[row] = name
            self._refresh_list(row)

    def _save(self, as_new):
        if not self.placements:
            return
        name = self.name.text()
        if as_new:
            name, ok = QInputDialog.getText(self, "Сохранить вариант", "Название нового набора",
                                            QLineEdit.Normal, f"{name[:110]} (копия)")
            if not ok:
                return
        args = (name, tuple(self.placements), tuple(self.names), dict(self.page_sizes))
        try:
            with progress_window(self, "Сохраняем набор штампов…") as job:
                if as_new or self.uid is None:
                    saved = job.run(stamp_sets.save_set, *args)
                else:
                    saved = job.run(stamp_sets.update_set, self.uid, *args, expected_revision=self.revision)
        except Cancelled:
            return
        except (PdfError, OSError) as exc:
            self._notice(human_error(exc))
            return
        self.saved_id = saved.id
        self.accept()
