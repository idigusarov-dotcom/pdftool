"""Редактирование текста, сканов и полей произвольного PDF."""
from __future__ import annotations

import os
import re
from dataclasses import replace

import pymupdf as pdf
from PySide6.QtCore import QEvent, QPointF, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QKeySequence, QPainterPath, QPen, QPixmap, QShortcut, QTransform
from PySide6.QtWidgets import (QBoxLayout, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QGraphicsView, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressDialog,
                               QPushButton, QScrollArea, QSizePolicy, QSpinBox, QToolButton, QVBoxLayout, QWidget)

from ..core import ocr
from ..core import textedit as editor
from ..core.intake import file_label
from ..core.pdfutil import Cancelled, NRect, PdfError, human_error, page_derotation, safe_output_path
from . import stamp_output, style
from .stamp_overlay import StampOverlay
from .stamp_target import text_layout
from .chrome import DropZone, FileStartPanel, ScreenHeader
from .infra import UndoMixin
from .thumbs import page_pixmap, visible_rows
from .tour import Step
from .widgets import (PageView, ask_open_pdf, ask_save, big_button, error, info, open_document, progress_window,
                      zoom_bar)

MODES = {
    "line": ("Изменить строку", "Щёлкните по строке, которую хотите изменить. Tab — следующая строка, Enter — править."),
    "add": ("Добавить текст", "Обведите место для новой надписи."),
    "block": ("Заменить абзац", "Обведите строки целиком. Новый текст будет перенесён внутри рамки."),
    "scan": ("Исправить скан", "Обведите текст на скане. Участок закрасится цветом бумаги вокруг него. "
             "«Взять цвет» копирует ручку или маркер, «Рисовать» проводит линию этим цветом."),
    "field": ("Заполнить поле", "Щёлкните по полю PDF-формы. Tab — следующее поле, Enter — заполнить."),
    "retouch": ("Рисовать и стирать", "Обведите участок страницы. В нём можно рисовать и стирать цветом бумаги. "
                "Закрашенное содержимое остаётся в PDF."),
}

EDIT_KEYS = "Enter — применить, Esc — отмена, Tab — применить и перейти к следующей строке."


def same_path(a, b):
    """Один и тот же файл, даже если путь записан по-разному (C:/x и C:\\X на Windows)."""
    if not a or not b:
        return False
    norm = lambda p: os.path.normcase(os.path.normpath(os.path.abspath(p)))
    return norm(a) == norm(b)


def seen_rect(rect, page):
    """Прямоугольник так, как его видно на экране. Цели хранятся без /Rotate."""
    box = pdf.Rect(rect)
    if page is not None and page.rotation:
        box = box * ~page_derotation(page)
    return box


def reading_order(targets, page=None):
    """Строки в порядке чтения на экране: сверху вниз, в строке — слева направо."""
    def key(t):
        r = seen_rect(t.rect, page)
        return round(r.y0 / max(2.0, r.height * 0.6)), r.x0
    return sorted(targets, key=key)


class TextView(PageView):
    picked = Signal(object)
    missed = Signal()
    sampled = Signal(object)        # точка, с которой берётся цвет ручки или маркера
    drawn = Signal(object)          # точки линии в неповёрнутых координатах

    def __init__(self):
        super().__init__()
        self.draw_enabled = False
        self.setMouseTracking(True)
        self.setAccessibleName("Страница PDF")
        self.page = None
        self.targets = []
        self.mode = "line"
        self.tool = "cover"        # на скане: cover — закрасить, pick — взять цвет, draw — рисовать
        self.pen_color = QColor("#1a2744")
        self.pen_width = 2.0
        self.start = None
        self._stroke = None
        self._ink_item = None
        self.preview_item = None
        self.highlight = None
        self.current = None         # строка, выбранная с клавиатуры
        self.marks = []
        self.setFocusPolicy(Qt.StrongFocus)

    def sizeHint(self):
        # Без этого подсказка размера страницы (~334×472) выталкивала нижнюю панель за край окна 720 px.
        return QSize(480, 260)

    def minimumSizeHint(self):
        return QSize(200, 160)

    def display(self, doc, number):
        page = doc[number]
        dpi = max(1, min(135, int(2200 * 72 / max(page.rect.width, page.rect.height))))
        self.set_page(page_pixmap(doc, number, dpi), page_number=number)
        self.page = page
        self.to_raw = page_derotation(page)
        self.to_display = ~self.to_raw
        self.preview_item = None
        self.start = None
        self._stroke = None
        self._ink_item = None
        pen = QPen(QColor("#0879db"), 2)
        pen.setCosmetic(True)
        self.highlight = self.scene().addRect(QRectF(), pen, QColor(44, 143, 239, 34))
        self.highlight.setZValue(2)
        self.highlight.hide()
        self.marks = []
        self.current = None

    def scene_rect(self, rect):
        box = pdf.Rect(rect) * self.to_display
        w, h = self._size()
        sx, sy = w / self.page.rect.width, h / self.page.rect.height
        return QRectF(box.x0 * sx, box.y0 * sy, box.width * sx, box.height * sy)

    def preview_scale(self):
        return min(self._size()[0] / self.page.rect.width, self._size()[1] / self.page.rect.height)

    def show_text_preview(self, image):
        if self.preview_item is None:
            self.preview_item = self.scene().addPixmap(QPixmap())
            self.preview_item.setParentItem(self.page_item)
            self.preview_item.setZValue(.5)
            self.preview_item.setTransformationMode(Qt.SmoothTransformation)
        rgb = QImage(image.samples, image.width, image.height, image.stride, QImage.Format_RGB888).copy()
        self.preview_item.setPixmap(QPixmap.fromImage(rgb))
        self.preview_item.setOffset(image.x, image.y)
        scale = self.preview_scale()
        w, h = self._size()
        self.preview_item.setTransform(QTransform.fromScale(w / self.page.rect.width / scale,
                                                          h / self.page.rect.height / scale))

    def clear_text_preview(self):
        if self.preview_item is not None:
            self.scene().removeItem(self.preview_item)
            self.preview_item = None

    def mark(self, rects):
        """Подсветка уже изменённых мест текущей страницы."""
        for item in self.marks:
            self.scene().removeItem(item)
        self.marks = []
        if self.page is None:
            return
        pen = QPen(QColor("#1f9d55"), 1.5, Qt.DashLine)
        pen.setCosmetic(True)
        for rect in rects:
            item = self.scene().addRect(self.scene_rect(rect).adjusted(-1, -1, 1, 1), pen, QColor(31, 157, 85, 28))
            item.setZValue(1)
            item.setToolTip("Изменено")
            self.marks.append(item)

    def step(self, delta):
        """Tab/Shift+Tab: выбрать следующую/предыдущую строку или поле."""
        order = reading_order(self.targets, self.page)
        if not order:
            return None
        if self.current in order:
            index = (order.index(self.current) + delta) % len(order)
        else:
            index = 0 if delta > 0 else len(order) - 1
        self.current = order[index]
        self.outline(self.current.rect)
        self.ensureVisible(self.scene_rect(self.current.rect), 40, 40)
        return self.current

    def event(self, event):
        # Tab в QGraphicsView обычно уводит фокус; здесь он переключает строки.
        if (event.type() == QEvent.KeyPress and self.mode in ("line", "field") and self.targets
                and event.key() in (Qt.Key_Tab, Qt.Key_Backtab)):
            self.step(-1 if event.key() == Qt.Key_Backtab or event.modifiers() & Qt.ShiftModifier else 1)
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if self.mode in ("line", "field") and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_F2):
            target = self.current or self.step(1)
            if target is not None:
                self.picked.emit(target)
            event.accept()
            return
        if event.key() == Qt.Key_Escape and self.current is not None:
            self.current = None
            self.outline()
            event.accept()
            return
        super().keyPressEvent(event)

    def point(self, event):
        pos = self.mapToScene(event.position().toPoint())
        w, h = self._size()
        return pdf.Point(pos.x() * self.page.rect.width / w,
                         pos.y() * self.page.rect.height / h) * self.to_raw

    def _scene_point(self, p):
        shown = pdf.Point(p) * self.to_display
        w, h = self._size()
        return QPointF(shown.x * w / self.page.rect.width, shown.y * h / self.page.rect.height)

    def cancel_stroke(self):
        self._stroke = None
        if self._ink_item is not None and self._ink_item.scene() is not None:
            self.scene().removeItem(self._ink_item)
        self._ink_item = None

    def _paint_stroke(self, pts):
        path = QPainterPath()
        scene_pts = [self._scene_point(p) for p in pts]
        w, _h = self._size()
        px = max(1.0, self.pen_width * w / max(self.page.rect.width, 1))
        if len(scene_pts) == 1:
            path.addEllipse(scene_pts[0], px / 2, px / 2)
        else:
            path.moveTo(scene_pts[0])
            for q in scene_pts[1:]:
                path.lineTo(q)
        pen = QPen(self.pen_color, 0 if len(pts) == 1 else px)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        if self._ink_item is None or self._ink_item.scene() is None:
            self._ink_item = self.scene().addPath(path, pen)
            self._ink_item.setZValue(4)
        else:
            self._ink_item.setPath(path)
            self._ink_item.setPen(pen)
        self._ink_item.setBrush(self.pen_color if len(pts) == 1 else Qt.NoBrush)

    def outline(self, rect=None, overflow=False):
        if self.highlight is None:
            return
        if rect is None:
            self.highlight.hide()
            return
        pen = self.highlight.pen()
        pen.setColor(QColor("#c63730" if overflow else "#0879db"))
        self.highlight.setPen(pen)
        self.highlight.setBrush(QColor(198, 55, 48, 34) if overflow else QColor(44, 143, 239, 34))
        self.highlight.setRect(self.scene_rect(rect))
        self.highlight.show()

    def hit(self, point):
        hits = [t for t in self.targets if point in pdf.Rect(t.rect)]
        return min(hits, key=lambda t: pdf.Rect(t.rect).get_area(), default=None)

    def region(self, end):
        return pdf.Rect(self.start, end).normalize() & editor.bounds(self.page)

    def mouseMoveEvent(self, event):
        if self.page is not None:
            p = self.point(event)
            if self._stroke is not None:
                if p in editor.bounds(self.page):
                    last = self._stroke[-1]
                    if abs(p.x - last.x) + abs(p.y - last.y) >= 0.35:
                        self._stroke.append(p)
                        self._paint_stroke(self._stroke)
                event.accept()
                return
            if self.start is not None:
                self.outline(self.region(p))
            else:
                target = self.hit(p)
                if target is None and self.current is not None:
                    target = self.current
                self.outline(target.rect if target else None)
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if self.page is not None and event.button() == Qt.LeftButton:
            p = self.point(event)
            if p in editor.bounds(self.page):
                if self.mode in ("line", "field"):
                    self.setFocus()
                    target = self.hit(p)
                    if target:
                        self.current = target
                        self.picked.emit(target)
                    else:
                        self.missed.emit()
                elif self.mode == "scan" and self.tool == "pick":
                    self.sampled.emit(p)
                elif self.mode == "scan" and self.tool == "draw":
                    self._stroke = [p]
                    self._paint_stroke(self._stroke)
                else:
                    self.start = p
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._stroke is not None and event.button() == Qt.LeftButton:
            p = self.point(event)
            if p in editor.bounds(self.page):
                last = self._stroke[-1]
                if abs(p.x - last.x) + abs(p.y - last.y) >= 0.35:
                    self._stroke.append(p)
            pts = tuple((float(p.x), float(p.y)) for p in self._stroke)
            self.cancel_stroke()
            if pts:
                self.drawn.emit(pts)
            event.accept()
            return
        if self.start is not None and event.button() == Qt.LeftButton:
            area = self.region(self.point(event))
            self.start = None
            if area.width >= 3 and area.height >= 3:
                self.picked.emit(editor.Target(tuple(area)))
            self.outline()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class EditablePage(QGraphicsView):
    """Фрагмент той же сцены PDF с единственным полем ввода рядом с редактируемым местом."""

    def __init__(self, source, area, field, single_line):
        super().__init__(source.scene())
        self.source = source
        self.area = area
        self.field = field
        self._manual_zoom = False
        self.setRenderHints(source.renderHints())
        self.setInteractive(False)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAccessibleName("Правка на странице")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setMinimumSize(250, 160)
        self.setBackgroundBrush(QColor(style.colors()["page"]))
        field.setParent(self.viewport())
        field.setAccessibleName("Текст на странице")
        field.setPlaceholderText("Введите текст")
        field.setFixedHeight(field.fontMetrics().lineSpacing() * (1 if single_line else 3) + 18)
        field.show()
        self.setFocusProxy(field)

    def position_field(self):
        if self.source.page is None:
            return
        box = self.source.scene_rect(self.area)
        w, h = self.viewport().width(), self.viewport().height()
        if self._manual_zoom:
            self.field.setGeometry(6, self.viewport().geometry().bottom() + 4, max(1, w - 12), self.field.height())
            return
        # Разместить полный результат набора и каретку в одном поле зрения.
        scale = max(.01, min(1.25, (w - 24) / max(1, box.width()),
                             (h - self.field.height() - 24) / max(1, box.height())))
        self.setTransform(QTransform.fromScale(scale, scale))
        # У края страницы centerOn ограничен границами сцены. Поля этого
        # представления оставляют место для каретки, не меняя основной просмотр.
        self.setSceneRect(box.adjusted(-w / scale, -h / scale, w / scale, h / scale))
        self.centerOn(box.center() + QPointF(0, self.field.height() / (2 * scale)))
        visible = self.mapFromScene(box).boundingRect()
        width = min(max(180, visible.width() + 16), max(1, w - 12))
        left = max(6, min(visible.left(), w - width - 6))
        top = visible.bottom() + 4
        if top + self.field.height() > h - 4:
            top = max(4, visible.top() - self.field.height() - 4)
        self.field.setGeometry(left, top, width, self.field.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.position_field()

    def zoom(self, factor):
        scale = max(.01, min(8.0, self.transform().m11() * factor))
        if not self._manual_zoom:
            self._set_manual_zoom(True)
        self.setSceneRect(self.scene().sceneRect().adjusted(-self.width() / scale, -self.height() / scale,
                                                           self.width() / scale, self.height() / scale))
        self.setTransform(QTransform.fromScale(scale, scale))
        self.position_field()

    def zoom_in(self):
        self.zoom(1.5)

    def zoom_out(self):
        self.zoom(1 / 1.5)

    def fit(self):
        if self._manual_zoom:
            self._set_manual_zoom(False)
        self.position_field()

    def _set_manual_zoom(self, on):
        # При увеличении страницу можно двигать отдельно от каретки. Поле в
        # нижнем отступе не закрывает ни одной буквы в видимой области страницы.
        focused = self.field.hasFocus()
        self._manual_zoom = on
        self.field.setParent(self if on else self.viewport())
        self.setViewportMargins(0, 0, 0, self.field.height() + 8 if on else 0)
        self.field.show()
        if focused:
            self.field.setFocus()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            self.zoom(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)
            event.accept()
        elif self._manual_zoom:
            super().wheelEvent(event)
        else:
            event.ignore()

    def viewportEvent(self, event):
        if event.type() == QEvent.NativeGesture and event.gestureType() == Qt.ZoomNativeGesture:
            self.zoom(1 + event.value())
            return True
        return super().viewportEvent(event)


class EditDialog(QDialog):
    def __init__(self, tab, target):
        super().__init__(tab)
        self.tab, self.target = tab, target
        mode = tab.mode.currentData()
        self.setWindowTitle(MODES[mode][0])
        self.resize(500, 360)
        outer = QVBoxLayout(self)
        details = QWidget()
        layout = QVBoxLayout(details)
        layout.setContentsMargins(0, 0, 4, 0)
        self.details_scroll = QScrollArea()
        self.details_scroll.setAccessibleName("Параметры правки и сообщения")
        self.details_scroll.setFrameShape(QScrollArea.NoFrame)
        self.details_scroll.setWidgetResizable(True)
        self.details_scroll.setWidget(details)
        self.details_scroll.setMinimumHeight(72)
        options = QWidget()
        form = QFormLayout(options)
        form.setContentsMargins(0, 0, 0, 0)
        self.input = QPlainTextEdit(self)
        self.choice = None
        self.checkbox = None
        self.custom_fonts = {}
        self.advance = 0            # после «Применить»: 1 — следующая строка, -1 — предыдущая
        self.original_value = None
        self.preview = None
        self.text_rect = None
        self.color = QColor.fromRgb(0xff000000 | target.color)
        if mode == "field":
            layout.addWidget(options)
            field = next((w for w in tab.view.page.widgets() if w.field_name == target.text and
                          w.rect == pdf.Rect(target.rect)), None)
            if field is None:
                raise PdfError("Поле больше не найдено на странице. Обновите страницу и выберите его снова.")
            if field.field_flags & pdf.PDF_FIELD_IS_READ_ONLY:
                raise PdfError("Поле доступно только для чтения.")
            if field.field_type == pdf.PDF_WIDGET_TYPE_TEXT:
                self.original_value = field.field_value or ""
                self.input.setPlainText(self.original_value)
                form.addRow(field.field_name, self.input)
            elif field.field_type == pdf.PDF_WIDGET_TYPE_CHECKBOX:
                self.checkbox = QCheckBox(field.field_name)
                self.checkbox.setChecked(field.field_value == field.on_state())
                self.original_value = "1" if self.checkbox.isChecked() else "0"
                form.addRow(self.checkbox)
            elif field.field_type in (pdf.PDF_WIDGET_TYPE_COMBOBOX, pdf.PDF_WIDGET_TYPE_LISTBOX):
                self.choice = QComboBox()
                self.choice.addItems(field.choice_values or [])
                self.choice.setCurrentText(field.field_value or "")
                self.original_value = field.field_value or ""
                form.addRow(field.field_name, self.choice)
            else:
                raise PdfError("Этот тип поля доступен только для просмотра.")
        else:
            value = target.text
            if mode == "block":
                value = tab.view.page.get_textbox(pdf.Rect(target.rect))
            self.original_value = value
            self.input.setPlainText(value)
            self.page_editor = EditablePage(tab.view, target.rect, self.input, mode == "line")
            outer.addWidget(self.page_editor, 2)
            self.resize(620, 420)
            if mode == "line":
                self.input.setTabChangesFocus(False)
                self.input.installEventFilter(self)
                self.input.moveCursor(self.input.textCursor().MoveOperation.End)
            row = QHBoxLayout()
            self.options_toggle = big_button("Параметры текста", tip="Шрифт, размер, цвет и выравнивание")
            self.options_toggle.setCheckable(True)
            self.options_toggle.toggled.connect(options.setVisible)
            row.addWidget(self.options_toggle)
            if mode == "scan":
                row.addWidget(big_button("Распознать текст", self.recognize,
                                         tip="Распознать русский и английский текст в рамке"))
            row.addStretch(1)
            layout.addLayout(row)
            layout.addWidget(options)
            options.hide()
            self.font = QComboBox()
            if mode == "line":
                self.font.addItem("Как в документе", "Как в документе")
                self.font.setItemText(0, f"Как в документе ({target.font})")
            for name in ("Inter", "Inter SemiBold", "Helvetica", "Times-Roman", "Courier"):
                self.font.addItem(name, name)
            fonts = QHBoxLayout()
            fonts.addWidget(self.font, 1)
            browse = big_button("Из файла…", self.load_font, tip="Выбрать шрифт в формате TTF или OTF")
            fonts.addWidget(browse)
            form.addRow("Шрифт", fonts)
            self.size = QDoubleSpinBox()
            self.size.setDecimals(2)
            self.size.setRange(1, 400)
            self.size.setValue(target.size)
            self.initial_size = self.size.value()
            self.size.setSuffix(" пт")
            form.addRow("Размер", self.size)
            self.color_button = QPushButton()
            self.update_color()
            self.color_button.clicked.connect(self.choose_color)
            form.addRow("Цвет", self.color_button)
            self.align = QComboBox()
            self.align.addItems(["По левому краю", "По центру", "По правому краю"])
            form.addRow("Выравнивание", self.align)
        if self.choice is not None or self.checkbox is not None:
            self.input.hide()
        if mode != "field":
            self.font_hint = QLabel()
            self.font_hint.setWordWrap(True)
            layout.addWidget(self.font_hint)
            self.preview_timer = QTimer(self, singleShot=True, interval=160)
            self.preview_timer.timeout.connect(self.refresh_preview)
            for signal in (self.font.currentIndexChanged, self.size.valueChanged,
                           self.align.currentIndexChanged, self.input.textChanged):
                signal.connect(lambda *_: self.preview_timer.start())
            self.preview_timer.start()
            self.fit_button = big_button("Уместить текст", self.fit_text,
                                         tip="Подобрать размер шрифта для этой рамки")
            self.expand_button = big_button("Расширить рамку", self.expand_frame,
                                            tip="Увеличить область набора с сохранением размера шрифта")
            fixes = QHBoxLayout()
            fixes.addWidget(self.fit_button)
            fixes.addWidget(self.expand_button)
            layout.addLayout(fixes)
            self.fit_button.setEnabled(False)
            self.expand_button.setEnabled(False)
        if mode in ("line", "field") and self.checkbox is None:
            keys = QLabel(EDIT_KEYS)
            keys.setWordWrap(True)
            keys.setProperty("role", "hint")
            layout.addWidget(keys)
            if mode == "field":
                self.input.installEventFilter(self)
            if self.choice is not None:
                self.choice.installEventFilter(self)
        if self.checkbox is not None:
            self.checkbox.installEventFilter(self)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        if mode != "field":
            layout.addStretch(1)
        outer.addWidget(self.details_scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.apply_button = apply_button = buttons.button(QDialogButtonBox.Ok)
        apply_button.setText("Применить")
        apply_button.setProperty("kind", "primary")
        apply_button.setDefault(True)
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.submit)
        buttons.rejected.connect(self.reject)
        if mode == "field":
            outer.addWidget(buttons)
        else:
            footer = zoom_bar(self.page_editor)
            footer.addWidget(buttons)
            outer.addLayout(footer)
        available = tab.screen().availableGeometry().size() - QSize(16, 48)
        self.resize(self.geometry().size().boundedTo(available))
        if mode != "field":
            self.input.setFocus()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers() & Qt.ShiftModifier:
                self.submit()
                return True
            if key in (Qt.Key_Tab, Qt.Key_Backtab):
                self.advance = -1 if key == Qt.Key_Backtab or event.modifiers() & Qt.ShiftModifier else 1
                self.submit()
                if not self.isVisible() or self.result() == QDialog.Accepted:
                    return True
                self.advance = 0
                return True
        return super().eventFilter(obj, event)

    def load_font(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите шрифт", "", "Шрифты (*.ttf *.otf)")
        if not path:
            return
        try:
            with open(path, "rb") as stream:
                data = stream.read()
            probe = editor.Edit(self.tab.number, self.tab.mode.currentData(), self.target, "", font_data=data)
            actual, _, _ = editor.choose_font(self.tab.view.page, probe)
        except Exception as exc:
            self.message.setText(human_error(exc))
            return
        self.custom_fonts[path] = data
        index = self.font.findData(path)
        if index < 0:
            self.font.addItem(actual.name, path)
            index = self.font.count() - 1
        self.font.setCurrentIndex(index)

    def current_edit(self):
        size = self.size.value()
        if size == self.initial_size and self.size.minimum() <= self.target.size <= self.size.maximum():
            size = self.target.size  # исходная точность может превышать две цифры на экране
        return editor.Edit(self.tab.number, self.tab.mode.currentData(), self.target, self.input.toPlainText(),
                           self.font.currentData(), size, self.color.rgb() & 0xffffff, self.align.currentIndex(),
                           self.custom_fonts.get(self.font.currentData()), text_rect=self.text_rect)

    def keeps_original(self, edit):
        return (edit.mode in ("line", "block") and bool(self.original_value)
                and edit.text == self.original_value and self.font.currentIndex() == 0
                and self.size.value() == self.initial_size and edit.color == edit.target.color
                and edit.align == 0 and edit.text_rect is None)

    def refresh_preview(self):
        self.preview_timer.stop()
        edit = self.current_edit()
        view = self.tab.view
        valid = False
        overflow = False
        area = edit.text_rect or edit.target.rect
        if self.keeps_original(edit):
            view.clear_text_preview()
            self.font_hint.setText("Исходное оформление")
            valid = True
        else:
            try:
                if self.preview is None:
                    targets = view.targets if edit.mode == "line" else None
                    self.preview = editor.TextPreview(view.page, edit, targets=targets)
                scale = view.preview_scale()
                pix, font = self.preview.render(edit, scale)
                view.show_text_preview(pix)
                area = tuple(pdf.Rect(*(v / scale for v in pix.irect)) * view.to_raw)
                self.font_hint.setText(f"Шрифт в PDF — {font}")
                valid = True
            except Exception as exc:
                overflow = isinstance(exc, editor.TextOverflow)
                message = human_error(exc)
                if overflow and self.preview is not None:
                    reason = message.partition(". ")[0].rstrip(".")
                    message = (f"{reason}. В красной рамке виден исходный участок страницы. "
                               "Нажмите «Уместить текст» или «Расширить рамку».")
                self.font_hint.setText(message)
                view.clear_text_preview()
        view.outline(edit.text_rect or edit.target.rect, overflow=overflow)
        self.page_editor.area = area
        self.page_editor.position_field()
        self.fit_button.setEnabled(overflow and self.preview is not None)
        self.expand_button.setEnabled(overflow and self.preview is not None)
        self.apply_button.setEnabled(valid)

    def fit_text(self):
        try:
            self.size.setValue(self.preview.fit_size(self.current_edit()))
            self.refresh_preview()
        except PdfError as exc:
            self.font_hint.setText(str(exc))

    def expand_frame(self):
        try:
            self.text_rect = self.preview.expand_box(self.current_edit())
            self.refresh_preview()
        except PdfError as exc:
            self.font_hint.setText(str(exc))

    def done(self, result):
        if hasattr(self, "preview_timer"):
            self.preview_timer.stop()
            self.tab.view.clear_text_preview()
            self.tab.view.outline()
            self.preview = None
        super().done(result)

    def update_color(self):
        chip = QPixmap(18, 18)
        chip.fill(self.color)
        self.color_button.setIcon(QIcon(chip))
        self.color_button.setText(self.color.name())
        self.color_button.setAccessibleName(f"Выбрать цвет текста, текущий цвет {self.color.name()}")
        self.color_button.setToolTip("Выбрать цвет текста")

    def choose_color(self):
        color = QColorDialog.getColor(self.color, self, "Цвет текста")
        if color.isValid():
            self.color = color
            self.update_color()
            self.preview_timer.start()

    def recognize(self):
        try:
            self.input.setPlainText(editor.recognize(self.tab.view.page, self.target.rect))
            self.message.setText("Проверьте распознанный текст." if self.input.toPlainText()
                                 else "Текст не распознан. Введите его вручную.")
        except Exception as exc:
            self.message.setText(human_error(exc))

    def submit(self):
        tab = self.tab
        mode = tab.mode.currentData()
        value = self.input.toPlainText()
        if self.checkbox is not None:
            value = "1" if self.checkbox.isChecked() else "0"
        elif self.choice is not None:
            value = self.choice.currentText()
        if mode == "field":
            if value == self.original_value:
                self.accept()
                return
            edit = editor.Edit(tab.number, mode, self.target, value)
        else:
            edit = self.current_edit()
            if self.keeps_original(edit):
                self.accept()
                return
            if self.preview_timer.isActive():
                self.refresh_preview()
            if not self.apply_button.isEnabled():
                return
        try:
            tab.change([edit])
        except Exception as exc:
            label = self.message if mode == "field" else self.font_hint
            label.setText(human_error(exc))
            return
        self.accept()


class TextTab(QWidget, UndoMixin):
    def __init__(self, *, fixed_document=False):
        super().__init__()
        self.fixed_document = fixed_document
        self.init_undo()
        self.path = ""
        self.doc = None
        self.source = None
        self.number = 0
        self.edits = []
        self.turns: dict[int, int] = {}
        self.opened_layout = None
        self.original_page_count = 0
        self.page_layout = None
        self.ink_rgb = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 16)
        if fixed_document:
            layout.setContentsMargins(8, 4, 8, 4)
        self.header = ScreenHeader("Текст", "Правьте текст, рисуйте и стирайте на странице или заполняйте формы.",
                                   ["Откройте файл", "Внесите правки", "Сохраните копию"])
        layout.addWidget(self.header)
        self.start = FileStartPanel("Откройте документ", "Перетащите PDF, Word или картинку для правки текста и рисунков",
                                   "Выбрать файл…", lambda: self.open(ask_open_pdf(self)))
        self.start.files.connect(self.accept_files)
        layout.addWidget(self.start, 1)
        self.editor = QWidget()
        layout.addWidget(self.editor, 1)
        layout = QVBoxLayout(self.editor)
        layout.setContentsMargins(0, 0, 0, 0)
        self.dz = DropZone("Открыть документ")
        self.dz.files.connect(self.accept_files)
        self.dz.clicked.connect(lambda: self.open(ask_open_pdf(self)))
        layout.addWidget(self.dz)
        self.toolbar = QBoxLayout(QBoxLayout.TopToBottom if fixed_document else QBoxLayout.LeftToRight)
        edit_tools = QHBoxLayout()
        find_tools = QHBoxLayout()
        self.toolbar.addLayout(edit_tools)
        self.toolbar.addLayout(find_tools, 1)
        self.mode = QComboBox()
        self.mode.setAccessibleName("Инструмент редактирования")
        for key, (name, _) in MODES.items():
            self.mode.addItem(name, key)
        edit_tools.addWidget(self.mode)
        self.btn_left = big_button("Влево", lambda: self.rotate_current(-90), icon_name="rotate-ccw",
                                   tip="Повернуть эту страницу против часовой стрелки")
        self.btn_rot = big_button("Вправо", lambda: self.rotate_current(90), icon_name="rotate-cw",
                                  tip="Повернуть эту страницу по часовой стрелке")
        edit_tools.addWidget(self.btn_left)
        edit_tools.addWidget(self.btn_rot)
        self.query = QLineEdit()
        self.query.setPlaceholderText("Найти текст в документе")
        self.query.setClearButtonEnabled(True)
        for button in self.query.findChildren(QToolButton):
            button.setToolTip("Очистить поиск")
            button.setAccessibleName("Очистить поиск")
        self.query.returnPressed.connect(self.search)
        QShortcut(QKeySequence.Find, self, context=Qt.WidgetWithChildrenShortcut, activated=self.focus_search)
        find_tools.addWidget(self.query, 1)
        self.btn_search = big_button("Найти…", self.search, icon_name="scan-search")
        find_tools.addWidget(self.btn_search)
        layout.addLayout(self.toolbar)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.scan_tools = QWidget()
        tools = QBoxLayout(QBoxLayout.TopToBottom if fixed_document else QBoxLayout.LeftToRight, self.scan_tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(8)
        scan_actions, brush_options = QHBoxLayout(), QHBoxLayout()
        tools.addLayout(scan_actions)
        tools.addLayout(brush_options)
        self.scan_group = QButtonGroup(self)
        self.scan_group.setExclusive(True)
        self.btn_cover = big_button("Закрасить", icon_name="square",
                                    tip="Обвести участок: он закрасится цветом бумаги вокруг")
        self.btn_pick = big_button("Взять цвет", icon_name="mouse-pointer-click",
                                   tip="Щёлкнуть по штриху ручки или маркера и взять его цвет со страницы")
        self.btn_draw = big_button("Рисовать", icon_name="pen-tool",
                                   tip="Провести линию цветом, взятым со страницы")
        self.btn_cover.setAccessibleName("Закрасить участок цветом бумаги")
        self.btn_pick.setAccessibleName("Взять цвет ручки или маркера")
        self.btn_draw.setAccessibleName("Рисовать взятым цветом")
        for button in (self.btn_cover, self.btn_pick, self.btn_draw):
            button.setCheckable(True)
            self.scan_group.addButton(button)
            scan_actions.addWidget(button)
        self.btn_cover.setChecked(True)
        self.ink_swatch = QLabel()
        self.ink_swatch.setFixedSize(18, 18)
        self.ink_label = QLabel("Цвет не взят")
        self.ink_label.setObjectName("Muted")
        brush_options.addWidget(self.ink_swatch)
        brush_options.addWidget(self.ink_label)
        brush_options.addWidget(QLabel("Толщина"))
        self.pen_width = QDoubleSpinBox()
        self.pen_width.setAccessibleName("Толщина линии")
        self.pen_width.setDecimals(1)
        self.pen_width.setRange(0.4, 24)
        self.pen_width.setSingleStep(0.2)
        self.pen_width.setValue(2.0)
        self.pen_width.setSuffix(" пт")
        self.pen_width.setMaximumWidth(92)
        brush_options.addWidget(self.pen_width)
        brush_options.addStretch(1)
        layout.addWidget(self.scan_tools)
        self.view = TextView()
        self.stamp_overlay = StampOverlay(self, self.view, layout=lambda: text_layout(self))
        self.mode.currentIndexChanged.connect(self.update_mode)
        self.view.picked.connect(self.edit)
        self.view.missed.connect(self.missed)
        self.view.sampled.connect(self.sample_ink)
        self.view.drawn.connect(self.add_stroke)
        self.scan_group.buttonToggled.connect(self._scan_tool_toggled)
        self.pen_width.valueChanged.connect(self._pen_width_changed)
        self._show_ink_chip()
        self._mark_scan_tools()
        body = QHBoxLayout()
        self.thumbs = QListWidget()
        self.thumbs.setAccessibleName("Миниатюры страниц")
        self.thumbs.setViewMode(QListWidget.IconMode)
        self.thumbs.setMovement(QListWidget.Static)
        self.thumbs.setResizeMode(QListWidget.Adjust)
        self.thumbs.setIconSize(QSize(68, 76))
        self.thumbs.setGridSize(QSize(82, 108))
        self.thumbs.setFixedWidth(106)
        if fixed_document:
            for panel in (self.view, self.thumbs):
                policy = panel.sizePolicy()
                policy.setVerticalPolicy(QSizePolicy.Ignored)
                panel.setSizePolicy(policy)
                panel.setMinimumHeight(135)
        self.thumbs.currentRowChanged.connect(lambda row: self.page_num.setValue(row + 1) if row >= 0 else None)
        self.thumb_timer = QTimer(self, interval=15, singleShot=True)
        self.thumb_timer.timeout.connect(self.next_thumbnail)
        self.thumbs.verticalScrollBar().valueChanged.connect(lambda *_: self.thumb_timer.start())
        self.thumbs.viewport().installEventFilter(self)
        body.addWidget(self.thumbs)
        body.addWidget(self.view, 1)
        layout.addLayout(body, 1)
        footer = zoom_bar(self.view)
        footer.addWidget(QLabel("Страница"))
        self.page_num = QSpinBox()
        self.page_num.setAccessibleName("Номер страницы")
        self.page_num.setRange(1, 1)
        self.page_num.valueChanged.connect(self.go)
        footer.addWidget(self.page_num)
        self.btn_save = big_button("Сохранить копию…", self.save, primary=True, icon_name="save")
        footer.addWidget(self.btn_save)
        layout.addLayout(footer)
        self.update_mode()
        self.reset_undo()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.fixed_document:
            self._fit_draft_tools()

    def _fit_draft_tools(self):
        width = self.width() - self.layout().contentsMargins().left() * 2
        for controls in (self.toolbar, self.scan_tools.layout()):
            needed = sum(controls.itemAt(i).sizeHint().width() for i in range(controls.count()))
            controls.setDirection(QBoxLayout.TopToBottom if width < needed + controls.spacing() + 16
                                  else QBoxLayout.LeftToRight)

    def get_state(self):
        return {"edits": tuple(self.edits), "turns": {k: v for k, v in self.turns.items() if v % 360}}

    def _sync_layout(self):
        """page_layout для сохранения: поворот с экрана «Страницы» плюс поворот отсюда."""
        base = self.opened_layout
        n = len(self.doc) if self.doc is not None else 0
        if base is None:
            items = [(i, self.turns.get(i, 0) % 360) for i in range(n)]
        else:
            items = [(orig, (rot + self.turns.get(pos, 0)) % 360) for pos, (orig, rot) in enumerate(base)]
        identity = (len(items) == self.original_page_count
                    and all(i == original and rotation % 360 == 0
                            for i, (original, rotation) in enumerate(items)))
        self.page_layout = None if identity else tuple(items)

    def set_state(self, state):
        # Снимок исходника позволяет отменять правки и после перемещения файла на диске.
        if isinstance(state, dict):
            edits = list(state["edits"])
            turns = {int(k): int(v) % 360 for k, v in state.get("turns", {}).items() if int(v) % 360}
        else:
            edits = list(state)
            turns = {k: v for k, v in self.turns.items() if v % 360}
        doc = pdf.open("pdf", self.source)
        try:
            for index, deg in turns.items():
                page = doc[index]
                page.set_rotation((page.rotation + deg) % 360)
            for edit in edits:
                editor.replay_edit(doc[edit.page], edit)
            self.view.display(doc, self.number)
        except Exception:
            doc.close()
            raise
        touched = {edit.page for edit in (*self.edits, *edits)} | set(self.turns) | set(turns)
        for number in touched:
            item = self.thumbs.item(number)
            if item is not None:
                item.setIcon(QIcon())
        self.thumb_timer.start()
        self.doc.close()
        self.doc = doc
        self.edits = edits
        self.turns = turns
        self._sync_layout()
        self.update_mode()

    def change(self, additions):
        if self.source is None:
            self.source = self.doc.tobytes()
        additions = [replace(edit, page_rotation=self.doc[edit.page].rotation) for edit in additions]
        self.set_state(self.edits + additions)
        self.commit("рисование и ластик" if additions and additions[0].mode == "retouch" else "правка текста")
        self.refresh_steps()

    def rotate_current(self, deg):
        if self.doc is None:
            return
        if self.source is None:
            self.source = self.doc.tobytes()
        turns = dict(self.turns)
        turns[self.number] = (turns.get(self.number, 0) + deg) % 360
        if turns[self.number] % 360 == 0:
            turns.pop(self.number, None)
        self.set_state({"edits": tuple(self.edits), "turns": turns})
        self.commit("поворот")
        self.refresh_steps()

    def accept_files(self, paths):
        if self.fixed_document:
            return
        if len(paths) == 1:
            self.open(paths[0])
        elif paths:
            self.window().show_screen(self.window().pages)
            self.window().pages.accept_files(paths)

    def open(self, path, page_number=0, layout=None):
        if not path or (self.fixed_document and self.doc is not None):
            return False
        path, doc = open_document(self, path)
        if doc is None:
            return False
        if (same_path(self.path, path) and self.page_layout == layout and os.path.isfile(path)
                and editor.file_stamp(path) == self.stamp):
            doc.close()
            self.page_num.setValue(page_number + 1)
            return True
        if self.is_dirty() and QMessageBox.question(self, "Открыть другой PDF?",
                "Закрыть документ с несохранёнными изменениями?", QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) != QMessageBox.Yes:
            doc.close()
            return False
        try:
            original_page_count = len(doc)
            editor.arrange(doc, layout)
            number = max(0, min(page_number, len(doc) - 1))
            stamp = editor.file_stamp(path)
            self.view.display(doc, number)
        except Exception as exc:
            doc.close()
            error(self, human_error(exc))
            return False
        if self.doc is not None:
            self.doc.close()
        stamp_output.reset(self)
        self.path, self.doc, self.stamp, self.source = path, doc, stamp, None
        self.turns = {}
        self.opened_layout = layout
        self.original_page_count = original_page_count
        self.page_layout = layout
        self.number = number
        self.edits = []
        self.ink_rgb = None
        self._show_ink_chip()
        if not self.btn_cover.isChecked():
            self.btn_cover.setChecked(True)
        self.query.clear()
        self.reset_undo()
        self.dz.set_loaded(file_label(path))
        with QSignalBlocker(self.thumbs):
            self.thumbs.clear()
            self.thumbs.addItems([str(i + 1) for i in range(len(doc))])
            self.thumbs.setCurrentRow(number)
        self.thumb_timer.start()
        with QSignalBlocker(self.page_num):
            self.page_num.setRange(1, len(doc))
            self.page_num.setSuffix(f" из {len(doc)}")
            self.page_num.setValue(number + 1)
        self.update_mode()
        return True

    def update_mode(self):
        ready = self.doc is not None
        self.editor.setVisible(ready)
        self.start.setVisible(not ready)
        for widget in (self.mode, self.query, self.btn_search, self.btn_left, self.btn_rot,
                       self.btn_save, self.page_num):
            widget.setEnabled(ready)
        key = self.mode.currentData()
        if self.view.mode != key:
            self.view.start = self.view.current = None
            self.view.cancel_stroke()
        self.view.mode = key
        self.view.tool = self._scan_tool_key() if key == "scan" else "cover"
        self.scan_tools.setVisible(ready and key == "scan")
        self.btn_draw.setEnabled(ready and key == "scan" and self.ink_rgb is not None)
        self.view.targets = []
        hint = self._scan_hint() if key == "scan" else MODES[key][1]
        if ready:
            page = self.view.page
            if key == "line":
                self.view.targets = editor.spans(page)
                if not self.view.targets:
                    hint = "Нет текстового слоя. Выберите «Исправить скан» или «Рисовать и стирать» и обведите участок."
            elif key == "field":
                self.view.targets = [editor.Target(tuple(w.rect), w.field_name) for w in page.widgets() or ()]
                if not self.view.targets:
                    hint = "На этой странице нет полей формы. Надпись можно добавить инструментом «Добавить текст»."
        self.hint.setText(hint if ready else "")
        self.view.outline()
        if ready:
            # Зелёная подсветка исказила бы оттенок бумаги после ретуши.
            self.view.mark([edit.text_rect or edit.target.rect for edit in self.edits
                            if edit.page == self.number and edit.mode != "retouch"])
        self.refresh_steps()

    def refresh_steps(self):
        # Шаги сверху обновляются по таймеру раз в 0,4 с; после открытия файла показываем сразу.
        if self.header.steps.items:
            self.header.steps.set_done(self.step_index())

    def _scan_tool_key(self):
        if self.btn_draw.isChecked() and self.ink_rgb is not None:
            return "draw"
        if self.btn_pick.isChecked():
            return "pick"
        return "cover"

    def _scan_hint(self):
        tool = self._scan_tool_key()
        if tool == "pick":
            return ("Щёлкните по штриху ручки или маркера. Цвет возьмётся со страницы, "
                    "как берётся цвет бумаги.")
        if tool == "draw":
            return "Проведите линию. Она сохранится цветом, взятым со страницы."
        return MODES["scan"][1]

    def _mark_scan_tools(self):
        """Выбранный инструмент скана — синяя кнопка, остальные — обычные."""
        for button in (self.btn_cover, self.btn_pick, self.btn_draw):
            on = button.isChecked()
            button.setProperty("kind", "primary" if on else "secondary")
            button.setIcon(style.icon(button.property("icon_name"), "#ffffff" if on else None))
            button.style().unpolish(button)
            button.style().polish(button)

    def _scan_tool_toggled(self, _button, on):
        if not on:
            return
        self.view.cancel_stroke()
        self._mark_scan_tools()
        if self.mode.currentData() == "scan":
            self.view.tool = self._scan_tool_key()
            self.hint.setText(self._scan_hint())

    def _pen_width_changed(self, value):
        self.view.pen_width = float(value)

    def _show_ink_chip(self):
        chip = QPixmap(18, 18)
        if self.ink_rgb is None:
            chip.fill(QColor("#d9d9d9"))
            self.ink_label.setText("Цвет не взят")
            self.ink_swatch.setAccessibleName("Цвет не взят")
            self.view.pen_color = QColor("#1a2744")
        else:
            color = QColor.fromRgbF(*self.ink_rgb)
            chip.fill(color)
            self.ink_label.setText("Цвет ручки")
            self.ink_swatch.setAccessibleName(f"Взятый цвет {color.name()}")
            self.view.pen_color = color
        self.ink_swatch.setPixmap(chip)
        self.btn_draw.setEnabled(self.doc is not None and self.mode.currentData() == "scan"
                                 and self.ink_rgb is not None)

    def sample_ink(self, point):
        color = editor.ink_color(self.view.page, point)
        if color is None:
            self.hint.setText("Здесь нет штриха. Щёлкните по ручке или маркеру, а не по бумаге.")
            return
        self.ink_rgb = color
        self._show_ink_chip()
        self.btn_draw.setChecked(True)
        self.hint.setText("Цвет взят со страницы. Проведите линию — она сохранится этим цветом.")

    def add_stroke(self, points):
        if not points or self.ink_rgb is None:
            self.hint.setText("Сначала нажмите «Взять цвет» и щёлкните по штриху на странице.")
            return
        width = float(self.pen_width.value())
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        pad = width / 2 + 0.4
        rect = (pdf.Rect(min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
                & editor.bounds(self.view.page))
        if rect.is_empty:
            rect = pdf.Rect(xs[0], ys[0], xs[0] + 0.6, ys[0] + 0.6)
        edit = editor.Edit(self.number, "pen", editor.Target(tuple(rect)), "",
                           size=width, color=editor.pack_color(self.ink_rgb), strokes=(tuple(points),))
        try:
            self.change([edit])
        except Exception as exc:
            self.hint.setText(human_error(exc))

    def missed(self):
        if self.view.mode == "line" and self.view.targets:
            self.hint.setText("Здесь нет строки текста. Щёлкните прямо по словам или нажмите Tab, "
                              "чтобы перебрать строки. Для новой надписи выберите «Добавить текст».")

    def place(self, dlg, target):
        """Окно правки — рядом со строкой, а не посреди экрана: видно, что именно меняем."""
        view = self.view
        box = view.mapFromScene(view.scene_rect(target.rect)).boundingRect()
        below = view.viewport().mapToGlobal(box.bottomLeft())
        above = view.viewport().mapToGlobal(box.topLeft())
        screen = (self.screen() or dlg.screen()).availableGeometry().adjusted(8, 24, -8, -8)
        size = dlg.minimumSizeHint().expandedTo(dlg.geometry().size()).boundedTo(screen.size())
        dlg.resize(size)    # dlg.size — поле «Размер» шрифта
        x = min(max(screen.left(), below.x() - 16), screen.right() - size.width())
        y = below.y() + 8
        if y + size.height() > screen.bottom():
            y = above.y() - size.height() - 8
        dlg.move(x, max(screen.top(), min(y, screen.bottom() - size.height())))

    def edit(self, target):
        if self.view.mode == "retouch":
            self._retouch(target)
            return
        while target is not None:
            advance = 0
            try:
                self.view.outline(target.rect)
                dlg = EditDialog(self, target)
                self.place(dlg, target)
                dlg.exec()
                advance = dlg.advance if dlg.result() == QDialog.Accepted else 0
                dlg.deleteLater()
            except Exception as exc:
                error(self, human_error(exc))
            target = self.neighbour(target, advance) if advance else None
        self.view.current = None
        self.view.outline()

    def _retouch(self, target):
        from .retouch_dialog import RetouchDialog
        page = self.view.page
        area = NRect.from_points(seen_rect(target.rect, page), page.rect)
        try:
            dlg = RetouchDialog(self, self.doc, self.number, area, "page")
            try:
                if dlg.exec() != QDialog.Accepted or not dlg.strokes():
                    return
                patch = dlg.page_patch()
                if patch is not None:
                    rect, overlay = patch
                    self.change([editor.Edit(self.number, "retouch", editor.Target(rect), "", overlay=overlay)])
            finally:
                dlg.deleteLater()
        except Exception as exc:
            error(self, human_error(exc))
        finally:
            self.view.outline()

    def neighbour(self, target, delta):
        """Следующая строка после правки: список строк перестроен, ищем по положению на экране."""
        page = self.view.page
        order = reading_order(self.view.targets, page)
        if not order:
            return None
        here = seen_rect(target.rect, page)

        def placed(item):
            return seen_rect(item.rect, page)

        same = [t for t in order if placed(t).intersects(here)
                and abs(placed(t).y0 - here.y0) < max(1.0, here.height / 2)]
        if same:
            index = order.index(min(same, key=lambda t: abs(placed(t).x0 - here.x0)))
        else:
            index = next((i for i, t in enumerate(order)
                          if reading_order([t, target], page)[0] is target), len(order))
            index -= 1 if delta > 0 else 0
        index += delta
        if not 0 <= index < len(order):
            return None
        self.view.current = order[index]
        return order[index]

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Show, QEvent.Resize):
            self.thumb_timer.start()
        return super().eventFilter(obj, event)

    def next_thumbnail(self):
        if self.doc is None:
            return
        for number in visible_rows(self.thumbs):
            item = self.thumbs.item(number)
            if item.icon().isNull():
                page = self.doc[number]
                dpi = max(1, min(24, int(110 * 72 / max(page.rect.width, page.rect.height))))
                item.setIcon(QIcon(page_pixmap(self.doc, number, dpi)))
                self.thumb_timer.start()
                break

    def go(self, value):
        self.number = value - 1
        with QSignalBlocker(self.thumbs):
            self.thumbs.setCurrentRow(self.number)
        self.view.display(self.doc, self.number)
        self.update_mode()

    def save(self, out=""):
        path = out or ask_save(self, safe_output_path(self.path, "текст"))
        if path:
            try:
                with progress_window(self, "Сохранение PDF…") as progress:
                    stamp_output.write(self, path, lambda target: progress.run(
                        editor.save, self.path, target, self.edits, self.stamp, self.page_layout),
                        inputs=(self.path,), run=progress.run)
                stamp_output.mark_saved(self)
                self.mark_saved()
                info(self, f"Сохранено в {path}")
            except Cancelled:
                pass
            except Exception as exc:
                error(self, human_error(exc))

    def focus_search(self):
        self.query.setFocus()
        self.query.selectAll()

    def search(self):
        term = self.query.text()
        if not term or self.doc is None:
            self.query.setFocus()
            return
        pattern = re.compile(re.escape(term), re.IGNORECASE)
        matches = []
        progress = QProgressDialog("Поиск по страницам…", "Отмена", 0, len(self.doc), self)
        progress.setWindowModality(Qt.WindowModal)
        try:
            for page in self.doc:
                progress.setValue(page.number)
                if progress.wasCanceled():
                    return
                spans = editor.spans(page)
                if spans:
                    for t in spans:
                        for match in pattern.finditer(t.text):
                            matches.append((page.number, t, match.span(), "line"))
                    continue
                # Скан без текстового слоя: то же распознавание, что у «Исправить скан».
                progress.setLabelText(f"Распознаю скан, страница {page.number + 1}…")
                for line in ocr.recognize_lines(page, editor.bounds(page)):
                    if not line.text.strip():
                        continue
                    target = editor.Target(tuple(line.rect), line.text, size=max(line.height, 1.0))
                    for match in pattern.finditer(line.text):
                        matches.append((page.number, target, match.span(), "scan"))
        except Exception as exc:
            error(self, human_error(exc))
            return
        finally:
            progress.close()
            progress.deleteLater()
        if not matches:
            self.hint.setText("Совпадений не найдено.")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Совпадений в документе — {len(matches)}")
        dlg.resize(540, 350)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel("Выберите совпадение для перехода или отметьте нужные для замены."))
        rows = QListWidget()
        for num, target, (start, end), _kind in matches:
            context = target.text[:start] + "【" + target.text[start:end] + "】" + target.text[end:]
            item = QListWidgetItem(f"Стр. {num+1} · {context}", rows)
            item.setCheckState(Qt.Unchecked)
        rows.setCurrentRow(0)
        layout.addWidget(rows)
        replacement = QLineEdit()
        replacement.setPlaceholderText("Заменить отмеченные совпадения на…")
        layout.addWidget(replacement)
        message = QLabel()
        message.setWordWrap(True)
        layout.addWidget(message)
        actions = QHBoxLayout()
        layout.addLayout(actions)

        def jump():
            num, target, _, kind = matches[rows.currentRow()]
            dlg.accept()
            self.page_num.setValue(num + 1)
            self.mode.setCurrentIndex(self.mode.findData(kind))
            self.edit(target)

        def replace():
            selected = [match for i, match in enumerate(matches) if rows.item(i).checkState() == Qt.Checked]
            if not selected:
                message.setText("Отметьте хотя бы одно совпадение.")
                return
            grouped = {}
            for num, target, span, kind in selected:
                grouped.setdefault((num, target, kind), []).append(span)
            changes = []
            for (num, target, kind), ranges in grouped.items():
                value = target.text
                for start, end in reversed(ranges):
                    value = value[:start] + replacement.text() + value[end:]
                changes.append(editor.Edit(num, kind, target, value, size=target.size, color=target.color))
            try:
                self.change(changes)
            except Exception as exc:
                message.setText(human_error(exc))
                return
            dlg.accept()
            self.page_num.setValue(selected[0][0] + 1)

        actions.addWidget(big_button("Закрыть", dlg.reject))
        actions.addStretch()
        actions.addWidget(big_button("Перейти к строке", jump))
        actions.addWidget(big_button("Заменить отмеченные", replace, primary=True))
        rows.itemDoubleClicked.connect(lambda *_: jump())
        dlg.exec()
        dlg.deleteLater()

    def step_index(self):
        if self.doc is None:
            return 0
        if self.edits or self.turns:
            return 2 if self.is_dirty() else 3
        return 1

    def tour_steps(self):
        return [Step(None, "Исправить текст", "Здесь правят текст в PDF: строку, абзац, текст на скане или поле "
                     "формы. Результат сохраняется копией, исходный файл не меняется."),
                Step(self.start.button, "Выбрать файл", "Откройте PDF для редактирования текста или скана."),
                Step(self.dz, "Открыть PDF", "Выберите документ или перетащите его сюда."),
                Step(self.mode, "Выбрать инструмент", "Щёлкните строку или поле формы. Для абзаца и скана обведите область. "
                     "Чтобы дорисовать или стереть цветом бумаги, выберите «Рисовать и стирать» и обведите участок."),
                Step(self.btn_pick, "Взять цвет штриха", "Щёлкните по ручке или маркеру на странице. "
                     "«Рисовать» проведёт линию этим цветом поверх бумаги."),
                Step(self.thumbs, "Страницы", "Выберите страницу по миниатюре или введите её номер внизу."),
                Step(self.view, "Проверить правку", "После применения правка видна на странице. Кнопка отмены вернёт предыдущий вариант."),
                Step(self.btn_rot, "Повернуть лист", "Если страница лежит боком, поверните её здесь — так же, как на экране «Страницы»."),
                Step(self.query, "Найти и заменить", "Введите текст и нажмите Enter. На скане без текстового слоя фраза ищется распознаванием."),
                Step(self.btn_save, "Сохранить копию", "Сохраните результат под новым именем.")]
