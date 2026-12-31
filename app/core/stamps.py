"""Локальная библиотека прозрачных PNG и размещение штампов на страницах PDF."""
from __future__ import annotations

import io
import math
import os
import re
import shutil
import tempfile
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from PIL import Image
from PySide6.QtCore import QLockFile, QStandardPaths

from . import imageinsert
from .ink import to_png_bytes
from .intake import opened_from
from .pdfutil import Cancelled, NRect, PdfError, check_output_path, check_page, file_stamp, insert_png, open_pdf, staged_pdf


@dataclass(frozen=True)
class Stamp:
    id: str
    name: str
    path: Path


@dataclass(frozen=True)
class StampPlacement:
    page: int
    rect: NRect
    png: bytes
    angle: float = 0.0


_ID = re.compile(r"[0-9a-f]{32}")
_MAX_PIXELS = 24_000_000
_PNG_END = bytes.fromhex("00000000 49454e44 ae426082")


def _folder(root):
    override = root or os.environ.get("PDFTOOL_STAMPS")
    if override:
        return Path(override)
    location = QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation)
    if not location:
        raise PdfError("Не удалось найти папку данных для библиотеки штампов.")
    return Path(location) / "PdfTool" / "stamps"


def _name(value):
    if not isinstance(value, str) or not value.strip():
        raise PdfError("Введите название штампа.")
    name = unicodedata.normalize("NFC", value.strip())
    if len(name) > 120 or any(unicodedata.category(ch) == "Cc" for ch in name):
        raise PdfError("Название штампа должно помещаться в одну строку длиной до 120 символов.")
    return name


def _check_png(data):
    if not isinstance(data, bytes) or not data:
        raise PdfError("Для штампа требуется непустое изображение PNG.")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != "PNG":
                raise PdfError("Для штампа требуется изображение PNG.")
            if not data.endswith(_PNG_END):
                raise PdfError("PNG штампа повреждён или записан не полностью.")
            if image.width * image.height > _MAX_PIXELS:
                raise PdfError("Изображение штампа слишком большое. Уменьшите его до 24 мегапикселей.")
            image.verify()  # проверяет CRC, в том числе у PNG с повреждёнными пикселями
        with Image.open(io.BytesIO(data)) as image:
            if getattr(image, "is_animated", False):
                raise PdfError("Выберите один кадр для штампа.")
            image.load()
            if image.mode in ("RGBA", "LA"):
                alpha = image.getchannel("A")
            elif "transparency" in image.info:
                alpha = image.convert("RGBA").getchannel("A")
            else:
                return
            if alpha.getextrema()[1] == 0:
                raise PdfError("Штамп полностью прозрачен. Выберите область, в которой виден рисунок.")
    except PdfError:
        raise
    except (EOFError, OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise PdfError("Не удалось прочитать PNG штампа. Проверьте изображение.") from exc


@contextmanager
def _write_lock(folder):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = QLockFile(str(folder / ".library.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(1500):
        raise PdfError("Не удалось открыть библиотеку штампов для записи. Повторите попытку.")
    try:
        yield
    finally:
        lock.unlock()


def _record(item):
    try:
        name = (item / "name.txt").read_text(encoding="utf-8")
    except UnicodeError:
        name = f"Штамп без названия ({item.name[:8]})"
    return Stamp(item.name, name, item / "image.png")


def list_stamps(*, root=None) -> list[Stamp]:
    folder = _folder(root)
    if not folder.exists():
        return []
    result = []
    for item in folder.iterdir():
        if not _ID.fullmatch(item.name) or not item.is_dir() or item.is_symlink():
            continue
        try:
            result.append(_record(item))
        except FileNotFoundError:  # штамп удалён в другом окне
            continue
    return sorted(result, key=lambda stamp: (stamp.name.casefold(), stamp.id))


def _check_name(folder, name, exclude=None):
    key = name.casefold()
    if any(s.name.casefold() == key and s.id != exclude for s in list_stamps(root=folder)):
        raise PdfError(f"Штамп «{name}» уже есть. Введите другое название.")


def _find(folder, stamp_id):
    if isinstance(stamp_id, str) and _ID.fullmatch(stamp_id):
        item = folder / stamp_id
        if item.is_dir() and not item.is_symlink():
            return item
    raise PdfError("Штамп не найден. Обновите библиотеку.")


def load_stamp(stamp_id, *, root=None) -> tuple[Stamp, bytes]:
    """Прочитать имя и неизменяемое изображение именно подтверждаемого штампа."""
    stamp = _record(_find(_folder(root), stamp_id))
    return stamp, stamp.path.read_bytes()


def _write(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def save_stamp(name: str, png_bytes: bytes, *, root=None) -> Stamp:
    name = _name(name)
    _check_png(png_bytes)
    folder = _folder(root)
    with _write_lock(folder):
        _check_name(folder, name)
        stamp_id = uuid4().hex
        item = folder / stamp_id
        staging = Path(tempfile.mkdtemp(prefix=".saving-", dir=folder))
        try:
            _write(staging / "image.png", png_bytes)
            _write(staging / "name.txt", name.encode("utf-8"))
            staging.rename(item)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
    return Stamp(stamp_id, name, item / "image.png")


def import_stamp(path, name: str | None = None, *, root=None) -> Stamp:
    image = imageinsert.load_image(str(path))
    return save_stamp(Path(path).stem if name is None else name, to_png_bytes(image), root=root)


def rename_stamp(id: str, name: str, *, root=None) -> Stamp:
    name = _name(name)
    folder = _folder(root)
    with _write_lock(folder):
        item = _find(folder, id)
        _check_name(folder, name, exclude=id)
        staging = item / (".name-" + uuid4().hex)
        try:
            _write(staging, name.encode("utf-8"))
            os.replace(staging, item / "name.txt")
        finally:
            staging.unlink(missing_ok=True)
    return Stamp(id, name, item / "image.png")


def remove_stamp(id: str, *, root=None) -> None:
    folder = _folder(root)
    with _write_lock(folder):
        item = _find(folder, id)
        # Список видит либо весь штамп, либо уже удалённую запись.
        removed = item.with_name(".removed-" + id)
        item.rename(removed)
        try:
            (removed / "image.png").unlink(missing_ok=True)
        except OSError:  # например, в Windows изображение ещё открыто другим приложением
            removed.rename(item)
            raise
        shutil.rmtree(removed)


def _source_stamp(source, expected):
    try:
        current = file_stamp(source)
    except OSError as exc:
        raise PdfError("Исходный документ недоступен. Откройте его заново.") from exc
    if expected is not None and current != expected:
        raise PdfError("Исходный документ изменился. Откройте его заново и проверьте размещение штампов.")
    return current


def _copy_original(source, out, progress, original, inputs, before_publish):
    """Отмена всех размещений в черновике восстанавливает в точности исходную ревизию."""
    size = original[2]
    with tempfile.TemporaryDirectory(dir=Path(out).parent) as staging:
        tmp = Path(staging) / "copy.pdf"
        done = 0
        with open(source, "rb") as reader, tmp.open("wb") as writer:
            while chunk := reader.read(1024 * 1024):
                if progress and progress(done, size) is False:
                    raise Cancelled()
                writer.write(chunk)
                done += len(chunk)
        with open_pdf(str(tmp)):
            pass
        if progress and progress(done, size) is False:
            raise Cancelled()
        _source_stamp(source, original)
        check_output_path(out, inputs)
        if before_publish is not None:
            before_publish()
        os.replace(tmp, out)


def apply_stamps(source, out, placements, progress=None, *, expected_stamp=None, protected_inputs=(),
                 before_publish=None) -> int:
    """Накладывает штампы в заданном порядке, в координатах видимого листа."""
    source, out = os.fspath(source), os.fspath(out)
    inputs = (source, opened_from(source), *protected_inputs)
    check_output_path(out, inputs)
    original = _source_stamp(source, expected_stamp)
    placements = list(placements)
    if not placements:
        _copy_original(source, out, progress, original, inputs, before_publish)
        return 0

    def report(i):
        if progress and progress(i, len(placements)) is False:
            raise Cancelled()

    with open_pdf(source) as doc:
        checked = set()
        for i, stamp in enumerate(placements):
            report(i)
            if not isinstance(stamp.page, int) or isinstance(stamp.page, bool):
                raise PdfError("Укажите номер страницы для штампа.")
            check_page(doc, stamp.page, source)
            rect = stamp.rect
            if not isinstance(rect, NRect) or not all(math.isfinite(v) for v in (rect.x0, rect.y0, rect.x1, rect.y1)):
                raise PdfError("Неверная область штампа.")
            page = doc[stamp.page]
            target = rect.to_points(page.rect)
            if target.is_empty or not target.intersects(page.rect):
                raise PdfError(f"Штамп находится вне страницы {stamp.page + 1}. Переместите его на лист.")
            if not isinstance(stamp.png, bytes):
                raise PdfError("Для штампа требуется изображение PNG.")
            if stamp.png not in checked:
                _check_png(stamp.png)
                checked.add(stamp.png)
            insert_png(page, target, stamp.png, angle=getattr(stamp, "angle", 0) or 0)
        report(len(placements))
        with staged_pdf(doc, out, inputs=inputs) as tmp:
            report(len(placements))  # отмена во время записи оставляет прежний результат
            _source_stamp(source, original)
            check_output_path(out, inputs)
            if before_publish is not None:
                before_publish()
            os.replace(tmp, out)
    return len(placements)
