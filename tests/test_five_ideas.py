"""Пять новых возможностей: вставка страниц, поворот оттиска, пакет штампов, оценка сжатия, две области."""
import io
import os

import pymupdf
import pytest
from PIL import Image, ImageDraw

from app.core import compress as cz
from app.core import fragment as fr
from app.core import pages, signatures, stamp_sets, stamps
from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect, insert_png, render_page
from app.core.stamps import StampPlacement, apply_stamps


def _pdf(path, pages_n=2, color=(1, 1, 1), mark=None):
    doc = pymupdf.open()
    for i in range(pages_n):
        page = doc.new_page(width=200, height=280)
        page.draw_rect(page.rect, color=None, fill=color)
        if mark:
            page.insert_text((20, 40), f"{mark}{i + 1}", fontsize=18)
        else:
            page.insert_text((20, 40), f"p{i + 1}", fontsize=18)
    doc.save(path)
    doc.close()
    return str(path)


def _png(color=(220, 20, 20, 255), size=(40, 16)):
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((0, 0, size[0] - 1, size[1] - 1), fill=color)
    return to_png_bytes(image)


def _scan_pdf(path, n=2, dpi=90):
    import numpy as np
    rng = np.random.default_rng(2)
    doc = pymupdf.open()
    for _ in range(n):
        w, h = int(8.27 * dpi), int(11.69 * dpi)
        arr = (230 + rng.integers(-18, 18, (h, w, 3))).clip(0, 255).astype("uint8")
        arr[40:70, 30:200] = (20, 20, 110)
        buf = io.BytesIO()
        Image.fromarray(arr).save(buf, "JPEG", quality=95)
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(path)
    doc.close()
    return str(path)


def test_assemble_inserts_selected_pages_from_another_file(tmp_path):
    base = _pdf(tmp_path / "base.pdf", 3, mark="A")
    extra = _pdf(tmp_path / "extra.pdf", 3, mark="B")
    out = tmp_path / "mixed.pdf"
    assert pages.assemble([(base, 0, 0), (extra, 2, 90), (base, 2, 0)], str(out)) == 3
    with pymupdf.open(out) as doc:
        assert len(doc) == 3
        assert "A1" in doc[0].get_text()
        assert "B3" in doc[1].get_text()
        assert doc[1].rotation == 90
        assert "A3" in doc[2].get_text()
    with pymupdf.open(base) as src:
        assert len(src) == 3


def test_rotated_stamp_changes_page_pixels_without_rotating_page(tmp_path):
    source = _pdf(tmp_path / "plain.pdf", 1)
    out = tmp_path / "turned.pdf"
    rect = NRect(.2, .3, .7, .45)
    apply_stamps(source, out, [StampPlacement(0, rect, _png(), 35)])
    with pymupdf.open(source) as before, pymupdf.open(out) as after:
        assert after[0].rotation == 0
        a, b = render_page(before, 0, 72), render_page(after, 0, 72)
        assert (a != b).any()
        # Повёрнутый прямоугольник занимает пиксели вне исходной горизонтальной полосы.
        band = b[int(.28 * b.shape[0]):int(.48 * b.shape[0])]
        assert (band[..., 0] > 150).any()


def test_insert_png_angle_keeps_inline_paint(tmp_path):
    path = _pdf(tmp_path / "one.pdf", 1)
    with pymupdf.open(path) as doc:
        insert_png(doc[0], pymupdf.Rect(40, 80, 120, 110), _png(), angle=20)
        assert doc[0].get_images() == []
        doc.save(tmp_path / "painted.pdf")


def test_fragment_and_transfer_honour_angle_and_second_region(tmp_path):
    src = _pdf(tmp_path / "src.pdf", 1, color=(1, 1, 1))
    dst = _pdf(tmp_path / "dst.pdf", 1)
    with pymupdf.open(src) as doc:
        page = doc[0]
        page.draw_rect(pymupdf.Rect(30, 180, 90, 210), color=None, fill=(0, 0, 0.8))
        page.draw_rect(pymupdf.Rect(110, 180, 170, 210), color=None, fill=(0.8, 0, 0))
        doc.save(tmp_path / "src2.pdf")
    src = str(tmp_path / "src2.pdf")
    out = tmp_path / "frag.pdf"
    placement = fr.Placement(src, 0, NRect(.1, .6, .5, .8), 0, NRect(.2, .2, .6, .4),
                             mode="none", angle=25)
    fr.apply(dst, [placement], str(out))
    with pymupdf.open(dst) as before, pymupdf.open(out) as after:
        assert (render_page(before, 0, 60) != render_page(after, 0, 60)).any()

    job = signatures.TransferJob(src, dst, [0], src_rect=NRect(.1, .6, .5, .8),
                                 dst_rect=NRect(.15, .15, .55, .35),
                                 src_rect2=NRect(.5, .6, .9, .8),
                                 dst_rect2=NRect(.15, .45, .55, .65),
                                 ink_mode="any", uniform_color=False, remove_form=False)
    result = tmp_path / "two.pdf"
    report = signatures.apply_transfer(job, str(result))
    assert report["placed"] == [(0, 0)]
    with pymupdf.open(dst) as before, pymupdf.open(result) as after:
        delta = render_page(after, 0, 60).astype(int) - render_page(before, 0, 60).astype(int)
        assert abs(delta).sum() > 0


def test_compress_estimate_matches_saved_size_and_mail_flag(tmp_path):
    src = _scan_pdf(tmp_path / "scan.pdf")
    estimate = cz.estimate(src, "strong")
    out = tmp_path / "scan_small.pdf"
    saved = cz.compress(src, str(out), "strong")
    assert estimate["before"] == saved["before"]
    assert estimate["fits_mail"] is True
    if saved["saved"]:
        assert abs(estimate["after"] - saved["after"]) / max(saved["after"], 1) < 0.08
    assert sorted(p.name for p in tmp_path.glob("*.pdf")) == ["scan.pdf", "scan_small.pdf"]


def test_apply_stamp_set_many_writes_copies_beside_originals(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "lib"))
    first = _pdf(tmp_path / "one.pdf", 1)
    second = _pdf(tmp_path / "two.pdf", 1)
    saved = stamp_sets.save_set("Бланк", [StampPlacement(0, NRect(.2, .2, .5, .4), _png())],
                                ["Печать"], {0: (200, 280)})
    results = stamp_sets.apply_set_many([first, second], saved.id, 0)
    assert all(out and os.path.isfile(out) for _, out, _ in results)
    assert all(os.path.dirname(out) == str(tmp_path) for _, out, _ in results)
    with pymupdf.open(first) as original:
        assert original[0].get_images() == []
    with pymupdf.open(results[0][1]) as stamped:
        assert (render_page(stamped, 0, 50) != render_page(pymupdf.open(first), 0, 50)).any()


def test_stamp_set_roundtrip_keeps_angle(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFTOOL_STAMPS", str(tmp_path / "lib"))
    saved = stamp_sets.save_set("Угол", [StampPlacement(0, NRect(.2, .2, .5, .4), _png(), 18)],
                                ["Печать"], {0: (200, 280)})
    loaded = stamp_sets.load_set(saved.id)
    assert loaded.placements[0].angle == 18


def test_pages_insert_and_compress_estimate_on_screens(win, tmp_path):
    base = _pdf(tmp_path / "open.pdf", 2, mark="A")
    extra = _pdf(tmp_path / "more.pdf", 2, mark="B")
    tab = win.pages
    win.show_screen(tab)
    tab.open(base)
    tab._foreign_docs[extra] = __import__("pymupdf").open(extra)
    page_id = tab._next_foreign
    tab._next_foreign += 1
    tab._foreign[page_id] = (extra, 1, "more · 2")
    tab._pix[page_id] = __import__("app.ui.thumbs", fromlist=["page_pixmap"]).page_pixmap(
        tab._foreign_docs[extra], 1, 25)
    tab._add_page_item(page_id)
    assert tab.grid.count() == 3
    out = str(tmp_path / "open_изменён.pdf")
    tab.save(out)
    with pymupdf.open(out) as doc:
        assert len(doc) == 3
        assert "B2" in doc[2].get_text()

    scan = _scan_pdf(tmp_path / "mail.pdf")
    win.show_screen(win.compress)
    win.compress.open(scan)
    assert "Ожидаемый размер" in win.compress.lbl_estimate.text()


def test_fragment_and_sign_show_all_page_previews(win, tmp_path):
    src = _pdf(tmp_path / "acts.pdf", 3)
    dst = _pdf(tmp_path / "recs.pdf", 2)
    win.show_screen(win.fragment)
    win.fragment.open_src(src)
    win.fragment.open_dst(dst)
    assert win.fragment.strip_src.count() == 3
    assert win.fragment.strip_dst.count() == 2
    win.fragment.strip_src.setCurrentRow(2)
    assert win.fragment.sp_src.value() == 3

    win.show_screen(win.sign)
    win.sign.open_acts(src)
    win.sign.open_receipts(dst)
    assert win.sign.strip_act.count() == 3
    assert win.sign.strip_rec.count() == 2
    win.sign.chk_second.setChecked(True)
    assert win.sign.job.src_rect2 is not None and win.sign.job.dst_rect2 is not None
