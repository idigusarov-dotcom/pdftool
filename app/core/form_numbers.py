"""Нумерация в узком столбце таблицы под печатным знаком №."""
from __future__ import annotations

import numpy as np


def _number_sign(glyph):
    """Две стойки N и маленький верхний знак справа от них."""
    h, w = glyph.shape
    if h < 8 or not 1.05 * h <= w <= 1.85 * h:
        return False
    stems = np.flatnonzero(glyph.sum(0) >= .78 * h)
    if not (np.any(stems < .2 * w) and np.any((stems > .32 * w) & (stems < .67 * w))):
        return False
    right = glyph[:, round(.7 * w):]
    return right[:h//2].mean() > .2 and not right[round(.8 * h):].any()


def strip_row_numbers(alpha, with_text, protected, grid):
    """Ищем № и короткие печатные номера на уровне подписей соседних ячеек.
    Отдельную цифру в поле ввода или рукописный номер в сетке не считаем нумерацией."""
    if len(grid) < 2:
        return alpha
    left, rows = grid[0]
    right, _ = grid[1]
    if abs(right.slope - left.slope) > .02:
        return alpha
    header = None
    for top, bottom in zip(rows, rows[1:]):
        mid = (top + bottom) / 2
        x0 = max(0, round(left.slope * mid + left.intercept + left.radius + 1))
        x1 = round(right.slope * mid + right.intercept - right.radius)
        if not 10 <= x1 - x0 <= 3 * (bottom - top):
            continue
        y0, y1 = max(0, round(top) + 3), round(bottom) - 2
        cell = alpha[y0:y1, x0:x1] > .45
        ys, xs = np.nonzero(cell)
        if not len(xs) or protected[y0:y1, x0:x1].any():
            continue
        t, b = int(ys.min()), int(ys.max()) + 1
        l, r = int(xs.min()), int(xs.max()) + 1
        h, w = b - t, r - l
        if h < 6 or h > .75 * (bottom - top) or w > .86 * (x1 - x0):
            continue
        if header is None:
            if not _number_sign(cell[t:b, l:r]):
                return alpha
            header = h
        elif not (.75 * header <= h <= 1.35 * header and .2 * h <= w < 1.8 * h):
            continue
        # Нужна распознанная печатная строка справа. Считаем только её
        # штрихи, без сетки и случайных точек от отсканированных границ.
        area = np.s_[y0 + t:y0 + b, x1:x1 + 16 * h]
        printed = (with_text[area] > .45) & (alpha[area] == 0)
        if printed.any(0).sum() < 1.5 * h:
            continue
        alpha[max(0, y0+t-2):y0+b+2, max(0, x0+l-2):x0+r+2] = 0
    return alpha
