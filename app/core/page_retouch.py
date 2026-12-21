"""Локальная правка страницы. В PDF попадают только мазки над исходным содержимым."""
from __future__ import annotations

import io
from math import ceil, floor

import numpy as np
import pymupdf as pdf
from PIL import Image

from . import paper, retouch
from .fragment import _extend_edge_colors
from .ink import to_png_bytes
from .pdfutil import NRect, PdfError, insert_png, page_derotation


class PageRenderer(retouch.Renderer):
    """Фон виден в окне, но не попадает в прозрачные места слоя правок."""

    def __init__(self, page, area: NRect, dpi=300):
        selected = area.clipped().to_points(page.rect)
        if selected.is_empty:
            raise PdfError("Выделите участок внутри страницы.")
        # Увеличение зависит от выделения, а не от длины всего листа.
        scale = min(dpi / 72, 4500 / max(selected.width, selected.height),
                    (12_000_000 / selected.get_area()) ** .5)
        self.scale = scale
        self.to_raw = page_derotation(page)
        self.left, self.top = ceil(selected.x0 * scale), ceil(selected.y0 * scale)
        w, h = floor(selected.x1 * scale) - self.left, floor(selected.y1 * scale) - self.top
        if w < 1 or h < 1:
            raise PdfError("Увеличьте выделенную область.")
        # Берём запас бумаги за рамкой, чтобы распознать фон даже вплотную к тексту.
        pad = 100 / scale
        clip = (selected + (-pad, -pad, pad, pad)) & page.rect
        pix = page.get_pixmap(matrix=pdf.Matrix(scale, scale), clip=clip, colorspace=pdf.csRGB, alpha=False)
        context = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
        x, y = self.left - pix.x, self.top - pix.y
        self.offset = x, y
        crop = context[y:y+h, x:x+w]
        if crop.shape[:2] != (h, w):
            raise PdfError("Не удалось получить выбранную часть страницы. Уточните рамку.")
        self.paper = paper.PaperMap(context)
        super().__init__(np.zeros((h, w, 4), np.uint8), crop, (0, 0, w, h), (w, h), "none", True)

    @property
    def restored(self):
        # «Вернуть» снимает все мазки в этой точке и открывает исходное содержимое.
        return self.auto

    def _erase(self, part, area, mask, stroke):
        if stroke.rgba is not None:
            part[mask] = stroke.rgba
        else:
            x, y = self.offset
            bg = self.paper.region(x + area[1].start, y + area[0].start, mask.shape[1], mask.shape[0])
            part[mask, :3] = bg[mask]
            part[mask, 3] = 255

    def visible(self, pixels, area):
        original = Image.fromarray(self.crop[area]).convert("RGBA")
        return np.asarray(Image.alpha_composite(original, Image.fromarray(pixels)))

    def preview(self, stroke, layer):
        """Пересчитываем только текущий мазок поверх уже принятых правок."""
        area, mask = retouch._mask(stroke, self.box, self.page_px)
        part = layer[area].copy()
        self._paint(part, area, mask, stroke)
        return area[1].start, area[0].start, self.visible(part, area)

    def patch(self, layer):
        """Прямоугольник в координатах PDF без поворота и два PNG — цвет и маска."""
        image = Image.fromarray(layer)
        bounds = image.getchannel("A").getbbox()
        if bounds is None:
            return None
        image = image.crop(bounds)
        x0, y0, x1, y1 = bounds
        # Чуть отступаем от границ пикселей. Иначе при обратном округлении
        # MuPDF иногда растягивает мазок на лишний пиксель с одной стороны.
        inset = .02
        rect = pdf.Rect(self.left + x0 + inset, self.top + y0 + inset,
                        self.left + x1 - inset, self.top + y1 - inset)
        raw = rect / self.scale * self.to_raw
        return tuple(raw), (to_png_bytes(_extend_edge_colors(image)), to_png_bytes(image.getchannel("A")))


def insert_patch(page, raw_rect, overlay):
    """Между двумя мазками могут быть поля и пометки. Не трогаем их под прозрачностью."""
    to_display = ~page_derotation(page)
    shown = pdf.Rect(raw_rect) * to_display
    rgb, alpha = overlay
    mask = None

    def touches(rect):
        nonlocal mask
        if mask is None:
            with Image.open(io.BytesIO(alpha)) as im:
                mask = im.copy()
        local = rect * to_display * shown.torect(pdf.Rect(0, 0, mask.width, mask.height))
        return mask.crop(tuple(local.irect)).getbbox() is not None

    insert_png(page, shown, rgb, alpha, touches=touches)
