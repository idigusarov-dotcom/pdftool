"""Маска прозрачности вставки (SMask) — всегда /DeviceGray.
С ручной доработкой фрагмент ставится как RGB + отдельная маска; PyMuPDF 1.28 писал её как ICCBased,
и poppler (pdftoppm, просмотрщики на нём) не рисовал вставку: «Bad image parameters».
Все PDF выдуманные: синий росчерк и красный круг, нарисованные здесь же."""
import os
import shutil
import subprocess

import numpy as np
import pymupdf
import pytest

from app.core import fragment as fr
from app.core import retouch as rt
from app.core.pdfutil import NRect, insert_png


SRC = NRect(0.10, 0.10, 0.60, 0.40)
DST = NRect(0.30, 0.50, 0.80, 0.80)


def _src_pdf(path):
    d = pymupdf.open()
    p = d.new_page(width=595, height=842)
    p.draw_rect(p.rect, color=None, fill=(0.97, 0.96, 0.93))            # «бумага»
    p.draw_circle((200, 200), 60, color=(0.8, 0.15, 0.2), width=5)    # выдуманный штамп
    pts = [(90 + t * 250, 200 + 30 * np.sin(t * 40)) for t in np.linspace(0, 1, 120)]
    p.draw_polyline(pts, color=(0.1, 0.2, 0.7), width=2.5)            # выдуманный росчерк
    d.save(path)
    d.close()


def _dst_pdf(path):
    d = pymupdf.open()
    p = d.new_page(width=595, height=842)
    p.insert_text((60, 80), "Fake target page", fontsize=14)
    d.save(path)
    d.close()


def _smask_spaces(path):
    d = pymupdf.open(path)
    try:
        out = []
        for page in d:
            for im in page.get_images(full=True):
                if im[1]:
                    out.append(d.xref_get_key(im[1], "ColorSpace"))
        return out
    finally:
        d.close()


def _poppler(path, tmp_path, name):
    if not shutil.which("pdftoppm"):
        return None, None
    stem = str(tmp_path / name)
    r = subprocess.run(["pdftoppm", "-r", "60", "-png", "-singlefile", path, stem],
                       capture_output=True, text=True, timeout=60)
    from PIL import Image
    return np.asarray(Image.open(stem + ".png").convert("RGB")).astype(int), r.stderr


def _retouched_placement(src):
    y = (SRC.y0 + SRC.y1) / 2
    erase = rt.Stroke(rt.ERASE, 0.02, tuple((x, y) for x in np.linspace(SRC.x0, SRC.x0 + 0.08, 6)))
    return fr.Placement(src, 0, SRC, 0, DST, "any", 0.5, True, retouch=(erase,))


def test_retouched_fragment_smask_is_device_gray_and_visible(tmp_path):
    src, dst, out = (str(tmp_path / n) for n in ("src.pdf", "dst.pdf", "out.pdf"))
    _src_pdf(src)
    _dst_pdf(dst)
    pl = _retouched_placement(src)
    assert pl.pdf_image[1] is not None, "с доработкой маска передаётся отдельно"
    fr.apply(dst, [pl], out).close()
    assert _smask_spaces(out) == []
    with pymupdf.open(out) as saved:
        assert not saved[0].get_images() and b"BI" in saved[0].read_contents()
    # MuPDF: вставка на месте
    d, b = pymupdf.open(out), pymupdf.open(dst)
    a = np.frombuffer(d[0].get_pixmap(dpi=60).samples, np.uint8).astype(int)
    z = np.frombuffer(b[0].get_pixmap(dpi=60).samples, np.uint8).astype(int)
    d.close(), b.close()
    assert (np.abs(a - z) > 40).sum() > 200
    # poppler: без ошибки и вставка видна
    got, err = _poppler(out, tmp_path, "out")
    if got is None:
        pytest.skip("pdftoppm не установлен")
    base, _ = _poppler(dst, tmp_path, "base")
    assert "Bad image parameters" not in err and "Error" not in err, err
    h, w = got.shape[:2]
    box = (slice(int(DST.y0 * h), int(DST.y1 * h)), slice(int(DST.x0 * w), int(DST.x1 * w)))
    assert (np.abs(got[box] - base[box]).sum(-1) > 40).sum() > 200, "poppler не рисует вставку"


@pytest.mark.parametrize("rotate", [0, 90])
def test_insert_png_with_mask_writes_device_gray(tmp_path, rotate):
    from PIL import Image
    from app.core.ink import to_png_bytes
    rgba = np.zeros((60, 90, 4), np.uint8)
    rgba[15:45, 10:80] = (30, 50, 170, 220)
    im = Image.fromarray(rgba)
    d = pymupdf.open()
    p = d.new_page()
    p.set_rotation(rotate)
    insert_png(p, pymupdf.Rect(50, 50, 200, 150), to_png_bytes(im.convert("RGB")), to_png_bytes(im.getchannel("A")))
    insert_png(p, pymupdf.Rect(50, 200, 200, 300), to_png_bytes(im))     # без отдельной маски — как раньше
    out = str(tmp_path / "m.pdf")
    d.save(out, garbage=3, deflate=True)
    pix = np.frombuffer(d[0].get_pixmap(dpi=72).samples, np.uint8).reshape(-1, 3)
    d.close()
    assert _smask_spaces(out) == []
    assert ((pix[:, 2] > 120) & (pix[:, 0] < 80)).sum() > 40
