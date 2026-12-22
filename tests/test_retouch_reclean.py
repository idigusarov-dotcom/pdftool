"""Повторная очистка доступна только при вырезании с удалением фона."""
import io

import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from app.core import fragment as fr, retouch as rt
from app.core.pdfutil import NRect
from app.ui.retouch_dialog import RetouchDialog
from e2e_lib import app
from pen_samples import SERIF

FULL = NRect(0, 0, 1, 1)


def test_repeat_after_restore_then_undo_redo_and_export(tmp_path):
    source = tmp_path / "Пример.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=144, height=96)
        page.draw_line((22, 30), (116, 30), width=1.5, color=(.12, .18, .72))
        page.insert_text((32, 70), "X", fontsize=17)
        doc.save(source)
        restored = rt.Stroke(rt.RESTORE, .11, ((.27, .65),))
        edits = (restored, rt.Stroke(rt.ERASE, .025, ((.5, .3125),)),
                 rt.Stroke(rt.PAINT, .02, ((.8, .65),), (75, 12, 150, 128)))
        d = RetouchDialog(None, doc, 0, FULL, "any", strokes=edits)
        d.resize(520, 380)
        d.show()
        app.processEvents()
        try:
            assert d.btn_reclean.isVisible() and d.btn_reclean.isEnabled()
            assert d.btn_reclean.geometry().right() < d.chk_orig.x()
            assert d.chk_orig.geometry().right() < d.width()
            d.chk_orig.setChecked(True)
            d.view.zoom(2.5)
            zoom = d.view.transform().m11()
            before = d.composed().copy()
            assert before[200:, :200, 3].max() > 200
            QTest.mouseClick(d.btn_reclean, Qt.LeftButton)
            after = d.composed().copy()
            assert d.view.transform().m11() == zoom
            assert not d.chk_orig.isChecked() and d.pos == 1
            assert not after[200:, :200, 3].any()
            assert (after[125, [200, 300, 400], 3] > 100).tolist() == [True, False, True]
            assert tuple(after[260, 480]) == (75, 12, 150, 128)
            QTest.mouseClick(d.btn_reclean, Qt.LeftButton)
            assert d.pos == 1 and "изменений нет" in d.hint.text()
            d.btn_undo.click()
            np.testing.assert_array_equal(d.composed(), before)
            d.btn_redo.click()
            np.testing.assert_array_equal(d.composed(), after)
            edits = d.strokes()
            d.btn_ok.click()
        finally:
            d.close()

        reopened = RetouchDialog(None, doc, 0, FULL, "any", strokes=edits)
        np.testing.assert_array_equal(reopened.composed(), after)
        reopened.close()
        # Новый возврат имеет приоритет над прежней очисткой.
        again = fr.cut(doc, 0, FULL, "any", retouch=edits + (restored,))
        np.testing.assert_array_equal(again, before)
    placement = fr.Placement(str(source), 0, FULL, 0, FULL, mode="any", retouch=edits)
    with Image.open(io.BytesIO(placement.png())) as png:
        np.testing.assert_array_equal(np.asarray(png), fr.trim(after, retouch=edits)[0])


def test_repeat_finds_vertical_caption_on_scan_without_manual_edits():
    image = Image.new("RGB", (410, 180), "white")
    d = ImageDraw.Draw(image)
    d.text((25, 16), "Подпись представителя", "black", font=ImageFont.truetype(SERIF, 24))
    d.line([(30, 93), (80, 110), (138, 72), (260, 132)], (18, 30, 150), width=5)
    buf = io.BytesIO()
    image.transpose(Image.Transpose.ROTATE_270).save(buf, "PNG")
    with pymupdf.open() as doc:
        page = doc.new_page(width=180, height=410)
        page.insert_image(page.rect, stream=buf.getvalue())
        dlg = RetouchDialog(None, doc, 0, FULL, "any", keep_colors=False, dpi=72)
        try:
            before = dlg.composed().copy()
            assert (before[:, 120:, 3] > 60).sum() > 1000
            dlg.btn_reclean.click()
            assert not dlg.composed()[:, 120:, 3].any()
            np.testing.assert_array_equal(dlg.composed()[:, :120], before[:, :120])
            dlg.btn_undo.click()
            np.testing.assert_array_equal(dlg.composed(), before)
        finally:
            dlg.close()


@pytest.mark.parametrize("mode", ["page", "none", "blue", "color", "black", "any"])
def test_repeat_visibility_and_cancel(mode, monkeypatch):
    with pymupdf.open() as doc:
        doc.new_page(width=120, height=80)
        dlg = RetouchDialog(None, doc, 0, FULL, mode, dpi=72)
        try:
            assert dlg.btn_reclean.isHidden() == (mode in ("page", "none"))
            def cancel(*args, **kwargs):
                raise fr.Cancelled()
            monkeypatch.setattr(dlg.renderer, "reclean", cancel)
            dlg.reclean()
            assert dlg.pos == 0 and not dlg.strokes()
        finally:
            dlg.close()
