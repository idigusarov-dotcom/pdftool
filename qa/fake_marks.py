"""Выдуманные куски сканов для проверок рамки переноса: печатный текст шаблона + рукописная отметка.
Всё придумано («Тестов», «Отметка ответственного»). Возвращают и «правду» — где рукопись, где печать."""
from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

try:
    from fake_scans import HANDS, SERIF
except ImportError:  # pragma: no cover
    from qa.fake_scans import HANDS, SERIF

W, H = 900, 260
PRINT = (25, 25, 25)


def _hand(draw_rgb, mask, xy, text, rng, size, color, font):
    f = ImageFont.truetype(font, size)
    x, y = xy
    for ch in text:
        jx, jy = rng.normal(0, 1.2), rng.normal(0, 1.5)
        ang = rng.normal(0, 3)
        tile = Image.new("L", (size * 2, size * 2), 0)
        ImageDraw.Draw(tile).text((size * 0.4, size * 0.2), ch, fill=255, font=f)
        tile = tile.rotate(ang, resample=Image.BICUBIC)
        a = np.asarray(tile, np.float32) / 255 * rng.uniform(0.8, 1.0)
        X, Y = int(x + jx), int(y + jy)
        h, w = a.shape
        sl = (slice(Y, Y + h), slice(X, X + w))
        sub = draw_rgb[sl]
        aa = a[:sub.shape[0], :sub.shape[1], None]
        draw_rgb[sl] = sub * (1 - aa) + np.array(color, np.float32) * aa
        mask[sl] |= aa[..., 0] > 0.35
        x += f.getlength(ch) * rng.uniform(0.95, 1.05)


def _scribble(rgb, mask, x0, y0, w, h, rng, color):
    """Росчерк: петли + подчёркивание (каждый раз чуть по-другому, как у живого человека)."""
    k, r = rng.uniform(13, 18), h * rng.uniform(0.35, 0.5)
    pts = []
    for t in np.linspace(0, 1, 160):
        pts.append((x0 + t * w + r * 0.6 * np.cos(k * t * 6.28), y0 + r * np.sin(k * t * 6.28) * (1 - 0.5 * t)))
    pts.append((x0 + w * 1.05, y0 + h * 0.6))
    pts.append((x0 - w * 0.05, y0 + h * 0.75))
    layer = Image.new("L", (W, H), 0)
    ImageDraw.Draw(layer).line([(int(a), int(b)) for a, b in pts], fill=255, width=int(rng.integers(2, 4)))
    a = np.asarray(layer.filter(ImageFilter.GaussianBlur(0.5)), np.float32)[..., None] / 255
    rgb[:] = rgb * (1 - a) + np.array(color, np.float32) * a
    mask |= a[..., 0] > 0.35


def form_crop(seed: int, mark: str = "same", ink=(35, 35, 40), paper=(236, 234, 228), shift=(0, 0),
              noise: float = 5.0, jpeg: int = 70):
    """mark: same — одна и та же рукописная отметка (один человек на всех страницах, с естественным
    разбросом), different — у каждой страницы своя, none — без отметки.
    Возвращает (rgb uint8, маска рукописи, маска печати)."""
    rng = np.random.default_rng(seed)
    dx, dy = shift
    im = Image.new("RGB", (W, H), paper)
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(SERIF, 26)
    d.text((30 + dx, 20 + dy), "Отметка ответственного:", fill=PRINT, font=f)
    d.text((40 + dx, 200 + dy), "(фамилия)", fill=PRINT, font=ImageFont.truetype(SERIF, 20))
    d.text((560 + dx, 200 + dy), "(отметка)", fill=PRINT, font=ImageFont.truetype(SERIF, 20))
    d.line([(30 + dx, 190 + dy), (420 + dx, 190 + dy)], fill=(40, 40, 40), width=2)
    d.line([(480 + dx, 190 + dy), (860 + dx, 190 + dy)], fill=(40, 40, 40), width=2)
    pmask = np.asarray(im.convert("L")) < 150
    rgb = np.asarray(im, np.float32).copy()
    hmask = np.zeros((H, W), bool)
    if mark != "none":
        mr = np.random.default_rng(1000 if mark == "same" else seed)   # «один человек» — тот же почерк/текст
        text = "Тестов" if mark == "same" else ["Пример", "Образец", "Вымыслов", "Тестова", "Демо"][seed % 5]
        _hand(rgb, hmask, (120 + dx + rng.normal(0, 4), 95 + dy + rng.normal(0, 4)), text,
              np.random.default_rng(rng.integers(1 << 30)), 46, ink, HANDS[1 if mark == "same" else seed % 3])
        _scribble(rgb, hmask, 560 + dx + rng.normal(0, 5), 125 + dy + rng.normal(0, 4), 200, 60,
                  np.random.default_rng(mr.integers(1 << 30) + (seed if mark != "same" else 0) + int(rng.integers(3))), ink)
    rgb += rng.normal(0, noise, rgb.shape)
    img = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.6))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=jpeg)
    out = np.asarray(Image.open(io.BytesIO(buf.getvalue())).convert("RGB"))
    return out, hmask, pmask & ~hmask


def dark_photo(rgb: np.ndarray, level: float = 0.55, cast=(1.0, 0.95, 0.85), vignette: float = 0.45,
               noise: float = 8.0, seed: int = 0) -> np.ndarray:
    """Как снимок телефоном при плохом свете: темнее, цветной оттенок, виньетка, шум."""
    rng = np.random.default_rng(seed)
    a = rgb.astype(np.float32) * level * np.array(cast, np.float32)
    h, w = a.shape[:2]
    yy, xx = np.mgrid[:h, :w]
    # плавное падение к краям (как у объектива телефона): в углах кадра яркость 1 - vignette
    rr = ((xx - w / 2) / w) ** 2 + ((yy - h / 2) / h) ** 2
    c = 2 * ((1 - vignette) ** -0.5 - 1)
    a *= ((1 + c * rr) ** -2)[..., None]
    a += rng.normal(0, noise, a.shape)
    return np.clip(a, 0, 255).astype(np.uint8)
