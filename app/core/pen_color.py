"""Отличаем цветные чернила от оттенка бумаги и цветной каймы на чёрной печати."""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter


def chromatic_support(rgb: np.ndarray, paper_c: np.ndarray, *, blue_only=False) -> np.ndarray:
    """Где цвет заметно отличается от нейтрального при данном освещении бумаги."""
    # Насыщенность HSV ненадёжна в тенях: у почти чёрного (2, 2, 6) она 67 %.
    # Сравниваем каналы после выравнивания белого по данному фрагменту.
    x = rgb.astype(np.float32, copy=False)
    scale = np.clip(np.mean(paper_c) / np.maximum(paper_c, 1), .65, 1.45)
    r, g, b = (x[..., k] * scale[k] for k in range(3))
    blue = b - .5 * (r + g)
    spread = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
    signal = blue if blue_only else spread

    # JPEG размазывает цвет вокруг чёрных штрихов. Около них требуем большего
    # контраста, вдали от них оставляем даже бледный штрих и точки после инициалов.
    neutral = (x.min(-1) < 52) & (spread < 23)
    near_print = np.asarray(Image.fromarray(neutral.astype(np.uint8)).filter(ImageFilter.MaxFilter(7))) != 0

    # При сдвиге канала сканером появляются парные синие и жёлтые края.
    # В пределах нескольких пикселей их цвет взаимно компенсируется.
    def local(field):
        data = np.clip(field + 128, 0, 255).astype(np.uint8)
        return np.asarray(Image.fromarray(data).filter(ImageFilter.BoxBlur(4)), np.float32) - 128

    mean = np.abs(local(blue))
    strength = local(np.abs(blue))
    fringe = (strength > 13) & (mean < .7 * strength)
    return (signal >= (6 if blue_only else 18)) & (~near_print | (signal >= 30)) & ~fringe
