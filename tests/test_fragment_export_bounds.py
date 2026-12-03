"""Проверка записанного документа при переносе фрагмента у края листа."""
import pymupdf
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from app.core import fragment
from app.core.pdfutil import NRect
from app.ui.fragment_review import _FragmentReview


def test_partial_cut_uses_only_visible_area_and_keeps_scale():
    with pymupdf.open() as doc:
        page = doc.new_page(width=100, height=100)
        partial = NRect(-.2, .4, .3, .7)
        rgba = fragment.cut(doc, 0, partial, "none", dpi=72)
        assert rgba.shape == (30, 30, 4)
        rect = fragment.natural_rect(doc, 0, partial, (0, 0, 1, 1), page.rect)
        assert rect.x1 - rect.x0 == pytest.approx(.3)
        assert fragment.ink_rect(partial, (0, 0, 1, 1)) == NRect(0, .4, .3, .7)
        for outside in (NRect(-.3, .1, -.1, .5), NRect(.1, -.3, .5, -.1)):
            assert not fragment.cut(doc, 0, outside, "none", dpi=72)[..., 3].any()


def test_review_tracks_first_page_pixels_edges_and_multiple_drawings(win, tmp_path):
    donor = str(tmp_path / "Два рисунка.pdf")
    dest = str(tmp_path / "Три страницы.pdf")
    out = str(tmp_path / "Проверка переноса.pdf")
    with pymupdf.open() as doc:
        page = doc.new_page(width=100, height=100)
        page.draw_rect((0, 0, 50, 100), color=None, fill=(1, 0, 0))
        page.draw_rect((50, 0, 100, 100), color=None, fill=(0, 0, 1))
        doc.save(donor)
    with pymupdf.open() as doc:
        for rot in (90, 0, 270):
            page = doc.new_page(width=280, height=350)
            page.set_cropbox(pymupdf.Rect(30, 40, 240, 300))
            page.set_rotation(rot)
        doc.save(dest)
    f = win.fragment
    win.show_screen(f)
    f.open_src(donor)
    f.open_dst(dest)
    f.cb_mode.setCurrentIndex(f.cb_mode.findData("none"))
    for number, area, target in (
            (1, NRect(.1, .1, .4, .4), NRect(-.1, .2, .2, .4)),
            (3, NRect(.6, .1, .9, .4), NRect(.6, .5, .8, .7))):
        f.sp_dst.setValue(number)
        f.view_src.set_nrect(area)
        f.recut()
        f.view_dst.set_nrect(target)
        f.place_current()
    f.save(out)
    f.btn_review.click()
    dlg = f.findChild(_FragmentReview)
    assert dlg.pages.count() == 2 and dlg.pages.currentData() == 0
    for index, x, y, color in [(0, .1, .3, "#ff0000"), (1, .7, .6, "#0000ff")]:
        dlg.pages.setCurrentIndex(index)
        def pixel():
            img = dlg.view.page_item.pixmap().toImage()
            return img.pixelColor(round(img.width() * x), round(img.height() * y)).name()
        assert pixel() == color
        outline = dlg._outlines[0].rect()
        assert outline.left() >= 0 and outline.contains(x * dlg._saved_image.width(), y * dlg._saved_image.height())
        QTest.mousePress(dlg.before, Qt.LeftButton)
        assert pixel() == "#ffffff"
        QTest.mouseRelease(dlg.before, Qt.LeftButton)
        assert pixel() == color
    dlg.reject()
    with pymupdf.open(out) as saved, pymupdf.open(dest) as initial:
        assert saved[1].get_pixmap().samples == initial[1].get_pixmap().samples

    # Полностью невидимая вставка не заменяет уже записанный удачный результат.
    before = (tmp_path / "Проверка переноса.pdf").read_bytes()
    f.view_src.set_nrect(NRect(.6, .1, .9, .4))
    f.recut()
    f.view_dst.set_nrect(NRect(1.05, .2, 1.25, .4))
    f.save(out)
    assert win.toasts_seen[-1][0] == "error" and "вне страницы 3" in win.toasts_seen[-1][1]
    assert (tmp_path / "Проверка переноса.pdf").read_bytes() == before
