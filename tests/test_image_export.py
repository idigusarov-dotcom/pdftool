"""Открытие реальных файлов, записанных кнопками редактора на синтетических документах."""
import io
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog

from app.core import image_export, retouch, stamps
from app.core.drafts import Draft
from app.core.ink import to_png_bytes
from app.core.pdfutil import Cancelled, NRect, PdfError
from app.ui import stamp_output
from app.ui.draft_editor import DraftEditor
from app.ui.stamp_target import for_screen


def _pages(path):
    with pymupdf.open() as doc:
        for i, rotation in enumerate((0, 90, 270)):
            page = doc.new_page(width=144 + 24*i, height=216 + 12*i)
            page.insert_text((18, 30), f"PAGE {i+1}", fontsize=9)
            page.set_rotation(rotation)
        doc.save(path)
    return path


def _save(monkeypatch, button, path):
    # Диалог возвращает введённое имя без расширения и выбранный формат.
    def choose(_parent, _title, _suggested, filters):
        selected = next(f for f in filters.split(";;") if "*" + path.suffix in f)
        return str(path.with_suffix("")), selected

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    QTest.mouseClick(button, Qt.LeftButton)
    assert path.is_file()


def _compare_image(path, expected, *, jpeg=False):
    with Image.open(path) as image:
        assert getattr(image, "n_frames", 1) == len(expected)
        for i, reference in enumerate(expected):
            image.seek(i)
            assert image.mode == "RGB"
            assert image.info["dpi"] == pytest.approx((300, 300), abs=.1)
            assert image.size == (reference.width, reference.height)
            # Эталон — рендер заново открытого PDF вместе с мелким текстом и оттисками.
            pixels = np.asarray(image).astype(np.int16)
            original = np.frombuffer(reference.samples, np.uint8).reshape(pixels.shape)
            assert np.count_nonzero(original.max(-1) < 70) > 200
            if jpeg:
                delta = np.abs(pixels - original)
                assert delta.mean() < 1 and delta.max() < 40
            else:
                np.testing.assert_array_equal(pixels, original)


def test_cut_and_result_formats_in_main_window(win, tmp_path, monkeypatch):
    target = _pages(tmp_path / "Листы.pdf")
    donor = tmp_path / "Печать.pdf"
    with pymupdf.open() as doc:
        doc.new_page(width=144, height=96)
        page = doc.new_page(width=144, height=96)
        page.draw_circle((72, 48), 30, color=(.05, .13, .85), width=3)
        page.set_rotation(90)
        doc.save(donor)
    originals = [p.read_bytes() for p in (target, donor)]
    tab = win.fragment
    win.resize(650, 540)
    win.show_screen(tab)
    tab.open_src(str(donor))
    tab.sp_src.setValue(2)
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("color"))
    tab.chk_keep.setChecked(True)
    tab.view_src.set_nrect(NRect(.08, .1, .92, .9))
    tab.cur_retouch = (retouch.Stroke(retouch.PAINT, .02, ((.4, .5), (.6, .5)), (78, 60, 202, 128)),)
    tab.recut()
    win.refresh_workspaces()
    tab.page_tabs.setCurrentIndex(2)
    tab.tools_scroll.ensureWidgetVisible(tab.btn_fragment)
    assert tab.btn_fragment.isVisible() and tab.btn_fragment.isEnabled()
    # Для сохранения вырезки не нужен получатель.
    for ext in (".png", ".tif", ".jpg"):
        out = tmp_path / ("Фрагмент" + ext)
        _save(monkeypatch, tab.btn_fragment, out)
        with Image.open(out) as image, Image.open(io.BytesIO(tab._current_png())) as original:
            assert image.size == original.size and min(image.size) > 250
            assert image.info["dpi"] == pytest.approx((300, 300), abs=.1)
            mid = tuple(n // 2 for n in image.size)
            if ext == ".jpg":
                assert image.mode == "RGB"
                assert image.getpixel((0, 0)) == pytest.approx((255, 255, 255), abs=5)
                assert image.getpixel(mid) == pytest.approx((166, 157, 228), abs=4)
            else:
                assert image.mode == "RGBA" and image.getpixel((0, 0))[3] == 0
                assert image.getpixel(mid) == (78, 60, 202, 128)
                np.testing.assert_array_equal(image, original)
                # Синее кольцо радиусом 30 pt при 300 dpi. Фильтр линий бланка
                # прежде отрезал дуги вдоль горизонтальной и вертикальной касательных.
                angles = np.radians(np.arange(360))
                x = np.rint(mid[0] + np.cos(angles) * 125).astype(int)
                y = np.rint(mid[1] + np.sin(angles) * 125).astype(int)
                assert np.all(np.asarray(image)[y, x, 3] > 200)

    tab.open_dst(str(target))
    tab.sp_dst.setValue(2)
    tab.btn_natural.click()
    box = tab.view_dst.get_nrect()
    dx, dy = (box.x1 - box.x0) / 2, (box.y1 - box.y0) / 2
    tab.view_dst.set_nrect(NRect(.5 - dx, .5 - dy, .5 + dx, .5 + dy))
    stamp = stamps.StampPlacement(0, NRect(.1, .7, .2, .8), to_png_bytes(Image.new("RGB", (20, 20), "red")))
    stamp_output.accept(tab, for_screen(tab), [stamp], ["Метка"])
    for ext in (".png", ".jpg", ".tif", ".pdf"):
        _save(monkeypatch, tab.btn_save, tmp_path / ("Результат" + ext))
        if ext in (".png", ".jpg"):
            assert tab.is_dirty()  # Выгрузка одной страницы не сохраняет правки остальных.
        if ext != ".pdf":
            assert not tab.btn_review.isEnabled()
    with pymupdf.open(tmp_path / "Результат.pdf") as doc, pymupdf.open(target) as before:
        assert [p.get_text().strip() for p in doc] == ["PAGE 1", "PAGE 2", "PAGE 3"]
        assert [(p.rect, p.rotation) for p in doc] == [(p.rect, p.rotation) for p in before]
        pages = [p.get_pixmap(dpi=300) for p in doc]
        assert pages[0].pixel(90, 675) == (255, 0, 0)
        center = pages[1].pixel(pages[1].width // 2, pages[1].height // 2)
        assert center == pytest.approx((166, 157, 228), abs=4)
        assert pages[1].pixel(475 + 125, 350)[0] < 60
        assert pages[1].pixel(475, 350 + 125)[0] < 60
        assert pages[2].samples == before[2].get_pixmap(dpi=300).samples
    _compare_image(tmp_path / "Результат.tif", pages)
    _compare_image(tmp_path / "Результат.png", pages[1:2])
    _compare_image(tmp_path / "Результат.jpg", pages[1:2], jpeg=True)
    assert [p.read_bytes() for p in (target, donor)] == originals


def test_draft_exports_current_reordered_rotated_page_and_whole_document(win, tmp_path, monkeypatch):
    source = _pages(tmp_path / "Страницы.pdf")
    editor = DraftEditor(win, Draft.create(tmp_path / "черновики", str(source)))
    editor.open()
    try:
        tab = editor.tab
        assert tab.grid.model().moveRow(QModelIndex(), 2, QModelIndex(), 0)
        tab.grid.setCurrentRow(1)
        tab.rotate(90)
        for ext in (".png", ".jpg", ".tif", ".pdf"):
            _save(monkeypatch, editor.btn_export, tmp_path / ("Черновик" + ext))
        with pymupdf.open(tmp_path / "Черновик.pdf") as doc:
            assert [p.get_text().strip() for p in doc] == ["PAGE 3", "PAGE 1", "PAGE 2"]
            assert doc[1].rotation == 90
            pages = [p.get_pixmap(dpi=300) for p in doc]
        _compare_image(tmp_path / "Черновик.png", pages[1:2])
        _compare_image(tmp_path / "Черновик.jpg", pages[1:2], jpeg=True)
        _compare_image(tmp_path / "Черновик.tif", pages)
    finally:
        editor.reject()


def test_stamp_result_and_original_image_protection(win, tmp_path, monkeypatch):
    image = tmp_path / "Скан.png"
    Image.new("RGB", (300, 300), "white").save(image, dpi=(100, 100))
    before = image.read_bytes()
    tab = win.stamps
    win.show_screen(tab)
    assert tab.open(str(image))
    tab.choose_stamp(to_png_bytes(Image.new("RGB", (25, 30), "blue")), "Метка")
    tab.view.set_nrect(NRect(.4, .4, .6, .6), tab.view.box.pixmap)
    tab.btn_place.click()
    assert not tab.save(str(image)) and tab.is_dirty()
    out = tmp_path / "Копия.png"
    _save(monkeypatch, tab.btn_save, out)
    with Image.open(out) as saved:
        assert saved.getpixel((saved.width // 2, saved.height // 2)) == (0, 0, 255)
    tab = win.fragment
    win.show_screen(tab)
    tab.open_src(str(image))
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("none"))
    tab.view_src.set_nrect(NRect(.1, .1, .6, .6))
    tab.open_dst(str(_pages(tmp_path / "Документ.pdf")))
    tab.export_fragment(str(image))
    tab.save(str(image))
    assert all(kind == "error" and "поверх исходного" in msg for kind, msg in win.toasts_seen[-2:])
    assert image.read_bytes() == before


def test_aborted_tiff_and_unknown_format_preserve_previous_result(tmp_path):
    doc = _pages(tmp_path / "Документ.pdf")
    out = tmp_path / "Копия.tiff"
    out.write_bytes(b"previous")
    with pytest.raises(Cancelled):
        image_export.save_pages(doc, out, 1, progress=lambda i, total: i < 1)
    assert out.read_bytes() == b"previous" and not list(tmp_path.glob("~pdftool.*"))
    with pytest.raises(PdfError):
        image_export.save_pages(doc, tmp_path / "out.bmp", 1)


def test_large_pages_reopen_at_exported_print_size(win, tmp_path):
    source = tmp_path / "Длинные листы.pdf"
    with pymupdf.open() as doc:
        for width, height, rotation in [(120, 2400, 0), (144, 216, 0), (120, 2400, 90)]:
            page = doc.new_page(width=width, height=height)
            page.insert_text((12, 24), "TEST")
            page.set_rotation(rotation)
        doc.save(source)
    tab = win.stamps
    win.show_screen(tab)
    for suffix in (".tif", ".png", ".jpg"):
        out = tmp_path / ("Копия" + suffix)
        image_export.save_pages(source, out, 2)
        assert tab.open(str(out))
        sizes = [(120, 2400), (144, 216), (2400, 120)] if suffix == ".tif" else [(2400, 120)]
        assert len(tab.doc) == len(sizes)
        for page, size in zip(tab.doc, sizes):
            assert (page.rect.width, page.rect.height) == pytest.approx(size, abs=.1)
