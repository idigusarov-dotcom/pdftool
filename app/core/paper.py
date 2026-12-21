"""Подбор местного цвета бумаги под ластиком при правке страницы."""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter


def _samples(length: int) -> np.ndarray:
    # До 7 отсчётов на ячейку, равномерно по её ширине. Даже на большом
    # скане считаем статистику на сетке не более 128 × 128 ячеек.
    cells = min(128, max(1, length // 12))
    count = min(7, length // cells)
    centers = (np.arange(cells * count) + .5) * length / (cells * count)
    return centers.astype(int).reshape(cells, count)


def _interpolate(colors, valid):
    """Заполнить пробелы между чистыми участками и целиком закрашенные строки."""
    # Поперёк линии цвет точнее, чем вдоль неё. Сравниваем расстояния
    # до чистых пикселей с двух сторон по горизонтали и по вертикали.
    span = np.where(valid, 0., np.inf)
    for axis in (0, 1, 0):
        grid, known = colors.swapaxes(0, axis), valid.swapaxes(0, axis)
        distance = span.swapaxes(0, axis)
        for i in np.flatnonzero(~known.all(axis=1)):
            keep = np.flatnonzero(known[i])
            if not keep.size:
                continue
            missing = np.flatnonzero(~known[i])
            idx = np.searchsorted(keep, missing)
            gap = keep[idx.clip(max=len(keep)-1)] - keep[(idx-1).clip(min=0)]
            gap[gap == 0] = max(valid.shape) + 1  # чистый участок только с одной стороны
            use = gap < distance[i, missing]
            missing = missing[use]
            distance[i, missing] = gap[use]
            for channel in grid[i].T:
                channel[missing] = np.interp(missing, keep, channel[keep])
        if axis == 1:  # на пересечениях могут остаться полностью закрытые столбцы и строки
            valid = np.isfinite(span)


def _grid(rgb):
    h, w = rgb.shape[:2]
    ys, xs = _samples(h), _samples(w)
    values = rgb[ys[:, None, :, None], xs[None, :, None, :]].reshape(len(ys), len(xs), -1, 3)
    # Печать темнее бумаги. Усредняем только близкие к светлому уровню
    # пиксели, чтобы не переносить в заливку шум и цвет тёмных штрихов.
    # Учитываем и самый тёмный канал: светло-синий маркер на сером
    # листе может иметь такую же среднюю яркость, как и сама бумага.
    light = (values.sum(axis=-1, dtype=np.int16) // 3 + values.min(axis=-1)) // 2
    k = int(light.shape[-1] * .85)
    anchor = np.partition(light, k, axis=-1)[..., k]
    clean = np.abs(light - anchor[..., None]) <= 10
    colors = np.einsum("ijk,ijkl->ijl", clean, values, dtype=np.uint16)
    colors = colors / clean.sum(axis=-1, keepdims=True)

    # Широкая линия может занять несколько ячеек целиком. Исключаем
    # резкие провалы яркости рядом с бумагой и тёмную сердцевину линии.
    level = (colors.mean(axis=-1) + colors.min(axis=-1)) / 2
    peak = np.asarray(Image.fromarray(level.astype(np.uint8)).filter(ImageFilter.MaxFilter(5)))
    valid = (level >= peak - 24.) & (level >= .65 * np.percentile(level, 96))
    # Отличаем цветные маркеры от плавного изменения освещения.
    tint = colors - colors.mean(axis=-1, keepdims=True)
    paper_tint = np.median(tint[valid], axis=0)
    valid &= np.max(np.abs(tint - paper_tint), axis=2) < 45
    _interpolate(colors, valid)
    return colors.round().astype(np.uint8)


class PaperMap:
    """Сетка оттенков листа. На каждом движении растягиваем только участок мазка."""

    def __init__(self, rgb):
        self.height, self.width = rgb.shape[:2]
        self.grid = Image.fromarray(_grid(rgb))

    def region(self, x, y, w, h):
        box = (x * self.grid.width / self.width, y * self.grid.height / self.height,
               (x + w) * self.grid.width / self.width, (y + h) * self.grid.height / self.height)
        return np.asarray(self.grid.resize((w, h), Image.Resampling.BILINEAR, box=box))
