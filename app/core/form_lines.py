"""Линии печатного бланка на маске тёмных чернил, в том числе на повёрнутых сканах."""
from __future__ import annotations

import numpy as np


def _runs(mask):
    edges = np.diff(np.pad(mask.astype(np.int8), (1, 1)))
    return zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1))


def _crossings(core, y, x, radius, band, short):
    """На пересечении с ручкой соединяем вход и выход штриха через полосу линии."""
    h = len(core)
    top, bottom = y - radius - 1, y + radius + 1
    above = core[top.clip(0, h - 1), x] & (top >= 0)
    below = core[bottom.clip(0, h - 1), x] & (bottom < h)
    # Основания нескольких цифр на одной высоте похожи на пунктир. В отличие
    # от настоящей линии к ним с одной стороны примыкают многочисленные штрихи.
    if not above.any() or not below.any():
        attachments = above | below
        if (attachments.mean() > .15 and core[y.clip(0, h - 1), x].mean() < .9
                and sum(1 for _ in _runs(attachments)) >= 4):
            band[:] = False
            return
    if short and (above.any() or below.any()):
        # У перекладины Т и основания цифры продолжение только с одной стороны.
        if not (core[(top - 4).clip(0, h - 1), x].any() and core[(bottom + 4).clip(0, h - 1), x].any()):
            band[:] = False
            return
    band[:radius - 1, above] = False
    band[-radius + 1:, below] = False
    if not above.any() or not below.any():
        return
    steps = np.arange(1, 2 * radius + 2) / (2 * radius + 2)
    exits = list(_runs(below))
    for a, b in _runs(above):
        # Продолжение должно быть рядом, иначе соседние буквы «склеятся» по линии.
        c, d = min(exits, key=lambda pair: abs((pair[0] + pair[1]) - (a + b)))
        gap = min(4 * (radius + 1), max(2 * radius, b - a + d - c))
        if max(c - b, a - d) > gap or abs((d - c) - (b - a)) > 5 * radius:
            continue
        left = np.rint(a + steps * (c - a)).astype(int)
        right = np.rint(b + steps * (d - b)).astype(int)
        for row, start, end in zip(band, left, right):
            row[start:end] = False


def _continues(core, x, m, b, radius):
    # Дуга или перекладина буквы переходит в другой штрих рядом с концом отрезка.
    y = int(round(m * x + b))
    xx = slice(max(0, x - 11), x + 12)
    return (core[max(0, y - radius - 4):max(0, y - radius), xx].sum() >= 3 or
            core[y + radius + 1:y + radius + 5, xx].sum() >= 3)


def _rules(core, vertical):
    """Ищем соосные узкие отрезки одинаковой толщины. Наклон уточняем по их серединам."""
    w = core.shape[1]
    # У букв тоже есть прямые стойки. Вертикальный разделитель проходит через большую часть рамки.
    min_len = max(40, int(.58 * w)) if vertical else max(30, min(55, w // 12))
    if w < min_len:
        return
    edges = np.diff(np.pad(core.T.astype(np.int8), ((0, 0), (1, 1))), axis=1)
    x, start = np.nonzero(edges == 1)
    widths = np.nonzero(edges == -1)[1] - start
    thin = widths <= 16
    if thin.sum() < min_len // 3:
        return
    x, widths = x[thin], widths[thin]
    center = start[thin] + (widths - 1) / 2
    claimed = np.zeros(len(x), bool)
    # Грубые углы и две сдвинутые сетки, чтобы линия не разрывалась на краю корзины.
    for slope in (0, -.04, .04, -.08, .08):
        for offset in (0, 2):
            bins = np.floor((center - slope * x + offset) / 4).astype(np.int32)
            order = np.argsort(bins, kind="stable")
            breaks = (np.diff(bins[order]) != 0) | (np.diff(x[order]) > 18)
            cuts = np.r_[0, np.flatnonzero(breaks) + 1, len(x)]
            for k in np.flatnonzero(np.diff(cuts) >= min_len // 3):
                group = order[cuts[k]:cuts[k + 1]]
                if x[group[-1]] - x[group[0]] + 1 < min_len or claimed[group].all():
                    continue
                xx, yy = x[group], center[group]
                thick = np.median(widths[group])
                # На пересечении полоса толще. Оцениваем ось только по неперекрытым местам.
                good = np.abs(widths[group] - thick) <= max(1, thick * .3)
                if good.sum() < min_len // 3:
                    continue
                xx, yy = xx[good], yy[good]
                dx = xx - xx.mean()
                m = np.dot(dx, yy) / max(np.dot(dx, dx), 1)
                b = np.median(yy - m * xx)
                aligned = np.abs(yy - m * xx - b) <= .8
                if abs(m) > .10 or aligned.sum() < .80 * len(xx):
                    continue
                xs = xx[aligned]
                span = xs[-1] - xs[0] + 1
                if span < max(min_len, 12 * thick) or len(xs) < .35 * span:
                    continue
                if thick > 6 and widths[group][good].std() > .55:
                    continue
                # Для пунктирной линии нужны хотя бы три штриха.
                if len(xs) < .72 * span:
                    runs = np.diff(np.r_[0, np.flatnonzero(np.diff(xs) > 2) + 1, len(xs)])
                    if len(runs) < 3 or np.median(runs) < max(3, .65 * thick):
                        continue
                radius = int(np.ceil(thick / 2)) + 1
                left, right = xs[0], xs[-1]
                if not vertical and abs(m - slope) < .028 and len(xs) > .6 * span:
                    # Под штрихом печатная линия толще, но её ось по-прежнему непрерывна.
                    line = np.arange(w)
                    yy = np.rint(m * line + b).astype(int).clip(0, len(core) - 1)
                    gaps = line[~core[yy, line]]
                    left = min(left, gaps[gaps < left].max(initial=-1) + 1)
                    right = max(right, gaps[gaps > right].min(initial=w) - 1)
                short = right - left < min(160, max(w * .32, 90))
                if short and (abs(m - slope) > .028 or xs[0] - left > 4 or right - xs[-1] > 4 or
                              any(_continues(core, i, m, b, radius) for i in (xs[0], xs[-1]))):
                    continue
                claimed[group] = True
                extension = w if span > w * .4 else 36
                yield max(left, xs[0] - extension), min(right, xs[-1] + extension), m, b, radius, short


def strip_form_lines(alpha: np.ndarray, *, protected: np.ndarray | None = None) -> np.ndarray:
    """Снять линии бланка вместе с ореолом, сохранив пересекающие штрихи и цветные чернила."""
    core = alpha > .4
    if not core.any():
        return alpha
    removed = np.zeros_like(core)
    for vertical in (False, True):
        pixels, drop = (core.T, removed.T) if vertical else (core, removed)
        h, w = pixels.shape
        rules = list(_rules(pixels, vertical))
        if not rules:
            continue
        # У росчерка над строкой толщина и наклон часто отличаются от линовки.
        # Выбираем толщину по суммарной длине отрезков, а наклон по самому длинному из них.
        support = {}
        for start, end, _, _, radius, _ in rules:
            support[radius] = support.get(radius, 0) + end - start
        left, right, angle, _, main_radius, _ = max(rules, key=lambda r: (support[r[4]], r[1] - r[0]))
        for start, end, slope, intercept, radius, short in rules:
            if not vertical and end - start < .6 * w and right - left > .18 * w:
                if radius > main_radius or abs(slope - angle) > .015:
                    continue
            x = np.arange(max(0, start - 2), min(w, end + 3))
            y = np.rint(slope * x + intercept).astype(int)
            rows = y + np.arange(-radius, radius + 1)[:, None]
            band = (rows >= 0) & (rows < h)
            _crossings(pixels, y, x, radius, band, short)
            drop[rows[band], x[np.nonzero(band)[1]]] = True
    if protected is not None:
        removed &= ~protected
    return alpha * ~removed
