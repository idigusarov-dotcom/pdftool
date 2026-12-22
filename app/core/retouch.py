"""Ручная доработка вырезанного фрагмента поверх автоматической маски.

Мазки хранятся в долях страницы-источника. При смене режима, рамки или разрешения
накладываем их в том же порядке на пересчитанную маску. Цветные мазки могут быть
полупрозрачными, а «Вернуть чернила» всегда берёт цвет из исходного скана.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from math import floor

import numpy as np
from PIL import Image, ImageDraw

from .ink import ink_color_for, refine_ink, unblend_white

ERASE, RESTORE, PAINT = "erase", "restore", "paint"
RESTORE_CLEAN = "restore_clean"
AUTO_CLEAN = "auto_clean"
_CODE = {ERASE: 1, RESTORE: 2, RESTORE_CLEAN: 3, PAINT: 4}
PAPER_BLOCK = 48


def _circle(diameter):
    mask = Image.new("L", (diameter, diameter), 255 if diameter == 1 else 0)
    if diameter > 1:
        ImageDraw.Draw(mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    return np.asarray(mask) != 0


@dataclass(frozen=True)
class BrushSample:
    """Снимок чернил на момент выбора. Мазки одной кистью разделяют одни и те же байты."""
    diameter: int
    pixels: bytes = field(repr=False)
    opacity: int = 255

    def image(self, width: int, *, repeat=False):
        d = self.diameter
        rgba = np.frombuffer(self.pixels, np.uint8).reshape(d, d, 4)
        if repeat or width != d:
            # В углах повторяющегося узора продолжаем край круга. При протяжке
            # сплошных чернил не получатся дыры, а соседний текст не попадёт в кисть.
            edge = _circle(d).argmax(axis=1)[:, None]
            rgba = rgba[np.arange(d)[:, None], np.clip(np.arange(d), edge, d - 1 - edge)]
        if width != d:
            # Ближайший сосед сохраняет реальные оттенки и не смешивает их с бумагой.
            idx = ((np.arange(width) + .5) * d / width).astype(int)
            rgba = rgba[idx[:, None], idx]
            if not repeat:
                rgba[~_circle(width)] = 0
        if self.opacity != 255:
            rgba = rgba.copy()
            rgba[..., 3] = (rgba[..., 3].astype(np.uint16) * self.opacity + 127) // 255
        return rgba


def sample_ink(rgba, x: int, y: int, diameter: int) -> BrushSample | None:
    """Круг под кистью в пикселях фрагмента. За границей оставляем прозрачность без сдвига."""
    h, w = rgba.shape[:2]
    left, top = x - diameter // 2, y - diameter // 2
    x0, y0 = max(0, left), max(0, top)
    x1, y1 = min(w, left + diameter), min(h, top + diameter)
    if x0 >= x1 or y0 >= y1:
        return None
    patch = np.zeros((diameter, diameter, 4), np.uint8)
    patch[y0-top:y1-top, x0-left:x1-left] = rgba[y0:y1, x0:x1]
    patch[~_circle(diameter)] = 0
    if not patch[..., 3].any():
        return None
    return BrushSample(diameter, patch.tobytes())


@dataclass(frozen=True)
class Stroke:
    op: str
    radius: float                             # радиус кисти в долях ширины страницы
    points: tuple[tuple[float, float], ...]   # точки (x, y) в долях страницы
    rgba: tuple[int, int, int, int] | None = None  # только для цветной кисти
    sample: BrushSample | None = None


Retouch = tuple  # tuple[Stroke, ...] — неизменяемый, удобно для отмены и сравнения


def has_auto_clean(strokes):
    return any(s.op == AUTO_CLEAN for s in strokes)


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


def _sample_pixels(stroke, area, mask, box, page_px):
    """Узор привязан к началу мазка на странице, даже если его обрезала новая рамка."""
    W, H = page_px
    width = max(1, round(2 * stroke.radius * W))
    tile = stroke.sample.image(width, repeat=len(stroke.points) > 1)
    x, y = stroke.points[0]
    left = floor(x * W) - box[0] - area[1].start - width // 2
    top = floor(y * H) - box[1] - area[0].start - width // 2
    ys, xs = np.nonzero(mask)
    return (ys, xs), tile[(ys - top) % width, (xs - left) % width]


def rasterize(strokes, box: tuple[int, int, int, int], page_px: tuple[int, int]) -> np.ndarray:
    """Последняя операция в каждой точке. Для смешивания цветов нужен весь список мазков."""
    x0, y0, x1, y1 = box
    lab = np.zeros((max(1, y1 - y0), max(1, x1 - x0)), np.uint8)
    for stroke in strokes:
        if stroke.op in _CODE and stroke.points:
            region = _mask(stroke, box, page_px)
            if region is not None:
                area, mask = region
                if stroke.op == PAINT and stroke.sample is not None:
                    coords, colors = _sample_pixels(stroke, area, mask, box, page_px)
                    mask[coords] = colors[:, 3] > 0
                lab[area][mask] = _CODE[stroke.op]
    return lab


def paper_level(crop_rgb: np.ndarray, block: int = PAPER_BLOCK):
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


def sample_original(crop, mode, x, y, diameter):
    """Запасной источник для пустого круга при включённом показе скана."""
    # Два блока вокруг нужны для оценки бумаги. Не готовим слой возврата
    # всей страницы ради одного щелчка. Берём реальные цвета исходника.
    pad = diameter // 2 + 2 * PAPER_BLOCK
    left, top = max(0, x - pad), max(0, y - pad)
    window = crop[top:y + pad + 1, left:x + pad + 1]
    original = restore_layer(window, mode, keep_colors=True)
    return sample_ink(original, x - left, y - top, diameter)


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

    @cached_property
    def refined(self):
        drop = refine_ink(self.auto, self.crop, self.mode)
        if not drop.any():
            return self.auto
        out = self.auto.copy()
        out[drop] = 0
        return out

    def reclean(self, strokes, progress):
        """Один шаг истории. Повторный запуск без новых правок не накапливает потери."""
        progress(0, 2)
        updated = tuple(s for s in strokes if s.op != AUTO_CLEAN) + (Stroke(AUTO_CLEAN, 0, ()),)
        _ = self.refined
        progress(1, 2)
        result = self.render(updated)
        progress(2, 2)
        return updated, result

    def _erase(self, part, area, mask, stroke):
        part[mask] = 0

    def _paint(self, part, area, mask, stroke, restore_from=None):
        if stroke.op == ERASE:
            self._erase(part, area, mask, stroke)
        elif stroke.op in (RESTORE, RESTORE_CLEAN):
            source = self.restored if restore_from is None else restore_from
            part[mask] = source[area][mask]
            if stroke.op == RESTORE_CLEAN:
                part[mask & yellow_stains(self.crop[area])] = 0
        elif stroke.op == PAINT and (stroke.sample is not None or stroke.rgba is not None):
            if stroke.sample is None and stroke.rgba[3] == 255:
                part[mask] = stroke.rgba
                return
            # Обычное наложение source-over, один раз на пиксель за весь мазок.
            if stroke.sample is not None:
                coords, colors = _sample_pixels(stroke, area, mask, self.box, self.page_px)
                ink = Image.fromarray(colors[None, ...])
            else:
                coords = mask
                ink = Image.new("RGBA", (np.count_nonzero(mask), 1), stroke.rgba)
            pixels = Image.fromarray(part[coords][None, ...])
            part[coords] = np.asarray(Image.alpha_composite(pixels, ink))[0]

    def render(self, strokes, base=None):
        # Повторный проход — граница в истории. Более ранний возврат снова
        # фильтруем, более поздний может вернуть даже удалённую букву. Ластик
        # и кисть (включая полупрозрачные образцы) воспроизводим как обычно.
        last = -1
        if self.mode != "none" and base is None:
            last = max((i for i, s in enumerate(strokes) if s.op == AUTO_CLEAN), default=-1)
        if base is None:
            base = self.refined if last >= 0 else self.auto
        out = base.copy()
        for i, stroke in enumerate(strokes):
            if not stroke.points:
                continue
            region = _mask(stroke, self.box, self.page_px)
            if region is None:
                continue
            area, mask = region
            self._paint(out[area], area, mask, stroke, restore_from=base if i < last else None)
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
