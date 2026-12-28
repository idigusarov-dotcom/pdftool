"""Выгрузка: старые файлы с маской ICCBased чинятся при любом сохранении; пустой фрагмент не сохраняется
как «поставленный». Все PDF выдуманные."""
import io
import os
import shutil
import subprocess

import numpy as np
import pymupdf
import pytest
from PIL import Image

from app.core import compress, pages, textedit
from app.core import fragment as fr
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect


def _scan_jpeg(seed=1):
    rng = np.random.default_rng(seed)
    a = np.full((700, 500, 3), 238, np.uint8)
    for y in range(60, 640, 28):
        a[y:y + 6, 40:460] = 40                                    # «строки текста» скана
    a = np.clip(a + rng.normal(0, 6, a.shape), 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(a).convert("L").save(buf, "JPEG", quality=80)   # серый скан, в памяти (без /tmp — Windows)
    return buf.getvalue()


def _legacy_pdf(path):
    """Как файл из 1.5.0: скан + вставка с отдельной маской, у маски /ColorSpace ICCBased."""
    d = pymupdf.open()
    for i in range(3):
        p = d.new_page(width=595, height=842)
        p.insert_image(p.rect, stream=_scan_jpeg(i))
    rgba = np.zeros((120, 200, 4), np.uint8)
    yy, xx = np.mgrid[:120, :200]
    ring = np.abs(np.hypot(yy - 60, xx - 100) - 45) < 5
    rgba[ring] = (200, 30, 40, 255)
    im = Image.fromarray(rgba)
    p = d[1]
    x = p.insert_image(pymupdf.Rect(200, 300, 400, 420), stream=to_png_bytes(im.convert("RGB")),
                       mask=to_png_bytes(im.getchannel("A")))
    sm = int(d.xref_get_key(x, "SMask")[1].split()[0])
    if d.xref_get_key(sm, "ColorSpace") == ("name", "/DeviceGray"):
        pytest.skip("эта версия PyMuPDF сама пишет маску /DeviceGray — старый файл не воспроизвести")
    d.save(path)
    d.close()
    return path


def _mask_spaces(path):
    d = pymupdf.open(path)
    out = []
    for x in range(1, d.xref_length()):
        if d.xref_get_key(x, "Subtype") == ("name", "/Image") and d.xref_get_key(x, "SMask")[0] == "xref":
            out.append(d.xref_get_key(int(d.xref_get_key(x, "SMask")[1].split()[0]), "ColorSpace"))
    d.close()
    return out


def _poppler_ok(path, tmp_path, page):
    if not shutil.which("pdftoppm"):
        return None
    stem = str(tmp_path / "pp")
    r = subprocess.run(["pdftoppm", "-r", "40", "-png", "-f", str(page + 1), "-l", str(page + 1), "-singlefile",
                        path, stem], capture_output=True, text=True, timeout=120)
    red = np.asarray(Image.open(stem + ".png").convert("RGB")).astype(int)
    red = (red[..., 0] > 150) & (red[..., 1] < 90) & (red[..., 2] < 90)
    return "Bad image parameters" not in r.stderr, int(red.sum())


@pytest.mark.parametrize("op", ["merge", "rebuild_rotate", "compress", "text_add", "fragment", "split"])
def test_legacy_iccbased_mask_repaired_on_any_save(tmp_path, op):
    src = _legacy_pdf(str(tmp_path / "старый.pdf"))
    assert _mask_spaces(src) and all(s != ("name", "/DeviceGray") for s in _mask_spaces(src))
    out = str(tmp_path / f"{op}.pdf")
    page = 1
    if op == "merge":
        pages.merge([src, src], out)
    elif op == "rebuild_rotate":
        pages.rebuild(src, [0, 1, 2], {1: 90}, out)
    elif op == "compress":
        compress.compress(src, out, "strong")
    elif op == "text_add":
        e = textedit.Edit(0, "add", textedit.Target(rect=(60, 60, 300, 100)), "Проверка", font="Inter", size=14)
        textedit.save(src, out, [e], textedit.file_stamp(src))
    elif op == "fragment":
        fr.apply(src, [fr.Placement(src, 0, NRect(.1, .1, .5, .2), 0, NRect(.5, .8, .9, .9), "none")], out).close()
    elif op == "split":
        out = pages.split(src, [[1]], str(tmp_path))[0]
        page = 0
    spaces = _mask_spaces(out)
    assert spaces and all(s == ("name", "/DeviceGray") for s in spaces), spaces
    got = _poppler_ok(out, tmp_path, page)
    if got is None:
        pytest.skip("pdftoppm не установлен")
    ok, red = got
    assert ok, "poppler: Bad image parameters"
    assert red > 20, "poppler не рисует вставку"


def test_extgstate_soft_mask_untouched(tmp_path):
    """/SMask в ExtGState — это не маска картинки: ColorSpace туда не дописывается."""
    d = pymupdf.open()
    p = d.new_page()
    form = d.get_new_xref()
    d.update_object(form, "<</Type/XObject/Subtype/Form/BBox[0 0 10 10]/Group<</S/Transparency/CS/DeviceGray>>>>")
    d.update_stream(form, b"1 g 0 0 10 10 re f")
    mask = d.get_new_xref()
    d.update_object(mask, f"<</Type/Mask/S/Luminosity/G {form} 0 R>>")
    gs = d.get_new_xref()
    d.update_object(gs, f"<</Type/ExtGState/SMask {mask} 0 R>>")
    p.insert_text((50, 50), "x")
    out = str(tmp_path / "gs.pdf")
    from app.core.pdfutil import save_doc
    save_doc(d, out)
    d.close()
    d = pymupdf.open(out)
    for x in range(1, d.xref_length()):
        if d.xref_get_key(x, "Type") == ("name", "/Mask"):
            assert d.xref_get_key(x, "ColorSpace")[0] == "null"
    d.close()


def _blank(path, n=2):
    d = pymupdf.open()
    for _ in range(n):
        d.new_page(width=595, height=842)
    d.save(path)
    d.close()
    return path


def _gray_scan_pdf(path):
    d = pymupdf.open()
    p = d.new_page(width=595, height=842)
    p.insert_image(p.rect, stream=_scan_jpeg(3))      # серый скан: «Цветной штамп» ничего не найдёт
    d.save(path)
    d.close()
    return path


def test_fragment_save_refuses_empty_cut(win, tmp_path):
    src = _gray_scan_pdf(str(tmp_path / "Откуда.pdf"))
    dst = _blank(str(tmp_path / "Куда.pdf"))
    f = win.fragment
    win.show_screen(f)
    f.open_src(src)
    f.open_dst(dst)
    f.cb_mode.setCurrentIndex(f.cb_mode.findData("color"))
    f.view_src.set_nrect(NRect(.1, .93, .6, .99), emit=False)      # чистое поле внизу скана
    f.recut()
    assert int((f.cur_rgba[..., 3] > 30).sum()) < 10
    out = str(tmp_path / "Куда_с_фрагментами.pdf")
    n = len(win.toasts_seen)
    f.save(out)
    assert not os.path.exists(out), "пустой фрагмент не сохраняется как «поставленный»"
    assert any(k == "error" and "ничего не найдено" in t for k, t in win.toasts_seen[n:])


def test_fragment_save_keeps_placed_when_current_empty(win, tmp_path):
    src = _gray_scan_pdf(str(tmp_path / "Откуда.pdf"))
    dst = _blank(str(tmp_path / "Куда.pdf"))
    f = win.fragment
    win.show_screen(f)
    f.open_src(src)
    f.open_dst(dst)
    f.cb_mode.setCurrentIndex(f.cb_mode.findData("none"))
    f.view_src.set_nrect(NRect(.1, .1, .6, .3), emit=False)
    f.recut()
    f.place_current()
    assert len(f.placed) == 1
    f.cb_mode.setCurrentIndex(f.cb_mode.findData("color"))
    f.view_src.set_nrect(NRect(.1, .93, .6, .99), emit=False)
    f.recut()
    assert int((f.cur_rgba[..., 3] > 30).sum()) < 10
    out = str(tmp_path / "Куда_с_фрагментами.pdf")
    n = len(win.toasts_seen)
    f.save(out)
    assert os.path.exists(out)
    assert any(k == "ok" and "Поставлено фрагментов: 1" in t for k, t in win.toasts_seen[n:])
    placed = f.placed[0]
    d = pymupdf.open(out)
    page = d[placed.dst_page]
    assert not page.get_images()
    contents = page.read_contents()
    assert b"BI" in contents and b"/fzImg" not in contents
    pix = page.get_pixmap(dpi=72, alpha=False)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
    x0, y0, x1, y1 = placed.dst_rect.to_pixels(pix.width, pix.height)
    assert (img[y0:y1, x0:x1].max(axis=2) < 80).sum() > 20, "фрагмент скана не попал в рамку"
    outside = np.any(img < 250, axis=2)
    outside[max(0, y0 - 2):y1 + 2, max(0, x0 - 2):x1 + 2] = False
    assert not outside.any(), "фрагмент вышел за рамку размещения"
    for other in d:
        if other.number != placed.dst_page:
            assert not other.get_images()
            assert other.get_pixmap(dpi=36).pixel(20, 20) == (255, 255, 255)
    d.close()
