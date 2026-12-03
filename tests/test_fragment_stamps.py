"""В библиотеку попадают пиксели открытого донора с исходной прозрачностью."""
import os

import numpy as np
import pymupdf
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QInputDialog

from app.core import fragment, retouch, stamps
from app.core.pdfutil import NRect
from app.ui import tab_fragment


def _drawing(path, rgb):
    with pymupdf.open() as doc:
        page = doc.new_page(width=144, height=108)
        page.draw_rect((32, 32, 112, 76), fill=rgb, color=None)
        doc.save(path)


def test_current_and_pinned_stamp_keep_open_pixels_and_retouch(win, tmp_path, monkeypatch):
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "stamps"))
    source, other = tmp_path / "donor.pdf", tmp_path / "other.pdf"
    _drawing(source, (0, .05, .8))
    _drawing(other, (.9, .1, 0))
    frag = win.fragment
    win.show_screen(frag)
    win.resize(685, 504)
    # Держим исходную версию в памяти, чтобы замена файла была возможна также на Windows.
    original_open = tab_fragment.open_document
    monkeypatch.setattr(tab_fragment, "open_document", lambda parent, path:
                        (path, pymupdf.open("pdf", source.read_bytes())) if path == str(source)
                        else original_open(parent, path))
    assert frag.open_src(str(source))
    os.replace(other, source)
    frag.cb_mode.setCurrentIndex(frag.cb_mode.findData("blue"))
    area = NRect(.12, .19, .9, .85)
    frag.cur_retouch = (retouch.Stroke(retouch.ERASE, .055, ((.5, .5),)),)
    frag.view_src.set_nrect(area)
    expected, _ = fragment.trim(fragment.cut(frag.src, 0, area, *frag._params(), retouch=frag.cur_retouch))
    preview, _ = fragment.trim(fragment.cut(frag.src, 0, area, *frag._params(), dpi=tab_fragment.PREVIEW_DPI,
                                            retouch=frag.cur_retouch))
    names = iter(("Текущий", "Закреплённый"))
    monkeypatch.setattr(QInputDialog, "getText", lambda *_args, **_kwargs: (next(names), True))
    win.refresh_workspaces()
    QTest.qWait(60)
    frag.page_tabs.setCurrentIndex(2)
    frag.tools_scroll.ensureWidgetVisible(frag.btn_stamp)
    QTest.mouseClick(frag.btn_stamp, Qt.LeftButton)
    first, = stamps.list_stamps()
    with Image.open(first.path) as image:
        assert np.array_equal(np.asarray(image.convert("RGBA")), expected)
        assert image.width > preview.shape[1]
        assert image.getpixel((image.width // 2, image.height // 2))[3] == 0

    _drawing(other, (.4, .2, 0))
    frag.open_dst(str(other))
    QTest.mouseClick(frag.btn_place, Qt.LeftButton)
    assert len(frag.placed) == 1
    frag.undo_stack.undo()
    frag.undo_stack.redo()
    frag.lst.setCurrentRow(0)
    assert frag.btn_placed_stamp.isEnabled()
    frag.page_tabs.setCurrentIndex(2)
    frag.tools_scroll.ensureWidgetVisible(frag.btn_placed_stamp)
    QTest.mouseClick(frag.btn_placed_stamp, Qt.LeftButton)
    stored = {stamp.name: stamp for stamp in stamps.list_stamps()}
    assert stored["Текущий"].path.read_bytes() == stored["Закреплённый"].path.read_bytes()


def test_empty_or_cancelled_stamp_does_not_write_to_library(win, tmp_path, monkeypatch):
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "stamps"))
    source = tmp_path / "donor.pdf"
    _drawing(source, (0, .05, .8))
    frag = win.fragment
    frag.open_src(str(source))
    frag.cb_mode.setCurrentIndex(frag.cb_mode.findData("blue"))
    prompts = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *_args, **_kw: (prompts.append(True), False))
    frag.view_src.set_nrect(NRect(0, 0, .1, .1))
    frag.btn_stamp.click()
    assert not prompts and "рамке" in win.toasts_seen[-1][1]
    frag.view_src.set_nrect(NRect(.1, .1, .9, .9))
    frag.btn_stamp.click()
    assert prompts == [True] and not stamps.list_stamps()
