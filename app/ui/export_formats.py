"""Форматы одного фрагмента и готового документа."""
import os
import tempfile
from contextlib import contextmanager

from ..core import image_export
from ..core.pdfutil import check_output_path
from .widgets import progress_window


FRAGMENT_FILTER = ("PNG с прозрачностью (*.png);;TIFF с прозрачностью (*.tif *.tiff);;"
                   "JPEG на белом фоне (*.jpg *.jpeg)")
RESULT_FILTER = ("PDF — все страницы (*.pdf);;TIFF — все страницы (*.tif *.tiff);;"
                 "PNG — текущая страница (*.png);;JPEG — текущая страница (*.jpg *.jpeg)")
RESULT_HINT = "Все страницы в PDF или TIFF. Текущая страница в PNG или JPEG."


@contextmanager
def result_pdf(parent, out, page, inputs, *, before_publish=None):
    """В растровом режиме используем тот же PDF со всеми слоями, что и при обычной записи."""
    check_output_path(os.fspath(out), image_export.protected_inputs(inputs))
    if image_export.output_format(out) == "PDF":
        yield out
        return
    with tempfile.TemporaryDirectory(prefix="pdftool-export-") as directory:
        path = os.path.join(directory, "document.pdf")
        yield path
        with progress_window(parent, "Сохраняем изображение…") as job:
            job.run(image_export.save_pages, path, out, page, inputs=inputs, before_publish=before_publish)
