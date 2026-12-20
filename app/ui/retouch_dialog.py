"""Окно «Доработать вручную»: ластик, возврат чернил, цветная кисть и пипетка поверх автоматически вырезанного фрагмента.

Правки — мазки в долях страницы-источника (app.core.retouch), поэтому переживают смену чувствительности,
режима и сдвиг рамки. Отмена/повтор здесь свои, на всё окно; при «Готово» правки целиком становятся одним
шагом отмены на экране «Вырезать и перенести»."""
from __future__ import annotations

from dataclasses import replace
from math import floor

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QColorDialog, QDialog, QGraphicsEllipseItem,
                               QGraphicsPixmapItem, QLayout, QSpinBox,
                               QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QPushButton, QSlider,
                               QVBoxLayout)

from ..core import fragment as fr
from ..core import retouch as rt
from . import style
from .infra import settings
from .widgets import big_button, np_to_pixmap

DLG_DPI = fr.CUT_DPI     # один пиксель в окне соответствует одному пикселю итогового штампа
BRUSH_MIN, BRUSH_MAX, BRUSH_DEFAULT = 1, 240, 28   # диаметр в пикселях
PICK = "pick"

# Цвета круглого курсора: контрастные на белой бумаге и на клетчатом фоне.
CURSOR_PRESETS = (("Красный", "#e53935"), ("Зелёный", "#2e9e44"), ("Оранжевый", "#f57c00"),
                  ("Пурпурный", "#c2189b"), ("Чёрный", "#111111"), ("Синий", "#1e5bd8"))
CURSOR_DEFAULTS = {rt.ERASE: "#e53935", rt.RESTORE: "#f57c00"}   # синий «вернуть» плохо видно на белом
CURSOR_KEY = "retouch/cursor_color/{}"


def cursor_color(tool: str) -> QColor:
    """Сохранённый цвет курсора инструмента (или цвет по умолчанию)."""
    default = CURSOR_DEFAULTS[tool]
    try:
        color = QColor(str(settings().value(CURSOR_KEY.format(tool), default)))
    except Exception:      # настройки недоступны — работаем с цветом по умолчанию
        color = QColor()
    return color if color.isValid() else QColor(default)


def save_cursor_color(tool: str, color: QColor) -> None:
    try:
        settings().setValue(CURSOR_KEY.format(tool), color.name())
    except Exception:
        pass


class CursorRing(QGraphicsEllipseItem):
    """Круг кисти: цветное кольцо между тонкими тёмным и светлым контурами — видно на любом фоне."""

    GAP = 1.6          # px экрана между цветным кольцом и контурами

    def __init__(self):
        super().__init__()
        self.px = 1.0      # длина экранного пикселя в единицах сцены (обновляет RetouchView)

    def set_px(self, px: float):
        if px > 0 and abs(px - self.px) > 1e-9:
            self.prepareGeometryChange()
            self.px = px

    def boundingRect(self):
        d = (self.GAP + 3) * self.px
        return self.rect().adjusted(-d, -d, d, d)

    def shape(self):
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.addEllipse(self.boundingRect())
        return path

    def paint(self, painter, option, widget=None):
        r, d = self.rect(), self.GAP * self.px
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(Qt.NoBrush)
        for color, width, rect in ((QColor(0, 0, 0, 200), 1.2, r.adjusted(-d, -d, d, d)),
                                   (QColor(255, 255, 255, 230), 1.2, r.adjusted(d, d, -d, -d))):
            pen = QPen(color, width)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawEllipse(rect)
        painter.setPen(self.pen())
        painter.drawEllipse(r)


def checker(h: int, w: int, dark: bool, cell: int = 10) -> np.ndarray:
    yy, xx = np.ogrid[:h, :w]
    a, b = (214, 186) if dark else (240, 208)   # светлые клетки и в тёмной теме: чернила тёмные
    v = np.where(((yy // cell + xx // cell) % 2) == 0, a, b).astype(np.uint8)
    return np.dstack([v, v, v])


class RetouchView(QGraphicsView):
    strokeStarted = Signal(QPointF)
    strokeMoved = Signal(QPointF)
    strokeEnded = Signal()
    brushWheel = Signal(int)
    scaleChanged = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(QColor(style.colors()["page"]))
        self.setMouseTracking(True)
        self.viewport().setCursor(Qt.BlankCursor)
        self.cursor_item = CursorRing()
        self.cursor_item.setZValue(10)
        self._drawing = False
        self._pan = None
        self._auto_fit = True
        self.radius = BRUSH_DEFAULT / 2
        self.picking = False
        self.cursor_item.hide()
        self.setMinimumSize(320, 120)

    def set_cursor_color(self, color):
        pen = QPen(QColor(color), 2)
        pen.setCosmetic(True)
        self.cursor_item.setPen(pen)
        self.cursor_item.update()

    def place_cursor(self, p: QPointF):
        if self.picking:
            return
        r = self.radius
        if r == 0.5:
            p = QPointF(floor(p.x()) + 0.5, floor(p.y()) + 0.5)
        scale = self.transform().m11()
        self.cursor_item.set_px(1 / scale if scale > 0 else 1.0)
        self.cursor_item.setRect(QRectF(p.x() - r, p.y() - r, 2 * r, 2 * r))
        self.cursor_item.setVisible(True)

    def fit(self):
        r = self.scene().sceneRect()
        if r.isEmpty():
            return
        self._auto_fit = True
        self.resetTransform()
        self.fitInView(r.adjusted(-8, -8, 8, 8), Qt.KeepAspectRatio)
        if self.transform().m11() > 16:
            self.resetTransform()
            self.scale(16, 16)
        self.scaleChanged.emit(self.transform().m11())

    def zoom(self, f: float):
        self._auto_fit = False
        cur = self.transform().m11()
        f = max(0.1 / cur, min(f, 16 / cur))
        self.scale(f, f)
        self.scaleChanged.emit(self.transform().m11())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._auto_fit:
            self.fit()

    def viewportEvent(self, e):
        if e.type() == QEvent.NativeGesture and e.gestureType() == Qt.ZoomNativeGesture:
            self.zoom(1.0 + e.value())
            e.accept()
            return True
        return super().viewportEvent(e)

    def wheelEvent(self, e):
        mods = e.modifiers()
        if mods & Qt.ControlModifier:
            self.zoom(1.15 if e.angleDelta().y() > 0 else 1 / 1.15)
            e.accept()
        elif mods & Qt.AltModifier:
            self.brushWheel.emit(1 if (e.angleDelta().y() or e.angleDelta().x()) > 0 else -1)
            e.accept()
        else:
            super().wheelEvent(e)

    def _scene_point(self, e):
        # Учитываем прокрутку и дробные координаты мыши (HiDPI) до выбора пикселя.
        return self.viewportTransform().inverted()[0].map(e.position())

    def mousePressEvent(self, e):
        if e.button() in (Qt.MiddleButton, Qt.RightButton):
            self._pan = e.position()
            self.cursor_item.hide()
            self.viewport().setCursor(Qt.ClosedHandCursor)
            return
        if e.button() == Qt.LeftButton:
            self._drawing = True
            self.strokeStarted.emit(self._scene_point(e))

    def mouseMoveEvent(self, e):
        if self._pan is not None:
            d = e.position() - self._pan
            self._pan = e.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(d.x()))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(d.y()))
            return
        p = self._scene_point(e)
        self.place_cursor(p)
        if self._drawing:
            self.strokeMoved.emit(p)

    def mouseReleaseEvent(self, e):
        if self._pan is not None and e.button() in (Qt.MiddleButton, Qt.RightButton):
            self._pan = None
            self.viewport().setCursor(Qt.CrossCursor if self.picking else Qt.BlankCursor)
            return
        if e.button() == Qt.LeftButton and self._drawing:
            self._drawing = False
            self.strokeMoved.emit(self._scene_point(e))
            self.strokeEnded.emit()

    def leaveEvent(self, e):
        self.cursor_item.setVisible(False)
        super().leaveEvent(e)


class RetouchDialog(QDialog):
    """strokes() после exec() == Accepted — новые правки (tuple[Stroke, ...])."""

    def __init__(self, parent, src_doc, page: int, nrect, mode: str, sensitivity: float, keep_colors: bool,
                 strokes=(), dpi: int = DLG_DPI):
        super().__init__(parent)
        self.setWindowTitle("Доработать вручную")
        self.setObjectName("RetouchDialog")
        self.mode, self.keep = mode, keep_colors
        self.auto, self.crop, self.box, self.page_px = fr.cut_parts(src_doc, page, nrect, mode, sensitivity,
                                                                    keep_colors, dpi)
        h, w = self.auto.shape[:2]
        self.hist: list[tuple] = [tuple(strokes)]
        self.pos = 0
        self._cur: list[tuple[float, float]] = []          # точки текущего мазка (в пикселях фрагмента)
        self.renderer = rt.Renderer(self.auto, self.crop, self.box, self.page_px, mode, keep_colors)
        self._result = None
        self.paint_color = QColor("#1c30a0")

        lay = QVBoxLayout(self)
        lay.setSizeConstraint(QLayout.SetNoConstraint)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.grp = QButtonGroup(self)
        self.btn_erase = self._tool_button("Ластик", "eraser", "Стереть лишнее (E)")
        self.btn_restore = self._tool_button("Вернуть чернила", "brush", "Вернуть штрихи из исходного скана (B)")
        self.btn_paint = self._tool_button("Кисть", "pencil", "Рисовать выбранным цветом (P)")
        self.btn_pick = self._tool_button("Пипетка", "pipette", "Взять цвет щелчком по изображению (I)")
        self.btn_erase.setChecked(True)
        self._tools = {rt.ERASE: self.btn_erase, rt.RESTORE: self.btn_restore,
                       rt.PAINT: self.btn_paint, PICK: self.btn_pick}
        for b in self._tools.values():
            self.grp.addButton(b)
            tools.addWidget(b)
        self.grp.buttonToggled.connect(lambda _, on: on and self._tool_changed())
        tools.addStretch()
        self.btn_clean = big_button("Убрать жёлтые пятна", self.clean_yellow, icon_name="sparkles",
                                    tip="Удалить желтизну только в местах возврата чернил. Можно отменить.")
        tools.addWidget(self.btn_clean)
        lay.addLayout(tools)

        size = QHBoxLayout()
        size.addWidget(QLabel("Диаметр"))
        self.sl_size = QSlider(Qt.Horizontal)
        self.sp_size = QSpinBox()
        self.sp_size.setSuffix(" px")
        for field in (self.sl_size, self.sp_size):
            field.setRange(BRUSH_MIN, BRUSH_MAX)
            field.setValue(BRUSH_DEFAULT)
            field.setAccessibleName("Диаметр кисти в пикселях")
            field.setToolTip("Диаметр кисти в пикселях штампа. Клавиши [ и ] или Alt + колесо мыши")
        self.sl_size.setMinimumWidth(75)
        self.sl_size.setMaximumWidth(260)
        self.sl_size.valueChanged.connect(self.sp_size.setValue)
        self.sp_size.valueChanged.connect(self.sl_size.setValue)
        self.sl_size.valueChanged.connect(self._size_changed)
        size.addWidget(self.sl_size, 2)
        size.addWidget(self.sp_size)
        size.addStretch(1)
        self.chk_orig = QCheckBox("Показать исходник")
        self.chk_orig.setToolTip("Бледно показать скан под фрагментом, чтобы видеть, что можно вернуть (O)")
        self.chk_orig.toggled.connect(self._show_orig)
        size.addWidget(self.chk_orig)
        lay.addLayout(size)

        colors = QHBoxLayout()
        colors.setSpacing(6)
        self.lbl_cursor = QLabel()
        colors.addWidget(self.lbl_cursor)
        self.color_grp = QButtonGroup(self)
        self.color_grp.setExclusive(False)   # «Другой…» — ни один квадратик не выбран
        self.swatches = {}
        for name, value in CURSOR_PRESETS:
            b = QPushButton()
            b.setCheckable(True)
            b.setFixedSize(28, 28)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(name)
            b.setAccessibleName(f"Цвет курсора: {name.lower()}")
            b.setProperty("swatch", value)
            b.clicked.connect(lambda _=False, v=value: self._select_color(QColor(v)))
            self.color_grp.addButton(b)
            self.swatches[value] = b
            colors.addWidget(b)
        self.btn_other_color = QPushButton("Другой…")
        self.btn_other_color.setProperty("kind", "ghost")
        self.btn_other_color.setCursor(Qt.PointingHandCursor)
        self.btn_other_color.setToolTip("Выбрать любой цвет курсора")
        self.btn_other_color.clicked.connect(self._choose_other_color)
        colors.addWidget(self.btn_other_color)
        self.lbl_opacity = QLabel("Непрозрачность")
        self.sp_opacity = QSpinBox()
        self.sp_opacity.setRange(1, 100)
        self.sp_opacity.setSuffix(" %")
        self.sp_opacity.setValue(100)
        self.sp_opacity.setAccessibleName("Непрозрачность кисти в процентах")
        self.sp_opacity.valueChanged.connect(lambda value: self.paint_color.setAlpha(round(value * 255 / 100)))
        colors.addSpacing(8)
        colors.addWidget(self.lbl_opacity)
        colors.addWidget(self.sp_opacity)
        colors.addStretch(1)
        lay.addLayout(colors)
        self._cursor_colors = {t: cursor_color(t) for t in (rt.ERASE, rt.RESTORE)}

        self.view = RetouchView()
        sc = self.view.scene()
        self.bg_item = QGraphicsPixmapItem(np_to_pixmap(checker(h, w, style.is_dark())))
        self.orig_item = QGraphicsPixmapItem(np_to_pixmap(self.crop))
        self.orig_item.setOpacity(0.28)
        self.orig_item.setVisible(False)
        self.res_item = QGraphicsPixmapItem()
        for it in (self.bg_item, self.orig_item, self.res_item):
            it.setTransformationMode(Qt.SmoothTransformation)
            sc.addItem(it)
        sc.addItem(self.view.cursor_item)
        sc.setSceneRect(QRectF(0, 0, w, h))
        self.view.strokeStarted.connect(self._start)
        self.view.strokeMoved.connect(self._move)
        self.view.strokeEnded.connect(self._end)
        self.view.brushWheel.connect(lambda d: self.sl_size.setValue(self.sl_size.value() + d))
        self.view.scaleChanged.connect(self._scale_changed)
        lay.addWidget(self.view, 1)

        status = QHBoxLayout()
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setObjectName("Muted")
        self.lbl_count = QLabel()
        self.lbl_count.setObjectName("Muted")
        status.addWidget(self.hint, 1)
        status.addWidget(self.lbl_count)
        lay.addLayout(status)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.btn_undo = big_button("", self.undo, icon_name="undo-2", ghost=True, tip="Отменить мазок (Ctrl + Z)")
        self.btn_redo = big_button("", self.redo, icon_name="redo-2", ghost=True,
                                   tip="Повторить (Ctrl + Shift + Z или Ctrl + Y)")
        self.btn_reset = big_button("Сбросить", self.reset, icon_name="refresh-ccw", ghost=True,
                                    tip="Убрать все ручные правки — как вырезалось автоматически")
        self.btn_fit = big_button("", self.view.fit, icon_name="maximize", ghost=True,
                                  tip="По размеру окна (Ctrl + 0). Масштаб — Ctrl + колесо мыши")
        self.btn_minus = big_button("", lambda: self.view.zoom(0.8), icon_name="zoom-out", ghost=True,
                                    tip="Уменьшить (Ctrl + −)")
        self.btn_plus = big_button("", lambda: self.view.zoom(1.25), icon_name="zoom-in", ghost=True,
                                   tip="Увеличить (Ctrl + +)")
        self.lbl_zoom = QLabel()
        self.lbl_zoom.setAlignment(Qt.AlignCenter)
        self.lbl_zoom.setMinimumWidth(48)
        for b in (self.btn_undo, self.btn_redo, self.btn_reset, self.btn_minus, self.lbl_zoom,
                  self.btn_plus, self.btn_fit):
            bottom.addWidget(b)
        bottom.addStretch(1)
        self.btn_cancel = big_button("Отмена", self.reject, tip="Закрыть без изменений (Esc)")
        self.btn_ok = big_button("Готово", self.accept, primary=True, icon_name="check",
                                 tip="Применить правки к фрагменту")
        bottom.addWidget(self.btn_cancel)
        bottom.addWidget(self.btn_ok)
        lay.addLayout(bottom)

        for seq, fn in (("Ctrl+Z", self.undo), ("Ctrl+Shift+Z", self.redo), ("Ctrl+Y", self.redo),
                        ("[", self.smaller), ("]", self.bigger),
                        ("Х", self.smaller), ("Ъ", self.bigger),          # те же клавиши в русской раскладке
                        ("E", lambda: self.btn_erase.setChecked(True)), ("У", lambda: self.btn_erase.setChecked(True)),
                        ("B", lambda: self.btn_restore.setChecked(True)),
                        ("И", lambda: self.btn_restore.setChecked(True)),
                        ("P", lambda: self.btn_paint.setChecked(True)), ("З", lambda: self.btn_paint.setChecked(True)),
                        ("I", lambda: self.btn_pick.setChecked(True)), ("Ш", lambda: self.btn_pick.setChecked(True)),
                        ("O", lambda: self.chk_orig.toggle()), ("Щ", lambda: self.chk_orig.toggle()),
                        ("Ctrl+0", self.view.fit),
                        ("Ctrl+=", lambda: self.view.zoom(1.25)), ("Ctrl++", lambda: self.view.zoom(1.25)),
                        ("Ctrl+-", lambda: self.view.zoom(0.8))):
            QShortcut(QKeySequence(seq), self, activated=fn)

        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.btn_ok.setDefault(True)
        self.view.setFocus()
        self.setMinimumSize(520, 380)
        self._compact = None
        if parent is not None and parent.window() is not None:
            pw = parent.window().size()
            self.resize(max(560, int(pw.width() * 0.8)), max(400, int(pw.height() * 0.8)))
        else:
            self.resize(900, 600)
        screen = self.screen()
        if screen is not None:
            available = screen.availableGeometry()
            self.resize(min(self.width(), available.width() - 12), min(self.height(), available.height() - 52))
        self._size_changed(self.sl_size.value())
        self._tool_changed()
        self._render()

    # ---------- кнопки ----------
    def _tool_button(self, text, icon_name, tip):
        b = QPushButton(text)
        b.setCheckable(True)
        b.setIcon(style.icon(icon_name))
        b.setProperty("kind", "secondary")
        b.setProperty("icon_name", icon_name)
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        return b

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 740
        if self._compact == compact:
            return
        self._compact = compact
        self.btn_clean.setAccessibleName("Убрать жёлтые пятна")
        self.btn_clean.setText("" if compact else "Убрать жёлтые пятна")
        self.btn_restore.setText("Вернуть" if compact else "Вернуть чернила")
        self.btn_reset.setAccessibleName("Сбросить ручные правки")
        self.btn_reset.setText("" if compact else "Сбросить")
        self.lbl_zoom.setVisible(not compact)
        for button in (self.btn_undo, self.btn_redo, self.btn_reset, self.btn_minus, self.btn_plus, self.btn_fit):
            button.setStyleSheet("QPushButton { padding: 6px; }" if compact else "")
        self.lbl_count.setVisible(not compact)
        self.lbl_opacity.setText("Плотность" if compact else "Непрозрачность")
        for value in ("#2e9e44", "#f57c00", "#c2189b"):
            self.swatches[value].setVisible(not compact)

    def smaller(self):
        self.sl_size.setValue(self.sl_size.value() - 1)

    def bigger(self):
        self.sl_size.setValue(self.sl_size.value() + 1)

    def tool(self) -> str:
        return next(key for key, button in self._tools.items() if button.isChecked())

    def _tool_changed(self):
        for b in self._tools.values():
            on = b.isChecked()
            b.setProperty("kind", "primary" if on else "secondary")
            b.setIcon(style.icon(b.property("icon_name"), "#ffffff" if on else None))
            b.style().unpolish(b)
            b.style().polish(b)
        tool = self.tool()
        self.view.picking = tool == PICK
        self.view.cursor_item.hide()
        self.view.viewport().setCursor(Qt.CrossCursor if tool == PICK else Qt.BlankCursor)
        self.hint.setText({
            rt.ERASE: "Сотрите лишнее. Клетки показывают прозрачные участки.",
            rt.RESTORE: "Проведите по пропавшим штрихам. Жёлтые пятна можно убрать после возврата.",
            rt.PAINT: "Рисуйте по фрагменту. Для точной правки увеличьте изображение.",
            PICK: "Щёлкните по штриху, чтобы взять цвет и вернуться к кисти.",
        }[tool])
        self._update_cursor_color()

    def _update_cursor_color(self):
        tool = self.tool()
        painting = tool in (rt.PAINT, PICK)
        self.lbl_opacity.setVisible(painting)
        self.sp_opacity.setVisible(painting)
        if painting:
            color = self.paint_color
            self.lbl_cursor.setText("Цвет кисти")
            self.btn_other_color.setText(color.name().upper())
            self.btn_other_color.setToolTip("Выбрать цвет кисти…")
            chip = QPixmap(16, 16)
            chip.fill(QColor(color.name()))
            self.btn_other_color.setIcon(QIcon(chip))
        else:
            color = self._cursor_colors[tool]
            self.lbl_cursor.setText("Цвет курсора")
            self.btn_other_color.setText("Другой…")
            self.btn_other_color.setToolTip("Выбрать любой цвет курсора")
            custom = color.name() not in self.swatches
            self.btn_other_color.setIcon(style.icon("circle-check", color.name()) if custom else QIcon())
        self.view.set_cursor_color(color.name())
        border = style.colors()["text"]
        for value, b in self.swatches.items():
            on = QColor(value).name() == color.name()
            b.setChecked(on)
            ring = f"3px solid {border}" if on else "1px solid rgba(128,128,128,.6)"
            b.setStyleSheet(f"QPushButton {{ background: {value}; border: {ring}; border-radius: 14px;"
                            " min-width: 0; padding: 0; }")
            target = "кисти" if painting else "курсора"
            b.setAccessibleName(f"Цвет {target} — {b.toolTip().lower()}")

    def _select_color(self, color):
        if self.tool() in (rt.PAINT, PICK):
            self.paint_color = QColor(color)
            self.paint_color.setAlpha(round(self.sp_opacity.value() * 255 / 100))
            self.btn_paint.setChecked(True)
            self._update_cursor_color()
        else:
            self.set_cursor_color(color)

    def set_cursor_color(self, color: QColor):
        """Цвет курсора текущего инструмента; запоминается в настройках."""
        if not color.isValid():
            return
        tool = self.tool()
        self._cursor_colors[tool] = QColor(color)
        save_cursor_color(tool, color)
        self._update_cursor_color()

    def _choose_other_color(self):
        painting = self.tool() in (rt.PAINT, PICK)
        current = self.paint_color if painting else self._cursor_colors[self.tool()]
        color = QColorDialog.getColor(current, self, "Цвет кисти" if painting else "Цвет курсора")
        if color.isValid():
            self._select_color(color)

    def _scale_changed(self, factor):
        self.lbl_zoom.setText(f"{factor:.0%}")
        for item in (self.res_item, self.orig_item):
            item.setTransformationMode(Qt.FastTransformation if factor > 1 else Qt.SmoothTransformation)

    def _size_changed(self, v):
        self.view.radius = v / 2
        if self.view.cursor_item.isVisible():
            c = self.view.cursor_item.rect().center()
            self.view.place_cursor(c)

    def _show_orig(self, on):
        self.orig_item.setVisible(on)

    # ---------- правки ----------
    def strokes(self) -> tuple:
        return self.hist[self.pos]

    def _push(self, strokes: tuple):
        self.hist = self.hist[:self.pos + 1] + [strokes]
        self.pos += 1
        self._result = None
        self._render()

    def undo(self):
        if self.pos > 0:
            self.pos -= 1
            self._result = None
            self._render()

    def redo(self):
        if self.pos < len(self.hist) - 1:
            self.pos += 1
            self._result = None
            self._render()

    def reset(self):
        if self.strokes():
            self._push(())

    def clean_yellow(self):
        # Меняем только возврат. Предыдущие и последующие цветные мазки остаются на своих местах.
        clean = tuple(replace(s, op=rt.RESTORE_CLEAN) if s.op == rt.RESTORE else s for s in self.strokes())
        if clean != self.strokes():
            self._push(clean)

    def _stroke_from(self, pts) -> rt.Stroke:
        color = self.paint_color.getRgb() if self.tool() == rt.PAINT else None
        return rt.Stroke(self.tool(), self.view.radius / self.page_px[0],
                         tuple(rt.page_point(x, y, self.box, self.page_px) for x, y in pts), color)

    def _start(self, p: QPointF):
        x, y = floor(p.x()), floor(p.y())
        h, w = self.auto.shape[:2]
        if not (0 <= x < w and 0 <= y < h):
            return
        if self.tool() == PICK:
            r, g, b, a = map(int, self.composed()[y, x])
            if not a:
                if not self.chk_orig.isChecked():
                    self.hint.setText("Здесь прозрачно. Выберите штрих или включите «Показать исходник».")
                    return
                r, g, b = map(int, self.crop[y, x])
                a = 255
            self.sp_opacity.setValue(max(1, round(a * 100 / 255)))
            self.paint_color = QColor(r, g, b, a)
            self.btn_paint.setChecked(True)
            return
        self._cur = [(x + 0.5, y + 0.5)]
        self._render(live=True)

    def _move(self, p: QPointF):
        if not self._cur:
            return
        point = (floor(p.x()) + 0.5, floor(p.y()) + 0.5)
        if point != self._cur[-1]:
            self._cur.append(point)
            self._render(live=True)

    def _end(self):
        if self._cur:
            s = self._stroke_from(self._cur)
            self._cur = []
            self._push(self.strokes() + (s,))

    def composed(self, live: bool = False) -> np.ndarray:
        if self._result is None:
            self._result = self.renderer.render(self.strokes())
        if live and self._cur:
            return self.renderer.render((self._stroke_from(self._cur),), self._result)
        return self._result

    def _render(self, live: bool = False):
        self.res_item.setPixmap(np_to_pixmap(self.composed(live)))
        n = len(self.strokes())
        self.lbl_count.setText(f"Ручных правок: {n}" if n else "Без ручных правок")
        self.btn_undo.setEnabled(self.pos > 0)
        self.btn_redo.setEnabled(self.pos < len(self.hist) - 1)
        self.btn_reset.setEnabled(bool(n))
        self.btn_clean.setEnabled(any(s.op == rt.RESTORE for s in self.strokes()))

    def showEvent(self, e):
        super().showEvent(e)
        self.view.fit()
