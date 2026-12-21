"""Выделение на бланке в главном окне и повторное открытие обеих выгрузок."""
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog

from e2e_lib import app, wait_until


def _form(source):
    font = Path(__file__).resolve().parents[1] / "app/ui/assets/fonts/Inter-Regular.ttf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=240, height=120)
        for x, y, text in ((17, 50, "Дата"), (56, 85, "(Ф.И.О.)"), (155, 85, "(подпись)")):
            page.insert_text((x, y), text, fontsize=8, fontname="Inter", fontfile=str(font))
        page.draw_line((16, 64), (226, 64), width=.7, color=(0, 0, 0))
        pen = (.08, .17, .73)
        page.draw_bezier((50, 57), (87, 12), (69, 97), (104, 43), color=pen, width=1.5)
        page.draw_bezier((104, 43), (83, 84), (143, 19), (175, 71), color=pen, width=1.5)
        page.draw_line((140, 35), (199, 58), color=pen, width=1.4)
        doc.save(source)


def _pixels(page):
    pix = page.get_pixmap(dpi=300)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)


def test_handwriting_on_printed_form_preview_png_and_pdf(win, tmp_path, monkeypatch):
    source, target, png, result = [tmp_path / name for name in ("Бланк.pdf", "Листы.pdf", "Ручка.png", "Копия.pdf")]
    _form(source)
    with pymupdf.open() as doc:
        for _ in range(2):
            doc.new_page(width=240, height=120)
        doc.save(target)
    with pymupdf.open(source) as doc:
        original = _pixels(doc[0])

    QTest.mouseClick(win.nav["fragment"], Qt.LeftButton)
    win.open_files([str(source), str(target)])
    tab = win.fragment
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("any"))
    tab.chk_keep.setChecked(True)
    tab.sp_dst.setValue(2)
    tab.page_tabs.setCurrentIndex(0)
    QTest.qWait(30)
    view = tab.view_src
    scene = view.sceneRect()
    start = view.mapFromScene(.04 * scene.width(), .10 * scene.height())
    end = view.mapFromScene(.97 * scene.width(), .90 * scene.height())
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=start)
    QTest.mouseMove(view.viewport(), end)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=end)
    assert wait_until(app, lambda: tab.cur_rgba is not None, timeout=5)
    preview = tab.cur_rgba.copy()
    if tab.page_tabs.isTabVisible(2):
        tab.page_tabs.setCurrentIndex(2)
    tab.tools_scroll.ensureWidgetVisible(tab.btn_fragment)
    paths = iter([(str(png), "PNG (*.png)"), (str(result), "PDF (*.pdf)")])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: next(paths))
    QTest.mouseClick(tab.btn_fragment, Qt.LeftButton)
    with Image.open(png) as image:
        assert image.mode == "RGBA"
        cut = np.asarray(image)
        np.testing.assert_array_equal(cut, preview)

    # Вернуть прозрачные поля вокруг вырезки и проверить след каждого объекта
    # по пикселям исходного PDF, включая чернила на пересечениях с линией.
    h, w = original.shape[:2]
    x0, y0, x1, y1 = view.get_nrect().to_pixels(w, h)
    x = x0 + round(tab.cur_frac[0] * (x1 - x0))
    y = y0 + round(tab.cur_frac[1] * (y1 - y0))
    alpha = np.zeros((h, w), np.uint8)
    alpha[y:y + len(cut), x:x + cut.shape[1]] = cut[..., 3]
    pen = original[..., 2].astype(int) - original[..., 0] > 100
    print_mask = original.max(-1) < 140
    underline = np.abs(np.arange(h)[:, None] - 64 * 300 / 72) < 3
    for label, form in (("линия", print_mask & underline), ("текст", print_mask & ~underline)):
        count = np.count_nonzero(form)
        remaining = np.count_nonzero(alpha[form] > 50)
        assert count > 2000 and remaining < .01 * count, f"{label} на бланке, осталось {remaining} из {count} пикселей"
    assert pen.sum() > 5000 and (alpha[pen] > 100).mean() > .98
    assert (pen & underline).any() and (alpha[pen & underline] > 100).mean() > .95

    QTest.mouseClick(tab.btn_save, Qt.LeftButton)
    with pymupdf.open(result) as saved:
        assert len(saved) == 2 and not saved[0].get_images()
        page = _pixels(saved[1])
        assert (page[..., 2].astype(int) - page[..., 0] > 100).sum() > .90 * pen.sum()
        assert (page.max(-1) < 140).sum() < 30
