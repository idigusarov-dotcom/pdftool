"""Окно «Доработать вручную»: ластик, возврат чернил, цветная кисть и пипетка поверх автоматически вырезанного фрагмента.

Правки — мазки в долях страницы-источника (app.core.retouch), поэтому переживают смену чувствительности,
режима и сдвиг рамки. Отмена/повтор здесь свои, на всё окно; при «Готово» правки целиком становятся одним
шагом отмены на экране «Вырезать и перенести»."""
from __future__ import annotations

from dataclasses import replace
from math import floor, isfinite

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPen, QPixmap, QShortcut, QTransform
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QColorDialog, QDialog, QGraphicsEllipseItem,
                               QGraphicsPixmapItem, QLayout, QSpinBox,
                               QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QPushButton, QSlider,
                               QRadioButton, QStackedLayout, QVBoxLayout, QWidget)

from ..core import fragment as fr
from ..core import retouch as rt
from . import style
from .infra import settings
from .widgets import big_button, error, np_to_pixmap, progress_window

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
        self.preview = None
        self.show_preview = False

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
        if self.show_preview and self.preview is not None:
            painter.save()
            painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
            painter.drawPixmap(r, self.preview, QRectF(self.preview.rect()))
            painter.restore()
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
    pinchChanged = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        # Все инструменты обрабатываются самим видом. Сцене не нужно строить
        # маску прозрачности каждой картинки для поиска объекта под мышью.
        self.setInteractive(False)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.setBackgroundBrush(QColor(style.colors()["page"]))
        self.setMouseTracking(True)
        self.viewport().setCursor(Qt.BlankCursor)
        self.cursor_item = CursorRing()
        self.cursor_item.setZValue(10)
        self._drawing = False
        self._pan = None
        self._auto_fit = True
        self._fit_scale = 1.0
        self._pinch_anchor = None
        self._ignore_momentum = False
        self._frame = QTimer(self, interval=16, timerType=Qt.PreciseTimer, timeout=self._flush_pinch)
        # Конец жеста может не прийти, например при смене активного окна.
        self._idle = QTimer(self, singleShot=True, interval=140, timeout=self.finish_pinch)
        self.radius = BRUSH_DEFAULT / 2
        self.cursor_point = QPointF()
        self.picking = False
        self.sampling = False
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
        self.cursor_point = p  # точка под мышью до привязки кольца к сетке
        r = self.radius
        if r == 0.5 or self.sampling or self.cursor_item.preview is not None:
            # Как в маске кисти, центр чётного диаметра лежит на границе пикселей.
            shift = r - floor(r)
            p = QPointF(floor(p.x()) + shift, floor(p.y()) + shift)
        scale = self.transform().m11()
        self.cursor_item.set_px(1 / scale if scale > 0 else 1.0)
        self.cursor_item.setRect(QRectF(p.x() - r, p.y() - r, 2 * r, 2 * r))
        self.cursor_item.setVisible(True)

    def fit(self):
        r = self.scene().sceneRect()
        if r.isEmpty():
            return
        self.finish_pinch()
        self._auto_fit = True
        self.setSceneRect(QRectF())   # снова используем границы исходного изображения
        size = self.maximumViewportSize()
        self._fit_scale = min(16.0, max(1, size.width() - 4) / (r.width() + 16),
                              max(1, size.height() - 4) / (r.height() + 16))
        self.setTransform(QTransform.fromScale(self._fit_scale, self._fit_scale))
        self.centerOn(r.center())
        self.scaleChanged.emit(self._fit_scale)

    def _anchor(self, pos):
        # Если жест начался на полях, изображение не должно уехать за край окна.
        point = self.viewportTransform().inverted()[0].map(pos)
        r = self.scene().sceneRect()
        point = QPointF(max(r.left(), min(point.x(), r.right())),
                        max(r.top(), min(point.y(), r.bottom())))
        return point, self.viewportTransform().map(point), pos

    def _bounded(self, scale):
        # У больших сканов начальный масштаб может быть меньше обычного минимума.
        return max(min(.1, self._fit_scale), min(scale, 16.0))

    def _apply_zoom(self, scale, anchor):
        if scale == self.transform().m11():
            return
        self._auto_fit = False
        point, pos, cursor = anchor
        # Даже у узкого фрагмента нужна свобода перемещения по обеим осям.
        # Расширяем только область прокрутки, размеры самого штампа прежние.
        width, height = self.viewport().width() / scale, self.viewport().height() / scale
        dx, dy = width / 2, height / 2
        area = self.scene().sceneRect().adjusted(-dx, -dy, dx, dy)
        # При сильном уменьшении у края точка может оказаться дальше половины
        # окна от центра. Оставляем место и для этого положения.
        visible = QRectF(point.x() - pos.x() / scale, point.y() - pos.y() / scale, width, height)
        self.setSceneRect(area.united(visible))
        # Полосы прокрутки принимают целые пиксели. Дробную часть оставляем в
        # матрице, иначе при множестве малых шагов точка ползёт по экрану.
        offset = point * scale - pos
        scroll = offset.toPoint()
        self.setTransform(QTransform(scale, 0, 0, scale, scroll.x() - offset.x(), scroll.y() - offset.y()))
        self.horizontalScrollBar().setValue(scroll.x())
        self.verticalScrollBar().setValue(scroll.y())
        if self.cursor_item.isVisible():
            self.place_cursor(self.viewportTransform().inverted()[0].map(cursor))
        self.scaleChanged.emit(scale)

    def zoom(self, f: float, pos=None):
        self.finish_pinch()
        if pos is None and self.cursor_item.isVisible():
            pos = self.viewportTransform().map(self.cursor_point)
        if pos is None:
            pos = QRectF(self.viewport().rect()).center()
        self._apply_zoom(self._bounded(self.transform().m11() * f), self._anchor(pos))

    def _pinch(self, e):
        factor = 1.0 + e.value()
        if not isfinite(factor) or factor <= 0 or factor == 1:
            return
        if self._pinch_anchor is None:
            if self._bounded(self.transform().m11() * factor) == self.transform().m11():
                return
            # Cocoa передаёт позицию относительно окна, а рисуем в viewport.
            pos = self.viewport().mapFromGlobal(e.globalPosition())
            self._ignore_momentum = True
            if self._drawing:
                self._drawing = False
                self.strokeEnded.emit()
            self._pinch_anchor = self._anchor(pos)
            self._target_scale = self.transform().m11()
            # Кадр меняется целиком. Копировать старое изображение при каждом
            # сдвиге полос прокрутки особенно дорого на дисплеях Retina.
            self.setViewportUpdateMode(QGraphicsView.FullViewportUpdate)
            self.pinchChanged.emit(True)
        self._target_scale = self._bounded(self._target_scale * factor)
        # Не теряем приращений трекпада, но пересчитываем вид один раз за кадр.
        # Первый шаг показываем сразу, последний применяем при отпускании пальцев.
        if not self._frame.isActive():
            self._flush_pinch()
            self._frame.start()
        self._idle.start()

    def _flush_pinch(self):
        if self._pinch_anchor is not None:
            self._apply_zoom(self._target_scale, self._pinch_anchor)

    @property
    def pinching(self):
        return self._pinch_anchor is not None

    def finish_pinch(self):
        if self._pinch_anchor is not None:
            self._frame.stop()
            self._idle.stop()
            self._flush_pinch()
            self._pinch_anchor = None
            self.setViewportUpdateMode(QGraphicsView.MinimalViewportUpdate)
            self.pinchChanged.emit(False)

    def showEvent(self, e):
        super().showEvent(e)
        if self._auto_fit:
            self.fit()

    def hideEvent(self, e):
        self.finish_pinch()
        super().hideEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._auto_fit:
            self.fit()

    def viewportEvent(self, e):
        if e.type() == QEvent.NativeGesture:
            kind = e.gestureType()
            if kind == Qt.ZoomNativeGesture:
                self._pinch(e)
            elif kind in (Qt.BeginNativeGesture, Qt.EndNativeGesture):
                self.finish_pinch()
            else:
                return super().viewportEvent(e)
            e.accept()
            return True
        return super().viewportEvent(e)

    def wheelEvent(self, e):
        mods = e.modifiers()
        if e.phase() in (Qt.ScrollBegin, Qt.ScrollUpdate, Qt.NoScrollPhase) and not self.pinching:
            self._ignore_momentum = False
        if self.pinching or (self._ignore_momentum and e.phase() == Qt.ScrollMomentum):
            # Остаточная прокрутка трекпада не должна сдвинуть точку жеста.
            e.accept()
        elif mods & Qt.ControlModifier:
            steps = e.pixelDelta().y() or e.angleDelta().y()
            if steps:
                self.zoom(1.15 ** max(-4., min(4., steps / 120)), e.position())
            e.accept()
        elif mods & Qt.AltModifier:
            delta = e.angleDelta().y() or e.angleDelta().x()
            if delta:
                self.brushWheel.emit(1 if delta > 0 else -1)
            e.accept()
        else:
            super().wheelEvent(e)
            if self.cursor_item.isVisible():
                self.place_cursor(self._scene_point(e))

    def _scene_point(self, e):
        # Учитываем прокрутку и дробные координаты мыши (HiDPI) до выбора пикселя.
        return self.viewportTransform().inverted()[0].map(e.position())

    def mousePressEvent(self, e):
        self.finish_pinch()
        if e.button() in (Qt.MiddleButton, Qt.RightButton):
            self._pan = e.position()
            self.cursor_item.hide()
            self.viewport().setCursor(Qt.ClosedHandCursor)
            return
        if e.button() == Qt.LeftButton:
            self._drawing = True
            self.cursor_item.show_preview = False
            self.cursor_item.update()
            self.strokeStarted.emit(self._scene_point(e))

    def mouseMoveEvent(self, e):
        if self._pan is not None:
            d = e.position() - self._pan
            self._pan = e.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(d.x()))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(d.y()))
            return
        p = self._scene_point(e)
        self.cursor_item.show_preview = not self._drawing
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

    def __init__(self, parent, src_doc, page: int, nrect, mode: str, sensitivity: float = .5, keep_colors: bool = True,
                 strokes=(), dpi: int = DLG_DPI):
        super().__init__(parent)
        self.page_mode = mode == "page"
        self.setWindowTitle("Рисовать и стирать" if self.page_mode else "Доработать вручную")
        self.setObjectName("RetouchDialog")
        self.mode, self.keep = mode, keep_colors
        if self.page_mode:
            from ..core.page_retouch import PageRenderer
            self.renderer = PageRenderer(src_doc[page], nrect, dpi)
        else:
            parts = fr.cut_parts(src_doc, page, nrect, mode, sensitivity, keep_colors, dpi)
            self.renderer = rt.Renderer(*parts, mode, keep_colors)
        self.auto, self.crop = self.renderer.auto, self.renderer.crop
        self.box, self.page_px = self.renderer.box, self.renderer.page_px
        h, w = self.auto.shape[:2]
        self.hist: list[tuple] = [tuple(strokes)]
        self.pos = 0
        self._cur: rt.Stroke | None = None
        self.paper_color = None
        self._result = None
        self.paint_color = QColor("#1c30a0")
        self.sample: rt.BrushSample | None = None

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
        self.btn_pick = self._tool_button("Пипетка", "pipette", "Взять цвет пикселя или участок с оттенками (I)")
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
        if self.page_mode:
            self.btn_clean.hide()
            self.btn_erase.setToolTip("Закрасить лишнее цветом бумаги (E)")
            self.btn_restore.setToolTip("Снять мазки и вернуть исходное изображение участка (B)")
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
            field.setToolTip("Диаметр кисти в пикселях. Клавиши [ и ] или Alt + колесо мыши")
        self.sl_size.setMinimumWidth(75)
        self.sl_size.setMaximumWidth(260)
        self.sl_size.valueChanged.connect(self.sp_size.setValue)
        self.sp_size.valueChanged.connect(self.sl_size.setValue)
        self.sl_size.valueChanged.connect(self._size_changed)
        size.addWidget(self.sl_size, 2)
        size.addWidget(self.sp_size)
        size.addStretch(1)
        self.btn_reclean = big_button(
            "Повторить автоочистку", self.reclean, icon_name="scan-search",
            tip="Ещё раз убрать печатный текст и линии, в том числе в местах возврата чернил. "
                "Кисть и ластик сохранятся. Можно отменить.")
        self.btn_reclean.setAccessibleName("Повторить автоочистку")
        self.btn_reclean.setVisible(mode not in ("page", "none"))
        size.addWidget(self.btn_reclean)
        self.chk_orig = QCheckBox("Показать исходник")
        self.chk_orig.setAccessibleName("Показать исходник")
        self.chk_orig.setToolTip("Сравнить с участком до правок (O)" if self.page_mode else
                                 "Бледно показать скан под фрагментом, чтобы видеть, что можно вернуть (O)")
        self.chk_orig.toggled.connect(self._show_orig)
        size.addWidget(self.chk_orig)
        lay.addLayout(size)

        # Обе панели занимают одну и ту же высоту. При переходе от пипетки
        # к кисти фрагмент остаётся под указателем даже в режиме «По размеру».
        self.palette = QStackedLayout()
        lay.addLayout(self.palette)
        self.picker_bar = QWidget()
        picker = QHBoxLayout(self.picker_bar)
        picker.setContentsMargins(0, 0, 0, 0)
        self.pick_pixel = QRadioButton("Один пиксель")
        self.pick_pixel.setChecked(True)
        self.chk_sample = QRadioButton("Взять участок")
        self.chk_sample.setToolTip("Скопировать цвета внутри круга, их расположение и прозрачность")
        self.chk_sample.toggled.connect(self._tool_changed)
        picker.addWidget(self.pick_pixel)
        picker.addWidget(self.chk_sample)
        picker.addStretch()
        self.palette.addWidget(self.picker_bar)

        self.color_bar = QWidget()
        colors = QHBoxLayout(self.color_bar)
        colors.setContentsMargins(0, 0, 0, 0)
        colors.setSpacing(6)
        self.lbl_cursor = QLabel()
        colors.addWidget(self.lbl_cursor)
        self.btn_sample = QPushButton()
        self.btn_sample.setProperty("kind", "ghost")
        self.btn_sample.setCursor(Qt.PointingHandCursor)
        self.btn_sample.clicked.connect(self._original_sample_size)
        colors.addWidget(self.btn_sample)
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
        self.sp_opacity.valueChanged.connect(self._opacity_changed)
        colors.addSpacing(8)
        colors.addWidget(self.lbl_opacity)
        colors.addWidget(self.sp_opacity)
        colors.addStretch(1)
        self.palette.addWidget(self.color_bar)
        if self.page_mode:
            self.paper_bar = QWidget()
            row = QHBoxLayout(self.paper_bar)
            row.setContentsMargins(0, 0, 0, 0)
            self.paper_swatch = QLabel()
            self.paper_label = QLabel()
            self.btn_pick_paper = big_button("Взять с листа", self._tool_changed, icon_name="pipette",
                                             tip="Щёлкнуть по чистому месту и взять цвет бумаги для ластика")
            self.btn_pick_paper.setCheckable(True)
            self.btn_auto_paper = big_button("Авто", self._auto_paper, icon_name="sparkles",
                                             tip="Снова подбирать цвет по бумаге рядом с каждым мазком")
            for widget in (self.paper_swatch, self.paper_label, self.btn_pick_paper, self.btn_auto_paper):
                row.addWidget(widget)
            row.addStretch()
            self.palette.addWidget(self.paper_bar)
        self._cursor_colors = {t: cursor_color(t) for t in (rt.ERASE, rt.RESTORE)}

        self.view = RetouchView()
        sc = self.view.scene()
        self._checker = np_to_pixmap(self.crop if self.page_mode else checker(h, w, style.is_dark()))
        self.bg_item = QGraphicsPixmapItem(self._checker)
        self.orig_item = QGraphicsPixmapItem(self._checker if self.page_mode else np_to_pixmap(self.crop))
        self.orig_item.setOpacity(0.28)
        self.orig_item.setVisible(False)
        self.res_item = QGraphicsPixmapItem()
        for it in (self.bg_item, self.orig_item, self.res_item):
            it.setTransformationMode(Qt.SmoothTransformation)
            sc.addItem(it)
        if self.page_mode:
            self.live_item = sc.addPixmap(QPixmap())
            self.live_item.setZValue(1)
        sc.addItem(self.view.cursor_item)
        sc.setSceneRect(QRectF(0, 0, w, h))
        self.view.strokeStarted.connect(self._start)
        self.view.strokeMoved.connect(self._move)
        self.view.strokeEnded.connect(self._end)
        self.view.brushWheel.connect(lambda d: self.sl_size.setValue(self.sl_size.value() + d))
        self.view.scaleChanged.connect(self._scale_changed)
        self.view.pinchChanged.connect(self._pinch_changed)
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
        self.btn_undo = big_button("", self.undo, icon_name="undo-2", ghost=True, tip="Отменить действие (Ctrl + Z)")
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
        if self.page_mode:
            self.btn_reset.setToolTip("Убрать все мазки в этом окне")
            self.btn_ok.setToolTip("Применить правки к странице")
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
        self.btn_reclean.setText("Автоочистка" if compact else "Повторить автоочистку")
        compact_tools = compact and not self.btn_reclean.isHidden()
        self.chk_orig.setText("Исходник" if compact_tools else "Показать исходник")
        self.sp_size.setMaximumWidth(89 if compact_tools else 160)
        self.sl_size.setMinimumWidth(50 if compact_tools else 75)
        self.btn_clean.setAccessibleName("Убрать жёлтые пятна")
        self.btn_clean.setText("" if compact else "Убрать жёлтые пятна")
        self.btn_restore.setText("Вернуть" if compact or self.page_mode else "Вернуть чернила")
        self.btn_reset.setAccessibleName("Сбросить ручные правки")
        self.btn_reset.setText("" if compact else "Сбросить")
        self.lbl_zoom.setVisible(not compact)
        for button in (self.btn_undo, self.btn_redo, self.btn_reset, self.btn_minus, self.btn_plus, self.btn_fit):
            button.setStyleSheet("QPushButton { padding: 6px; }" if compact else "")
        self.lbl_count.setVisible(not compact)
        self.lbl_opacity.setText("Плотность" if compact else "Непрозрачность")
        self._sample_label()
        for value in ("#2e9e44", "#f57c00", "#c2189b"):
            self.swatches[value].setVisible(not compact)

    def smaller(self):
        self.sl_size.setValue(self.sl_size.value() - 1)

    def bigger(self):
        self.sl_size.setValue(self.sl_size.value() + 1)

    def tool(self) -> str:
        return next(key for key, button in self._tools.items() if button.isChecked())

    def _auto_paper(self):
        self.paper_color = None
        self.btn_pick_paper.setChecked(False)
        self._tool_changed()

    def _paper_options(self):
        self.palette.setCurrentWidget(self.paper_bar)
        self.view.picking = self.btn_pick_paper.isChecked()
        self.paper_swatch.setVisible(self.paper_color is not None)
        self.btn_auto_paper.setEnabled(self.view.picking or self.paper_color is not None)
        if self.paper_color is None:
            self.paper_label.setText("Бумага · авто")
        else:
            chip = QPixmap(18, 18)
            chip.fill(self.paper_color)
            self.paper_swatch.setPixmap(chip)
            self.paper_label.setText(self.paper_color.name().upper())
        if self.view.picking:
            return "Щёлкните по чистой бумаге, чтобы взять цвет для ластика."
        if self.paper_color is None:
            return "Ластик подбирает цвет бумаги. Текст под ним остаётся в PDF."
        return "Ластик закрашивает выбранным цветом. Текст остаётся в PDF."

    def _tool_changed(self):
        for b in self._tools.values():
            on = b.isChecked()
            b.setProperty("kind", "primary" if on else "secondary")
            b.setIcon(style.icon(b.property("icon_name"), "#ffffff" if on else None))
            b.style().unpolish(b)
            b.style().polish(b)
        tool = self.tool()
        self.view.sampling = tool == PICK and self.chk_sample.isChecked()
        self.view.picking = tool == PICK and not self.view.sampling
        hint = {
            rt.ERASE: "Сотрите лишнее. Клетки показывают прозрачные участки.",
            rt.RESTORE: "Проведите по пропавшим штрихам. Жёлтые пятна можно убрать после возврата.",
            rt.PAINT: ("Щелчок переносит образец. Ведите кисть, чтобы повторять узор."
                       if self.sample else "Рисуйте по фрагменту. Для точной правки увеличьте изображение."),
            PICK: ("Задайте диаметр и щёлкните по участку с чернилами."
                   if self.view.sampling else "Щёлкните по штриху, чтобы взять цвет и вернуться к кисти."),
        }[tool]
        if self.page_mode and tool == rt.ERASE:
            hint = self._paper_options()
        else:
            self.palette.setCurrentWidget(self.picker_bar if tool == PICK else self.color_bar)
            if self.page_mode:
                self.btn_pick_paper.setChecked(False)
                if tool == rt.RESTORE:
                    hint = "Проведите кистью, чтобы вернуть участок к виду до открытия этого окна."
        self.view.cursor_item.hide()
        self.view.viewport().setCursor(Qt.CrossCursor if self.view.picking else Qt.BlankCursor)
        self._tool_hint = hint
        self.hint.setText(hint)
        self._update_cursor_color()
        self._update_sample_preview()

    def _update_cursor_color(self):
        tool = self.tool()
        painting = tool in (rt.PAINT, PICK)
        self.lbl_opacity.setVisible(painting)
        self.sp_opacity.setVisible(painting)
        textured = tool == rt.PAINT and self.sample is not None
        self.lbl_cursor.setVisible(not textured)
        self.btn_sample.setVisible(textured)
        if textured:
            color = self.paint_color
            self._sample_label()
            self.btn_other_color.setText("Цвет…")
            self.btn_other_color.setIcon(QIcon())
            self.btn_other_color.setToolTip("Заменить образец однотонным цветом")
        elif painting:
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
            on = not textured and QColor(value).name() == color.name()
            b.setChecked(on)
            ring = f"3px solid {border}" if on else "1px solid rgba(128,128,128,.6)"
            b.setStyleSheet(f"QPushButton {{ background: {value}; border: {ring}; border-radius: 14px;"
                            " min-width: 0; padding: 0; }")
            target = "кисти" if painting else "курсора"
            b.setAccessibleName(f"Цвет {target} — {b.toolTip().lower()}")

    def _select_color(self, color):
        if self.tool() in (rt.PAINT, PICK):
            self.sample = None
            self.paint_color = QColor(color)
            self.paint_color.setAlpha(round(self.sp_opacity.value() * 255 / 100))
            if self.btn_paint.isChecked():
                self._tool_changed()
            else:
                self.btn_paint.setChecked(True)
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
        text = f"{factor:.0%}"
        if self.lbl_zoom.text() != text:
            self.lbl_zoom.setText(text)
        if not self.view.pinching:
            for item in (self.res_item, self.orig_item):
                item.setTransformationMode(Qt.FastTransformation if factor > 1 else Qt.SmoothTransformation)

    def _pinch_changed(self, active):
        # Во время жеста двигаем одну непрозрачную картинку. На Retina это
        # избавляет от повторного смешивания трёх слоёв на каждом кадре.
        if active:
            for item in (self.bg_item, self.orig_item, self.res_item):
                item.setTransformationMode(Qt.FastTransformation)
            # У очень больших сканов не выделяем ещё одну полную копию (>48 МБ).
            if self._checker.width() * self._checker.height() > 12_000_000:
                return
            preview = self._checker.copy()
            with QPainter(preview) as painter:
                if self.orig_item.isVisible():
                    painter.setOpacity(self.orig_item.opacity())
                    painter.drawPixmap(0, 0, self.orig_item.pixmap())
                painter.setOpacity(1.0)
                if self.res_item.isVisible():
                    painter.drawPixmap(0, 0, self.res_item.pixmap())
            self.bg_item.setPixmap(preview)
            self.orig_item.hide()
            self.res_item.hide()
        else:
            self.bg_item.setPixmap(self._checker)
            self.bg_item.setTransformationMode(Qt.SmoothTransformation)
            self._show_orig(self.chk_orig.isChecked())
            self._scale_changed(self.view.transform().m11())

    def _size_changed(self, v):
        self.view.radius = v / 2
        self._update_sample_preview()
        if self.view.cursor_item.isVisible():
            self.view.place_cursor(self.view.cursor_point)

    def _opacity_changed(self, value):
        self.paint_color.setAlpha(round(value * 255 / 100))
        self._update_sample_preview()

    def _brush_sample(self):
        if self.tool() == rt.PAINT and self.sample is not None:
            return replace(self.sample, opacity=round(self.sp_opacity.value() * 255 / 100))
        return None

    def _sample_label(self):
        if self.sample:
            size = f"{self.sample.diameter} px"
            self.btn_sample.setText(size if self._compact else f"Образец {size}")

    def _original_sample_size(self):
        if self.sample:
            self.sp_size.setValue(self.sample.diameter)
            self.sp_opacity.setValue(100)

    def _update_sample_preview(self):
        sample = self._brush_sample()
        ring = self.view.cursor_item
        ring.preview = np_to_pixmap(sample.image(self.sp_size.value())) if sample else None
        ring.update()

    def _show_orig(self, on):
        self.view.finish_pinch()
        self.orig_item.setVisible(on and not self.page_mode)
        self.res_item.setVisible(not (on and self.page_mode))

    # ---------- правки ----------
    def strokes(self) -> tuple:
        return self.hist[self.pos]

    def _push(self, strokes: tuple, result=None):
        self.hist = self.hist[:self.pos + 1] + [strokes]
        self.pos += 1
        self._result = result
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

    def reclean(self):
        if self.page_mode or self.mode == "none" or self._cur:
            return
        self.view.finish_pinch()
        try:
            with progress_window(self, "Проверяю фрагмент на печатный текст и линии…") as job:
                updated, result = job.run(self.renderer.reclean, self.strokes())
        except fr.Cancelled:
            return
        except Exception as exc:
            error(self, f"Не удалось повторить автоочистку. {exc}")
            return
        self.chk_orig.setChecked(False)
        if np.array_equal(result, self._layer()):
            self.hint.setText("Автоочистка завершена. Дополнительных изменений нет.")
            return
        self._push(updated, result)
        self.hint.setText("Автоочистка выполнена. Для сравнения нажмите «Отменить».")

    def clean_yellow(self):
        # Меняем только возврат. Предыдущие и последующие цветные мазки остаются на своих местах.
        clean = tuple(replace(s, op=rt.RESTORE_CLEAN) if s.op == rt.RESTORE else s for s in self.strokes())
        if clean != self.strokes():
            self._push(clean)

    def _pick_sample(self, x, y):
        diameter = self.sp_size.value()
        r = diameter // 2
        left, top = max(0, x-r), max(0, y-r)
        pixels = self.composed(area=np.s_[top:y+r+1, left:x+r+1])
        sample = rt.sample_ink(pixels, x-left, y-top, diameter)
        # Не заполняем просветы штриха бумагой или удалённым печатным текстом.
        if sample is None and self.chk_orig.isChecked():
            sample = rt.sample_original(self.crop, self.mode, x, y, diameter)
        if sample is None:
            self.hint.setText("В круге нет чернил. Передвиньте его на штрих или увеличьте диаметр.")
            return
        self.sample = sample
        patch = sample.image(diameter)
        self.btn_sample.setIcon(QIcon(np_to_pixmap(patch)))
        rgb = patch[patch[..., 3] > 0, :3]
        self.btn_sample.setToolTip(f"Пикселей в образце — {len(rgb)}, оттенков — {len(np.unique(rgb, axis=0))}.\n"
                                   "Нажмите, чтобы вернуть исходный размер и непрозрачность.")
        self.sp_opacity.setValue(100)
        self.btn_paint.setChecked(True)

    def _start(self, p: QPointF):
        x, y = floor(p.x()), floor(p.y())
        h, w = self.auto.shape[:2]
        if not (0 <= x < w and 0 <= y < h):
            return
        if self.page_mode and self.btn_pick_paper.isChecked():
            # Медиана небольшой окрестности подавляет единичные точки и шум сканера.
            area = self.composed(area=np.s_[max(0, y-2):y+3, max(0, x-2):x+3])
            self.paper_color = QColor(*map(int, np.median(area[..., :3], axis=(0, 1))))
            self.btn_pick_paper.setChecked(False)
            self._tool_changed()
            return
        if self.tool() == PICK:
            if self.view.sampling:
                self._pick_sample(x, y)
                return
            r, g, b, a = map(int, self.composed(area=np.s_[y:y+1, x:x+1])[0, 0])
            if not a:
                if not self.chk_orig.isChecked():
                    self.hint.setText("Здесь прозрачно. Выберите штрих или включите «Показать исходник».")
                    return
                r, g, b = map(int, self.crop[y, x])
                a = 255
            self.sample = None
            self.sp_opacity.setValue(max(1, round(a * 100 / 255)))
            self.paint_color = QColor(r, g, b, a)
            self.btn_paint.setChecked(True)
            return
        # При смене инструмента горячей клавишей уже начатый мазок не меняется.
        if self.page_mode:
            self.chk_orig.setChecked(False)
        sample = self._brush_sample()
        color = self.paint_color.getRgb() if self.tool() == rt.PAINT and sample is None else None
        if self.tool() == rt.ERASE and self.paper_color is not None:
            color = self.paper_color.getRgb()
        point = rt.page_point(x + .5, y + .5, self.box, self.page_px)
        self._cur = rt.Stroke(self.tool(), self.view.radius / self.page_px[0], (point,), color, sample)
        self._render(live=True)

    def _move(self, p: QPointF):
        if not self._cur:
            return
        point = rt.page_point(floor(p.x()) + .5, floor(p.y()) + .5, self.box, self.page_px)
        if point != self._cur.points[-1]:
            self._cur = replace(self._cur, points=self._cur.points + (point,))
            self._render(live=True)

    def _end(self):
        if self._cur:
            s = self._cur
            self._cur = None
            self._push(self.strokes() + (s,))

    def _layer(self, live: bool = False) -> np.ndarray:
        if self._result is None:
            self._result = self.renderer.render(self.strokes())
        if live and self._cur:
            return self.renderer.render((self._cur,), self._result)
        return self._result

    def composed(self, live: bool = False, *, area=np.s_[:, :]) -> np.ndarray:
        if self.page_mode:
            layer = self.auto if self.chk_orig.isChecked() else self._layer(live)
            return self.renderer.visible(layer[area], area)
        return self._layer(live)[area]

    def page_patch(self):
        return self.renderer.patch(self._layer())

    def _render(self, live: bool = False):
        self.view.finish_pinch()
        if not live:
            self.hint.setText(self._tool_hint)
        if self.page_mode:
            if live and self._cur:
                x, y, pixels = self.renderer.preview(self._cur, self._layer())
                self.live_item.setPos(x, y)
                self.live_item.setTransformationMode(self.res_item.transformationMode())
                self.live_item.setPixmap(np_to_pixmap(pixels))
                return
            self.live_item.setPixmap(QPixmap())
        self.res_item.setPixmap(np_to_pixmap(self._layer(live)))
        n = len(self.strokes())
        self.lbl_count.setText(f"Правок: {n}" if n else "Без ручных правок")
        self.btn_undo.setEnabled(self.pos > 0)
        self.btn_redo.setEnabled(self.pos < len(self.hist) - 1)
        self.btn_reset.setEnabled(bool(n))
        self.btn_clean.setEnabled(any(s.op == rt.RESTORE for s in self.strokes()))
