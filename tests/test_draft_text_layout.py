"""Поиск, повороты и инструменты скана помещаются по ширине рабочего черновика."""
import pymupdf as pdf
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from app.core.drafts import Draft
from app.ui.draft_editor import DraftEditor
from e2e_lib import wait_until


def test_draft_text_and_scan_tools_fit_after_resizing(win, tmp_path):
    path = tmp_path / "страница.pdf"
    with pdf.open() as doc:
        doc.new_page().insert_text((60, 80), "Example")
        doc.save(path)
    draft = Draft.create(tmp_path / "drafts", str(path), str(path))
    dlg = DraftEditor(win, draft)
    dlg.open()
    try:
        dlg.tools.setCurrentIndex(dlg.tools.findText("Текст"))
        app = QApplication.instance()
        assert wait_until(app, lambda: dlg.key == "text", timeout=3)
        tab = dlg.tab
        viewport = dlg.scroll.viewport()
        for width, height in ((480, 450), (560, 430), (900, 680), (480, 450)):
            dlg.resize(width, height)
            for key in ("line", "scan", "field", "retouch"):
                tab.mode.setCurrentIndex(tab.mode.findData(key))
                controls = [tab.mode, tab.btn_left, tab.btn_rot, tab.query, tab.btn_search,
                            tab.thumbs, tab.view, tab.page_num]
                if key == "scan":
                    controls.extend((tab.btn_cover, tab.btn_pick, tab.btn_draw, tab.ink_label, tab.pen_width))

                def fits():
                    if dlg.scroll.horizontalScrollBar().maximum() or tab.view.viewport().height() < 112:
                        return False
                    for control in controls:
                        left = control.mapTo(viewport, QPoint()).x()
                        if not control.isVisible() or left < 0 or left + control.width() > viewport.width():
                            return False
                    return True

                assert wait_until(app, fits, timeout=3), (width, height, key, tab.size(), viewport.size())
                def page_selector_reachable():
                    bar = dlg.scroll.verticalScrollBar()
                    bar.setValue(bar.maximum())
                    top = tab.page_num.mapTo(viewport, QPoint()).y()
                    return 0 <= top <= viewport.height() - tab.page_num.height()

                assert wait_until(app, page_selector_reachable, timeout=3), (
                    width, height, key, dlg.scroll.verticalScrollBar().maximum(),
                    tab.page_num.mapTo(viewport, QPoint()), tab.page_num.size(), viewport.size())
    finally:
        dlg.reject()
