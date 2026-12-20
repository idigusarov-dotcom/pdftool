"""Растровый экспорт страниц готового PDF и вырезки в исходном разрешении."""
from __future__ import annotations

import io
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, TiffImagePlugin

from .intake import opened_from, suffix
from .pdfutil import (MAX_RENDER_SIDE, Cancelled, PdfError, check_output_path, check_page, file_stamp,
                      open_pdf, render_page)

FORMATS = {".png": "PNG", ".tif": "TIFF", ".tiff": "TIFF", ".jpg": "JPEG", ".jpeg": "JPEG"}
PAGE_DPI = 300


def output_format(path, *, image_only=False):
    if not image_only and suffix(path) == ".pdf":
        return "PDF"
    try:
        return FORMATS[suffix(path)]
    except KeyError:
        allowed = "PNG, TIFF или JPEG" if image_only else "PDF, TIFF, PNG или JPEG"
        raise PdfError(f"Выберите формат файла {allowed}.") from None


def protected_inputs(paths):
    return tuple(dict.fromkeys(name for path in paths if path for name in (path, opened_from(path))))


def render_dpi(page, requested=PAGE_DPI):
    # render_page ограничивает большие листы. Физический размер в метаданных сохраняем.
    return min(requested, MAX_RENDER_SIDE * 72 / max(page.rect.width, page.rect.height))


@contextmanager
def _image_file(out, inputs, before_publish=None):
    out = os.fspath(out)
    paths = protected_inputs(inputs)
    check_output_path(out, paths)
    stream = tempfile.NamedTemporaryFile(dir=Path(out).parent, prefix="~pdftool.", delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        if before_publish:
            before_publish()
        check_output_path(out, paths)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)


def _save(image, stream, fmt, dpi):
    options = {}
    if fmt == "JPEG":
        if image.mode == "RGBA":
            paper = Image.new("RGB", image.size, "white")
            paper.paste(image, mask=image.getchannel("A"))
            image = paper
        options = dict(quality=96, subsampling=0)
    elif fmt == "TIFF":
        options = dict(compression="tiff_adobe_deflate")
    try:
        image.save(stream, format=fmt, dpi=(dpi, dpi), **options)
    except (OSError, ValueError, RuntimeError) as exc:
        raise PdfError(f"Не удалось сохранить изображение {fmt}. {exc}") from exc


def save_fragment(png, out, *, dpi=PAGE_DPI, inputs=()):
    fmt = output_format(out, image_only=True)
    with _image_file(out, inputs) as stream, Image.open(io.BytesIO(png)) as image:
        _save(image, stream, fmt, dpi)


def save_pages(source, out, page, *, inputs=(), before_publish=None, progress=None):
    """TIFF — все листы, PNG и JPEG — видимая страница с номером от нуля."""
    fmt = output_format(out, image_only=True)

    def report(done, total):
        if progress and progress(done, total) is False:
            raise Cancelled()

    stamp = file_stamp(source)
    with _image_file(out, (source, *inputs), before_publish) as stream, open_pdf(source) as doc:
        if fmt == "TIFF":
            # Pillow save_all превращает даже генератор в список всех растров.
            with TiffImagePlugin.AppendingTiffWriter(stream) as writer:
                for index in range(len(doc)):
                    report(index, len(doc))
                    with Image.fromarray(render_page(doc, index, PAGE_DPI)) as image:
                        _save(image, writer, fmt, render_dpi(doc[index]))
                    writer.newFrame()
            report(len(doc), len(doc))
        else:
            report(0, 1)
            check_page(doc, page, source)
            with Image.fromarray(render_page(doc, page, PAGE_DPI)) as image:
                _save(image, stream, fmt, render_dpi(doc[page]))
            report(1, 1)
        if file_stamp(source) != stamp:
            raise PdfError("Документ изменился при экспорте. Откройте его заново.")
