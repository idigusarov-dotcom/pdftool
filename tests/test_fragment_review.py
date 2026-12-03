import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from app.core.pdfutil import NRect
from app.ui.fragment_review import open_fragment_review, review_stamp

app = QApplication.instance() or QApplication([])


def test_review_reads_export_preserves_zoom_and_releases_files(tmp_path):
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


def _solid_pdf(path, color):
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=150)
        page.draw_rect(page.rect, color=None, fill=color)
        doc.save(path)


def test_result_replaced_after_export_has_no_stale_highlights(tmp_path, monkeypatch):
    from app.ui import fragment_review

    parent = QWidget()
    original, saved, other = (str(tmp_path / name) for name in ("до.pdf", "после.pdf", "другой.pdf"))
    _solid_pdf(original, (1, 1, 1))
    _solid_pdf(saved, (1, 0, 0))
    stamps = review_stamp(saved), review_stamp(original)
    _solid_pdf(other, (0, 0, 1))
    os.replace(other, saved)
    messages = []
    monkeypatch.setattr(fragment_review, "error", lambda _, text: messages.append(text))
    assert open_fragment_review(parent, saved, original, {0: [NRect(.1, .1, .5, .5)]}, stamps=stamps) is None
    assert "сохранённую версию" in messages[0]


def test_source_changed_after_cached_comparison_and_result_changed_while_open(tmp_path):
    parent = QWidget()
    original, saved = (str(tmp_path / name) for name in ("до.pdf", "после.pdf"))
    _solid_pdf(original, (1, 1, 1))
    _solid_pdf(saved, (1, 0, 0))
    stamps = review_stamp(saved), review_stamp(original)
    dlg = open_fragment_review(parent, saved, original, {0: [NRect(.1, .1, .5, .5)]}, stamps=stamps)
    app.processEvents()
    QTest.mouseClick(dlg.before, Qt.LeftButton)
    assert dlg._original_image is not None
    # Меняем версию файла, пока документы всё ещё открыты. Так можно проверить
    # и Windows, где читатель может заблокировать замену через os.replace.
    for path in (original, saved):
        os.utime(path, ns=(os.stat(path).st_atime_ns, os.stat(path).st_mtime_ns + 5_000_000_000))
        if path == original:
            QTest.mouseClick(dlg.before, Qt.LeftButton)
            assert not dlg.before.isEnabled() and "недоступна" in dlg.status.text()
            assert dlg.view.page_item.pixmap().toImage().pixelColor(100, 100).name() == "#ff0000"
        else:
            # QFileSystemWatcher уведомляет асинхронно.
            for _ in range(100):
                if dlg.view.page_item is None:
                    break
                QTest.qWait(20)
            assert dlg.view.page_item is None and not dlg._outlines
            assert not dlg.highlight.isEnabled() and not dlg.pages.isEnabled()
    dlg.reject()


def test_export_opens_first_changed_page_even_when_editing_last(tmp_path, win):
    original, source, saved = (str(tmp_path / name) for name in ("до.pdf", "рисунок.pdf", "после.pdf"))
    _solid_pdf(source, (1, 0, 0))
    with pymupdf.open() as doc:
        for _ in range(3):
            doc.new_page(width=200, height=150)
        doc.save(original)
    tab = win.fragment
    win.show_screen(tab)
    tab.open_src(source)
    tab.open_dst(original)
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("none"))
    tab.sp_dst.setValue(3)
    tab.r_sel.setChecked(True)
    tab.ed_pages.setText("1,3")
    tab.view_src.set_nrect(NRect(.1, .1, .6, .6))
    tab.save(saved)
    tab.review_last_export()
    from app.ui.fragment_review import _FragmentReview
    dlg = tab.findChild(_FragmentReview)
    assert dlg.pages.currentData() == 0 and dlg.pages.count() == 2
    dlg.reject()
