"""Поиск строк печатного бланка на скане без распознавания содержимого."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter


@dataclass
class _Glyph:
    x: int
    y: int
    w: int
    h: int
    density: float
    upright: float
    edge: float
    joined: bool = False

    @property
    def middle(self):
        return self.y + self.h * .5


def _rows(glyphs):
    """Соседние буквы вдоль строки. При небольшом наклоне важен местный перепад высот."""
    rows = []
    for glyph in sorted(glyphs, key=lambda g: g.x):
        active = []
        for row in rows:
            last = row[-1]
            # Уже пройденные строки больше не сравниваем со всеми буквами страницы.
            if glyph.x - last.x - last.w > 4 * last.h:
                yield row
            else:
                active.append(row)
        rows = active
        for row in reversed(rows):
            last = row[-1]
            gap = glyph.x - last.x - last.w
            if gap > 2 * max(last.h, glyph.h):
                continue
            if (abs(last.middle - glyph.middle) <= .35 * min(last.h, glyph.h) + 1
                    and max(last.h, glyph.h) <= 2 * min(last.h, glyph.h)):
                row.append(glyph)
                break
        else:
            rows.append([glyph])
    yield from rows


def _joined_word(ys, xs, w, h):
    """Слипшееся слово. В нём повторяются прямые стойки одной высоты на одной строке."""
    # Учитываем только столбцы, которые заполнены целиком. Изогнутая дуга
    # той же высоты не должна восприниматься как стойка буквы.
    top = np.full(w, h)
    bottom = np.zeros(w, int)
    np.minimum.at(top, xs, ys)
    np.maximum.at(bottom, xs, ys)
    height = bottom - top + 1
    counts = np.bincount(xs)
    solid = (height >= max(5, .55 * h)) & (height == counts)
    if solid.sum() < 4:
        return False
    baseline = np.bincount(bottom[solid]).argmax()
    summit = np.bincount(top[solid]).argmax()
    stems = np.flatnonzero(solid & (abs(bottom - baseline) <= 1) & (abs(top - summit) <= 1))
    edges = np.abs(np.diff(counts, prepend=0, append=0))
    return (np.count_nonzero(np.diff(stems) > 1) >= 3
            and np.count_nonzero(np.maximum(edges[stems], edges[stems + 1]) >= .55 * height[stems]) >= 2)


def _is_print(row, marks):
    if any(g.joined for g in row):
        return True
    # Инициалы и короткие подписи полей. Даже когда «М» в «М.П.» слита с
    # росчерком, остаются две точки и заглавная буква на общей базовой линии.
    if len(row) >= 4 and all(g.w <= .35 * g.h for g in (row[0], row[-1])):
        row = row[1:-1]  # парные скобки
    # У печатной строки несколько почти вертикальных стоек. Ровно написанная
    # ручкой дата тоже выровнена по строке, но её штрихи наклонны или изогнуты.
    stems = sum(g.upright >= .88 for g in row)
    density = np.median([g.density for g in row]) if len(row) >= 3 else 0
    if len(row) >= 3 and max(g.edge for g in row) < .62 and density > .47:
        return False
    if len(row) >= 4 and stems >= 1 and density >= .30:
        # У «Сдал» заглавная выше, а у «д» часть под строкой. Вместо медианы
        # двух разных высот проверяем совпадение верхнего и нижнего краёв.
        tops = np.array([g.y for g in row])
        bases = tops + [g.h for g in row]
        rigid = sum(g.edge >= .73 for g in row)
        gaps = [b.x - a.x - a.w for a, b in zip(row, row[1:])]
        if (rigid >= 2 and stems >= .22 * len(row) and np.median([g.upright for g in row]) >= .72
                and max(gaps) < max(g.h for g in row) and np.median(gaps) < .4 * np.median(bases - tops)
                and np.count_nonzero(abs(tops - np.median(tops)) <= 1) >= .75 * len(row)
                and np.count_nonzero(abs(bases - np.median(bases)) <= 1) >= .75 * len(row)):
            return True
    # При наклонном скане стойки антиквы и курсива чуть короче.
    # Проверяем сохранность местной базовой линии по соседним буквам.
    if len(row) >= 5 and .33 <= density <= .46 and stems and min(g.h for g in row) >= 12:
        upright = sum(g.upright >= .82 for g in row)
        aligned = sum(abs(a.y + a.h - b.y - b.h) <= 1.5 + .05 * abs(a.x - b.x)
                      for a, b in zip(row, row[1:]))
        if upright >= .4 * len(row) and aligned >= .75 * (len(row) - 1):
            return True
    if 3 * stems < len(row) or (3 * stems == len(row) and np.median([g.upright for g in row]) < .8):
        return False
    if len(row) <= 2:
        def dots(g):
            baseline = g.y + g.h
            radius = int(.2 * g.h)
            return [m for y in range(baseline - radius, baseline + radius + 1)
                    for m in marks.get(y, ())
                    if max(m.w, m.h) <= .4 * g.h and min(m.w, m.h) >= .08 * g.h]
        if not all(any(-.10 * g.h <= m.x - g.x - g.w < .55 * g.h for m in dots(g)) for g in row):
            return False
        g = row[0]
        if len(row) == 2:
            return all(letter.upright >= .84 for letter in row)
        return any(0 <= g.x - m.x - m.w < .55 * g.h for m in dots(g))

    # Печатные буквы сходны по высоте и густоте, стоят на общей базовой линии.
    # Не сравниваем с самым высоким росчерком: в рамке может быть только бланк.
    h = float(np.median([g.h for g in row]))
    if density < .34:
        return False
    if len(row) <= 4 and max(b.x - a.x - a.w for a, b in zip(row, row[1:])) > 1.3 * h:
        return False
    # Скобки выше букв и выступают за нижнюю границу строки. На размытой
    # фотографии погрешность в 2 пикселя заметна даже у одинаковых букв.
    body = [g for g in row if abs(g.h - h) <= max(2, .15 * h) and g.w >= .25 * h]
    if len(body) < 2 or len(body) < .45 * len(row):
        return False
    tol = 2 if h <= 12 else 1.5
    aligned = sum(abs(a.y + a.h - b.y - b.h) <= tol + .06 * abs(a.x - b.x) for a, b in zip(body, body[1:]))
    return aligned >= .55 * (len(body) - 1)


def _extend(core, drop, g, h, left):
    """С краю строки буквы могут сливаться с ручкой. Ищем их по нижней части строки."""
    edge = g.x if left else g.x + g.w
    y = int(g.middle)
    x0, x1 = (max(0, edge - 5 * h), edge) if left else (edge, edge + 5 * h)
    body = core[y:y + int(.55 * h), x0:x1].any(axis=0)
    if left:
        body = body[::-1]
    cols = np.flatnonzero(body)
    if not len(cols) or cols[0] > .7 * h:
        return
    gaps = np.flatnonzero(np.diff(cols) > .65 * h)
    span = int(cols[gaps[0]] if len(gaps) else cols[-1]) + 3
    if span <= .6 * h or span > 4.6 * h:
        return
    x0, x1 = (max(0, edge - span), edge) if left else (edge, edge + span)
    drop[max(0, y - h // 2):y + h, x0:x1] = True


def _repeated_abbreviations(rows, marks):
    """Одинаковое сокращение с точкой в конце нескольких строк, например «руб.»."""
    # Даже когда у курсива нет вертикальных стоек, от строки к строке
    # повторяются габариты слова, последняя буква и положение точки.
    previous = defaultdict(list)
    for i, row in enumerate(rows):
        if not 2 <= len(row) <= 4:
            continue
        a, b = row[0], row[-1]
        h = b.h
        width = b.x + b.w - a.x
        if not (h >= 8 and 1.2 * h < width < 4 * h and abs(a.h - h) <= 2):
            continue
        if not any(-.1 * h <= m.x - b.x - b.w < .45 * h and .1 * h <= min(m.w, m.h)
                   and max(m.w, m.h) <= .34 * h
                   for y in range(b.y + h - 2, b.y + h + 3) for m in marks.get(y, ())):
            continue
        for x in range(a.x - h // 3, a.x + h // 3 + 1):
            for j in previous.get(x, ()):
                c, d = rows[j][0], rows[j][-1]
                if (abs(h - d.h) <= 2 and abs(b.w - d.w) <= 2 and abs(a.w - c.w) <= 2
                        and abs(width - (d.x + d.w - c.x)) <= 2
                        and 1.5 * h < abs(b.y - d.y) < 10 * h):
                    yield j
                    yield i
        previous[a.x].append(i)


def _print_mask(core):
    from .ink import _components

    letters, marks = [], defaultdict(list)
    for ys, xs in _components(core):
        if len(ys) < 2:
            continue
        x, y = int(xs.min()), int(ys.min())
        w, h = int(xs.max()) - x + 1, int(ys.max()) - y + 1
        if h > 90:
            continue
        if w > 1.8 * h + 1:
            if (h >= 6 and len(ys) >= .4 * w * h
                    and _joined_word(ys - y, xs - x, w, h)):
                letters.append(_Glyph(x, y, w, h, len(ys) / (w * h), 1., 1., joined=True))
            continue
        counts = np.bincount(xs - x)
        edge = np.abs(np.diff(counts, prepend=0, append=0)).max() / h
        g = _Glyph(x, y, w, h, len(ys) / (w * h), counts.max() / h, edge)
        if h >= 5 and g.density >= .21:
            letters.append(g)
        if max(w, h) <= 18:
            marks[y + h].append(g)
    drop = np.zeros_like(core)
    rows = list(_rows(letters))
    repeated = set(_repeated_abbreviations(rows, marks))
    for index, row in enumerate(rows):
        if index not in repeated and not _is_print(row, marks):
            continue
        h = round(float(np.median([g.h for g in row])))
        # Снимаем и точки, скобки, слабые края и короткие обрывы в промежутках.
        # У наклонной строки полоса следует за буквами.
        for i, g in enumerate(row):
            l = row[i-1].x + row[i-1].w if i else g.x - int(.65 * h)
            r = row[i+1].x if i+1 < len(row) else g.x + g.w + int(.65 * h)
            x0, x1 = max(0, min(l, g.x)), max(r, g.x + g.w)
            y0, y1 = max(0, int(g.middle - .88 * h)), int(g.middle + .92 * h + 1)
            drop[y0:y1, x0:x1] = True
        _extend(core, drop, row[0], h, True)
        _extend(core, drop, row[-1], h, False)
    # Скобка, которая примыкает к строке, но выше попавшего в неё росчерка.
    # Не оставляем торчащий край скобки в виде отдельного штриха.
    for g in letters:
        if g.w < .35 * g.h and drop[g.y + g.h // 2, g.x + g.w // 2]:
            drop[max(0, g.y - 2):g.y + g.h + 2, max(0, g.x - 2):g.x + g.w + 2] = True
    return drop


def strip_form_text(alpha, rgb, protected, photo=False, context=None):
    """Разделяем буквы по контрасту исходника, пока их края не слились после усиления альфы."""
    gray = np.asarray(Image.fromarray(rgb).convert("L"))
    dark, paper = np.percentile(gray, (.5, 88))
    contrast = max(45, paper - dark)
    core = (gray < paper - .48 * contrast) & ~protected
    if not core.any():
        return alpha
    # Кусочек буквы на границе рамки сам по себе похож на короткую чёрточку.
    # Распознаём строку целиком. Выровненное фото и невыровненный край могут
    # различаться по яркости, поэтому там работаем в пределах снимка.
    if context is not None and not photo and (
            core[:2].any() or core[-2:].any() or core[:, :2].any() or core[:, -2:].any()):
        padded, region = context
        gray_pad = np.asarray(Image.fromarray(padded).convert("L"))
        expanded = gray_pad < paper - .48 * contrast
        expanded[region] = core
        drop = _print_mask(expanded)[region]
    else:
        drop = _print_mask(core)
    if photo:
        drop |= _print_mask((gray < paper - .32 * contrast) & ~protected)
    # Бледные строки на фоне тёмной ручки не попадают в общую маску.
    # Оцениваем контраст повторно за пределами тёмных штрихов и их каймы.
    if contrast > 70:
        faint = (gray < paper - 24) & ~protected & ~core & ~drop
        if faint.sum() >= 30:
            near = np.asarray(Image.fromarray(core).filter(ImageFilter.MaxFilter(5)))
            faint &= ~near
            if faint.sum() >= 30:
                local = paper - np.percentile(gray[faint], 5)
                faint &= gray < paper - .48 * local
                drop |= _print_mask(faint)
                core |= faint
    if not drop.any():
        return alpha
    # Не обрезаем верхушки и хвосты соседних рукописных букв, попавшие на край полосы.
    outside = core & ~drop
    guard = np.asarray(Image.fromarray(outside.astype(np.uint8)).filter(ImageFilter.MaxFilter(5))) > 0
    return alpha * (~drop | protected | guard)
