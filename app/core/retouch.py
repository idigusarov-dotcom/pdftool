"""Ручная доработка вырезанного фрагмента поверх автоматической маски.

Мазки хранятся в долях страницы-источника. При смене режима, рамки или разрешения
накладываем их в том же порядке на пересчитанную маску. Цветные мазки могут быть
полупрозрачными, а «Вернуть чернила» всегда берёт цвет из исходного скана.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from math import floor

import numpy as np
from PIL import Image, ImageDraw

from .ink import ink_color_for, unblend_white

ERASE, RESTORE, PAINT = "erase", "restore", "paint"
RESTORE_CLEAN = "restore_clean"
_CODE = {ERASE: 1, RESTORE: 2, RESTORE_CLEAN: 3, PAINT: 4}


@dataclass(frozen=True)
class Stroke:
    op: str
    radius: float                             # радиус кисти в долях ширины страницы
    points: tuple[tuple[float, float], ...]   # точки (x, y) в долях страницы
    rgba: tuple[int, int, int, int] | None = None  # только для цветной кисти


Retouch = tuple  # tuple[Stroke, ...] — неизменяемый, удобно для отмены и сравнения


def _mask(stroke: Stroke, box, page_px):
    """Маска в границах мазка. Даже при повторном проходе одна точка закрашивается один раз."""
    x0, y0, x1, y1 = box
    W, H = page_px
    width = max(1, round(2 * stroke.radius * W))
    # Сцене [x, x+1) соответствует ровно один пиксель x, включая последний в рамке.
    pts = [(floor(x * W) - x0, floor(y * H) - y0) for x, y in stroke.points]
    xs, ys = zip(*pts)
    pad = width // 2 + 1
    left, top = max(0, min(xs) - pad), max(0, min(ys) - pad)
    right, bottom = min(x1 - x0, max(xs) + pad + 1), min(y1 - y0, max(ys) + pad + 1)
    if left >= right or top >= bottom:
        return None
    local = [(x - left, y - top) for x, y in pts]
    mask = Image.new("L", (right - left, bottom - top))
    draw = ImageDraw.Draw(mask)
    if len(local) > 1:
        if width % 2:
            draw.line(local, fill=255, width=width)
        else:
            # У чётных линий Pillow лишний пиксель зависит от направления движения.
            for p, q in zip(local, local[1:]):
                axis = 0 if abs(q[0] - p[0]) >= abs(q[1] - p[1]) else 1
                draw.line((p, q) if p[axis] >= q[axis] else (q, p), fill=255, width=width)
    if width == 1:
        draw.point(local, fill=255)
    else:
        # Pillow включает обе границы эллипса. Диаметр d занимает d, а не d+1 пикселей.
        a, b = width // 2, (width - 1) // 2
        for x, y in local:
            draw.ellipse((x - a, y - a, x + b, y + b), fill=255)
    return np.s_[top:bottom, left:right], np.asarray(mask) != 0


def rasterize(strokes, box: tuple[int, int, int, int], page_px: tuple[int, int]) -> np.ndarray:
    """Последняя операция в каждой точке. Для смешивания цветов нужен весь список мазков."""
    x0, y0, x1, y1 = box
    lab = np.zeros((max(1, y1 - y0), max(1, x1 - x0)), np.uint8)
    for stroke in strokes:
        if stroke.op in _CODE and stroke.points:
            region = _mask(stroke, box, page_px)
            if region is not None:
                area, mask = region
                lab[area][mask] = _CODE[stroke.op]
    return lab


def paper_level(crop_rgb: np.ndarray, block: int = 48):
    """Уровень бумаги по самому фрагменту: карта H×W (яркость «самого светлого канала» минус шум, т. е.
    min(R,G,B)) и её цвет H×W×3. Сканы бывают серые, желтоватые, с градиентом — белой бумагу считать нельзя.
    Считаем по блокам (80-й процентиль — бумага, даже если в блоке есть чернила), плавно растягиваем на весь
    кусок. Блок почти целиком в чернилах (печать) не должен «стать бумагой» — снизу ограничиваем общим уровнем."""
    rgb = crop_rgb.astype(np.float32)
    mn = rgb.min(-1)
    h, w = mn.shape
    g = float(np.percentile(mn, 90))
    floor = g - 25.0
    ny, nx = max(1, round(h / block)), max(1, round(w / block))
    lv = np.empty((ny, nx), np.float32)
    col = np.empty((ny, nx, 3), np.float32)
    for i in range(ny):
        for j in range(nx):
            ys = slice(i * h // ny, max(i * h // ny + 1, (i + 1) * h // ny))
            xs = slice(j * w // nx, max(j * w // nx + 1, (j + 1) * w // nx))
            m = mn[ys, xs]
            v = max(float(np.percentile(m, 80)), floor)
            lv[i, j] = v
            sel = m >= v - 6
            col[i, j] = rgb[ys, xs][sel].mean(0) if sel.any() else rgb[ys, xs].reshape(-1, 3).max(0)
    up = lambda arr: np.asarray(Image.fromarray(arr).resize((w, h), Image.BILINEAR), np.float32)  # noqa: E731
    level = up(lv)
    color = np.dstack([up(np.ascontiguousarray(col[..., k])) for k in range(3)])
    # шум бумаги: разброс светлых пикселей вокруг уровня (MAD), чтобы зерно скана не «возвращалось»
    d = level - mn
    paperish = d < 20
    noise = 1.4826 * float(np.median(np.abs(d[paperish] - np.median(d[paperish])))) if paperish.any() else 0.0
    return level, color, noise


def restore_layer(crop_rgb: np.ndarray, mode: str, keep_colors: bool) -> np.ndarray:
    """Что появится под кистью «Вернуть чернила»: пиксели исходного скана без бумаги.
    Прозрачность — по тому, насколько пиксель темнее бумаги ВОКРУГ (уровень бумаги оценивается по самому
    фрагменту — серый, желтоватый скан тоже даёт прозрачную бумагу), цвет — как у автоматического
    вырезания: настоящий (без ореола цвета бумаги) или единый цвет синей ручки."""
    if mode == "none":           # «без удаления фона» — возвращаем кусок как есть
        return np.dstack([crop_rgb, np.full(crop_rgb.shape[:2], 255, np.uint8)])
    mn = crop_rgb.astype(np.float32).min(-1)
    level, color, noise = paper_level(crop_rgb)
    margin = max(10.0, 3.5 * noise)            # на белой бумаге (255) — прежний порог 245
    a = np.clip((level - margin - mn) / 70.0, 0, 1) ** 0.7
    a[a < 0.04] = 0
    if keep_colors:
        col = unblend_white(crop_rgb, a, paper=color)
    else:
        col = np.broadcast_to(np.array(ink_color_for(mode), np.uint8), a.shape + (3,))
    return np.dstack([col, (a * 255).astype(np.uint8)]).astype(np.uint8)


def yellow_stains(rgb: np.ndarray) -> np.ndarray:
    """Светлые жёлтые пятна на бумаге. Проверяем скан до усиления цвета или перекраски.

    Оба тёплых канала заметно ярче синего и близки между собой. Сохраняем
    синие линии, серый текст, красные, оранжевые, зелёные и тёмные оттиски.
    """
    r, g, b = rgb.astype(np.int16).transpose(2, 0, 1)
    warmth = np.minimum(r, g) - b
    return (np.minimum(r, g) >= 160) & (warmth >= 10) & (np.abs(r - g) <= 5 + warmth * 0.45)


class Renderer:
    """Общий рендерер предпросмотра и экспорта. Слой исходных чернил считаем один раз."""

    def __init__(self, auto, crop, box, page_px, mode, keep_colors):
        self.auto, self.crop = auto, crop
        self.box, self.page_px = box, page_px
        self.mode, self.keep_colors = mode, keep_colors

    @cached_property
    def restored(self):
        layer = restore_layer(self.crop, self.mode, self.keep_colors)
        keep = self.auto[..., 3] > layer[..., 3]
        layer[keep] = self.auto[keep]
        return layer

    def render(self, strokes, base=None):
        out = (self.auto if base is None else base).copy()
        for stroke in strokes:
            if not stroke.points:
                continue
            region = _mask(stroke, self.box, self.page_px)
            if region is None:
                continue
            area, mask = region
            part = out[area]
            if stroke.op == ERASE:
                part[mask] = 0
            elif stroke.op in (RESTORE, RESTORE_CLEAN):
                part[mask] = self.restored[area][mask]
                if stroke.op == RESTORE_CLEAN:
                    part[mask & yellow_stains(self.crop[area])] = 0
            elif stroke.op == PAINT and stroke.rgba is not None:
                if stroke.rgba[3] == 255:
                    part[mask] = stroke.rgba
                else:
                    # Обычное наложение source-over, без примеси цвета шахматного фона.
                    pixels = Image.fromarray(part[mask][None, ...])
                    ink = Image.new("RGBA", pixels.size, stroke.rgba)
                    part[mask] = np.asarray(Image.alpha_composite(pixels, ink))[0]
        return out


def apply(auto_rgba: np.ndarray, crop_rgb: np.ndarray, strokes, box, page_px, mode: str,
          keep_colors: bool, labels: np.ndarray | None = None) -> np.ndarray:
    """Наложить правки в порядке рисования или применить готовую маску ластика и возврата."""
    renderer = Renderer(auto_rgba, crop_rgb, box, page_px, mode, keep_colors)
    if labels is None:
        return renderer.render(strokes) if strokes else auto_rgba
    out = auto_rgba.copy()
    lab = labels[:out.shape[0], :out.shape[1]]
    out[lab == 1] = 0
    restore = (lab == 2) | (lab == 3)
    if restore.any():
        out[restore] = renderer.restored[restore]
        if (lab == 3).any():
            out[(lab == 3) & yellow_stains(crop_rgb)] = 0
    return out


def page_point(x_px: float, y_px: float, box, page_px) -> tuple[float, float]:
    """Точка в пикселях фрагмента -> доли страницы."""
    return ((box[0] + x_px) / page_px[0], (box[1] + y_px) / page_px[1])
