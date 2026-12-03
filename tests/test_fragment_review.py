import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from app.core.pdfutil import NRect
from app.ui.fragment_review import open_fragment_review


def test_review_reads_export_preserves_zoom_and_releases_files(tmp_path):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    original, saved = (str(tmp_path / name) for name in ("до.pdf", "после.pdf"))
    with pymupdf.open() as doc:
        for i in range(3):
            doc.new_page(width=200, height=150)
        doc.save(original)
        doc[2].draw_rect((40, 30, 160, 120), color=(1, 0, 0), fill=(1, 0, 0))
        doc.save(saved)
    area = NRect(.2, .2, .8, .8)
    dialog = open_fragment_review(parent, saved, original, {0: [area], 2: [area]}, start_page=2)
    app.processEvents()
    assert dialog.pages.currentText() == "3 из 3"
    assert "после.pdf" in dialog.windowTitle()
    assert dialog._outlines[0].isVisible()

    def center_color():
        image = dialog.view.page_item.pixmap().toImage()
        return image.pixelColor(image.width() // 2, image.height() // 2).name()

    assert center_color() == "#ff0000"
    dialog.view.zoom(2.5)
    scale = dialog.view.transform()
    scroll = dialog.view.horizontalScrollBar()
    scroll.setValue(scroll.maximum() // 3)
    position = scroll.value()
    QTest.mousePress(dialog.before, Qt.LeftButton)
    assert center_color() == "#ffffff" and not dialog._outlines[0].isVisible()
    QTest.mouseRelease(dialog.before, Qt.LeftButton)
    assert center_color() == "#ff0000" and dialog._outlines[0].isVisible()
    assert dialog.view.transform() == scale and scroll.value() == position
    dialog.highlight.setChecked(False)
    dialog.pages.setCurrentIndex(0)
    assert center_color() == "#ffffff" and not dialog._outlines[0].isVisible()
    saved_doc, original_doc = dialog._saved_doc, dialog._original_doc
    dialog.reject()
    assert saved_doc.is_closed and original_doc.is_closed


def test_missing_original_does_not_hide_saved_pdf(tmp_path):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    saved = str(tmp_path / "сохранённый.pdf")
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(saved)
    dlg = open_fragment_review(parent, saved, str(tmp_path / "перемещён.pdf"),
                               {0: [NRect(.2, .2, .4, .4)]})
    app.processEvents()
    QTest.mouseClick(dlg.before, Qt.LeftButton)
    assert not dlg.before.isEnabled() and "недоступна" in dlg.status.text()
    assert dlg.view.page_item.isVisible()
    dlg.reject()
