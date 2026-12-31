"""Миниатюры страниц: ленивая отрисовка в фоновом потоке."""
from __future__ import annotations

import threading

import numpy as np
import pymupdf
from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap, QTransform
from PySide6.QtWidgets import QListWidget, QSizePolicy

from ..core.logsetup import log
from ..core.pdfutil import render_page
from .widgets import np_to_pixmap


def page_pixmap(doc: pymupdf.Document, i: int, dpi: int = 100) -> QPixmap:
    return np_to_pixmap(render_page(doc, i, dpi))


def thumb_icon(doc: pymupdf.Document, i: int, rotation: int = 0, dpi: int = 30) -> QIcon:
    pm = page_pixmap(doc, i, dpi)
    if rotation:
        pm = pm.transformed(QTransform().rotate(rotation))
    return QIcon(pm)


def placeholder_icon(w: int = 60, h: int = 84) -> QIcon:
    pm = QPixmap(w, h)
    pm.fill(Qt.lightGray)
    return QIcon(pm)


class ThumbLoader(QObject):
    """Рисует миниатюры по запросу в отдельном потоке (свой экземпляр документа).
    Последние запрошенные (видимые) страницы рисуются первыми."""
    ready = Signal(str, int, QImage)

    def __init__(self, path: str, dpi: int = 30, parent=None):
        super().__init__(parent)
        self.path, self.dpi = path, dpi
        self._stack: list[int] = []
        self._seen: set[int] = set()
        self._cv = threading.Condition()
        self._stop = False
        self._th = threading.Thread(target=self._run, daemon=True)
        self._th.start()

    def request(self, indices):
        with self._cv:
            # Если видимая область изменилась, старые страницы вернутся в очередь
            # только при прокрутке обратно. Уже начатый рендер завершается.
            self._stack = list(dict.fromkeys(i for i in indices if i not in self._seen))
            if self._stack:
                self._cv.notify()

    def stop(self):
        with self._cv:
            self._stop = True
            self._cv.notify()
        self._th.join()

    def _run(self):
        try:
            # Читаем файл в память и сразу отпускаем его: на Windows иначе нельзя
            # заменить или удалить PDF, пока крутятся миниатюры.
            with open(self.path, "rb") as fh:
                data = fh.read()
            doc = pymupdf.open(stream=data, filetype="pdf")
        except Exception:  # noqa: BLE001
            log.exception("Не удалось открыть для миниатюр: %s", self.path)
            return
        while True:
            with self._cv:
                while not self._stack and not self._stop:
                    self._cv.wait()
                if self._stop:
                    break
                i = self._stack.pop()
                self._seen.add(i)
            try:
                arr = np.ascontiguousarray(render_page(doc, i, self.dpi, max_side=300))
                h, w = arr.shape[:2]
                img = QImage(arr.data, w, h, 3 * w, QImage.Format_RGB888).copy()
            except Exception:  # noqa: BLE001
                log.exception("Миниатюра стр. %s", i)
                continue
            try:
                self.ready.emit(self.path, i, img)
            except RuntimeError:   # окно уже закрыто (объект-источник сигнала удалён) — просто выходим
                break
        doc.close()


class PageStrip(QListWidget):
    """Все страницы документа сразу — миниатюры, а не только номер текущей."""
    pageSelected = Signal(int)

    def __init__(self, parent=None):
        from PySide6.QtWidgets import QAbstractItemView, QListWidget
        super().__init__(parent)
        self.setObjectName("PageStrip")
        self.setViewMode(QListWidget.IconMode)
        self.setFlow(QListWidget.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListWidget.Adjust)
        self.setMovement(QListWidget.Static)
        self.setIconSize(QSize(56, 76))
        self.setGridSize(QSize(68, 98))
        self.setMaximumHeight(118)
        self.setMinimumWidth(72)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setAccessibleName("Все страницы")
        self.setToolTip("Все страницы документа. Нажмите миниатюру, чтобы открыть лист.")
        self._loader = None
        self._path = ""
        self.currentRowChanged.connect(self._chosen)
        self.verticalScrollBar().valueChanged.connect(self._request)
        self.horizontalScrollBar().valueChanged.connect(self._request)

    def set_document(self, path: str, count: int, current: int = 0):
        from PySide6.QtWidgets import QListWidgetItem
        if self._loader is not None:
            self._loader.stop()
            self._loader = None
        self.blockSignals(True)
        self.clear()
        self.blockSignals(False)
        self._path = path or ""
        if not path or count <= 0:
            return
        placeholder = placeholder_icon(56, 76)
        for i in range(count):
            item = QListWidgetItem(placeholder, f"{i + 1}")
            item.setData(Qt.UserRole, i)
            self.addItem(item)
        self._loader = ThumbLoader(path, 28, self)
        self._loader.ready.connect(self._ready)
        row = min(max(current, 0), count - 1)
        self.blockSignals(True)
        self.setCurrentRow(row)
        self.blockSignals(False)
        self._request()

    def select_page(self, index: int):
        if 0 <= index < self.count() and self.currentRow() != index:
            self.blockSignals(True)
            self.setCurrentRow(index)
            self.blockSignals(False)

    def _chosen(self, row):
        if 0 <= row < self.count():
            self.pageSelected.emit(row)

    def _request(self, *_):
        if self._loader and self.count():
            self._loader.request(list(visible_rows(self)))

    def _ready(self, path, i, img):
        if path != self._path or not 0 <= i < self.count():
            return
        item = self.item(i)
        pix = QPixmap.fromImage(img)
        icon = QIcon(pix)
        icon.addPixmap(pix, QIcon.Selected)
        item.setIcon(icon)

    def stop(self):
        if self._loader is not None:
            self._loader.stop()
            self._loader = None

    def closeEvent(self, event):
        self.stop()
        super().closeEvent(event)


def visible_rows(view) -> range:
    """Видимые строки таблицы/списка (с запасом)."""
    vp = view.viewport()
    if hasattr(view, "rowAt"):
        top = view.rowAt(0)
        bot = view.rowAt(vp.height() - 1)
        n = view.rowCount()
    else:
        # В сетке между миниатюрами есть свободное место. Углы viewport часто попадают
        # в него даже в середине длинного документа, поэтому indexAt там возвращает -1.
        n = view.count()
        cell = view.gridSize()
        if not n or not vp.isVisible() or cell.isEmpty():
            return range(0)
        columns = max(1, vp.width() // cell.width())
        offset = -view.visualItemRect(view.item(0)).top()
        top = max(0, offset // cell.height()) * columns
        last_line = max(0, (offset + vp.height() - 1) // cell.height())
        bot = (last_line + 1) * columns - 1
    top = 0 if top < 0 else top
    bot = n - 1 if bot < 0 else bot
    return range(max(0, top - 5), min(n, bot + 10))
