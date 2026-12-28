"""Чёрные чернила + маска бланка (одинаковая отметка на всех страницах), тёмное фото с телефона,
счётчик «Областей перенесено». Только выдуманные данные: бланки и отметки рисуются здесь же."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pymupdf  # noqa: E402
import pytest  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "qa"))
sys.path.insert(0, str(ROOT / "tests"))

from app.core import formmask, ink, signatures as sig  # noqa: E402
from app.core.ink import extract_ink  # noqa: E402
from app.core.pdfutil import NRect  # noqa: E402
from fake_marks import dark_photo, form_crop  # noqa: E402
from test_qa142 import _crop  # noqa: E402

SHIFTS = [(0, 0), (4, -3), (-5, 2), (2, 5)]


def _dil(m, k=7):
    return np.asarray(Image.fromarray(m.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(k))) > 0


# ---------- A: одна и та же отметка на всех страницах не стирается как бланк ----------
def _moved(img, dx, dy, fill):
    """Весь кусок страницы сдвинут, как при сканировании (бланк и отметка — вместе)."""
    out = np.empty_like(img)
    out[...] = fill
    h, w = img.shape[:2]
    out[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)] = img[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]
    return out


def test_same_mark_on_every_page_is_kept_form_text_removed():
    base, mark = _crop(7)                              # одна и та же отметка на всех 4 страницах
    crops, marks = {}, {}
    for p, (dx, dy) in enumerate(SHIFTS):
        crops[p] = _moved(base, dx, dy, (238, 236, 230))
        marks[p] = _moved(mark, dx, dy, False)
    fm = formmask.form_masks(crops)
    assert set(fm) == set(crops)
    for p in crops:
        printed = formmask.dark(crops[p]) & ~_dil(marks[p], 5)     # без сглаженного края самой отметки
        assert (printed & fm[p]).sum() / printed.sum() > 0.9, "печать бланка должна уйти"
        assert (marks[p] & fm[p]).sum() / marks[p].sum() < 0.1, "повторяющаяся отметка не бланк"
        a = extract_ink(crops[p], mode="black", exclude=fm[p])[..., 3] > 60
        assert (a & marks[p]).sum() / marks[p].sum() > 0.9
        assert (a & printed).sum() < 0.1 * printed.sum()


def test_form_letter_height_is_print_size():
    crops = [_crop(p, dx, dy)[0] for p, (dx, dy) in enumerate(SHIFTS)]
    ref = formmask.FormRef(crops, dpi=200)
    assert ref.ok and ref.glyph_h is not None
    assert 10 <= ref.glyph_h <= 30          # шрифт 22 px: буквы бланка, а не линии и не крапинки


# ---------- B: тёмное фото с телефона ----------
INKS = {"red": (170, 30, 30), "blue": (28, 46, 150), "black": (35, 35, 40)}
PHOTOS = {
    "0.75": dict(level=0.75, seed=1),
    "0.55": dict(level=0.55, seed=2),
    "0.4 голубоватое": dict(level=0.4, cast=(0.85, 0.95, 1.05), seed=3),
    "0.55 жёлтое": dict(level=0.55, cast=(1.0, 0.9, 0.65), seed=4),
    "0.3 тень": dict(level=0.3, vignette=0.6, noise=6, seed=5),
}


def test_scans_are_not_treated_as_photos():
    from pen_samples import make_crop
    for paper in ("cream", "yellow", "grey"):
        rgb = make_crop("blue_ballpoint", paper, phone=False, seed=2026)[0]
        assert ink._flatten(rgb)[1] is None, paper
        assert ink.normalize_photo(rgb) is rgb
    for c in INKS.values():
        rgb = form_crop(11, "different", ink=c)[0]
        assert ink._flatten(rgb)[1] is None


@pytest.mark.parametrize("photo", list(PHOTOS))
@pytest.mark.parametrize("pen", list(INKS))
def test_dark_photo_any_mode_finds_ink_not_paper(pen, photo):
    rgb, hand, _ = form_crop(11, "different", ink=INKS[pen])
    img = dark_photo(rgb, **PHOTOS[photo])
    assert ink._flatten(img)[1] is not None, "снимок должен узнаваться"
    a = extract_ink(img, mode="any", sensitivity=0.5)[..., 3] > 60
    recall = (a & hand).sum() / hand.sum()
    extra = (a & ~_dil(hand)).sum() / hand.sum()
    assert recall >= 0.6, f"{pen}/{photo}: рукопись найдена на {recall:.2f}"
    # было: бумага/виньетка в 1,6–6 раз больше самой рукописи
    assert extra <= 0.35, f"{pen}/{photo}: лишнего {extra:.2f}"


@pytest.mark.parametrize("photo", ["0.55", "0.4 голубоватое", "0.3 тень"])
def test_dark_photo_blue_mode_does_not_fill_paper(photo):
    rgb, hand, _ = form_crop(3, "different", ink=INKS["blue"])
    a = extract_ink(dark_photo(rgb, **PHOTOS[photo]), mode="blue", sensitivity=0.5)[..., 3] > 60
    assert (a & hand).sum() / hand.sum() >= 0.8
    assert (a & ~_dil(hand)).sum() / hand.sum() <= 0.2     # было до 19–28× на голубоватом снимке


def test_dark_photo_sensitivity_has_effect():
    rgb, hand, _ = form_crop(3, "different", ink=INKS["blue"])
    img = dark_photo(rgb, **PHOTOS["0.55"])
    n = [int((extract_ink(img, mode="blue", sensitivity=s)[..., 3] > 60).sum()) for s in (0.2, 0.5, 0.8)]
    assert n[0] < n[1] < n[2], n
    flat, gain = ink._flatten(img)
    g = [float(ink._noise_gate(flat, gain, s).sum()) for s in (0.2, 0.5, 0.8)]
    assert g[0] < g[1] < g[2], g


def test_dark_photo_form_mask_does_not_eat_ink():
    """Маска бланка на тёмном снимке: раньше «тёмным» было всё, и с бумагой уходили чернила."""
    crops, hands = {}, {}
    for p, (dx, dy) in enumerate(SHIFTS):
        rgb, hand, _ = form_crop(20 + p, "different", ink=INKS["red"], shift=(dx, dy))
        crops[p], hands[p] = dark_photo(rgb, level=0.5, seed=p), hand
    fm = formmask.form_masks(crops)
    for p in crops:
        m = fm.get(p)
        lost = 0.0 if m is None else (hands[p] & m).sum() / hands[p].sum()
        assert lost < 0.2, f"стр. {p}: маска бланка закрыла {lost:.2f} рукописи"


# ---------- C: счётчик «Областей перенесено» ----------
def _rgba_from_mask(m):
    out = np.zeros(m.shape + (4,), np.uint8)
    out[..., 3] = m * 255
    return out


def _specks(shape, n, seed, size=2):
    rng = np.random.default_rng(seed)
    m = np.zeros(shape, bool)
    for _ in range(n):
        y, x = rng.integers(0, shape[0] - size), rng.integers(0, shape[1] - size)
        m[y:y + size, x:x + size] = True
    return m


@pytest.mark.parametrize("dpi", [150, 200, 300])
def test_specks_are_not_ink_a_stroke_is(dpi):
    h, w = int(dpi * 0.8), int(dpi * 3)
    sp = _specks((h, w), 60, dpi, size=max(2, dpi // 100))       # 60 крапинок ~0,25 мм: >30 пикселей, как раньше
    assert ink.has_ink(_rgba_from_mask(sp)), "старое правило считало крапинки областью"
    assert not ink.has_real_ink(_rgba_from_mask(sp), dpi)
    # короткая галочка ручкой: 5 мм + 3 мм, толщина 0,5 мм
    px = dpi / 25.4
    im = Image.new("L", (w, h), 0)
    ImageDraw.Draw(im).line([(int(20 * px), int(5 * px)), (int(22 * px), int(8 * px)), (int(26 * px), int(2 * px))],
                            fill=255, width=max(2, int(0.5 * px)))
    tick = np.asarray(im) > 0
    assert ink.has_real_ink(_rgba_from_mask(tick | sp), dpi)
    assert ink.has_real_ink(_rgba_from_mask(tick), dpi)


def _page_pdf(path, images):
    d = pymupdf.open()
    for im in images:
        p = d.new_page(width=595, height=842)
        buf = Image.fromarray(im)
        import io
        b = io.BytesIO()
        buf.save(b, "PNG")
        p.insert_image(pymupdf.Rect(0, 0, 595, 842), stream=b.getvalue())
    d.save(path)
    d.close()
    return path


def test_transfer_counts_only_areas_with_real_ink(tmp_path):
    """Страница с одними крапинками шума — «пустая рамка», не «перенесено»; и на назначение ничего не ставится."""
    W, H = 595 * 2, 842 * 2
    pages = []
    rng = np.random.default_rng(5)
    for kind in ("ink", "specks", "ink"):
        im = np.full((H, W, 3), (236, 234, 228), np.uint8)
        if kind == "ink":
            rgb, _, _ = form_crop(int(rng.integers(100)), "different", ink=INKS["blue"])
        else:
            rgb, _, _ = form_crop(1, "none", ink=INKS["blue"])
            sp = _specks(rgb.shape[:2], 25, 9, size=6)
            rgb = rgb.copy()
            rgb[sp] = (40, 60, 170)                                   # синие крапинки ~1 мм
        im[1300:1300 + rgb.shape[0], 150:150 + rgb.shape[1]] = rgb
        pages.append(im)
    src = _page_pdf(str(tmp_path / "источник.pdf"), pages)
    dst = _page_pdf(str(tmp_path / "назначение.pdf"), [np.full((H, W, 3), 250, np.uint8)] * 3)
    rect = NRect(150 / W, 1300 / H, (150 + 900) / W, (1300 + 260) / H)
    job = sig.TransferJob(src, dst, [0, 1, 2], src_rect=rect, ink_mode="blue")
    with pymupdf.open(src) as d:
        assert ink.has_ink(sig._cut(job, d, 1, rect)), "крапинки проходят старый порог — иначе тест ничего не проверяет"
    out = str(tmp_path / "out.pdf")
    rep = sig.apply_transfer(job, out)
    assert [i for i, _ in rep["placed"]] == [0, 2]
    assert rep["empty_ink"] == [1]
    with pymupdf.open(out) as d:
        assert [len(p.get_images()) for p in d] == [1, 1, 1]   # подпись в содержимом, не вторым изображением
        dark = []
        for page in d:
            pix = page.get_pixmap(dpi=40, alpha=False)
            dark.append(int((np.frombuffer(pix.samples, np.uint8) < 180).sum()))
        assert dark[0] > dark[1] + 100 and dark[1] < 30
