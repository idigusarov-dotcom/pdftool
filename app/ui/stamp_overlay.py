"""Предпросмотр уже принятых штампов на рабочей странице назначения."""
from functools import lru_cache, partial
from math import ceil
from threading import Event

from PySide6.QtCore import QBuffer, QIODevice, QObject, QRectF, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QImage, QImageReader, QPainter, QPainterPath, QPixmap, QTransform
from PySide6.QtWidgets import QGraphicsItem, QGraphicsPixmapItem

from . import stamp_output
from .infra import run_task


class StampPixmap(QGraphicsPixmapItem):
    """Штампы рисуются над листом, но itemAt и мышь видят рабочий лист и его рамки."""
    def shape(self):
        return QPainterPath()

    def contains(self, point):
        return False


class _WorkingImages(QGraphicsItem):
    """Картинка текущего инструмента лежит под штампами, её рамка остаётся сверху."""
    def __init__(self, view):
        super().__init__(view.page_item)
        self.view = view
        self.bounds = view.page_item.boundingRect()
        self.setAcceptedMouseButtons(Qt.NoButton)

    def boundingRect(self):
        return self.bounds

    def shape(self):
        return QPainterPath()

    def paint(self, painter, option, widget=None):
        for box in self.view.boxes.values():
            if box.pixmap is not None:
                painter.drawPixmap(box.scene_rect(), box.pixmap, QRectF(box.pixmap.rect()))


def _render(placements, size, closed, progress):
    @lru_cache(maxsize=4)
    def read(png, width, height):
        data = QBuffer()
        data.setData(png)
        data.open(QIODevice.ReadOnly)
        reader = QImageReader(data, b"PNG")
        original = reader.size()
        if original.isValid():
            reader.setScaledSize(original.boundedTo(QSize(width, height)))
        return reader.read()

    image = QImage(size, QImage.Format_ARGB32_Premultiplied)
    if not image.isNull():
        image.fill(Qt.transparent)
        w, h = size.width(), size.height()
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            for i, placement in enumerate(placements):
                if closed.is_set() or not progress(i, len(placements)):
                    break
                r = placement.rect
                area = QRectF(r.x0 * w, r.y0 * h, (r.x1 - r.x0) * w, (r.y1 - r.y0) * h)
                pix = read(placement.png, max(1, ceil(area.width())), max(1, ceil(area.height())))
                painter.drawImage(area, pix)
    return image


class StampOverlay(QObject):
    def __init__(self, screen, view, layout=None, *, over_box_images=False, output_page=None):
        super().__init__(view)
        self.screen, self.view = screen, view
        self.layout = layout
        self.over_box_images = over_box_images
        self.output_page = output_page
        self.source = ()
        self.page = None
        self.size = QSize()
        self.visible = ()
        self.owner = self.item = self.pixels = self.job = None
        self.working = None
        self.closed = Event()
        self.destroyed.connect(self.closed.set)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(0)
        self.timer.timeout.connect(self.refresh)
        # Текстовый редактор обновляет документ и повороты после замены растра страницы.
        view.pageDisplayed.connect(self.timer.start)
        screen.header.state_changed.connect(self.timer.start)

    @Slot()
    def refresh(self):
        owner = self.view.page_item
        if self.owner is not owner:
            self.owner, self.item = owner, None   # scene.clear() удалила старый рисунок
            self.working = None
            self.view.set_box_images_on_page(False)
        page = self.view.displayed_page
        source = stamp_output.placements_for_screen(self.screen) if owner is not None and page is not None else ()
        if source and self.layout is not None:
            layout = self.layout()
            source = stamp_output.preview_placements(self.screen, layout)
            if source and self.output_page:
                page = self.output_page(page, layout)
        size = owner.pixmap().size() if source else QSize()
        if self.source is not source or self.size != size or self.page != page:
            if self.item is not None:
                self.view.scene().removeItem(self.item)
                self.item = None
            if self.working is not None:
                self.view.scene().removeItem(self.working)
                self.working = None
                self.view.set_box_images_on_page(False)
            self.source, self.size, self.page = source, size, page
            self.visible = tuple(p for p in source if p.page == page)
            self.pixels = None
            if self.job is not None:
                self.job.cancelled = True
        if not self.visible:
            return
        if self.pixels is not None:
            if self.item is None and not self.pixels.isNull():
                if self.over_box_images:
                    self.working = _WorkingImages(self.view)
                    self.view.set_box_images_on_page(True)
                self.item = StampPixmap(self.pixels, owner)
                self.item.setZValue(1)
                self.item.setAcceptedMouseButtons(Qt.NoButton)
                self.item.setTransformationMode(Qt.SmoothTransformation)
                self.item.setTransform(QTransform.fromScale(size.width() / self.pixels.width(),
                                                            size.height() / self.pixels.height()))
            return
        if self.job is None:
            # При быстрых переходах работает не более одной отрисовки на экран.
            bounded = size.scaled(2000, 2000, Qt.KeepAspectRatio) if max(size.width(), size.height()) > 2000 else size
            fn = partial(_render, self.visible, bounded.expandedTo(QSize(1, 1)), self.closed)
            self.job = run_task(fn, self._finished, self._failed)

    @Slot(str)
    def _failed(self, _message):
        self._finished(QImage())

    @Slot(object)
    def _finished(self, image):
        if not self.job.cancelled:
            self.pixels = QPixmap.fromImage(image)
        self.job = None
        self.refresh()
