"""Долгое открытие оставляет Qt отзывчивым, а устаревшие миниатюры можно запросить заново."""
import os
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pymupdf
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QProgressDialog

from app.core import intake
from app.ui import thumbs
from app.ui.widgets import open_document


def test_cancel_import_keeps_original_and_clears_partial_conversion(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    source = tmp_path / "таблица.csv"
    source.write_text("Номер,Площадь\n15,30\n", encoding="utf-8")
    monkeypatch.setattr(intake.tempfile, "tempdir", str(tmp_path))
    ticks = []

    def cancel():
        dialog = app.activeModalWidget()
        assert isinstance(dialog, QProgressDialog)
        ticks.append(True)
        dialog.close()

    QTimer.singleShot(0, cancel)
    assert open_document(None, str(source)) == (None, None)
    assert ticks == [True]
    assert list(tmp_path.iterdir()) == [source]

    saved, doc = open_document(None, str(source))
    assert doc is not None and doc.page_count == 1
    doc.close()
    assert intake.opened_from(saved) == str(source)


def test_scrolling_discards_stale_thumbnails_and_can_request_them_again(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "страницы.pdf"
    with pymupdf.open() as pdf:
        for i in range(5):
            pdf.new_page()
        pdf.save(path)
    started, release, last, returned = (threading.Event() for i in range(4))
    rendered = []

    def render(doc, page, dpi, *, max_side):
        assert max_side == 300
        rendered.append(page)
        if page == 2:
            started.set()
            release.wait(5)
        if page == 4:
            last.set()
        if page == 0:
            returned.set()
        return np.zeros((4, 4, 3), dtype=np.uint8)

    monkeypatch.setattr(thumbs, "render_page", render)
    loader = thumbs.ThumbLoader(str(path))
    try:
        loader.request([0, 1, 2])
        assert started.wait(5)
        loader.request([4])
        release.set()
        assert last.wait(5)
        loader.request([0])
        assert returned.wait(5)
        assert rendered == [2, 4, 0]
    finally:
        release.set()
        loader.stop()
    app.processEvents()


def test_multiframe_tiff_preserves_frame_colors_and_dimensions(tmp_path):
    from PIL import Image
    colors = [(22, 38, 77), (114, 198, 11), (22, 38, 77)]
    frames = [Image.new("RGB", (120, 70), color) for color in colors]
    source = str(tmp_path / "листы.tif")
    frames[0].save(source, save_all=True, append_images=frames[1:], compression="tiff_lzw")
    with pymupdf.open(intake.ensure_pdf_path(source)) as pdf:
        assert len(pdf) == len(colors)
        for page, color in zip(pdf, colors):
            image = pymupdf.Pixmap(pdf, page.get_images()[0][0])
            assert (image.width, image.height) == (120, 70)
            assert image.pixel(12, 34) == color


def test_step_bar_follows_open_and_edit_without_idle_polling(win, tmp_path):
    path = tmp_path / "страница.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(path)
    app = QApplication.instance()
    tab = win.pages
    win.show_screen(tab)
    tab.open(str(path))
    app.processEvents()
    assert tab.header.steps._done == 1
    assert not win._step_timer.isActive()
    tab.grid.setCurrentRow(0)
    tab.rotate(90)
    app.processEvents()
    assert tab.header.steps._done == 2
    assert not win._step_timer.isActive()
    tab.undo_stack.undo()
    app.processEvents()
    assert tab.header.steps._done == 1
