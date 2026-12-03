"""Свободное место вокруг исправляемого текста на отсканированной странице."""
import pymupdf as pdf
from PIL import Image, ImageChops, ImageFilter

from .pdfutil import page_derotation


class ScanInk:
    """Маска контрастных штрихов вне исходной рамки в видимой ориентации страницы."""

    def __init__(self, page, target, paper_color):
        scale = min(2, 1500 / max(page.rect.width, page.rect.height))
        self.matrix = pdf.Matrix(scale, scale)
        pix = page.get_pixmap(matrix=self.matrix, colorspace=pdf.csRGB, alpha=False)
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        inside = (pdf.Rect(target) * ~page_derotation(page) * self.matrix).irect
        # Штрихи, которые будут стёрты, не должны затенять оценку бумаги за их краем.
        im.paste(tuple(round(255 * c) for c in paper_color), tuple(inside))
        # Оценка бумаги в окрестности штриха учитывает тон, зерно и тени от сканера.
        small = im.resize((max(1, im.width // 8), max(1, im.height // 8)), Image.Resampling.BOX)
        paper = small.filter(ImageFilter.MedianFilter(5)).resize(im.size, Image.Resampling.BILINEAR)
        red, green, blue = ImageChops.difference(im, paper).split()
        contrast = ImageChops.lighter(red, ImageChops.lighter(green, blue))
        marks = contrast.point(lambda v: 255 if v >= 32 else 0)
        neighbours = marks.filter(ImageFilter.BoxBlur(1)).point(lambda v: 255 if v >= 72 else 0)
        self.mask = ImageChops.multiply(marks, neighbours)
        self.mask.paste(0, tuple(inside))

    def intersects(self, display_rect):
        area = (display_rect * self.matrix).irect
        return self.mask.crop(tuple(area)).getbbox() is not None
