"""Выделение подписи (синие чернила) и удаление белого фона у картинок."""
from __future__ import annotations

import io

import numpy as np
from PIL import Image

DEFAULT_INK_RGB = (28, 48, 160)  # единый цвет "шариковой ручки"
BLACK_INK_RGB = (32, 32, 36)     # единый цвет для чёрной ручки / карандаша


def ink_color_for(mode: str):
    """Единый цвет чернил («настоящий цвет» выключен): чёрная ручка остаётся чёрной, а не синей."""
    return BLACK_INK_RGB if mode in ("black", "any") else DEFAULT_INK_RGB


def _rgb_to_hsv_cv(rgb: np.ndarray) -> np.ndarray:
    """HSV в шкале OpenCV (H 0..180, S,V 0..255) без зависимости от cv2."""
    f = rgb.astype(np.float32) / 255.0
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    mx = f.max(-1)
    mn = f.min(-1)
    d = mx - mn
    h = np.zeros_like(mx)
    nz = d > 1e-6
    rm = nz & (mx == r)
    gm = nz & (mx == g) & ~rm
    bm = nz & ~rm & ~gm
    h[rm] = ((g - b)[rm] / d[rm]) % 6
    h[gm] = (b - r)[gm] / d[gm] + 2
    h[bm] = (r - g)[bm] / d[bm] + 4
    h = h * 30.0  # 60 градусов / 2
    s = np.where(mx > 0, d / np.maximum(mx, 1e-6), 0) * 255
    return np.dstack([h, s, mx * 255])


def _paper_ref(rgb: np.ndarray) -> tuple[float, np.ndarray]:
    """Яркость и цвет бумаги (90-й процентиль самого тёмного канала и средний цвет таких пикселей)."""
    x = rgb.astype(np.float32)
    mn = x.min(-1)
    paper_v = float(np.percentile(mn, 90))
    sel = mn >= paper_v - 10
    if int(sel.sum()) < 20:
        sel = mn >= float(np.percentile(mn, 75))
    paper_c = x[sel].mean(0) if sel.any() else x.reshape(-1, 3).mean(0)
    return paper_v, paper_c


def _paper_level(rgb: np.ndarray) -> float:
    return _paper_ref(rgb)[0]


def _vs_paper(rgb: np.ndarray, paper_v: float, paper_c: np.ndarray):
    """Насколько пиксель темнее бумаги и насколько его цвет от неё отличается (бледная ручка на
    жёлтом фоне в min-канале почти как бумага, зато тон другой)."""
    x = rgb.astype(np.float32)
    mn = x.min(-1)
    dark = np.clip((paper_v - 8.0 - mn) / 36.0, 0, 1)
    dist = np.sqrt(((x - paper_c) ** 2).sum(-1))
    chroma = np.clip((dist - 16.0) / 45.0, 0, 1)
    return dark, chroma, mn, x


def blue_ink_alpha(rgb: np.ndarray, sat_min: float = 14, hue_lo: float = 92, hue_hi: float = 145) -> np.ndarray:
    """Маска синих/фиолетовых чернил 0..1 (как в ручной обработке job2).
    Для вырезки с бледной/navy/жёлтой бумагой ink_alpha(mode='blue') берёт расширенный детектор."""
    hsv = _rgb_to_hsv_cv(rgb)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    a = np.clip((S - sat_min) / 40.0, 0, 1) * ((H >= hue_lo) & (H <= hue_hi)) * np.clip((250 - V) / 35.0, 0, 1)
    return a.astype(np.float32)


def _blue_ink_adaptive(rgb: np.ndarray, sat_min: float = 14, hue_lo: float = 88, hue_hi: float = 152,
                   paper_v: float | None = None, paper_c: np.ndarray | None = None) -> np.ndarray:
    """Маска синих/голубых/фиолетовых чернил 0..1. Порог — относительно бумаги, чтобы бледная и
    тёмно-синяя (navy) ручка не пропадали, а желтоватый фон не считался чернилами."""
    from .pen_color import chromatic_support

    hsv = _rgb_to_hsv_cv(rgb)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    if paper_v is None or paper_c is None:
        paper_v, paper_c = _paper_ref(rgb)
    # узкий тон — как в 01ed5db / job2: печатный текст бланка не считаем синей ручкой
    hue_classic = (H >= 92) & (H <= 145)
    sat = np.clip((S - sat_min) / 40.0, 0, 1)
    classic = sat * hue_classic * np.clip((250.0 - V) / 35.0, 0, 1)
    supported = chromatic_support(rgb, paper_c, blue_only=True)
    # Достаточно уверенных штрихов обычной ручки. Сомнительную кайму
    # печатных букв не учитываем ни при выборе режима, ни при вырезании.
    if np.count_nonzero((classic > .3) & supported) >= max(2500, .02 * classic.size):
        return classic * supported
    dark, chroma, mn, x = _vs_paper(rgb, paper_v, paper_c)
    hue = (H >= hue_lo) & (H <= hue_hi)
    sat_dark = np.clip((S - 6.0) / 28.0, 0, 1) * np.clip((paper_v - 24.0 - mn) / 35.0, 0, 1)
    # фото с телефона почти обесцвечивает синюю ручку: берём отклонение «в синюю сторону» от бумаги
    dev = paper_c - x
    blue_dir = (dev[..., 2] < dev[..., 0] - 3) | (dev[..., 2] < dev[..., 1] - 3)
    toward = chroma * blue_dir.astype(np.float32)
    strength = np.maximum(np.maximum(sat, sat_dark), toward)
    pix_blue = x[..., 2] - 0.5 * (x[..., 0] + x[..., 1])
    paper_blue = float(paper_c[2] - 0.5 * (paper_c[0] + paper_c[1]))
    # серая линия бланка на белой бумаге чуть «синее» фона (dblue ~4); у ручки обычно >10
    bluer = pix_blue > paper_blue + 10
    extra = strength * hue * np.maximum(dark, toward) * bluer.astype(np.float32)
    looks_blue = np.maximum(classic, extra) * supported
    # на СИЛЬНО цветной бумаге (жёлтый скан) синяя ручка выглядит коричневой.
    # Включаем этот путь только если фон сам цветной (на кремовой бумаге иначе
    # печатный чёрный текст «синее» желтоватого фона и попадает в подпись).
    p_s = float(_rgb_to_hsv_cv(np.array([[paper_c]], np.uint8))[0, 0, 1])
    if p_s <= 35 or paper_blue >= 0:
        return looks_blue
    from PIL import ImageFilter
    from .form_text import strip_form_text

    printish = (mn < 55) & ((S < 35) | (V < 54))
    near_print = np.asarray(Image.fromarray((printish.astype(np.uint8) * 255)).filter(
        ImageFilter.MaxFilter(5))) > 0
    tinted = bluer.astype(np.float32) * np.maximum(dark, chroma) * (S > 20) * (~near_print)
    # Убираем линии бланка лишь у неоднозначных тёплых оттенков. Синяя
    # горизонтальная черта подписи должна оставаться даже на жёлтой бумаге.
    tinted = _strip_form_lines(tinted)
    return np.maximum(looks_blue, strip_form_text(tinted, rgb, supported & (tinted > .4)))


INK_MODES = {"blue": "синяя", "black": "чёрная", "any": "любая"}
# для «Вырезать и перенести»: ещё цветная печать и «без удаления фона»
FRAGMENT_MODES = {"blue": "синие чернила", "black": "чёрные чернила / карандаш", "color": "цветной штамп",
                  "any": "всё, кроме белого фона", "none": "без удаления фона (как есть)"}


def _remove_long_lines(mask: np.ndarray, min_len: int, *, axes=(1, 0)) -> np.ndarray:
    """Убирает длинные горизонтальные и вертикальные отрезки (линии бланка)."""
    out = mask.copy()
    for axis in axes:
        m = mask if axis == 1 else mask.T
        o = out if axis == 1 else out.T
        # длина серии подряд идущих пикселей вдоль оси
        d = np.diff(np.pad(m.astype(np.int8), ((0, 0), (1, 1))), axis=1)
        for r in range(m.shape[0]):
            starts = np.nonzero(d[r] == 1)[0]
            ends = np.nonzero(d[r] == -1)[0]
            for s0, e0 in zip(starts, ends):
                if e0 - s0 >= min_len:
                    o[r, s0:e0] = False
    return out


def _strip_form_lines(a: np.ndarray, dull: np.ndarray | None = None) -> np.ndarray:
    """Убирает длинные горизонтальные и вертикальные линии бланка. Сначала закрываем мелкие
    разрывы (JPEG), иначе линия распадается на короткие куски и остаётся в подписи.
    dull — если задана, линии ищем только среди этих пикселей (серая черта бланка, а не
    насыщенная синяя черта подписи)."""
    from PIL import ImageFilter
    h, w = a.shape
    core = a > 0.3
    closed = np.asarray(Image.fromarray((core.astype(np.uint8) * 255)).filter(ImageFilter.MaxFilter(3))) > 0
    if dull is not None:
        closed = closed & dull
    lines = closed & ~_remove_long_lines(closed, max(40, int(0.35 * w)))
    if h > 40:
        lines |= closed & ~_remove_long_lines(closed, max(40, int(0.5 * h)))
    lines = np.asarray(Image.fromarray((lines.astype(np.uint8) * 255)).filter(ImageFilter.MaxFilter(3))) > 0
    return a * ~lines


PHOTO_DARK = 175      # бумага темнее — снимок при плохом свете
PHOTO_UNEVEN = 0.22   # яркость бумаги по кадру меняется больше чем на 22 % — тень/виньетка от телефона
PAPER_TARGET = 238.0


def _paper_fit_small(rgb: np.ndarray) -> np.ndarray:
    """Цвет бумаги на уменьшенной сетке (≈64 точки по короткой стороне), float32 sh×sw×3. Освещение снимка
    меняется плавно, поэтому по каждому каналу подбираем гладкую поверхность (многочлен 3-й степени по x, y)
    по светлым точкам: чернила и печать темнее бумаги и после нескольких проходов в подгонку не попадают."""
    h, w = rgb.shape[:2]
    k = max(1, int(round(min(h, w) / 64)))
    sw, sh = max(4, w // k), max(4, h // k)
    small = np.asarray(Image.fromarray(rgb).resize((sw, sh), Image.BOX), np.float32)
    ys, xs = np.mgrid[:sh, :sw]
    yy, xx = (ys.ravel() + 0.5) / sh * 2 - 1, (xs.ravel() + 0.5) / sw * 2 - 1
    B = np.stack([xx ** i * yy ** j for i in range(4) for j in range(4 - i)], -1).astype(np.float64)
    # Если в выделение попал белый край листа вокруг тёмного фото, даже одна
    # такая строка сдвигает оценку освещения. Экстраполируем фон изнутри.
    interior = np.ones(B.shape[0], bool)
    if min(sw, sh) >= 16:
        interior = ((xs >= 2) & (xs < sw - 2) & (ys >= 2) & (ys < sh - 2)).ravel()
    lum = small.mean(-1).ravel()
    # У тёмной фотографии яркая белая рамка листа может быть шире.
    bright_edge = np.median(lum) < 180 and 0 < np.mean(lum > 244) < .24
    if bright_edge:
        interior &= lum < 240
    keep = interior
    for _ in range(5):                          # каждый раз отбрасываем то, что заметно темнее поверхности
        coef, *_ = np.linalg.lstsq(B[keep], lum[keep], rcond=None)
        r = lum - B @ coef
        sd = float(np.std(r[keep])) or 1.0
        keep = (r > -sd) & interior
        if bright_edge:
            keep &= r < 3 * sd
        if keep.sum() < B.shape[1] * 3:
            keep = (r >= np.median(r[interior])) & interior
    coef, *_ = np.linalg.lstsq(B[keep], small.reshape(-1, 3)[keep], rcond=None)
    return np.maximum((B @ coef).reshape(sh, sw, 3), 1.0).astype(np.float32)


def _upscale(bg_small: np.ndarray, h: int, w: int) -> np.ndarray:
    return np.dstack([np.asarray(Image.fromarray(bg_small[..., c], "F").resize((w, h), Image.BILINEAR))
                      for c in range(3)]).astype(np.float32)


def paper_background(rgb: np.ndarray) -> np.ndarray:
    """Оценка цвета бумаги в каждой точке (H×W×3 float32)."""
    return _upscale(_paper_fit_small(rgb), *rgb.shape[:2])


def _flatten(rgb: np.ndarray):
    """(выровненный снимок, карта шума) для снимка телефоном или (rgb, None) для обычного скана.
    Решение «снимок или скан» — по уменьшенной сетке, так что для скана это почти ничего не стоит."""
    if rgb.ndim != 3 or min(rgb.shape[:2]) < 16:
        return rgb, None
    small = _paper_fit_small(rgb)
    lum_s = small.mean(-1)
    lo, hi = float(np.percentile(lum_s, 5)), float(np.percentile(lum_s, 95))
    if hi >= PHOTO_DARK and (hi - lo) / max(hi, 1.0) <= PHOTO_UNEVEN:
        return rgb, None
    # У плотного оттиска на белом листе модель может принять заливку за тень
    # и предсказать фон намного ярче белого. Как и в _paper_ref, для оценки
    # бумаги достаточно десятой части рамки. Сохраняем исходные цвета PDF.
    if hi > 255 * (1 + PHOTO_UNEVEN) and np.mean((rgb == 255).all(-1)) >= 0.1:
        return rgb, None
    bg = _upscale(small, *rgb.shape[:2])
    flat = np.clip(rgb.astype(np.float32) / bg * PAPER_TARGET, 0, 255).astype(np.uint8)
    # шум матрицы усиливается вместе с бумагой (в тёмном углу — в несколько раз). Не размываем: буквы бланка
    # склеились бы в слова и перестали узнаваться. Вместо этого — порог по карте шума (_noise_gate);
    # карта пропорциональна усилению, сам уровень шума _noise_gate меряет по кадру.
    gain = (PAPER_TARGET / np.maximum(bg.mean(-1), 1.0)).astype(np.float32)
    return flat, gain


def normalize_photo(rgb: np.ndarray) -> np.ndarray:
    """Снимок телефоном (тёмный, с тенью или цветным оттенком) → как скан: бумага ровная и светлая,
    цвет чернил — относительно бумаги рядом. Обычные сканы возвращаются без изменений."""
    return _flatten(rgb)[0]


def _noise_gate(flat: np.ndarray, sigma: np.ndarray, sens: float) -> np.ndarray:
    """0..1: насколько пиксель отличается от бумаги сильнее шума в этом месте кадра (в тёмных углах снимка
    шум после выравнивания в несколько раз больше — там нужен более явный штрих). Уровень шума меряем
    по самому кадру: бумаги в нём больше всего, поэтому медиана — это бумага."""
    x = flat.astype(np.float32)
    mn = x.min(-1)
    paper_mn = float(np.median(mn))
    paper_c = np.median(x.reshape(-1, 3), 0)
    z_dark = (paper_mn - mn) / sigma
    z_col = np.sqrt(((x - paper_c) ** 2).sum(-1)) / sigma
    s_dark = max(1e-3, 1.4826 * float(np.median(np.abs(z_dark))))
    s_col = max(1e-3, float(np.median(z_col)) / 1.54)        # расстояние в 3 каналах: медиана ≈ 1.54 σ
    k = 4.5 - 2.0 * sens                                      # чувствительность: 4.5σ … 2.5σ
    return np.clip(np.maximum(z_dark / s_dark - k, z_col / s_col - k - 0.5), 0, 1).astype(np.float32)


def ink_alpha(rgb: np.ndarray, mode: str = "blue", sensitivity: float = 0.5) -> np.ndarray:
    """Маска чернил 0..1. mode: blue — синие/голубые/фиолетовые; black — тёмные серые/чёрные
    (линии бланка и печатные буквы убираются); color — цветные чернила и печати, не чёрный текст
    и не бумага; any — тёмные или цветные, линии и печатные буквы бланка у тёмного тоже убираются.
    sensitivity 0..1: выше — берём бледнее. Пороги — от цвета бумаги кадра, не от «почти белого»."""
    flat, sigma = _flatten(rgb)
    return _alpha_prepared(flat, sigma, mode, sensitivity)


def _alpha_prepared(flat: np.ndarray, sigma, mode: str, sensitivity: float, context=None) -> np.ndarray:
    # снимок телефоном: разбор по выровненной бумаге + порог выше шума в этом месте кадра
    gate = None if sigma is None else _noise_gate(flat, sigma, float(np.clip(sensitivity, 0, 1)))
    return _ink_alpha_core(flat, mode, sensitivity, gate, context).astype(np.float32)


def _ink_alpha_core(rgb: np.ndarray, mode: str, sensitivity: float, gate=None, context=None) -> np.ndarray:
    """gate — для снимка: 0..1 «отличие от бумаги больше шума»; применяется до разбора на буквы и линии,
    чтобы зерно снимка не склеивало печатные буквы с фоном."""
    g = 1.0 if gate is None else gate
    sens = float(np.clip(sensitivity, 0, 1))
    paper_v, paper_c = _paper_ref(rgb)
    dark, chroma, mn, _x = _vs_paper(rgb, paper_v, paper_c)
    if mode == "blue":
        return _blue_ink_adaptive(rgb, sat_min=26 - 24 * sens, paper_v=paper_v, paper_c=paper_c) * g
    if mode == "color":   # цветное и не как бумага; чёрный текст (низкая S) и жёлтый фон не берём
        hsv = _rgb_to_hsv_cv(rgb)
        smin = 40 - 30 * sens
        sat = np.clip((hsv[..., 1] - smin) / 40.0, 0, 1)
        ph, p_s, _ = _rgb_to_hsv_cv(np.array([[paper_c]], np.uint8))[0, 0]
        hd = np.minimum(np.abs(hsv[..., 0] - ph), 180.0 - np.abs(hsv[..., 0] - ph))
        # красная ручка на жёлтом: разница тона ~20; бумага и коричневая кайма текста — около 0
        hue_sep = np.clip((hd - 8.0) / 14.0, 0, 1)
        # У белой и серой бумаги тон не определён. В HSV он может совпасть с красным штампом.
        hue_sep = np.maximum(hue_sep, float(np.clip((20.0 - p_s) / 10.0, 0, 1)))
        a = (sat * np.maximum(dark, chroma) * hue_sep * g).astype(np.float32)
        cleaned = _strip_printed_letters(_strip_form_lines(a), gate is not None)
        if gate is None and p_s < 20:
            # На нейтральной бумаге фильтр бланка нужен для серых линий и букв.
            # Сохраняем цветные надписи, рамку и горизонтальные участки дуг оттиска.
            # Размах каналов отделяет их от шума около чёрных букв.
            return np.where(_x.max(-1) - mn >= 40, a, cleaned)
        return cleaned
    # чёрная / любая: темнее бумаги; плюс отличие цвета — карандаш на жёлтом фоне
    margin = 34 - 18 * sens
    a = np.clip((paper_v - margin - mn) / 40.0, 0, 1) * g
    if mode == "black":
        sat = _rgb_to_hsv_cv(rgb)[..., 1]
        # на жёлтой бумаге чёрная ручка выглядит коричневой (S > 80)
        p_s = float(_rgb_to_hsv_cv(np.array([[paper_c]], np.uint8))[0, 0, 1])
        sat_max = 80.0 + 0.7 * p_s
        not_colored = sat < sat_max
        if gate is not None:     # снимок: в самой тёмной середине штриха шум даёт ложную «насыщенность»
            not_colored |= _x.max(-1) < 70
        a = np.maximum(a, chroma * 0.9 * g) * not_colored
    if mode in ("any", "black"):
        from .form_lines import strip_form_lines
        from .form_numbers import strip_row_numbers
        from .form_text import strip_form_text
        from .pen_color import chromatic_support

        # Надпись может быть разноцветной. Добавляем цвет ДО очистки: если наложить
        # поверх результата маску штампа, на нём снова появится кайма печатных букв.
        protected = np.zeros(a.shape, bool)
        if mode == "any":
            colored = chromatic_support(rgb, paper_c)
            spread = _x.max(-1) - mn
            # У очень тёмных синих чернил даже при высокой насыщенности
            # размах RGB невелик. Учитываем их отдельно от каймы на бумаге.
            navy = (mn < 24) & (_x[..., 2] - np.maximum(_x[..., 0], _x[..., 1]) >= 24)
            protected = colored & ((spread >= 35) | navy)
            # JPEG разносит цвет ручки на соседнюю бумагу. Если яркость
            # практически не изменилась, приглушаем эту цветную бахрому.
            shade = np.clip((paper_c.mean() - _x.mean(-1) - 7) / 16, 0, 1)
            fringe = colored & (spread < 80)
            a = np.maximum(a, chroma * colored * g) * np.where(fringe, shade, 1)
        grid = []
        with_text = strip_form_lines(a, protected=protected, grid=grid)
        a = strip_form_text(with_text, rgb, protected, gate is not None, context)
        if len(grid) >= 2:
            a = strip_row_numbers(a, with_text, protected, grid)
    return a.astype(np.float32)


def _components(mask: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """Связные области (8-связность) маски: список (ys, xs). Без OpenCV/SciPy: сначала отрезки подряд идущих
    пикселей по строкам, затем объединение пересекающихся отрезков соседних строк (быстро и на больших масках)."""
    h, w = mask.shape
    if not mask.any():
        return []
    pad = np.zeros((h, w + 2), np.int8)
    pad[:, 1:-1] = mask
    d = np.diff(pad, axis=1)
    runs = []                         # (строка, начало, конец)
    row_runs = []
    for y in range(h):
        st, en = np.nonzero(d[y] == 1)[0], np.nonzero(d[y] == -1)[0]
        row_runs.append(list(range(len(runs), len(runs) + len(st))))
        runs.extend((y, int(a), int(b)) for a, b in zip(st, en))
    parent = list(range(len(runs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for y in range(1, h):
        prev, cur = row_runs[y - 1], row_runs[y]
        j = 0
        for i in cur:
            _, a, b = runs[i]
            while j < len(prev) and runs[prev[j]][2] < a:     # 8-связность: касание по диагонали
                j += 1
            k = j
            while k < len(prev) and runs[prev[k]][1] <= b:
                ri, rk = find(i), find(prev[k])
                if ri != rk:
                    parent[ri] = rk
                k += 1
    groups: dict = {}
    for i, (y, a, b) in enumerate(runs):
        groups.setdefault(find(i), []).append((y, a, b))
    out = []
    for rs in groups.values():
        ys = np.concatenate([np.full(b - a, y) for y, a, b in rs])
        xs = np.concatenate([np.arange(a, b) for y, a, b in rs])
        out.append((ys, xs))
    return out


def _strip_printed_letters(a: np.ndarray, photo: bool = False) -> np.ndarray:
    """Убирает отдельные печатные буквы бланка (ровные, похожего роста, стоят в строку).
    Рукописная строка обычно один-два связных штриха, её не трогаем.
    photo — снимок телефоном: буквы там размыты и слипаются краями, поэтому ещё раз ищем их
    по самой тёмной середине штриха."""
    if photo:
        # рост самой крупной надписи — по всем заметным штрихам (бледный карандаш тоже). На снимке рукописные
        # буквы чаще распадаются на куски, поэтому строже: «печать» — не выше 0.4 крупной надписи и буквы
        # одного роста (±20 %: у шрифта строчные одинаковые, у куска рукописи — разные)
        from PIL import ImageFilter
        tall = np.asarray(Image.fromarray(((a > 0.15) * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(5))) > 0
        a = _strip_letters_core(a, a > 0.45, tall, max_rel=0.4, tol=0.2)
        for thr in (0.8, 0.95):      # размытые буквы слипаются краями — ищем по тёмной середине, убираем с запасом
            a = _strip_letters_core(a, a > thr, tall, grow_px=7, words=True, max_rel=0.4, tol=0.2)
        return a
    return _strip_letters_core(a, a > 0.45)


def _strip_letters_core(a: np.ndarray, core: np.ndarray, tall: np.ndarray | None = None, grow_px: int = 3,
                        words: bool = False, max_rel: float = 0.5, tol: float = 0.5) -> np.ndarray:
    """words — снимок: размытые печатные буквы слипаются в слово; такое слово считаем за w/h букв."""
    from PIL import ImageFilter
    comps = _components(core)
    if len(comps) < 5:
        return a
    largest_h = max(int(ys.max() - ys.min() + 1) for ys, xs in (comps if tall is None else _components(tall) or comps))
    glyphs = []
    for ys, xs in comps:
        h = int(ys.max() - ys.min() + 1)
        w = int(xs.max() - xs.min() + 1)
        n = len(ys)
        if 6 <= h <= 52 and w <= 3.0 * h + 8 and n >= 0.25 * h * w and n <= 1800:
            glyphs.append((float(ys.mean()), h, ys, xs, 1.0))
        elif words and 6 <= h <= 52 and n >= 0.2 * h * w:
            glyphs.append((float(ys.mean()), h, ys, xs, w / (0.8 * h)))
    if sum(g[4] for g in glyphs) < 6:
        return a
    glyphs.sort(key=lambda g: g[0])
    used = [False] * len(glyphs)
    drop = np.zeros(a.shape, bool)
    for i, g in enumerate(glyphs):
        if used[i]:
            continue
        cluster = [g]
        used[i] = True
        for j in range(i + 1, len(glyphs)):
            if used[j]:
                continue
            if abs(glyphs[j][0] - g[0]) <= max(4.0, 0.45 * g[1]):
                cluster.append(glyphs[j])
                used[j] = True
        hs = np.array([c[1] for c in cluster], float)
        med = float(np.median(hs))
        close = [c for c, h in zip(cluster, hs) if abs(h - med) <= tol * med]
        n_letters = sum(c[4] for c in close)
        if tol < 0.5 and n_letters >= 6:     # строка печати узнана по одинаковым строчным — заглавные и ф/д/у тоже её
            close = [c for c, h in zip(cluster, hs) if abs(h - med) <= 0.5 * med]
        # одна более высокая буква не должна спасать всю печатную строку
        # печатные буквы заметно ниже, чем основной штрих подписи; куски самой подписи не трогаем
        if n_letters >= 6 and med <= max_rel * largest_h - 2:
            for _, _, ys, xs, _ in close:
                drop[ys, xs] = True
    if drop.any():
        grow = np.asarray(Image.fromarray((drop.astype(np.uint8) * 255)).filter(ImageFilter.MaxFilter(grow_px))) > 0
        a = a * ~grow
    return a


def stroke_width(core: np.ndarray) -> float:
    """Толщина штриха в пикселях: 2 * площадь / периметр (для линии ≈ её ширина)."""
    from PIL import ImageFilter
    area = int(core.sum())
    if area < 20:
        return 2.0
    er = np.asarray(Image.fromarray((core * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(3))) > 0
    perim = int((core & ~er).sum())
    return float(np.clip(2.0 * area / max(perim, 1), 1.5, 12.0))


def _beside_letters(kept: np.ndarray, ys, xs, sw: float, reach: int) -> bool:
    """Точка стоит рядом с буквой, как точка после инициала: слева/справа (в пределах reach) есть
    заметный кусок чернил, который поднимается выше точки (буква выше точки) и опускается примерно до
    её низа (точка — на строке, а не висит над или под надписью). Цветная «бахрома» сжатия у края
    печатного текста и пыль у кромки этому не отвечают."""
    h, w = kept.shape
    y0, y1 = int(ys.min()), int(ys.max())
    x0, x1 = int(xs.min()), int(xs.max())
    win = kept[max(0, y0 - int(8 * sw) - reach):min(h, y1 + reach + 1), max(0, x0 - reach):min(w, x1 + reach + 1)]
    if win.sum() < 4 * sw * sw:
        return False
    rows = np.nonzero(win.any(1))[0] + max(0, y0 - int(8 * sw) - reach)
    return rows.min() <= y0 - 2 * sw and rows.max() >= y1 - 2 * sw


def _remove_specks(a: np.ndarray, radius: int = 7, min_pixels: int = 30) -> np.ndarray:
    """Убирает одиночные точки (пыль скана): оставляем чернила только там, где в окне
    (2*radius+1)^2 набирается не меньше min_pixels «уверенных» пикселей. Без OpenCV.

    Но точка, поставленная ручкой рядом с надписью (точки после инициалов «Е. П.», точка над «i»),
    по плотности неотличима от пыли — её возвращаем, если она: (1) не мельче следа ручки
    (площадь от трети квадрата толщины штриха), (2) компактная и круглая — не длиннее ~2,5 толщин, не тоньше
    0,5 толщины, вытянутость до 2,5 раз (обрывки линий бланка и волоски так не выглядят), (3) уверенно
    закрашена, (4) лежит вплотную к уже принятым чернилам (не дальше ~4 толщин штриха), (5) стоит «на строке»
    рядом с буквой (см. _beside_letters).
    У тонких штрихов сохраняем также короткие изгибы, соединённые с буквой.
    Пыль посреди пустого места по-прежнему убирается."""
    from PIL import ImageFilter
    # бледная ручка даёт мало «уверенных» пикселей — порог 0.5 съедает штрих;
    # обычная шариковая (тысячи пикселей >0.5) при 0.35 оставляет кайму бланка.
    core_t = 0.5 if int((a > 0.5).sum()) >= 2000 else 0.35
    core = a > core_t
    win = (2 * radius + 1) ** 2
    dens = Image.fromarray((core * 255).astype(np.uint8)).filter(ImageFilter.BoxBlur(radius))
    ok = np.asarray(dens, np.float32) / 255.0 * win >= min_pixels
    keep = np.asarray(Image.fromarray((ok * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(5))) > 0
    lost = core & ~keep
    kept = core & keep
    if lost.any() and kept.sum() >= min_pixels:
        sw = stroke_width(kept)
        reach = int(round(4 * sw + 3))
        # Для маски достаточно узнать, есть ли хотя бы один пиксель в квадрате.
        # Два одномерных прохода вместо MaxFilter с окном до 103×103 пикселей.
        # После каждого прохода 255 / (2 * reach + 1) > 1, даже одиночная точка видна.
        near = Image.fromarray(kept.astype(np.uint8) * 255)
        for size in ((reach, 0), (0, reach)):
            near = near.filter(ImageFilter.BoxBlur(size)).point([0] + [255] * 255)
        near = np.asarray(near) != 0
        comps = _components(lost & near) if (lost & near).sum() < 20000 else []
        rescue = np.zeros_like(core)
        adjacent = None
        for ys, xs in comps:
            n = len(ys)
            bw, bh = xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
            # У тонкой ручки дуга буквы может не набрать 30 пикселей в окне.
            # Возвращаем короткие участки с непосредственным контактом с буквой.
            # Не восстанавливаем изолированные точки, прямые линии и их бахрому.
            if (core_t < .5 and sw <= 2.5 and min(bw, bh) >= 3
                    and max(bw, bh) <= min(reach, 3 * min(bw, bh))
                    and n >= 1.25 * max(bw, bh) and float(a[ys, xs].mean()) >= .6):
                if adjacent is None:
                    adjacent = np.asarray(Image.fromarray(kept).filter(ImageFilter.MaxFilter(3)))
                if adjacent[ys, xs].any():
                    rescue[ys, xs] = True
                    continue
            if (n >= max(4, 0.33 * sw * sw) and max(bw, bh) <= 2.5 * sw + 2
                    and min(bw, bh) >= max(2, 0.5 * sw) and max(bw, bh) <= 2.5 * min(bw, bh)
                    and n >= 0.5 * bw * bh and float(a[ys, xs].mean()) >= 0.6
                    and _beside_letters(kept, ys, xs, sw, reach)):
                rescue[ys, xs] = True
        if rescue.any():
            grow = np.asarray(Image.fromarray((rescue * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3))) > 0
            keep = keep | grow
    return a * keep


def extract_ink(rgb: np.ndarray, color=None, uniform: bool = True,
                mode: str = "blue", sensitivity: float = 0.5, exclude: np.ndarray | None = None,
                *, context=None) -> np.ndarray:
    """Возвращает RGBA (H,W,4) uint8: только чернила, фон прозрачный.
    exclude — маска пикселей, которые точно не подпись (печатный текст бланка), они убираются.
    context — окрестность рамки (RGB, срез) для поиска частично обрезанных печатных букв."""
    if color is None:
        color = ink_color_for(mode)
    if rgb.shape[0] == 0 or rgb.shape[1] == 0:      # пустая область (рамка вне страницы)
        return np.zeros(rgb.shape[:2] + (4,), np.uint8)
    rgb, sigma = _flatten(rgb)        # тёмный снимок: и маска, и «настоящий цвет» — от выровненной бумаги
    a = _alpha_prepared(rgb, sigma, mode, sensitivity, context)
    if exclude is not None and exclude.shape == a.shape:
        a = a * ~exclude
    a = _remove_specks(a)
    a = np.power(a, 0.7)
    v = a[a > 0.4]
    if v.size:
        gain = min(2.5, 0.95 / max(float(np.percentile(v, 95)), 1e-3))
        a = np.clip(a * gain, 0, 1)
    a[a < 0.04] = 0
    if uniform:
        col = np.broadcast_to(np.array(color, np.uint8), a.shape + (3,))
    else:
        col = unblend_white(rgb, a)
    return np.dstack([col, (a * 255).astype(np.uint8)]).astype(np.uint8)


def _darker_pen(source, visible, protected):
    """Два устойчивых тона чёрного. Сравниваем уже убранную печать с оставшимися
    чернилами. У шумного снимка без отчётливых пиков такое разделение ненадёжно."""
    from PIL import ImageFilter

    gray = np.asarray(Image.fromarray(source).convert("L"))
    core = (gray < 140) & ~protected
    form = np.bincount(gray[core & ~visible], minlength=256)
    dark = form.argmax()
    if dark < 6 or form[dark] < max(100, .20 * form.sum()):
        return None
    ink = np.bincount(gray[core & visible], minlength=256)
    peak = ink[:dark-5].argmax()
    if ink[peak] < max(60, .12 * ink.sum()) or form[peak] >= .5 * form[dark]:
        return None
    # Тонкие сглаженные края пера светлее сердцевины.
    pen = gray < (dark + peak) / 2
    edge = np.asarray(Image.fromarray(pen).filter(ImageFilter.MaxFilter(3)))
    return edge & (gray != dark)


def _text_across_stroke(alpha, source, protected):
    """Прямой штрих иногда склеивает целое слово. Отделяем его для поиска
    печатных букв и уточняем маску только рядом с этим штрихом."""
    from PIL import ImageFilter
    from .form_text import strip_form_text

    gray = np.asarray(Image.fromarray(source).convert("L"))
    core = (gray < 130) & ~protected
    spans = core & ~_remove_long_lines(core, 40, axes=(1,))
    if np.count_nonzero(spans & (alpha > .4)) < 40:
        return alpha
    line = Image.fromarray(spans)
    pen = np.asarray(line.filter(ImageFilter.MaxFilter(3)))
    clean = strip_form_text(alpha, source, protected | pen)
    if clean is alpha:
        return alpha
    near = Image.fromarray(spans.astype(np.uint8) * 255).filter(ImageFilter.BoxBlur((0, 24)))
    outside = ~np.asarray(line.filter(ImageFilter.MaxFilter(5)))
    return np.where((np.asarray(near) > 0) & outside, clean, alpha)


def refine_ink(auto: np.ndarray, crop: np.ndarray, mode: str) -> np.ndarray:
    """Второй проход по оставшимся штрихам. Возвращаем только маску удаления,
    чтобы повторная обработка не меняла прозрачность и оттенки самих чернил."""
    from .form_lines import strip_form_lines
    from .form_text import strip_form_text
    from .pen_color import chromatic_support

    alpha = auto[..., 3].astype(np.float32) / 255
    visible = alpha > 0
    if not visible.any() or mode == "none":
        return np.zeros_like(visible)
    source = normalize_photo(crop)
    if mode == "black":
        protected = np.zeros_like(visible)
    else:
        # Даже при перекраске в один цвет отличаем ручку по цвету оригинала.
        protected = chromatic_support(source, _paper_ref(source)[1], blue_only=mode == "blue")
    if not (visible & ~protected).any():
        return np.zeros_like(visible)
    remaining = alpha
    pen = None
    if mode in ("any", "black"):
        pen = _darker_pen(source, visible, protected)
        if pen is not None:
            protected |= pen
            # Без тёмного росчерка снова видна базовая линия букв на пересечении.
            remaining = strip_form_text(remaining, source, protected)
    # Удалённые линии больше не склеивают соседние буквы. Контраст берём
    # с исходника, на усиленной маске склеиваются тонкие штрихи ручки.
    remaining = strip_form_lines(remaining, protected=protected)
    rgb = source.copy()
    paper = _paper_ref(rgb)[1]
    for turn in (0, 1):
        rgb[remaining == 0] = paper
        a = np.rot90(remaining, turn)
        cleaned = strip_form_text(a, np.rot90(rgb, turn), np.rot90(protected, turn))
        remaining = np.rot90(cleaned, -turn)
    if mode in ("any", "black") and pen is None:
        remaining = _text_across_stroke(remaining, source, protected)
    remaining = _remove_specks(remaining)
    return visible & ~protected & (remaining == 0)


def unblend_white(rgb: np.ndarray, alpha: np.ndarray, paper=255.0) -> np.ndarray:
    """Настоящий цвет чернил: пиксель скана = a*цвет + (1-a)*бумага  ->  цвет = бумага - (бумага - пиксель)/a.
    Без этого края подписи/печати в режиме «сохранить цвет» получаются бледными с белым ореолом.
    paper — цвет бумаги (число, RGB или карта H×W×3); по умолчанию белая."""
    a = np.clip(alpha.astype(np.float32), 1e-3, 1)[..., None]
    p = np.asarray(paper, np.float32)
    c = p - (p - rgb.astype(np.float32)) / a
    return np.clip(c, 0, 255).astype(np.uint8)


def has_ink(rgba: np.ndarray, min_pixels: int = 30) -> bool:
    return int((rgba[..., 3] > 100).sum()) >= min_pixels


# Что считать «перенесённой областью»: штрих ручки, а не крапинки шума/пыли. Размеры — в миллиметрах
# на бумаге, поэтому одинаково для любого DPI.
STROKE_MIN_LEN_MM = 2.0     # кусок короче 2 мм — точка/крапинка (точку после инициала спасает соседняя буква)
STROKE_MIN_AREA_MM2 = 0.3   # и не меньше 0,3 мм² закрашено
INK_MIN_AREA_MM2 = 2.0      # всего штрихов — хотя бы 2 мм² (короткая галочка ручкой ≈ 3–4 мм²)
INK_MIN_LEN_MM = 3.0        # и хотя бы один штрих длиной от 3 мм


def ink_strokes(rgba: np.ndarray, dpi: float) -> tuple[float, float]:
    """(площадь штрихов, мм²; самый длинный штрих, мм) — без крапинок."""
    from PIL import ImageFilter
    m = rgba[..., 3] > 100
    if int(m.sum()) == 0:
        return 0.0, 0.0
    px_mm = float(dpi) / 25.4
    # соединяем разрывы в 1–2 пикселя (JPEG, тонкая ручка), площадь считаем по настоящим пикселям
    joined = np.asarray(Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3))) > 0
    area = longest = 0.0
    for ys, xs in _components(joined):
        n = int(m[ys, xs].sum())
        ext = max(int(ys.max() - ys.min()) + 1, int(xs.max() - xs.min()) + 1) / px_mm
        a_mm2 = n / (px_mm * px_mm)
        if ext >= STROKE_MIN_LEN_MM and a_mm2 >= STROKE_MIN_AREA_MM2:
            area += a_mm2
            longest = max(longest, ext)
    return area, longest


def has_real_ink(rgba: np.ndarray, dpi: float) -> bool:
    """В вырезке есть штрих ручки (а не только крапинки) — такую область переносим и считаем."""
    area, longest = ink_strokes(rgba, dpi)
    return area >= INK_MIN_AREA_MM2 and longest >= INK_MIN_LEN_MM


def remove_white_background(img: Image.Image, threshold: int = 235, soft: int = 30) -> Image.Image:
    """Делает белый/светлый фон прозрачным с мягким краем."""
    rgba = np.array(img.convert("RGBA")).astype(np.float32)
    mn = rgba[..., :3].min(-1)
    a = np.clip((threshold - mn) / max(soft, 1), 0, 1)
    rgba[..., 3] = rgba[..., 3] * a
    return Image.fromarray(rgba.astype(np.uint8), "RGBA")


def to_png_bytes(arr_or_img) -> bytes:
    img = arr_or_img if isinstance(arr_or_img, Image.Image) else Image.fromarray(arr_or_img)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
