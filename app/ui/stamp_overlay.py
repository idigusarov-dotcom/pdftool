"""Предпросмотр уже принятых штампов на рабочей странице назначения."""
from functools import lru_cache
from math import ceil
from threading import Event

from PySide6.QtCore import QBuffer, QIODevice, QObject, QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QImage, QImageReader, QPainter, QPainterPath, QPixmap, QTransform
from PySide6.QtWidgets import QGraphicsPixmapItem

from . import stamp_output


class StampPixmap(QGraphicsPixmapItem):
    """Штампы рисуются над листом, но itemAt и мышь видят рабочий лист и его рамки."""
    def shape(self):
        return QPainterPath()

    def contains(self, point):
        return False


class _Result(QObject):
    ready = Signal(QImage)


class _Render(QRunnable):
    def __init__(self, placements, size):
        super().__init__()
        self.placements = placements
        self.size = size
        self.cancel = Event()
        self.result = _Result()

    def run(self):
        @lru_cache(maxsize=4)
        def read(png, width, height):
            data = QBuffer()
            data.setData(png)
            data.open(QIODevice.ReadOnly)
            reader = QImageReader(data, b"PNG")
            size = reader.size()
            if size.isValid():
                reader.setScaledSize(size.boundedTo(QSize(width, height)))
            return reader.read()

        image = QImage(self.size, QImage.Format_ARGB32_Premultiplied)
        if not image.isNull():
            image.fill(Qt.transparent)
            painter = QPainter(image)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            w, h = self.size.width(), self.size.height()
            for item in self.placements:
                if self.cancel.is_set():
                    break
                r = item.rect
                area = QRectF(r.x0 * w, r.y0 * h, (r.x1 - r.x0) * w, (r.y1 - r.y0) * h)
                pix = read(item.png, max(1, ceil(area.width())), max(1, ceil(area.height())))
                painter.drawImage(area, pix)
            painter.end()
        self.result.ready.emit(image)


class StampOverlay(QObject):
    def __init__(self, screen, view, layout=None):
        super().__init__(view)
        self.screen, self.view = screen, view
        self.layout = layout
        self.source = ()
        self.page = None
        self.size = QSize()
        self.visible = ()
        self.owner = self.item = self.pixels = self.job = None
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
        page = self.view.displayed_page
        source = stamp_output.placements_for_screen(self.screen) if owner is not None and page is not None else ()
        if source and self.layout is not None:
            source = stamp_output.preview_placements(self.screen, self.layout())
        size = owner.pixmap().size() if source else QSize()
        if self.source is not source or self.size != size or self.page != page:
            if self.item is not None:
                self.view.scene().removeItem(self.item)
                self.item = None
            self.source, self.size, self.page = source, size, page
            self.visible = tuple(p for p in source if p.page == page)
            self.pixels = None
            if self.job is not None:
                self.job.cancel.set()
        if not self.visible:
            return
        if self.pixels is not None:
            if self.item is None and not self.pixels.isNull():
                self.item = StampPixmap(self.pixels, owner)
                self.item.setAcceptedMouseButtons(Qt.NoButton)
                self.item.setTransformationMode(Qt.SmoothTransformation)
                self.item.setTransform(QTransform.fromScale(size.width() / self.pixels.width(),
                                                            size.height() / self.pixels.height()))
            return
        if self.job is None:
            # При быстрых переходах работает не более одной отрисовки на экран.
            bounded = size.scaled(2000, 2000, Qt.KeepAspectRatio) if max(size.width(), size.height()) > 2000 else size
            self.job = _Render(self.visible, bounded.expandedTo(QSize(1, 1)))
            self.job.result.ready.connect(self._finished)
            QThreadPool.globalInstance().start(self.job)

    @Slot(QImage)
    def _finished(self, image):
        if not self.job.cancel.is_set():
            self.pixels = QPixmap.fromImage(image)
        self.job = None
        self.refresh()
