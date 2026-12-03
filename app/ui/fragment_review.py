"""Проверка записанного PDF на страницах, куда перенесены фрагменты."""
from __future__ import annotations

import os
from contextlib import ExitStack

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..core.pdfutil import NRect, open_pdf, render_page
from .widgets import PageView, error, np_to_pixmap, open_folder, zoom_bar


def fragment_page_pixmap(doc, page, dpi=120):
    return np_to_pixmap(render_page(doc, page, dpi, max_side=2400))


class _FragmentReview(QDialog):
    def __init__(self, parent, saved_path, original_path, changes, start_page, saved_doc, files):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setObjectName("FragmentReview")
        self.setWindowTitle(f"Проверить результат — {os.path.basename(saved_path)}")
        self.setToolTip(os.path.abspath(saved_path))
        self._changes = changes
        self._saved_doc = saved_doc
        self._files = files
        self._original_path = original_path
        self._original_doc = None
        self._original_image = self._saved_image = None
        self._outlines = []
        self.finished.connect(lambda _: files.close())
        self.destroyed.connect(lambda: files.close())

        layout = QVBoxLayout(self)
        nav = QHBoxLayout()
        label = QLabel("Изменённая страница")
        self.pages = QComboBox()
        self.pages.setAccessibleName(label.text())
        label.setBuddy(self.pages)
        for page in sorted(changes):
            self.pages.addItem(f"{page + 1} из {len(saved_doc)}", page)
        self.pages.setCurrentIndex(max(0, self.pages.findData(start_page)))
        nav.addWidget(label)
        nav.addWidget(self.pages)
        nav.addStretch()
        layout.addLayout(nav)

        self.view = PageView()
        self.view.draw_enabled = False
        self.view.setDragMode(PageView.ScrollHandDrag)
        layout.addWidget(self.view, 1)
        options = QHBoxLayout()
        self.highlight = QCheckBox("Подсветить вставки")
        self.highlight.setChecked(True)
        self.highlight.toggled.connect(self._show_outlines)
        self.before = QPushButton("Удерживать для сравнения")
        self.before.setAutoDefault(False)
        self.before.setToolTip("Удерживайте мышь или пробел, чтобы увидеть страницу до вставки")
        self.before.pressed.connect(self._show_original)
        self.before.released.connect(self._show_saved)
        options.addWidget(self.highlight)
        options.addStretch()
        options.addWidget(self.before)
        layout.addLayout(options)

        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        footer = zoom_bar(self.view)
        folder = QPushButton("Открыть папку")
        folder.clicked.connect(lambda: open_folder(saved_path))
        close = QPushButton("Закрыть")
        close.clicked.connect(self.accept)
        for button in (folder, close):
            button.setAutoDefault(False)
            footer.addWidget(button)
        layout.addLayout(footer)
        self.pages.currentIndexChanged.connect(self._load_page)
        available = parent.window().screen().availableGeometry().size()
        self.resize(QSize(900, 800).boundedTo(available - QSize(40, 60)))
        self._load_page()

    def _load_page(self):
        page = self.pages.currentData()
        self._original_image = self._saved_image = None
        self._outlines = []
        try:
            self._saved_image = fragment_page_pixmap(self._saved_doc, page)
        except Exception as exc:
            self.view.show_message("Страница недоступна")
            self.status.setText(f"Не удалось прочитать страницу {page + 1} из сохранённого PDF. {exc}")
            self.before.setEnabled(False)
            return
        self.before.setEnabled(True)
        self.view.set_page(self._saved_image)
        pen = QPen(QColor("#007ac2"), 2, Qt.DashLine)
        pen.setCosmetic(True)
        width, height = self._saved_image.width(), self._saved_image.height()
        for rect in self._changes[page]:
            r = rect.normalized()
            area = QRectF(r.x0 * width, r.y0 * height, (r.x1 - r.x0) * width, (r.y1 - r.y0) * height)
            outline = self.view.scene().addRect(area, pen)
            outline.setAcceptedMouseButtons(Qt.NoButton)
            self._outlines.append(outline)
        self._show_saved()

    def _show_outlines(self, show):
        for outline in self._outlines:
            outline.setVisible(show)

    def _show_original(self):
        page = self.pages.currentData()
        try:
            if self._original_doc is None:
                self._original_doc = self._files.enter_context(open_pdf(self._original_path))
            if self._original_image is None:
                self._original_image = fragment_page_pixmap(self._original_doc, page)
            if self._original_image.size() != self._saved_image.size():
                raise ValueError("Размер исходной страницы изменился.")
        except Exception as exc:
            self.before.setEnabled(False)
            self.status.setText(f"Открыт сохранённый PDF. Исходная страница недоступна для сравнения. {exc}")
            return
        self.view.page_item.setPixmap(self._original_image)
        self._show_outlines(False)
        self.status.setText("До вставки")

    def _show_saved(self):
        if self._saved_image is not None and self.before.isEnabled():
            self.view.page_item.setPixmap(self._saved_image)
            self._show_outlines(self.highlight.isChecked())
            self.status.setText(f"Сохранённый PDF · Вставок на странице: {len(self._outlines)}")


def open_fragment_review(parent, saved_path: str, original_path: str, changes: dict[int, list[NRect]],
                         start_page: int | None = None):
    files = ExitStack()
    try:
        doc = files.enter_context(open_pdf(saved_path))
        if not changes or any(p < 0 or p >= len(doc) for p in changes):
            raise ValueError("Страницы с перенесёнными фрагментами отсутствуют в сохранённом PDF.")
        dlg = _FragmentReview(parent, saved_path, original_path, changes, start_page, doc, files)
    except Exception as exc:
        files.close()
        error(parent, f"Не удалось открыть результат. {exc}")
        return None
    dlg.open()
    return dlg
