"""Размещение штампов из локальной библиотеки на страницах PDF."""
from __future__ import annotations

import os
from dataclasses import replace

from PySide6.QtCore import QEvent, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QKeySequence, QPainterPath, QPixmap, QShortcut, QTransform
from PySide6.QtWidgets import (QBoxLayout, QCheckBox, QComboBox, QFrame, QGraphicsPixmapItem, QGraphicsRectItem, QHBoxLayout,
                               QLabel, QLineEdit, QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from ..core import image_export, pages, stamp_sets, stamps
from ..core.intake import file_label, is_image
from ..core.pdfutil import Cancelled, NRect, PdfError, file_stamp, safe_output_path
from .chrome import DropZone, ScreenHeader
from .export_formats import RESULT_FILTER, RESULT_HINT, result_pdf
from .infra import UndoMixin, confirm_discard
from .stamp_library import StampPickerDialog
from .stamp_sets_dialog import StampSetsDialog
from .thumbs import page_pixmap
from .tour import Step
from .widgets import BoxItem, PageView, angle_bar, ask_open_pdf, ask_save, big_button, error, info, open_document, open_folder, progress_window, zoom_bar


def _bounded(rect):
    """Сохраняет пропорции и сдвигает рамку внутрь видимой страницы."""
    r = rect.normalized()
    w, h = r.x1 - r.x0, r.y1 - r.y0
    scale = max(1., w, h)
    w, h = w / scale, h / scale
    x, y = max(0., min(r.x0, 1. - w)), max(0., min(r.y0, 1. - h))
    return NRect(x, y, x + w, y + h)


class StampBox(BoxItem):
    """Рамка активного штампа над остальными слоями. Изображение остаётся на своём слое."""
    artwork = None
    grip_size = 11.

    def handle_rect(self):
        r = self.rect()
        # У тонкого или маленького оттиска центр остаётся доступен для перетаскивания.
        size = self.grip_size
        return QRectF(r.right() - min(size * .7, r.width() * .28),
                      r.bottom() - min(size * .7, r.height() * .28), size, size)

    def fit_grip(self, scale):
        if scale <= 0.:
            return
        size = 11. / scale
        if self.grip_size != size:
            self.prepareGeometryChange()
            self.grip_size = size
            self.update()

    def boundingRect(self):
        return super().boundingRect().united(self.handle_rect())

    def shape(self):
        handle = QPainterPath()
        handle.addRect(self.handle_rect())
        return super().shape().united(handle)

    def _in_handle(self, point):
        return self.handle_rect().contains(point)

    def sync_artwork(self):
        if self.artwork is not None:
            self.artwork.setPos(self.pos())
            self.artwork.setTransformOriginPoint(self.artwork.boundingRect().center())
            self.artwork.setTransform(QTransform.fromScale(self.rect().width() / self.pixmap.width(),
                                                         self.rect().height() / self.pixmap.height()))
            self.artwork.setRotation(self.angle)

    def itemChange(self, change, value):
        result = super().itemChange(change, value)
        if change in (self.GraphicsItemChange.ItemPositionHasChanged,
                      self.GraphicsItemChange.ItemRotationHasChanged,
                      self.GraphicsItemChange.ItemTransformOriginPointHasChanged):
            self.sync_artwork()
        return result

    def mousePressEvent(self, event):
        self._before_drag = self.scene_rect()
        self._press_point = event.scenePos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if not self._resizing:
            super().mouseMoveEvent(event)
            return
        r = self._before_drag
        dx = event.scenePos() - self._press_point
        w, h = r.width(), r.height()
        # Проекция движения ручки на диагональ сохраняет пропорции и точку захвата.
        scale = 1. + (dx.x() * w + dx.y() * h) / (w * w + h * h)
        page = self.scene().sceneRect()
        limit = min((page.right() - r.left()) / w, (page.bottom() - r.top()) / h)
        scale = min(limit, max(min(1., 1. / max(w, h)), scale))
        self.setRect(0., 0., w * scale, h * scale)
        self.sync_artwork()
        event.accept()

    def mouseReleaseEvent(self, event):
        self._resizing = False
        QGraphicsRectItem.mouseReleaseEvent(self, event)
        if self.on_change and self.scene_rect() != self._before_drag:
            self.on_change()


class StampPageView(PageView):
    box_type = StampBox
    minimum_box_size = 0.
    placedClicked = Signal(int)

    def set_nrect(self, nr, pixmap=None, key="main", emit=True):
        super().set_nrect(nr, pixmap, key=key, emit=emit)
        self._fit_grip()

    def fit(self):
        super().fit()
        self._fit_grip()

    def zoom(self, factor):
        super().zoom(factor)
        self._fit_grip()

    def _fit_grip(self):
        if self.box is not None:
            self.box.fit_grip(self.transform().m11())

    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        if event.button() == Qt.LeftButton and item is not None and item.data(0) is not None:
            self.placedClicked.emit(item.data(0))
            # При размещении нового штампа щелчок по существующему задаёт
            # положение картинки так же, как щелчок на пустой части листа.
            if self.itemAt(pos) is item and self.box is not None:
                center = self.mapToScene(pos)
                self.box.setPos(center - self.box.rect().center())
                self.rectChanged.emit(self.active)
                event.accept()
                return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        offsets = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}
        if self.box is not None and event.key() in offsets and not (event.modifiers() & ~Qt.ShiftModifier):
            x, y = offsets[event.key()]
            step = 10 if event.modifiers() & Qt.ShiftModifier else 1
            self.box.moveBy(step * x, step * y)
            self.rectChanged.emit(self.active)
            event.accept()
            return
        super().keyPressEvent(event)


class StampsTab(QWidget, UndoMixin):
    placementChanged = Signal()

    def __init__(self, draft_mode=False):
        super().__init__()
        self.init_undo()
        self.draft_mode = draft_mode
        self.doc = None
        self.path = ""
        self.stamp = None
        self.placements = []
        self._names = []
        self._pixmaps = {}
        self._overlays = []
        self._pending = None             # (имя, PNG) до явного нажатия «Поставить»
        self._preview_anchor = None       # последняя заданная рамка и размер листа в пунктах
        self._repeat_stamped = False
        self._selected = -1
        self.last_export_count = None
        self._short = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 8)
        outer.setSpacing(6)
        self.work_scroll = QScrollArea()
        self.work_scroll.setFrameShape(QFrame.NoFrame)
        self.work_scroll.setWidgetResizable(True)
        self.work_scroll.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.work_scroll.setWidget(body)
        outer.addWidget(self.work_scroll, 1)
        self.header = ScreenHeader("Штампы", "Выберите штамп из библиотеки и укажите, где его поставить.",
                                   ["Откройте файл", "Поставьте штампы", "Сохраните результат"])
        layout.addWidget(self.header)
        self.dz = DropZone("Открыть документ", "Нажмите или перетащите PDF")
        self.dz.clicked.connect(lambda: self.open())
        self.dz.files.connect(self.accept_files)
        layout.addWidget(self.dz)

        self.stamp_bar = QBoxLayout(QBoxLayout.LeftToRight)
        library_actions = QHBoxLayout()
        self.btn_library = big_button("Выбрать штамп…", self.open_library, icon_name="stamp",
                                      tip="Открыть библиотеку штампов и создать новый")
        library_actions.addWidget(self.btn_library)
        self.sets_dialog = None
        self.btn_sets = big_button("Наборы…", self.open_sets, icon_name="layers",
                                   tip="Сохранить расположение штампов или применить набор к документу")
        self.btn_sets.setAccessibleName("Наборы штампов")
        self.btn_sets.setFocusPolicy(Qt.StrongFocus)
        library_actions.addWidget(self.btn_sets)
        self.stamp_bar.addLayout(library_actions)
        placed = QHBoxLayout()
        self.list = QComboBox()
        self.list.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.list.setMinimumContentsLength(5)
        self.list.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.list.setAccessibleName("Поставленные штампы")
        self.list.setToolTip("Выберите поставленный штамп, чтобы передвинуть его или убрать")
        self.list.activated.connect(self._select_placed)
        placed.addWidget(self.list, 1)
        self.btn_remove = big_button("", self.remove_selected, icon_name="trash-2", tip="Убрать выбранный штамп")
        placed.addWidget(self.btn_remove)
        self.stamp_bar.addLayout(placed, 1)
        layout.addLayout(self.stamp_bar)
        self.view = StampPageView(color="#176ec5")
        self.view.draw_enabled = False
        self.view.setResizeAnchor(PageView.ViewportAnchor.AnchorViewCenter)
        self.view.setAccessibleName("Страница со штампами")
        self.view.setToolTip("При наложении выберите нужный штамп в списке. Двигайте мышью или стрелками. "
                             "Shift + стрелка — большой шаг. "
                             "Потяните за угол, чтобы изменить размер. Enter — поставить, Esc — снять предпросмотр или выделение.")
        self.view.show_message("Откройте документ, чтобы разместить штамп")
        self.view.rectChanged.connect(self._box_changed)
        self.view.placedClicked.connect(self._click_placed)
        layout.addWidget(self.view, 1)
        nav = zoom_bar(self.view)
        nav.addWidget(QLabel("Страница"))
        self.spin = QSpinBox()
        self.spin.setAccessibleName("Номер страницы со штампами")
        self.spin.setRange(1, 1)
        self.spin.setKeyboardTracking(False)
        self.spin.valueChanged.connect(self._page_changed)
        nav.addWidget(self.spin)
        layout.addLayout(nav)
        self.angle_controls = angle_bar(self.view, lambda: self._box_changed())
        layout.addLayout(self.angle_controls)
        self.placement_bar = QBoxLayout(QBoxLayout.LeftToRight)
        target = QHBoxLayout()
        self.where = QComboBox()
        self.where.setAccessibleName("Страницы для нового штампа")
        for title, key in (("Эта страница", "current"), ("Все страницы", "all"), ("Диапазон", "range")):
            self.where.addItem(title, key)
        self.where.currentIndexChanged.connect(self._sync)
        target.addWidget(self.where)
        self.range = QLineEdit()
        self.range.setAccessibleName("Диапазон страниц")
        self.range.setPlaceholderText("1–3, 5")
        self.range.setMinimumWidth(45)
        self.range.setMaximumWidth(140)
        target.addWidget(self.range)
        self.placement_bar.addLayout(target)
        actions = QHBoxLayout()
        actions.addStretch(1)
        self.repeat = QCheckBox("Повторять")
        self.repeat.setAccessibleName("Повторять штамп")
        self.repeat.setToolTip("После вставки оставлять штамп для следующего места или страницы. "
                               "В результат попадут только поставленные оттиски. Esc завершает повтор.")
        self.repeat.toggled.connect(self._repeat_toggled)
        actions.addWidget(self.repeat)
        self.btn_place = big_button("Поставить", self.place, icon_name="stamp")
        actions.addWidget(self.btn_place)
        self.placement_bar.addLayout(actions, 1)
        layout.addLayout(self.placement_bar)
        self._flow_rows = (library_actions, target, actions, self.stamp_bar, self.placement_bar)
        self.work_scroll.viewport().installEventFilter(self)
        body.installEventFilter(self)
        self.place_keys = [QShortcut(QKeySequence(key), self.view, context=Qt.WidgetWithChildrenShortcut,
                                     activated=self.place) for key in (Qt.Key_Return, Qt.Key_Enter)]
        self.cancel_key = QShortcut(QKeySequence(Qt.Key_Escape), self, context=Qt.WindowShortcut,
                                    activated=self._escape)
        footer = QHBoxLayout()
        self.btn_undo = big_button("", self.undo_stack.undo, icon_name="undo-2", tip="Отменить правку штампов")
        self.btn_redo = big_button("", self.undo_stack.redo, icon_name="redo-2", tip="Повторить правку штампов")
        self.undo_stack.canUndoChanged.connect(self.btn_undo.setEnabled)
        self.undo_stack.canRedoChanged.connect(self.btn_redo.setEnabled)
        self.btn_undo.setEnabled(False)
        self.btn_redo.setEnabled(False)
        footer.addWidget(self.btn_undo)
        footer.addWidget(self.btn_redo)
        footer.addStretch(1)
        self.btn_save = big_button("Сохранить…", self.save, primary=True, icon_name="save")
        footer.addWidget(self.btn_save)
        outer.addLayout(footer)
        if draft_mode:
            self.header.hide()
            self.dz.hide()
            self.btn_save.hide()

        self.library_dialog = StampPickerDialog(self, self.choose_stamp)
        self.library = self.library_dialog.library
        self.choose_button = self.library_dialog.choose_button
        self._sync_list()
        self.reset_undo()

    @property
    def number(self):
        return self.spin.value() - 1

    @property
    def has_pending(self):
        # После первого оттиска следующая рамка — подсказка для повторения. Она не задерживает экспорт.
        return self.doc is not None and self._pending is not None and not self._repeat_stamped

    @property
    def can_export(self):
        return self.doc is not None and not self.has_pending and bool(self.placements or self.last_export_count)

    def record_export(self, mark_clean=True):
        self.last_export_count = len(self.placements)
        if mark_clean:
            self.mark_saved()
        self._sync()

    def showEvent(self, event):
        super().showEvent(event)
        self.library.refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        short = self.window().height() < 660 or event.size().width() < 600
        if short != self._short:
            self._short = short
            self.header.set_compact_offer(short)
            self.header.sub.setVisible(not short)
            self.header.steps.setVisible(not short)
            self.dz.s.setVisible(not short)
            self.dz.layout().setContentsMargins(14, 3 if short else 10, 14, 3 if short else 10)
            self.view.setMinimumHeight(106 if short else 140)

    def open_library(self):
        self.library_dialog.open()

    def open_sets(self):
        if self.sets_dialog is None:
            self.sets_dialog = StampSetsDialog(self)
        self.sets_dialog.refresh()
        self.sets_dialog.open()

    def stamp_page_sizes(self, pages):
        if self.doc is None:
            raise PdfError("Откройте PDF для штампов.")
        sizes = {}
        for page in pages:
            if not 0 <= page < len(self.doc):
                raise PdfError("Для всего набора в документе недостаточно страниц.")
            try:
                bounds = self.doc[page].rect
            except (ValueError, RuntimeError, IndexError) as exc:
                raise PdfError(f"Не удалось прочитать страницу {page + 1} документа.") from exc
            sizes[page] = (bounds.width, bounds.height)
        return sizes

    def apply_stamp_set(self, contents, first_page):
        if self.has_pending:
            raise PdfError("Нажмите «Поставить» или снимите предпросмотр перед применением набора.")
        first_source = min(contents.page_sizes)
        sizes = self.stamp_page_sizes(first_page + page - first_source for page in contents.page_sizes)
        new = contents.for_document(sizes, first_page)
        start = len(self.placements)
        first = next(i for i, placement in enumerate(new) if placement.page == first_page)
        previous_page, previous_selection = self.number, self._selected
        self.placements.extend(new)
        self._names.extend(contents.names)
        try:
            self._select_placed(start + first + 1, rebuild=True)
        except Exception as exc:
            del self.placements[start:], self._names[start:]
            self._selected = previous_selection
            with QSignalBlocker(self.spin):
                self.spin.setValue(previous_page + 1)
            self._page_changed(rebuild=True)
            raise PdfError(f"Не удалось показать набор на странице: {exc}") from exc
        self.commit("добавить набор штампов")

    def choose_stamp(self, png, name, *, repeat=None):
        self._pixmap(png)
        if repeat is not None:
            with QSignalBlocker(self.repeat):
                self.repeat.setChecked(repeat)
        self._pending = (name, png)
        self._selected = -1
        self._preview_anchor = None
        self._repeat_stamped = False
        self._sync_list()
        self._paint_stamps()

    def _repeat_toggled(self, checked):
        candidate = self.view.get_nrect() if checked and self._selected >= 0 else None
        was_stamped = self._repeat_stamped
        self._repeat_stamped = checked and self._selected >= 0
        if checked and self._selected >= 0:
            self._pending = (self._names[self._selected], self.placements[self._selected].png)
            self._selected = -1
        elif not checked and was_stamped:
            self._pending = None
        if self._pending is None:
            self._preview_anchor = None
        self._sync_list(rebuild=False)
        self._paint_stamps(candidate)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Resize, QEvent.LayoutRequest):
            self._fit_toolbars()
        return super().eventFilter(watched, event)

    def _fit_toolbars(self):
        # Ширина viewport уже учитывает поля и появление вертикальной полосы прокрутки.
        available = self.work_scroll.viewport().contentsRect().width()
        for row in self._flow_rows:
            items = [row.itemAt(i) for i in range(row.count()) if not row.itemAt(i).isEmpty()]
            needed = sum(max(item.minimumSize().width(), item.sizeHint().width()) for item in items)
            needed += max(0, len(items) - 1) * row.spacing()
            if row is self.stamp_bar:
                # Селектор допускает сжатие: оставляем место для читаемого имени выбранного оттиска.
                needed += self.list.fontMetrics().horizontalAdvance("Поставленные штампы")
            direction = QBoxLayout.TopToBottom if needed > available else QBoxLayout.LeftToRight
            if row.direction() != direction:
                row.setDirection(direction)

    def _pixmap(self, png):
        if png not in self._pixmaps:
            pix = QPixmap()
            if not pix.loadFromData(png, "PNG"):
                raise PdfError("Не удалось прочитать изображение штампа.")
            if max(pix.width(), pix.height()) > 1400:
                pix = pix.scaled(1400, 1400, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self._pixmaps[png] = pix
        return self._pixmaps[png]

    def _sync(self, *_):
        if not hasattr(self, "btn_place"):
            return
        active = self._selected >= 0
        self.btn_place.setEnabled(self.doc is not None and (self._pending is not None or active))
        self.btn_place.setText("Ещё копия" if active else "Поставить")
        self.repeat.setEnabled(self.doc is not None or self._pending is not None)
        for key in self.place_keys:
            key.setEnabled(self.doc is not None and self._pending is not None)
        self.cancel_key.setEnabled(self._pending is not None or active)
        self.where.setEnabled(self.doc is not None and self._pending is not None)
        self.range.setVisible(self.where.currentData() == "range")
        self.range.setEnabled(self.where.isEnabled())
        self._fit_toolbars()
        self.btn_save.setEnabled(self.can_export)
        save_hint = ("Нажмите «Поставить» или снимите предпросмотр кнопкой с корзиной." if self.has_pending
                     else "Сохранить документ с поставленными штампами. " + RESULT_HINT)
        self.btn_save.setToolTip(save_hint)
        self.btn_save.setAccessibleDescription(save_hint)
        self.btn_remove.setEnabled(active or self._pending is not None)
        remove_label = "Снять предпросмотр" if self._pending else "Убрать выбранный штамп"
        if self._pending and self.repeat.isChecked():
            remove_label = "Завершить повтор штампа"
        self.btn_remove.setAccessibleName(remove_label)
        self.btn_remove.setToolTip(remove_label)
        self.spin.setEnabled(self.doc is not None)
        self.placementChanged.emit()

    def _sync_list(self, *, rebuild=True):
        with QSignalBlocker(self.list):
            if rebuild:
                self.list.clear()
                self.list.addItem("")
                for name, placement in zip(self._names, self.placements):
                    self.list.addItem(f"{name} · стр. {placement.page + 1}")
            prefix = "Повтор" if self.repeat.isChecked() else "Предпросмотр"
            label = f"{prefix}: {self._pending[0]}" if self._pending else "Поставленные штампы"
            self.list.setItemText(0, label)
            self.list.setCurrentIndex(self._selected + 1)
        self.list.setToolTip(self.list.currentText())
        self._sync()

    def _click_placed(self, index):
        if self._pending is None:
            self._select_placed(index + 1)

    def _select_placed(self, index, *, rebuild=False):
        self._pending = None
        self._preview_anchor = None
        self._repeat_stamped = False
        with QSignalBlocker(self.repeat):
            self.repeat.setChecked(False)
        self._selected = index - 1
        if self._selected >= 0 and self.placements[self._selected].page != self.number:
            with QSignalBlocker(self.spin):
                self.spin.setValue(self.placements[self._selected].page + 1)
            self._page_changed(rebuild=rebuild)
        else:
            self._paint_stamps()
            self._sync_list(rebuild=rebuild)

    def _page_changed(self, *_, rebuild=False):
        if self.doc is None:
            return
        if self._selected >= 0 and self.placements[self._selected].page != self.number:
            self._selected = -1
        self._overlays.clear()
        self.view.clear_boxes()
        self.view.set_page(page_pixmap(self.doc, self.number, 90))
        self._paint_stamps()
        self._sync_list(rebuild=rebuild)

    def _paint_stamps(self, candidate=None):
        if self.doc is None or self.view.page_item is None:
            return
        for item in self._overlays:
            self.view.scene().removeItem(item)
        self._overlays.clear()
        self.view.clear_boxes()
        width, height = self.view._size()
        visible_pngs = {p.png for p in self.placements if p.page == self.number}
        if self._pending is not None:
            visible_pngs.add(self._pending[1])
        self._pixmaps = {png: pix for png, pix in self._pixmaps.items() if png in visible_pngs}
        for index, pl in enumerate(self.placements):
            if pl.page != self.number:
                continue
            pix = self._pixmap(pl.png)
            item = self.view.scene().addPixmap(pix)
            item.setTransformationMode(Qt.SmoothTransformation)
            item.setShapeMode(QGraphicsPixmapItem.BoundingRectShape)
            item.setData(0, index)
            item.setAcceptedMouseButtons(Qt.NoButton)
            item.setPos(pl.rect.x0 * width, pl.rect.y0 * height)
            item.setTransformOriginPoint(item.boundingRect().center())
            item.setTransform(QTransform.fromScale((pl.rect.x1 - pl.rect.x0) * width / pix.width(),
                                                    (pl.rect.y1 - pl.rect.y0) * height / pix.height()))
            item.setRotation(getattr(pl, "angle", 0) or 0)
            item.setZValue(index + 1)
            self._overlays.append(item)
            if index == self._selected:
                self.view.set_nrect(pl.rect, pix, emit=False)
                self.view.set_angle(getattr(pl, "angle", 0) or 0, emit=False)
                self.view.box.artwork = item
                self.view.box.paint_image = False
                self.view.box.setZValue(len(self.placements) + 1)
        if self._pending is not None:
            pix = self._pixmap(self._pending[1])
            ratio = pix.height() * width / (pix.width() * height)
            w = min(.26, .32 / ratio)
            h = w * ratio
            default_rect = NRect(.5 - w / 2, .5 - h / 2, .5 + w / 2, .5 + h / 2)
            box = self.doc[self.number].rect
            size = (box.width, box.height)
            if candidate is not None or self._preview_anchor is None:
                self._preview_anchor = (_bounded(candidate or default_rect), size)
            anchor, source_size = self._preview_anchor
            projected = stamp_sets.on_page(anchor, source_size, size)
            self.view.set_nrect(projected, pix, emit=False)
            if self.repeat.isChecked():
                self.view.box.setOpacity(.65)
            self.view.box.setZValue(len(self.placements) + 1)

    def _box_changed(self, *_):
        rect = self.view.get_nrect()
        if rect is None:
            return
        bounded = _bounded(rect)
        if bounded != rect:
            w, h = self.view._size()
            self.view.box.setRect(0., 0., (bounded.x1 - bounded.x0) * w, (bounded.y1 - bounded.y0) * h)
            self.view.box.setPos(bounded.x0 * w, bounded.y0 * h)
            self.view.box.sync_artwork()
        if self._pending is not None:
            page = self.doc[self.number].rect
            self._preview_anchor = (bounded, (page.width, page.height))
            if self.repeat.isChecked():
                self.view.box.setOpacity(.65)
        if self._selected >= 0:
            pl = self.placements[self._selected]
            self.placements[self._selected] = replace(pl, rect=bounded, angle=self.view.get_angle())
            if self.view.box.artwork is None:
                self._paint_stamps()
            self.commit("место штампа")

    def place(self):
        if self.doc is None:
            return
        if self._selected >= 0:
            pl = self.placements[self._selected]
            self.choose_stamp(pl.png, self._names[self._selected])
            self._paint_stamps(_bounded(NRect(pl.rect.x0 + .025, pl.rect.y0 + .025, pl.rect.x1 + .025, pl.rect.y1 + .025)))
            return
        rect = self.view.get_nrect()
        if self._pending is None or rect is None:
            return
        rect = _bounded(rect)
        target = self.where.currentData()
        dest = [self.number]
        if target == "all":
            dest = range(len(self.doc))
        elif target == "range":
            try:
                dest = sorted({n for group in pages.parse_ranges(self.range.text(), len(self.doc)) for n in group})
            except ValueError as exc:
                error(self, str(exc))
                return
        name, png = self._pending
        start = len(self.placements)
        try:
            sizes = self.stamp_page_sizes({self.number, *dest})
            angle = self.view.get_angle()
            additions = [stamps.StampPlacement(page, stamp_sets.on_page(rect, sizes[self.number], sizes[page]), png, angle)
                         for page in dest]
        except PdfError as exc:
            error(self, str(exc))
            return
        self.placements.extend(additions)
        self._names.extend([name] * len(additions))
        if self.repeat.isChecked():
            self._repeat_stamped = True
            self._sync_list()
            self._paint_stamps()
        else:
            idx = dest.index(self.number) if self.number in dest else 0
            self._select_placed(start + idx + 1, rebuild=True)
        self.commit("добавить штамп")

    def _escape(self):
        if self._pending is not None:
            self.remove_selected()
        elif self._selected >= 0:
            self._select_placed(0)

    def remove_selected(self):
        if self._pending is not None:
            with QSignalBlocker(self.repeat):
                self.repeat.setChecked(False)
            self._pending = self._preview_anchor = None
            self._repeat_stamped = False
            self._sync_list()
            self._paint_stamps()
        elif self._selected >= 0:
            self.placements.pop(self._selected)
            self._names.pop(self._selected)
            self._selected = -1
            self._sync_list()
            self._paint_stamps()
            self.commit("убрать штамп")

    def get_state(self):
        return tuple(self.placements), tuple(self._names)

    def set_state(self, state):
        index = self._selected
        if index >= 0:
            items, names = state
            old = self.placements[index]
            if (index >= len(items) or old.png != items[index].png or old.page != items[index].page
                    or self._names[index] != names[index] or items[index].page != self.number):
                index = -1
        self.placements, self._names = map(list, state)
        self._selected = index
        if not self._repeat_stamped:
            self._pending = None
            self._preview_anchor = None
        self._sync_list()
        self._paint_stamps()

    def open(self, path="", page=0):
        if self.draft_mode and self.doc is not None:
            return False
        path = path or ask_open_pdf(self, "Документ для штампов")
        if not path:
            return False
        path, doc = open_document(self, path)
        if doc is None:
            return False
        try:
            stamp = file_stamp(path)
        except OSError:
            doc.close()
            error(self, "Исходный PDF перемещён или недоступен. Выберите его заново.")
            return False
        if self.is_dirty() and not confirm_discard(self, "поставленные штампы"):
            doc.close()
            return False
        pending = self._pending if self.doc is None else None
        self.close_document()
        self._pending = pending
        self.doc, self.path, self.stamp = doc, path, stamp
        with QSignalBlocker(self.spin):
            self.spin.setRange(1, len(doc))
            self.spin.setSuffix(f" из {len(doc)}")
            self.spin.setValue(max(1, min(page + 1, len(doc))))
        self.dz.set_loaded(file_label(path))
        self._page_changed()
        return True

    def close_document(self):
        if self.doc is not None:
            self.doc.close()
            self.doc = None
        self.path = ""
        self.stamp = None
        self.placements.clear()
        self._names.clear()
        self._overlays.clear()
        self._pixmaps.clear()
        self._pending = None
        self._preview_anchor = None
        self._repeat_stamped = False
        self._selected = -1
        self.last_export_count = None
        self.view.show_message("Откройте документ для штампов")
        self.dz.set_loaded("")
        with QSignalBlocker(self.spin):
            self.spin.setRange(1, 1)
            self.spin.setSuffix("")
        self._sync_list()
        self.reset_undo()

    def save(self, out=""):
        if self.draft_mode or not self.can_export:
            return False
        suffix = "со_штампами" if self.placements else "без_штампов"
        out = out or ask_save(self, safe_output_path(self.path, suffix), RESULT_FILTER)
        if not out:
            return False
        try:
            self.write_result(out)
        except Cancelled:
            return False
        except Exception as exc:
            error(self, str(exc))
            return False
        page_only = image_export.output_format(out) in ("PNG", "JPEG")
        detail = f"Страница {self.number + 1}" if page_only else f"Штампов: {len(self.placements)}"
        info(self, f"Сохранён {os.path.basename(out)}. {detail}.",
             action=("Открыть папку", lambda: open_folder(out)))
        return True

    def write_result(self, out, *, protected_inputs=(), before_publish=None, mark_clean=True):
        inputs = (self.path, *protected_inputs)
        with result_pdf(self, out, self.number, inputs, before_publish=before_publish) as path:
            with progress_window(self, "Ставим штампы…") as job:
                job.run(stamps.apply_stamps, self.path, path, tuple(self.placements), expected_stamp=self.stamp,
                        protected_inputs=protected_inputs, before_publish=before_publish)
        if image_export.output_format(out) in ("PDF", "TIFF") or len(self.doc) == 1:
            self.record_export(mark_clean=mark_clean)

    def accept_files(self, paths):
        # При совместном перетаскивании сначала открываем назначение, затем
        # предлагаем размещение импортированной картинки независимо от порядка.
        for path in sorted(paths, key=is_image):
            if is_image(path):
                stamp = self.library.import_image(path)
                if stamp is not None:
                    try:
                        self.choose_stamp(stamp.path.read_bytes(), stamp.name)
                    except (OSError, PdfError) as exc:
                        error(self, str(exc))
            elif not self.draft_mode and not self.open(path):
                return

    def step_index(self):
        if self.doc is None:
            return 0
        if self.last_export_count is not None and not self.is_dirty():
            return 3
        return 2 if self.placements else 1

    def tour_steps(self):
        steps = []
        for step in self.help_steps():
            if step.target is self.view and self.view.box is None:
                continue
            if step.target is not None and not step.target.isEnabled():
                continue
            if step.target is self.btn_place and self._selected >= 0:
                step = Step(self.btn_place, "Ещё копия", "Подготовьте ещё один оттиск выбранного штампа. "
                            "Затем укажите страницы и нажмите «Поставить».")
            steps.append(step)
        return steps

    def help_steps(self):
        return [
            Step(None, "Штампы", "Выберите штамп и поставьте его на нужные страницы."),
            Step(self.dz, "Документ", "Откройте файл, в котором нужны штампы."),
            Step(None, "Штамп из другого PDF", "На экране «Вырезать и перенести» обведите рисунок или надпись "
                 "и нажмите «Сохранить как штамп…». Вырезка появится в этой библиотеке."),
            Step(self.btn_library, "Библиотека", "Выберите готовый штамп или создайте свой из изображения или текста. "
                 "Нажмите «Выбрать штамп», чтобы увидеть его на открытой странице."),
            Step(self.btn_sets, "Наборы штампов", "Сохраните расстановку для других PDF. Кнопка «Изменить…» "
                 "откроет редактор набора. При вставке можно выбрать отдельные штампы и стартовую страницу."),
            Step(self.view, "Место и размер", "Двигайте штамп мышью или стрелками. Потяните за синий угол рамки, чтобы изменить размер."),
            Step(self.where, "Страницы", "Поставьте штамп на текущую страницу, диапазон или весь документ."),
            Step(self.btn_place, "Поставить", "Включите «Повторять», чтобы ставить один штамп в нескольких местах. "
                 "Enter на странице ставит оттиск, Esc завершает повтор."),
            Step(self.btn_save, "Сохранить", "Запишите результат в отдельный файл. " + RESULT_HINT),
        ]
