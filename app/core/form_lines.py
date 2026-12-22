"""Линии печатного бланка на маске тёмных чернил, в том числе на повёрнутых сканах."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True, eq=False)
class _Rule:
    start: int
    end: int
    slope: float
    intercept: float
    radius: int
    short: bool
    needs_grid: bool


def _periodic(xs):
    """Редкий пунктир и точки распознаём по шагу, а не по плотности заливки."""
    edges = np.flatnonzero(np.diff(xs) > 2)
    if len(edges) < 5:
        return False
    centers = (xs[np.r_[0, edges + 1]] + xs[np.r_[edges, -1]]) / 2
    periods = np.diff(centers)
    step = np.median(periods)
    return (np.abs(periods - step) <= max(1.5, .12 * step)).mean() >= .65


def _runs(mask):
    edges = np.diff(np.pad(mask.astype(np.int8), (1, 1)))
    return zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1))


def _crossings(core, y, x, radius, band, short, joins):
    """На пересечении с ручкой соединяем вход и выход штриха через полосу линии."""
    h = len(core)
    top, bottom = y - radius - 1, y + radius + 1
    above = core[top.clip(0, h - 1), x] & (top >= 0)
    below = core[bottom.clip(0, h - 1), x] & (bottom < h)
    # Перпендикулярную сторону ячейки не считаем продолжением ручки.
    for at, other_radius in joins:
        distance = np.abs(x - at)
        inside = distance <= other_radius - .5
        for side in (above, below):
            if not side[(distance > other_radius) & (distance < other_radius + 3)].any():
                side[inside] = False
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
    # Галочка касается рамки, а основание цифры — пунктира. У такого
    # штриха нет выхода с другой стороны, продолжаем его до края линовки.
    if joins or core[y.clip(0, h - 1), x].mean() < .85:
        kernel = np.ones(min(len(x), 8 * radius + 1), bool)
        if joins and radius > max(r for _, r in joins):
            # Дуга может идти вдоль тонкой стойки и слиться с ней. Если к
            # утолщению подходят штрихи с одной стороны, сохраняем и середину.
            for side in (above, below):
                hits = np.flatnonzero(side & band.any(axis=0))
                if len(hits) >= 4 and hits[-1] - hits[0] > 4 * radius:
                    band[:, hits[0]:hits[-1] + 1] = False
        for side, opposite in ((above, below), (below, above)):
            # На тёмном фото вдоль значительной части линии бывает сплошной
            # ореол. Не восстанавливаем его как односторонний штрих ручки.
            if side.any() and (joins or side.mean() < .4):
                band[:, side & ~np.convolve(opposite, kernel, 'same')] = False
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


def _rules(core, vertical, *, slopes=(0, -.04, .04, -.08, .08, -.12, .12), gap=22):
    """Ищем соосные узкие отрезки одинаковой толщины. Наклон уточняем по их серединам."""
    w = core.shape[1]
    # У букв тоже есть прямые стойки. Вертикальный разделитель проходит через большую часть рамки.
    min_len = max(40, int(.58 * w)) if vertical else max(30, min(55, w // 12))
    # Короткую сторону ячейки проверим отдельно по обеим точкам примыкания.
    candidate_len = 24
    if w < candidate_len:
        return
    edges = np.diff(np.pad(core.T.astype(np.int8), ((0, 0), (1, 1))), axis=1)
    x, start = np.nonzero(edges == 1)
    widths = np.nonzero(edges == -1)[1] - start
    thin = widths <= 16
    if thin.sum() < candidate_len // 3:
        return
    x, widths = x[thin], widths[thin]
    center = start[thin] + (widths - 1) / 2
    claimed = np.zeros(len(x), bool)
    pending = []
    # Грубые углы и две сдвинутые сетки, чтобы линия не разрывалась на краю корзины.
    for slope in slopes:
        for offset in (0, 2):
            bins = np.floor((center - slope * x + offset) / 4).astype(np.int32)
            order = np.argsort(bins, kind="stable")
            breaks = (np.diff(bins[order]) != 0) | (np.diff(x[order]) > gap)
            cuts = np.r_[0, np.flatnonzero(breaks) + 1, len(x)]
            lengths = np.diff(cuts)
            spans = x[order[cuts[1:] - 1]] - x[order[cuts[:-1]]] + 1
            # Отсечь короткие группы до оценки медианы и наклона. У стороны
            # ячейки должны быть видны хотя бы 50% пикселей минимальной длины.
            possible = (lengths >= candidate_len // 3) & (spans >= candidate_len)
            possible &= (spans >= min_len) | (lengths >= .5 * candidate_len)
            for k in np.flatnonzero(possible):
                group = order[cuts[k]:cuts[k + 1]]
                if claimed[group].all():
                    continue
                xx, yy = x[group], center[group]
                thick = np.median(widths[group])
                # На пересечении полоса толще. Оцениваем ось только по неперекрытым местам.
                good = np.abs(widths[group] - thick) <= max(1, thick * .3)
                if good.sum() < candidate_len // 3:
                    continue
                xx, yy = xx[good], yy[good]
                dx = xx - xx.mean()
                m = np.dot(dx, yy) / max(np.dot(dx, dx), 1)
                b = np.median(yy - m * xx)
                aligned = np.abs(yy - m * xx - b) <= .8
                if abs(m) > .126 or aligned.sum() < .80 * len(xx):
                    continue
                xs = xx[aligned]
                span = xs[-1] - xs[0] + 1
                if span < max(candidate_len, 6 * thick):
                    continue
                if thick > 6 and widths[group][good].std() > .55:
                    continue
                # Для пунктирной линии нужны хотя бы три штриха.
                partial = False
                if len(xs) < .72 * span:
                    runs = np.diff(np.r_[0, np.flatnonzero(np.diff(xs) > 2) + 1, len(xs)])
                    partial = len(runs) < 3
                    if len(xs) < .35 * span or np.median(runs) < max(3, .65 * thick):
                        if not (_periodic(xs) or _periodic(x[group])):
                            continue
                radius = int(np.ceil(thick / 2)) + 1
                left, right = xs[0], xs[-1]
                if abs(m - slope) < .028 and len(xs) > .5 * span:
                    # Под штрихом печатная линия толще, но её ось по-прежнему непрерывна.
                    line = np.arange(w)
                    yy = np.rint(m * line + b).astype(int).clip(0, len(core) - 1)
                    gaps = line[~core[yy, line]]
                    left = min(left, gaps[gaps < left].max(initial=-1) + 1)
                    right = max(right, gaps[gaps > right].min(initial=w) - 1)
                short = right - left < min(160, max(w * .32, 90))
                needs_grid = partial or span < max(min_len, 12 * thick) or (short and (
                    abs(m - slope) > .028 or xs[0] - left > 4 or right - xs[-1] > 4 or
                    any(_continues(core, i, m, b, radius) for i in (xs[0], xs[-1]))))
                if needs_grid and (len(xs) < .5 * span or abs(m - slope) > .028):
                    continue
                extension = w if span > w * .4 else 36
                rule = _Rule(max(left, xs[0] - extension), min(right, xs[-1] + extension),
                             m, b, radius, short, needs_grid)
                if needs_grid:
                    pending.append((rule, group))
                else:
                    claimed[group] = True
                    yield rule
    # Не разбивать длинный разделитель на фрагменты из соседних угловых корзин.
    for rule, group in sorted(pending, key=lambda pair: pair[0].start - pair[0].end):
        if not claimed[group].all():
            claimed[group] = True
            yield rule


def _junctions(horizontal, vertical):
    """Углы и Т-образные стыки печатных линий. Одиночный крест не образует ячейку."""
    neighbors = {r: [] for r in horizontal + vertical}
    for h in horizontal:
        for v in vertical:
            if abs(h.slope + v.slope) > .044 or abs(h.radius - v.radius) > 1:
                continue
            x = (v.intercept + h.intercept * v.slope) / (1 - h.slope * v.slope)
            y = h.intercept + h.slope * x
            pad = max(h.radius, v.radius) + 4
            if h.start - pad <= x <= h.end + pad and v.start - pad <= y <= v.end + pad:
                neighbors[h].append((x, v))
                neighbors[v].append((y, h))
    # Оба конца короткой линии должны упираться в подтверждённые стороны ячеек.
    while True:
        incomplete = []
        for r, hits in neighbors.items():
            # Край, закрытый галочкой, может продолжиться за рамкой. Предел
            # в 30% не даёт одному пересечению подтвердить сразу оба конца.
            tolerance = min(3 * (r.radius + 1), .3 * (r.end - r.start))
            if r.needs_grid and not all(any(other in neighbors and abs(at - edge) <= tolerance
                                            for at, other in hits) for edge in (r.start, r.end)):
                incomplete.append(r)
        if not incomplete:
            break
        for r in incomplete:
            del neighbors[r]
    return {r: [(at, other.radius) for at, other in hits if other in neighbors]
            for r, hits in neighbors.items()}


def _bends(rule, rules, core):
    """Почти прямой росчерк разбивается на перекрывающиеся отрезки с разным наклоном."""
    for other in rules:
        if abs(rule.slope - other.slope) <= .015:
            continue
        left = max(rule.start, other.start)
        right = min(rule.end, other.end)
        if right - left < 28:
            continue
        mid = (left + right) / 2
        if abs((other.slope - rule.slope) * mid + other.intercept - rule.intercept) < rule.radius:
            x = np.arange(rule.start, rule.end + 1)
            y = np.rint(rule.slope * x + rule.intercept).astype(int).clip(0, len(core) - 1)
            return core[y, x].mean() > .7
    return False


def _grid_columns(rules, junctions):
    """Вертикали с двумя и более ячейками, без повторов из соседних угловых корзин."""
    columns = []
    for rule in sorted(rules, key=lambda r: r.start - r.end):
        ys = []
        for y, _ in sorted(junctions[rule]):
            if not ys or y - ys[-1] > 3:
                ys.append(float(y))
        if len(ys) < 3:
            continue
        mid = (ys[0] + ys[-1]) / 2
        if any(other.start <= mid <= other.end and
               abs((other.slope - rule.slope) * mid + other.intercept - rule.intercept) <= 3
               for other, _ in columns):
            continue
        columns.append((rule, ys))
    return sorted(columns, key=lambda col: col[0].intercept)


def _covered_dashes(neutral, protected, rules):
    """Пересчитать пунктир по серым штрихам, когда цветная ручка перекрыла его ось."""
    # Оценка наклона по бланку не разбивает длинный пунктир между угловыми корзинами.
    angle = np.median([r.slope for r in rules])
    for r in _rules(neutral, False, slopes=(angle,), gap=50):
        if r.short or r.needs_grid:
            continue
        x = np.arange(r.start, r.end + 1)
        y = np.rint(r.slope * x + r.intercept).astype(int).clip(0, len(neutral) - 1)
        ink = neutral[y, x]
        # Чернила могут касаться края полосы и не задевать саму ось.
        rows = (y + np.arange(-r.radius, r.radius + 1)[:, None]).clip(0, len(neutral) - 1)
        color = protected[rows, x].any(axis=0)
        if not color.any() or ink.mean() > .75:
            continue
        # Длинная запись разрывает отдельные штрихи. При большом перекрытии
        # достаточно нескольких фрагментов уже подтверждённой толщины и наклона.
        covered = len(x) > .4 * neutral.shape[1] and color.mean() > .15
        # Отдельные штрихи под надписью распадаются на несколько частей.
        # Проверяем шаг также на открытых участках до и после цветных букв.
        visible = any(_periodic(x[left:right][ink[left:right]])
                      for left, right in _runs(~color) if right - left >= 24)
        if visible or _periodic(x[ink]) or (covered and sum(1 for _ in _runs(ink)) >= 6):
            yield r


def strip_form_lines(alpha: np.ndarray, *, protected: np.ndarray | None = None,
                     grid: list[tuple[_Rule, list[float]]] | None = None) -> np.ndarray:
    """Снять линовку, сохранив пересекающие штрихи и цветные чернила.

    Если передан grid, записать туда вертикальные границы таблицы и ординаты их стыков.
    """
    core = alpha > .4
    if not core.any():
        return alpha
    removed = np.zeros_like(core)
    axes = list(_rules(core, False)), list(_rules(core.T, True))
    junctions = _junctions(*axes)
    # В углу рамки обе линии пересекают один штрих. Достаточно опознать
    # его по одной из осей, чтобы вторая не прорезала диагональ крестика.
    restored = np.zeros_like(core) if any(junctions.values()) else None
    for vertical, candidates in enumerate(axes):
        pixels, drop = (core.T, removed.T) if vertical else (core, removed)
        h, w = pixels.shape
        rules = [r for r in candidates if r in junctions]
        if not rules:
            continue
        if vertical and grid is not None:
            grid.extend(_grid_columns(rules, junctions))
        # У росчерка над строкой толщина и наклон часто отличаются от линовки.
        # Выбираем толщину по суммарной длине отрезков, а наклон по самому длинному из них.
        support = {}
        for rule in rules:
            support[rule.radius] = support.get(rule.radius, 0) + rule.end - rule.start
        main = max(rules, key=lambda r: (support[r.radius], r.end - r.start))
        sources = {r: pixels for r in rules}
        if not vertical and protected is not None and protected.any():
            neutral = pixels & ~protected
            sources.update((r, neutral) for r in _covered_dashes(neutral, protected, rules))
        for rule, source in sources.items():
            radius = rule.radius
            joins = junctions.get(rule, [])
            if not joins and _bends(rule, rules, source):
                continue
            if not vertical and not joins and rule.end - rule.start < .6 * w and main.end - main.start > .18 * w:
                if radius > main.radius or abs(rule.slope - main.slope) > .015:
                    continue
            # Диагональ крестика выходит за углы ячейки. Ищем её за пределами рамки.
            pad = radius * 4 if joins else 2
            x = np.arange(max(0, rule.start - pad), min(w, rule.end + pad + 1))
            y = np.rint(rule.slope * x + rule.intercept).astype(int)
            rows = y + np.arange(-radius, radius + 1)[:, None]
            band = (rows >= 0) & (rows < h)
            band &= (x >= rule.start - 2) & (x <= rule.end + 2)
            if joins:
                original = band.copy()
            _crossings(source, y, x, radius, band, rule.short and not joins, joins)
            if joins:
                keep = restored.T if vertical else restored
                crossing = original & ~band
                keep[rows[crossing], x[np.nonzero(crossing)[1]]] = True
            drop[rows[band], x[np.nonzero(band)[1]]] = True
    if restored is not None:
        removed &= ~restored
    if protected is not None:
        removed &= ~protected
    return alpha * ~removed
