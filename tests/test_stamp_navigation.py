"""Навигация на низком экране и открытие системных файлов в рабочем окне штампов."""
import pymupdf as pdf
from PIL import Image
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from app.core import stamps


def test_stamps_sidebar_fits_short_window(win):
    win.more_tools.setChecked(True)
    win.show_screen(win.stamps)
    viewport = win.nav_scroll.viewport()
    page = win.tabs.widget(win.tabs.currentIndex())
    win.stamps.header.show_offer(len(win.tour_steps_for(win.stamps)))
    button = win.nav["stamps"]
    for width, height in ((685, 430), (460, 430), (900, 504), (1366, 550)):
        win.resize(width, height)
        QTest.qWait(60)
        assert win.minimumSizeHint().height() <= height
        assert win.height() <= height and button.isChecked()
        assert viewport.rect().contains(QRect(button.mapTo(viewport, QPoint()), button.size()))
        assert win.sidebar.rect().contains(QRect(win.nav["help"].mapTo(win.sidebar, QPoint()), win.nav["help"].size()))
        save = win.stamps.btn_save
        assert page.viewport().rect().contains(QRect(save.mapTo(page.viewport(), QPoint()), save.size()))
        assert page.verticalScrollBar().maximum() == 0
        assert win.stamps.work_scroll.horizontalScrollBar().maximum() == 0
    win.nav["help"].click()
    win.nav_scroll.ensureWidgetVisible(button)
    QTest.mouseClick(button, Qt.LeftButton)
    assert win.current() is win.stamps


def test_system_open_images_first_and_replace_documents_in_stamps(win, tmp_path, monkeypatch):
    sources = [tmp_path / name for name in ("Первый.pdf", "Второй.pdf")]
    pictures = [tmp_path / name for name in ("Красный.png", "Синий.png")]
    for path in sources:
        with pdf.open() as doc:
            doc.new_page(width=250, height=180).insert_text((20, 25), path.stem)
            doc.save(path)
    for path, color in zip(pictures, ("red", "blue")):
        Image.new("RGBA", (48, 24), color).save(path)
    tab = win.stamps
    win.show_screen(tab)
    win.open_files([str(pictures[0])])
    assert win.current() is tab and tab.doc is None
    assert [stamp.name for stamp in stamps.list_stamps()] == ["Красный"]
    win.open_files([str(sources[0])])
    assert tab.btn_place.isEnabled()
    tab.btn_place.click()
    assert len(tab.placements) == 1 and tab.is_dirty()

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *_: QMessageBox.No))
    win.open_files([str(sources[1]), str(pictures[1])])
    assert win.current() is tab and tab.path == str(sources[0])
    assert len(tab.placements) == 1 and not tab.has_pending
    assert [stamp.name for stamp in stamps.list_stamps()] == ["Красный"]

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *_: QMessageBox.Yes))
    win.open_files([str(pictures[1]), str(sources[1])])
    assert win.current() is tab and tab.path == str(sources[1])
    assert tab.has_pending and not tab.placements
    assert [stamp.name for stamp in stamps.list_stamps()] == ["Красный", "Синий"]
    tab.btn_place.click()
    out = tmp_path / "Со штампом.pdf"
    assert tab.save(str(out))
    with pdf.open(out) as saved:
        stamp = tab.placements[0]
        pix = saved[stamp.page].get_pixmap()
        x0, y0, x1, y1 = stamp.rect.to_pixels(pix.width, pix.height)
        assert pix.pixel((x0 + x1) // 2, (y0 + y1) // 2) == (0, 0, 255)
