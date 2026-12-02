"""Текст на скане: страница остаётся JPEG того же размера и цвета, старые пиксели под текстом затёрты.
Только выдуманные «сканы»."""
import io
import os
import shutil
import subprocess

import numpy as np
import pymupdf as pdf
import pytest
from PIL import Image, ImageDraw

from app.core import textedit as text

RECT = pdf.Rect(60, 590, 300, 640)


def _scan_jpeg(seed, mode="RGB", size=(1240, 1754)):
    rng = np.random.default_rng(seed)
    base = np.full((size[1], size[0], 3), (236, 230, 214), np.float32)        # кремовая бумага
    base += rng.normal(0, 6, base.shape)                                     # зерно скана
    img = Image.fromarray(base.clip(0, 255).astype(np.uint8))
    d = ImageDraw.Draw(img)
    for y in range(150, 1700, 60):
        d.line((120, y, 1100, y), fill=(60, 60, 70), width=3)
    d.rectangle((260, 1250, 560, 1310), fill=(20, 20, 30))                    # «старый текст» под правкой
    img = img.convert(mode)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


def _scan_pdf(path, mode="RGB", pages=3):
    doc = pdf.open()
    sizes = []
    for i in range(pages):
        page = doc.new_page(width=595.28, height=841.89)
        data = _scan_jpeg(i, mode)
        xref = page.insert_image(page.rect, stream=data)
        doc.xref_set_key(xref, "ColorSpace", "/DeviceRGB" if mode == "RGB" else "/DeviceGray")
        sizes.append(len(data))
    doc.save(path, garbage=3, deflate=True)
    doc.close()
    return sizes


def _render(path, pno, dpi=50):
    with pdf.open(path) as doc:
        pix = doc[pno].get_pixmap(dpi=dpi, colorspace=pdf.csRGB)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3).astype(int)


def _edit(src, out, pages, mode="scan"):
    edits = [text.Edit(p, mode, text.Target(rect=tuple(RECT)), "Проверка 123", font="Inter", size=14)
             for p in pages]
    text.save(src, out, edits, text.file_stamp(src))
    return os.path.getsize(out)


@pytest.mark.parametrize("mode", ["RGB", "L"])
def test_scan_text_keeps_jpeg_size_and_colour(tmp_path, mode):
    src = str(tmp_path / "скан.pdf")
    jpeg_sizes = _scan_pdf(src, mode)
    add_two = _edit(src, str(tmp_path / "add.pdf"), [0, 1], mode="add")      # только шрифт и текст
    scan_two = _edit(src, str(tmp_path / "scan.pdf"), [0, 1])
    per_page = (scan_two - add_two) / 2
    # Раньше страница становилась Flate ~2–6 МБ; теперь прирост не больше размера исходной страницы
    assert per_page < 0.35 * max(jpeg_sizes), (per_page, jpeg_sizes)
    assert scan_two - os.path.getsize(src) < 1.2 * max(jpeg_sizes) + (add_two - os.path.getsize(src))
    out = str(tmp_path / "scan.pdf")
    with pdf.open(out) as doc:
        for pno in (0, 1):
            (xref, *_rest), = doc[pno].get_images(full=True)
            assert doc.xref_get_key(xref, "Filter")[1] == "/DCTDecode"
            assert doc.xref_get_key(xref, "ColorSpace")[1] == ("/DeviceRGB" if mode == "RGB" else "/DeviceGray")
            # старый «текст» затёрт в самой картинке, а не только закрыт сверху
            img = np.asarray(Image.open(io.BytesIO(doc.xref_stream_raw(xref))).convert("L")).astype(int)
            sx = img.shape[1] / doc[pno].rect.width
            inner = img[int((RECT.y0 + 4) * sx):int((RECT.y1 - 4) * sx), int((RECT.x0 + 4) * sx):int((RECT.x1 - 4) * sx)]
            assert np.median(inner) > 180
        assert "Проверка 123" in doc[0].get_text()
    # цвет страницы вне правки не сдвинулся
    for pno in (0, 1, 2):
        a, b = _render(src, pno), _render(out, pno)
        s = a.shape[1] / 595.28
        keep = np.ones(a.shape[:2], bool)
        keep[int(RECT.y0 * s) - 3:int(RECT.y1 * s) + 3, int(RECT.x0 * s) - 3:int(RECT.x1 * s) + 3] = False
        diff = (b - a)[keep]
        assert np.abs(diff.mean(0)).max() < 1.0 and np.abs(diff).mean() < 1.5, (pno, diff.mean(0))
    if shutil.which("pdftoppm"):
        png = subprocess.run(["pdftoppm", "-f", "1", "-l", "1", "-r", "72", "-png", out], capture_output=True,
                             timeout=60).stdout
        pop = np.asarray(Image.open(io.BytesIO(png)).convert("L")).astype(int)
        crop = pop[int(RECT.y0):int(RECT.y1), int(RECT.x0):int(RECT.x1)]
        assert (crop < 100).sum() > 80           # новый текст виден и в poppler


def test_scan_text_on_shared_image_keeps_other_pages(tmp_path):
    """Одна и та же картинка на нескольких страницах: меняется только отредактированная."""
    src, out = str(tmp_path / "общий.pdf"), str(tmp_path / "out.pdf")
    data = _scan_jpeg(7)
    doc = pdf.open()
    for _ in range(3):
        doc.new_page(width=595.28, height=841.89).insert_image(pdf.Rect(0, 0, 595.28, 841.89), stream=data)
    doc.save(src)
    doc.close()
    _edit(src, out, [1])
    with pdf.open(out) as doc:
        shared = {doc[p].get_images()[0][0] for p in (0, 2)}
        own = doc[1].get_images()[0][0]
        assert len(shared) == 1 and own not in shared
        assert doc.xref_get_key(own, "Filter")[1] == "/DCTDecode"
        assert len(doc.xref_stream_raw(own)) < 1.3 * len(data)
    for pno in (0, 2):
        assert np.abs(_render(src, pno) - _render(out, pno)).max() == 0


def test_scan_text_on_flate_wrapped_jpeg_stays_small(tmp_path):
    """Некоторые сканеры кладут JPEG внутрь Flate (/Filter [/FlateDecode /DCTDecode]) — вес не должен расти."""
    import zlib
    src, out = str(tmp_path / "flate_jpeg.pdf"), str(tmp_path / "out.pdf")
    data = _scan_jpeg(3)
    doc = pdf.open()
    for _ in range(2):
        page = doc.new_page(width=595.28, height=841.89)
        xref = page.insert_image(page.rect, stream=data)
        doc.update_stream(xref, zlib.compress(data), compress=False)
        doc.xref_set_key(xref, "Filter", "[/FlateDecode /DCTDecode]")
        doc.xref_set_key(xref, "ColorSpace", "/DeviceRGB")
    doc.save(src)
    doc.close()
    only_text = _edit(src, str(tmp_path / "add.pdf"), [0], mode="add")      # шрифт и текст без затирания
    grown = _edit(src, out, [0]) - only_text
    assert grown < 1.0 * len(data), grown          # как одна страница-JPEG, а не Flate на мегабайты
    with pdf.open(out) as doc:
        (xref, *_), = doc[0].get_images(full=True)
        assert doc.xref_get_key(xref, "Filter")[1] == "/DCTDecode"
        assert doc.xref_get_key(xref, "ColorSpace")[1] == "/DeviceRGB"
    assert np.abs(_render(src, 1) - _render(out, 1)).max() == 0
