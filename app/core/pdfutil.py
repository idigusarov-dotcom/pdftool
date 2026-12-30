"""Общие функции работы с PDF (PyMuPDF)."""
from __future__ import annotations

import errno
import io
import os
import re
import sys
import tempfile
import unicodedata
import zlib
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np
import pymupdf
from PIL import Image


@dataclass
class NRect:
    """Прямоугольник в долях страницы (0..1), не зависит от DPI."""
    x0: float
    y0: float
    x1: float
    y1: float

    def normalized(self) -> "NRect":
        return NRect(min(self.x0, self.x1), min(self.y0, self.y1),
                     max(self.x0, self.x1), max(self.y0, self.y1))

    def clipped(self) -> "NRect":
        r = self.normalized()
        return NRect(*(min(1.0, max(0.0, value)) for value in (r.x0, r.y0, r.x1, r.y1)))

    def to_points(self, page_rect: pymupdf.Rect) -> pymupdf.Rect:
        r = self.normalized()
        return pymupdf.Rect(page_rect.x0 + r.x0 * page_rect.width, page_rect.y0 + r.y0 * page_rect.height,
                            page_rect.x0 + r.x1 * page_rect.width, page_rect.y0 + r.y1 * page_rect.height)

    def to_pixels(self, w: int, h: int) -> tuple[int, int, int, int]:
        r = self.clipped()
        return round(r.x0 * w), round(r.y0 * h), round(r.x1 * w), round(r.y1 * h)

    @staticmethod
    def from_points(rect: pymupdf.Rect, page_rect: pymupdf.Rect) -> "NRect":
        return NRect((rect.x0 - page_rect.x0) / page_rect.width, (rect.y0 - page_rect.y0) / page_rect.height,
                     (rect.x1 - page_rect.x0) / page_rect.width, (rect.y1 - page_rect.y0) / page_rect.height)


class PdfError(ValueError):
    """Понятная пользователю ошибка: файл нельзя открыть или сохранить."""


def human_error(e) -> str:
    """Текст ошибки для человека. Сообщения MuPDF («code=2: cannot open file … Permission denied») и
    системные ошибки Windows переводятся на понятный язык; техническая причина остаётся в конце."""
    text = str(e).strip()
    if not re.match(r"code=\d+:", text) and not isinstance(e, OSError):
        return text
    low = text.lower()
    if "no space" in low or "disk full" in low or getattr(e, "errno", None) == errno.ENOSPC:
        msg = "На диске не хватает места. Освободите место или сохраните в другую папку."
    elif "permission denied" in low or "access is denied" in low or isinstance(e, PermissionError):
        msg = ("Нет доступа к файлу или папке: файл открыт в другой программе (закройте его) "
               "или нет прав на запись в эту папку.")
    elif "too long" in low or getattr(e, "errno", None) == errno.ENAMETOOLONG:
        msg = "Слишком длинное имя файла или путь. Выберите папку ближе к диску или имя короче."
    elif "invalid argument" in low or getattr(e, "errno", None) == errno.EINVAL:
        msg = "Недопустимое имя файла. Не используйте символы \\ / : * ? \" < > | и имена вроде CON, NUL, COM1."
    elif "out of range" in low or "format error" in low or "syntax error" in low or "repair" in low:
        msg = "PDF повреждён, программа не может прочитать его страницы. Пересохраните файл (например, «Печать → PDF»)."
    else:
        msg = "Не удалось обработать PDF."
    tech = re.sub(r"^code=\d+:\s*", "", text)
    return f"{msg}\n(техническая причина: {tech[:160]})"


class Cancelled(Exception):
    """Пользователь нажал «Отмена» в окне хода работы — файл не сохраняется."""


def path_key(path: str):
    """Замечаем ссылки на один файл и совпадающие будущие имена результатов."""
    try:
        st = os.stat(path)
        if st.st_ino:
            return st.st_dev, st.st_ino
    except ValueError:
        return os.fspath(path)
    except OSError:
        pass
    name = os.path.normcase(os.path.realpath(os.path.abspath(path)))
    if sys.platform == "darwin":
        name = unicodedata.normalize("NFD", name).casefold()
    return name


def same_file(a: str, b: str) -> bool:
    return bool(a and b and path_key(a) == path_key(b))


def file_stamp(path: str) -> tuple[int, int, int, int]:
    st = os.stat(path)
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def open_pdf(path: str) -> pymupdf.Document:
    """Открывает PDF и проверяет, что с ним можно работать. Иначе — PdfError с понятным текстом."""
    name = os.path.basename(path) or path
    if not path or not os.path.isfile(path):
        raise PdfError(f"Файл «{name}» не найден. Возможно, его переместили или удалили.")
    if os.path.getsize(path) == 0:
        raise PdfError(f"Файл «{name}» пустой (0 байт). Скорее всего, он не докачался или повреждён.")
    try:
        with open(path, "rb") as f:       # занят без общего доступа / нет прав — это не «повреждён»
            f.read(8)
    except PermissionError as e:
        raise PdfError(f"Файл «{name}» сейчас нельзя прочитать: он открыт в другой программе без общего "
                       "доступа или нет прав на чтение. Закройте его там и попробуйте снова.") from e
    except OSError as e:
        raise PdfError(f"Файл «{name}» не читается: {e.strerror or e}.") from e
    try:
        doc = pymupdf.open(path)
    except Exception:  # noqa: BLE001
        # Кадры исключения MuPDF держат открытый FzStream. Выйти из except до передачи ошибки
        # вызывающему коду, чтобы он сразу мог удалить или заменить этот файл в Windows.
        doc = None
    if doc is None:
        raise PdfError(f"Не удалось открыть «{name}»: файл повреждён или это не PDF.")
    if not doc.is_pdf:
        doc.close()
        raise PdfError(f"Файл «{name}» — не PDF.")
    if doc.needs_pass and not doc.authenticate(""):
        doc.close()
        raise PdfError(f"Файл «{name}» защищён паролем. Снимите пароль (например, распечатайте в PDF) "
                       "и откройте снова.")
    if len(doc) == 0:
        doc.close()
        raise PdfError(f"В файле «{name}» нет ни одной страницы.")
    try:
        doc[0].bound()
        bad_page = _first_broken_page(doc)
    except Exception as e:  # noqa: BLE001
        doc.close()
        raise PdfError(f"Не удалось прочитать страницы «{name}»: файл повреждён.") from e
    if bad_page is not None:
        doc.close()
        raise PdfError(f"Файл «{name}» повреждён (не докачан или обрезан): страница {bad_page + 1} ссылается "
                       "на данные, которых в файле нет. Пересохраните файл (например, «Печать → PDF») "
                       "или скачайте его заново.")
    return doc


def _first_broken_page(doc: pymupdf.Document):
    """Номер (с 0) первой страницы, которая ссылается на отсутствующие объекты файла, иначе None.
    Так ловится обрезанный/недокачанный PDF: MuPDF его «чинит» и открывает, но страницы пустые,
    а объединение падает с «source object number out of range». Проверка быстрая: без отрисовки."""
    n = doc.xref_length()
    for i in range(len(doc)):
        page = doc.load_page(i)
        if not 0 < page.xref < n:
            return i
        if any(not 0 < x < n for x in page.get_contents()):
            return i
    return None


def check_page(doc: pymupdf.Document, index: int, name: str = "") -> None:
    """Номер страницы в пределах файла — иначе понятная ошибка (файл могли заменить более коротким)."""
    if not 0 <= index < len(doc):
        where = f"В файле «{os.path.basename(name)}»" if name else "В файле"
        raise PdfError(f"{where} нет страницы {index + 1} (всего {len(doc)} стр.). "
                       "Возможно, файл заменили, пока он был открыт. Откройте его заново.")


MAX_RENDER_SIDE = 8000   # px: страница 5×5 м при 200 dpi иначе съедала бы гигабайты памяти


def render_page(doc: pymupdf.Document, index: int, dpi: int = 150, *, max_side: int = MAX_RENDER_SIDE) -> np.ndarray:
    """Растр страницы как RGB-массив (H, W, 3) uint8.
    Огромные страницы рендерятся мельче: длинная сторона не больше MAX_RENDER_SIDE пикселей
    (все вызывающие работают в долях страницы, поэтому точный dpi им не важен)."""
    page = doc[index]
    zoom = dpi / 72.0
    side = max(page.rect.width, page.rect.height) * zoom
    if side > max_side:
        zoom *= max_side / side
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, colorspace=pymupdf.csRGB)
    arr = np.frombuffer(pix.samples_mv, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    return arr[..., :3].copy()


def safe_output_path(input_path: str, suffix: str, ext: str = ".pdf") -> str:
    """Новое имя файла рядом с исходным, никогда не перезаписывает существующий.
    Если PDF собран из Word, Excel, презентации или картинки, имя предлагается рядом с тем файлом,
    а не во временной папке."""
    from .intake import opened_from
    input_path = opened_from(input_path)
    base, _ = os.path.splitext(input_path)
    cand = f"{base}_{suffix}{ext}"
    n = 2
    while os.path.exists(cand):
        cand = f"{base}_{suffix}_{n}{ext}"
        n += 1
    return cand


def check_output_path(out_path: str, inputs=()) -> None:
    """Проверки до сохранения: имя задано, папка есть, это не исходный файл."""
    if not out_path or not out_path.strip():
        raise PdfError("Не указано имя файла для сохранения.")
    if sys.platform == "win32":
        # до abspath: на Windows 10 / Server 2022 abspath() для «…\CON.pdf» даёт «\\.\CON»,
        # и пользователь видел бы непонятное «Папки «\\.\CON» нет»
        bad = windows_name_problem(os.path.basename(out_path))
        if bad:
            raise PdfError(bad)
    for p in inputs:
        if p and same_file(p, out_path):
            raise PdfError("Нельзя сохранять поверх исходного файла. Выберите другое имя.")
    d = os.path.dirname(os.path.abspath(out_path))
    if not os.path.isdir(d):
        raise PdfError(f"Папки «{d}» нет. Выберите другую папку для сохранения.")


_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{p}{i}" for p in ("COM", "LPT") for i in "123456789¹²³")}


def windows_name_problem(name: str) -> str:
    """Почему такое имя файла нельзя на Windows (пустая строка — можно)."""
    if any(ch in name for ch in '<>:"/\\|?*') or any(ord(ch) < 32 for ch in name):
        return f"В имени «{name}» есть недопустимый символ (\\ / : * ? \" < > |). Выберите другое имя."
    if name.rstrip(" .") != name:
        return f"Имя «{name}» не может заканчиваться точкой или пробелом. Выберите другое имя."
    if name.split(".")[0].strip().upper() in _WIN_RESERVED:
        return f"Имя «{name}» зарезервировано в Windows (CON, NUL, COM1 и т.п.). Выберите другое имя."
    if len(name) > 255:
        return "Слишком длинное имя файла (больше 255 символов). Выберите имя короче."
    return ""


@contextmanager
def staged_pdf(doc: pymupdf.Document, out_path: str, inputs=()):
    """Записывает PDF рядом с целью. Вызывающий переносит готовый файл через os.replace."""
    check_output_path(out_path, inputs)
    d = os.path.dirname(os.path.abspath(out_path))
    name = os.path.basename(out_path)
    # короткое имя временного файла: длинное имя результата + «.tmp» не должно упереться в предел длины
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=d, prefix="~pdftool.", suffix=".tmp", delete=False) as f:
            tmp = f.name
        _repair_smasks(doc)
        doc.save(tmp, garbage=3, deflate=True)
        yield tmp
    except PermissionError as e:
        raise PdfError(f"Не удалось записать «{name}»: файл открыт в другой программе "
                       "(закройте его) или нет прав на запись в эту папку.") from e
    except OSError as e:
        raise PdfError(f"Не удалось записать «{name}». " + human_error(e).split("\n")[0]) from e
    except RuntimeError as e:      # ошибки MuPDF при записи (нет места, сбой диска)
        raise PdfError(f"Не удалось записать «{name}». " + human_error(e)) from e
    finally:
        if tmp is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass


def save_doc(doc: pymupdf.Document, out_path: str, inputs: list[str] | tuple[str, ...] = ()) -> str:
    """Атомарно сохраняет PDF, защищая входные файлы от перезаписи."""
    with staged_pdf(doc, out_path, inputs) as tmp:
        os.replace(tmp, out_path)
    return out_path


def page_user_unit(page: pymupdf.Page) -> float:
    """Сколько физических пунктов занимает одна единица содержимого страницы."""
    doc = page.parent
    kind, value = doc.xref_get_key(page.xref, "UserUnit")
    if kind == "xref":
        value = doc.xref_object(int(value.split()[0]))
    try:
        unit = float(value)
    except ValueError:
        return 1.0
    return unit if unit > 0 else 1.0


def page_derotation(page: pymupdf.Page) -> pymupdf.Matrix:
    """Из видимой области в координаты листа без /Rotate; обе системы в физических пунктах."""
    unrotate = pymupdf.Matrix(-page.rotation)
    # page.derotation_matrix берёт сдвиг из CropBox до применения /UserUnit.
    turned = page.rect * unrotate
    unrotate.e, unrotate.f = -turned.x0, -turned.y0
    return unrotate


_INLINE_EI = re.compile(rb"(?:^|[\x00\t\n\f\r ])EI(?:[\x00\t\n\f\r ]|$)")


def _rotate_overlay(png: bytes, mask: bytes | None, display_rect: pymupdf.Rect, angle: float):
    """Поворачивает оттиск вокруг центра рамки. angle — градусы по часовой стрелке на экране."""
    try:
        turn = float(angle)
    except (TypeError, ValueError):
        turn = 0.0
    if not turn or abs(turn) < 0.05:
        return png, mask, pymupdf.Rect(display_rect)
    image = _stamp_image(png, mask)
    rotated = image.rotate(-turn, expand=True, resample=Image.Resampling.BICUBIC)
    sx = rotated.width / max(image.width, 1)
    sy = rotated.height / max(image.height, 1)
    box = pymupdf.Rect(display_rect)
    cx, cy = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
    hw, hh = box.width * sx / 2, box.height * sy / 2
    buf = io.BytesIO()
    rotated.save(buf, "PNG")
    return buf.getvalue(), None, pymupdf.Rect(cx - hw, cy - hh, cx + hw, cy + hh)


def insert_png(page: pymupdf.Page, display_rect: pymupdf.Rect, png: bytes, mask: bytes | None = None,
               *, image_xref: int = 0, angle: float = 0) -> int:
    """Рисует картинку в содержимое страницы так, как её видно на экране, с учётом /Rotate.

    display_rect — в координатах отображаемой страницы. Картинка не становится именованным
    XObject: прозрачность впекается в пиксели поверх уже нарисованного листа, и результат
    записывается inline-изображением в поток страницы. image_xref оставлен для старых вызовов
    и не используется: повторная вставка снова рисует те же пиксели.
    angle — наклон самого оттиска в градусах по часовой стрелке, страница не крутится."""
    del image_xref
    png, mask, display_rect = _rotate_overlay(png, mask, display_rect, angle)
    rot = page.rotation % 360
    target = display_rect
    if rot:
        target = display_rect * page_derotation(page)
        # MuPDF учитывает смещение CropBox при вставке на неповёрнутую страницу.
        page.set_rotation(0)
    try:
        uncover(page, target)
        _paint_png(page, target, png, mask, rot)
    finally:
        if rot:
            page.set_rotation(rot)
    return 0


def _stamp_image(png: bytes, mask: bytes | None) -> Image.Image:
    image = Image.open(io.BytesIO(png)).convert("RGBA")
    if mask is None:
        return image
    alpha = Image.open(io.BytesIO(mask)).convert("L")
    if alpha.size != image.size:
        alpha = alpha.resize(image.size, Image.Resampling.NEAREST)
    image.putalpha(alpha)
    return image


def _orient_stamp(image: Image.Image, rot: int) -> Image.Image:
    """Поворачивает оттиск так, чтобы после /Rotate страницы он стоял как на экране."""
    turn = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180,
            270: Image.Transpose.ROTATE_270}.get(rot)
    return image.transpose(turn) if turn else image


def _inline_payload(raw: bytes) -> tuple[str, bytes]:
    payload = zlib.compress(raw, 6)
    if _INLINE_EI.search(payload):
        return "ASCIIHexDecode", raw.hex().encode("ascii")
    return "FlateDecode", payload


def _inline_image_ops(image: Image.Image, pdf_rect: pymupdf.Rect, *, gray: bool = False, prefix: str = "") -> bytes:
    raw = image.tobytes() if gray else image.convert("RGB").tobytes()
    filt, payload = _inline_payload(raw)
    space = "/G" if gray else "/RGB"
    header = (
        f"q\n{prefix}{_num(pdf_rect.width)} 0 0 {_num(pdf_rect.height)} {_num(pdf_rect.x0)} {_num(pdf_rect.y0)} cm\n"
        f"BI\n/W {image.width}\n/H {image.height}\n/CS {space}\n/BPC 8\n/F /{filt}\n/L {len(payload)}\nID\n"
    ).encode("latin-1")
    return header + payload + b"\nEI\nQ\n"


def _soft_mask_gs(page: pymupdf.Page, pdf_rect: pymupdf.Rect, alpha: Image.Image) -> str:
    """Маска прозрачности — группа в ExtGState, не изображение страницы и не /SMask у XObject."""
    doc = page.parent
    form = doc.get_new_xref()
    bbox = f"[{_num(pdf_rect.x0)} {_num(pdf_rect.y0)} {_num(pdf_rect.x1)} {_num(pdf_rect.y1)}]"
    doc.update_object(form, "<< /Type /XObject /Subtype /Form /BBox " + bbox
                      + " /Group << /S /Transparency /CS /DeviceGray >> >>")
    doc.update_stream(form, _inline_image_ops(alpha, pdf_rect, gray=True))
    _soft_mask_gs.n += 1
    name = f"PTsm{_soft_mask_gs.n}"
    _add_resource(page, "ExtGState", name,
                  f"<< /Type /ExtGState /SMask << /Type /Mask /S /Luminosity /G {form} 0 R >> >>")
    return f"/{name} gs\n"


_soft_mask_gs.n = 0


def _paint_png(page: pymupdf.Page, target: pymupdf.Rect, png: bytes, mask: bytes | None, rot: int) -> None:
    """Рисует оттиск inline-изображением в потоке страницы. Прозрачность — мягкая маска в ExtGState."""
    stamp = _orient_stamp(_stamp_image(png, mask), rot)
    target = pymupdf.Rect(target)
    if target.is_empty or target.is_infinite:
        return
    pdf_rect = (target * ~page.transformation_matrix).normalize()
    if pdf_rect.is_empty:
        return
    alpha = stamp.getchannel("A")
    prefix = "" if alpha.getextrema() == (255, 255) else _soft_mask_gs(page, pdf_rect, alpha)
    _append_content(page, _inline_image_ops(stamp, pdf_rect, prefix=prefix))


def _repair_smasks(doc: pymupdf.Document) -> None:
    """Перед любым сохранением: у всех масок прозрачности картинок — /DeviceGray. Файлы, сохранённые 1.5.0
    (маска ICCBased после ручной доработки), так чинятся при любой следующей операции: сжатие, объединение,
    текст, новая вставка. Трогаются только картинки (/SMask в ExtGState — другое и не меняется)."""
    for xref in range(1, doc.xref_length()):
        try:
            if doc.xref_get_key(xref, "Subtype") != ("name", "/Image"):
                continue
            kind, val = doc.xref_get_key(xref, "SMask")
            if kind != "xref":
                continue
            mask = int(val.split()[0])
            if (doc.xref_get_key(mask, "Subtype") == ("name", "/Image")
                    and doc.xref_get_key(mask, "ColorSpace") != ("name", "/DeviceGray")):
                doc.xref_set_key(mask, "ColorSpace", "/DeviceGray")
        except (RuntimeError, ValueError):
            continue                      # битый объект — не наш случай, сохраняем как есть


# Аннотации, которые нельзя «вклеить» в страницу: заметки и вложения потеряли бы свой текст/файл,
# ссылки и пометки удаления — не рисунок, поля формы обрабатываются отдельно.
_KEEP_ANNOTS = {"Text", "FileAttachment", "Sound", "Link", "Popup", "Redact", "Widget", "Movie", "Screen",
                "3D", "RichMedia", "PrinterMark", "TrapNet", "Watermark"}
_HIDDEN = 2 | 32           # флаги Hidden и NoView: аннотацию не видно, она ничего не закрывает


def uncover(page: pymupdf.Page, rect: pymupdf.Rect) -> int:
    """Чтобы то, что сейчас добавится в содержимое страницы на место rect, было видно, как в окне программы.

    Аннотации и поля формы любой программа просмотра рисует поверх содержимого страницы, и белая заливка
    поля или прямоугольника закрыла бы вставку. Поэтому только для тех, что пересекают rect:
    • поля формы (текст, флажки, списки) остаются полями со своим значением; их заливка (/MK /BG) переходит
      в саму страницу под вставку, а внешний вид поля пересоздаётся без заливки;
    • прочие видимые аннотации (прямоугольник, надпись, штамп…) вклеиваются в страницу ровно в том виде, как
      выглядели, — уже под вставкой. Остальные аннотации и поля страницы не трогаются.
    Возвращает, сколько объектов изменено. rect — в координатах неповёрнутой страницы (как annot.rect)."""
    rect = pymupdf.Rect(rect)
    changed = 0
    for widget in list(page.widgets() or ()):
        if widget.rect.intersects(rect) and _clear_widget_background(page, widget):
            changed += 1
    flatten = [a for a in (page.annots() or ())
               if a.rect.intersects(rect) and not (a.flags & _HIDDEN) and a.type[1] not in _KEEP_ANNOTS]
    for annot in flatten:
        if _flatten_annot(page, annot):
            changed += 1
    return changed


def _clear_widget_background(page, widget) -> bool:
    doc = page.parent
    if widget.field_type not in (pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.PDF_WIDGET_TYPE_CHECKBOX,
                                 pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON, pymupdf.PDF_WIDGET_TYPE_COMBOBOX,
                                 pymupdf.PDF_WIDGET_TYPE_LISTBOX):
        return False          # кнопки с картинкой и поля подписи пересоздавать нельзя
    flags = doc.xref_get_key(widget.xref, "F")
    if doc.xref_get_key(widget.xref, "MK/BG")[0] != "array" or (flags[0] == "int" and int(flags[1]) & _HIDDEN):
        return False
    xref = widget.xref
    # Заливка поля переходит в саму страницу (под вставку): страница выглядит как раньше, а поле
    # остаётся полем со своим значением и больше ничего не закрывает.
    found = _ap_background(doc, xref)
    if found is not None:
        paint, rect, stripped = found
        _append_content(page, f"q {paint} {_rect_ops(rect)} re f Q\n".encode())
        doc.xref_set_key(xref, "MK/BG", "null")
        for sx, data in stripped.items():
            doc.update_stream(sx, data)     # внешний вид тот же — значение, рамка, галочка, — без фона
        return True
    # Внешний вид необычный — пересоздаём его без заливки (значение остаётся, вид может чуть измениться).
    try:
        bg = _numbers(doc.xref_get_key(xref, "MK/BG")[1])
        x0, y0, x1, y1 = _numbers(doc.xref_get_key(xref, "Rect")[1])
    except (ValueError, TypeError):
        return False
    op = {1: "g", 3: "rg", 4: "k"}.get(len(bg))
    if op is None:
        return False
    rect = pymupdf.Rect(x0, y0, x1, y1).normalize()
    _append_content(page, f"q {' '.join(_num(v) for v in bg)} {op} {_rect_ops(rect)} re f Q\n".encode())
    bs = doc.xref_get_key(xref, "BS")
    doc.xref_set_key(xref, "MK/BG", "null")
    fresh = next((w for w in page.widgets() if w.xref == xref), None)
    if fresh is None:
        return False
    fresh.fill_color = None
    fresh.update()
    if bs[0] != "null":
        doc.xref_set_key(xref, "BS", bs[1])     # PyMuPDF при update() меняет толщину рамки 0 → 1
    return True


def _rect_ops(rect) -> str:
    return " ".join(_num(v) for v in (rect.x0, rect.y0, rect.width, rect.height))


_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)"
_BG_FILL = re.compile(rf"((?:{_NUM}\s+){{1,4}}(?:rg|g|k))\s+({_NUM})\s+({_NUM})\s+({_NUM})\s+({_NUM})\s+re\s+f\*?(?=\s|$)")


def _ap_streams(doc, xref) -> dict:
    """Потоки внешнего вида /AP /N: {состояние: xref}; у простого поля состояние — ""."""
    kind, val = doc.xref_get_key(xref, "AP/N")
    if kind == "xref":
        return {"": int(val.split()[0])}
    if kind == "dict":
        return {k: int(n) for k, n in re.findall(r"/([^\s/<>\[\]()]+)\s+(\d+)\s+0\s+R", val)}
    return {}


def _form_matrix(doc, annot_xref, form) -> pymupdf.Matrix | None:
    """Как внешний вид ложится на страницу (PDF 32000, 12.5.5): Matrix формы × подгонка BBox к /Rect."""
    try:
        x0, y0, x1, y1 = _numbers(doc.xref_get_key(annot_xref, "Rect")[1])
        bbox = _numbers(doc.xref_get_key(form, "BBox")[1])
        m = doc.xref_get_key(form, "Matrix")
        mat = pymupdf.Matrix(*_numbers(m[1])) if m[0] == "array" else pymupdf.Matrix(1, 0, 0, 1, 0, 0)
    except (ValueError, TypeError):
        return None
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    box = (pymupdf.Rect(*bbox) * mat).normalize()
    if box.is_empty or x1 <= x0 or y1 <= y0:
        return None
    sx, sy = (x1 - x0) / box.width, (y1 - y0) / box.height
    return mat * pymupdf.Matrix(sx, 0, 0, sy, x0 - box.x0 * sx, y0 - box.y0 * sy)


def _ap_background(doc, xref):
    """Фон в готовом внешнем виде поля: первая крупная заливка прямоугольником в каждом состоянии.
    → (цвет, прямоугольник на странице в координатах PDF, {xref: поток без фона}) или None."""
    streams = _ap_streams(doc, xref)
    state = doc.xref_get_key(xref, "AS")
    current = streams.get("") or streams.get(state[1].lstrip("/") if state[0] == "name" else "")
    if not current:
        return None
    result, stripped = None, {}
    for sx in set(streams.values()):
        try:
            data = doc.xref_stream(sx).decode("latin-1")
            bx0, by0, bx1, by1 = _numbers(doc.xref_get_key(sx, "BBox")[1])
        except (ValueError, TypeError, RuntimeError, AttributeError):
            return None
        m = _BG_FILL.search(data)
        if m is None:
            if re.search(r"\bre\s+f", data):
                return None                     # заливка есть, но не та, что мы понимаем
            continue
        x, y, w, h = (float(v) for v in m.groups()[1:])
        if w * h < .5 * abs(bx1 - bx0) * abs(by1 - by0):
            return None                         # маленькая заливка — это не фон
        stripped[sx] = (data[:m.end(1)] + data[m.end():]).encode("latin-1")
        if sx == current:
            mat = _form_matrix(doc, xref, sx)
            if mat is None:
                return None
            result = (m.group(1), (pymupdf.Rect(x, y, x + w, y + h) * mat).normalize())
    if result is None:
        return None
    return result[0], result[1], stripped


def _flatten_annot(page, annot) -> bool:
    """Рисует внешний вид аннотации (/AP /N) в содержимое страницы и удаляет саму аннотацию."""
    doc = page.parent
    kind, val = doc.xref_get_key(annot.xref, "AP/N")
    if kind == "dict":                                   # состояния (/AS) — берём текущее
        state = doc.xref_get_key(annot.xref, "AS")
        if state[0] != "name":
            return False
        kind, val = doc.xref_get_key(annot.xref, f"AP/N/{state[1].lstrip('/')}")
    if kind != "xref":
        return False
    form = int(val.split()[0])
    mat = _form_matrix(doc, annot.xref, form)
    if mat is None:
        return False
    # Do сам применяет /Matrix формы, поэтому в cm — только подгонка BBox к /Rect
    fm = doc.xref_get_key(form, "Matrix")
    own = pymupdf.Matrix(*_numbers(fm[1])) if fm[0] == "array" else pymupdf.Matrix(1, 0, 0, 1, 0, 0)
    fit = ~own * mat
    if doc.xref_get_key(form, "Subtype")[1] != "/Form":
        doc.xref_set_key(form, "Type", "/XObject")
        doc.xref_set_key(form, "Subtype", "/Form")
    name = f"PTannot{form}"
    _add_xobject(page, name, form)
    alpha = doc.xref_get_key(annot.xref, "CA")
    gs = ""
    if alpha[0] in ("int", "real") and float(alpha[1]) < 1:
        gs_name = f"PTca{form}"
        _add_resource(page, "ExtGState", gs_name, f"<</CA {_num(float(alpha[1]))}/ca {_num(float(alpha[1]))}>>")
        gs = f"/{gs_name} gs "
    nums = " ".join(_num(v) for v in fit)
    _append_content(page, f"q {gs}{nums} cm /{name} Do Q\n".encode())
    page.delete_annot(annot)
    return True


def _append_content(page, stream: bytes) -> None:
    """Дописывает поток в конец содержимого страницы (в координатах PDF, без учёта /Rotate)."""
    doc = page.parent
    if not page.is_wrapped:
        page.wrap_contents()
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, stream)
    refs = " ".join(f"{x} 0 R" for x in page.get_contents())
    doc.xref_set_key(page.xref, "Contents", f"[{refs} {xref} 0 R]")


def _num(v: float) -> str:
    """Число для потока PDF: без экспоненты (1e-05 PDF не понимает)."""
    text = f"{v:.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _numbers(text: str) -> list[float]:
    return [float(v) for v in text.strip("[] ").split()]


def _resources_xref(page) -> tuple[int, str]:
    """(xref, путь) словаря ресурсов страницы. Унаследованные ресурсы привязываются к самой странице."""
    doc = page.parent
    kind, val = doc.xref_get_key(page.xref, "Resources")
    if kind == "xref":
        return int(val.split()[0]), ""
    if kind == "dict":
        return page.xref, "Resources/"
    node = page.xref
    while True:
        parent = doc.xref_get_key(node, "Parent")
        if parent[0] != "xref":
            doc.xref_set_key(page.xref, "Resources", "<<>>")
            return page.xref, "Resources/"
        node = int(parent[1].split()[0])
        kind, val = doc.xref_get_key(node, "Resources")
        if kind in ("xref", "dict"):
            doc.xref_set_key(page.xref, "Resources", val)
            return _resources_xref(page)


def _add_resource(page, category: str, name: str, value: str) -> None:
    doc = page.parent
    holder, prefix = _resources_xref(page)
    kind, val = doc.xref_get_key(holder, prefix + category)
    if kind == "xref":
        doc.xref_set_key(int(val.split()[0]), name, value)
    elif kind == "dict":
        doc.xref_set_key(holder, f"{prefix}{category}/{name}", value)
    else:
        doc.xref_set_key(holder, prefix + category, f"<</{name} {value}>>")


def _add_xobject(page, name: str, xref: int) -> None:
    _add_resource(page, "XObject", name, f"{xref} 0 R")
