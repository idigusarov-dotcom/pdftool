"""Чужой файл → PDF, с которым уже умеет работать программа.

Word, Excel и PowerPoint читает MuPDF (тот же движок, что открывает PDF) и переводит в PDF.
Картинки собираются в страницы здесь: так сохраняются поворот с телефона и несколько кадров.
Исходный файл не меняется. Дальше открытие, правки и сохранение идут обычным путём PDF.
"""
from __future__ import annotations

import csv
import html
import io
import os
import posixpath
import re
import tempfile
import zipfile
import zlib
import xml.etree.ElementTree as ET
from collections.abc import Callable
from functools import lru_cache

import pymupdf
from PIL import Image, ImageOps

from .logsetup import log
from .pdfutil import MAX_RENDER_SIDE, PdfError, open_pdf
from .resources import resource

# То, что диалог «Открыть» показывает и что можно перетащить в окно.
WORD = (".docx", ".docm", ".dotx")
SLIDES = (".pptx", ".pptm", ".potx", ".ppsx")
SHEETS = (".xlsx", ".xlsm", ".xltx")
IMAGES = (".png", ".jpg", ".jpeg", ".jfif", ".gif", ".bmp", ".tif", ".tiff", ".webp")
# Редкие картинки: MuPDF открывает их сам, в диалоге они тоже есть.
EXTRA_IMAGES = (".pnm", ".ppm", ".pgm", ".pbm", ".jp2", ".jpx")
TEXT = (".txt", ".csv", ".html", ".htm")
DRAWINGS = (".svg",)
OPEN_EXTS = (".pdf",) + WORD + SLIDES + SHEETS + IMAGES + EXTRA_IMAGES + TEXT + DRAWINGS

# Старые и чужие офисные форматы: честно говорим, во что пересохранить.
LEGACY = {
    ".doc": (".docx", "Word"),
    ".dot": (".docx", "Word"),
    ".xls": (".xlsx", "Excel"),
    ".xlt": (".xlsx", "Excel"),
    ".ppt": (".pptx", "PowerPoint"),
    ".pps": (".pptx", "PowerPoint"),
    ".odt": (".docx", "текстовый документ"),
    ".ods": (".xlsx", "таблица"),
    ".odp": (".pptx", "презентация"),
    ".rtf": (".docx", "документ"),
}
DROP_EXTS = OPEN_EXTS + tuple(LEGACY)

OPEN_FILTER = "Документы и картинки (" + " ".join("*" + ext for ext in OPEN_EXTS) + ")"
IMAGE_FILTER = "Картинки (" + " ".join("*" + ext for ext in IMAGES) + ")"

_A4 = (595.0, 842.0)
_A4_LAND = (842.0, 595.0)
_WIDE = (960.0, 540.0)   # слайд 13,333×7,5 дюйма
_EMU = 12700            # единиц EMU в одном пункте PDF

_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"

# pdf, полученный переводом → исходный файл. Нужен, чтобы «Сохранить» предлагал папку оригинала,
# а не временную, и показывал знакомое имя.
_ORIGIN: dict[str, str] = {}
_CACHE: dict[tuple, str] = {}
# Вкладка может всё ещё пользоваться предыдущей версией исходника. Держим все
# её преобразования до выхода из программы и затем удаляем временные файлы.
_IMPORT_DIRS: list[tempfile.TemporaryDirectory] = []


def suffix(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def is_pdf(path: str) -> bool:
    return suffix(path) == ".pdf"


def is_supported(path: str) -> bool:
    return suffix(path) in OPEN_EXTS


def is_image(path: str) -> bool:
    """Картинка, которую можно поставить на страницу, а не только открыть как документ."""
    return suffix(path) in IMAGES


def legacy_message(path: str) -> str:
    item = LEGACY.get(suffix(path))
    if not item:
        return ""
    modern, kind = item
    name = os.path.basename(path) or path
    return (f"Файл «{name}» ({kind}) так открыть нельзя. Сохраните его как {modern} "
            "и откройте снова.")


def opened_from(path: str) -> str:
    """Исходный файл, если `path` — PDF, собранный из него. Иначе сам `path`."""
    if not path:
        return path
    return _ORIGIN.get(os.path.normcase(os.path.abspath(path)), path)


def file_label(path: str) -> str:
    """Имя для подписи на экране: у переведённого файла — исходное, не временное."""
    return os.path.basename(opened_from(path)) or os.path.basename(path or "") or path


def ensure_pdf_path(path: str, *, converter: Callable[[str, str], None] | None = None) -> str:
    """Путь PDF для обычного открытия. PDF возвращается как есть.
    Остальное переводится во временный PDF; исходный файл не меняется."""
    if is_pdf(path):
        return path
    name = os.path.basename(path) or path
    if not path or not os.path.isfile(path):
        raise PdfError(f"Файл «{name}» не найден. Возможно, его переместили или удалили.")
    message = legacy_message(path)
    if message:
        raise PdfError(message)
    if not is_supported(path):
        raise PdfError(f"Файл «{name}» такого формата открыть нельзя. Подойдут PDF, документы Word, "
                       "таблицы Excel, презентации PowerPoint, текст и картинки.")
    if os.path.getsize(path) == 0:
        raise PdfError(f"Файл «{name}» пустой (0 байт). Скорее всего, он не докачался или повреждён.")
    if _office_encrypted(path):
        raise PdfError(f"Файл «{name}» защищён паролем. Снимите пароль и откройте снова.")
    try:
        st = os.stat(path)
        key = (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size)
    except OSError as exc:
        raise PdfError(f"Файл «{name}» не читается: {exc.strerror or exc}.") from exc
    cached = _CACHE.get(key)
    if cached and os.path.isfile(cached):
        return cached
    folder = tempfile.TemporaryDirectory(prefix="pdftool-", ignore_cleanup_errors=True)
    dest = os.path.join(folder.name, _stem(path) + ".pdf")
    try:
        (converter or convert_file)(path, dest)
    except BaseException:
        # В том числе при отмене во время записи: в кэш попадают только готовые PDF.
        folder.cleanup()
        raise
    _IMPORT_DIRS.append(folder)
    _CACHE[key] = dest
    _ORIGIN[os.path.normcase(os.path.abspath(dest))] = os.path.abspath(path)
    return dest


def convert_file(path: str, dest: str) -> None:
    try:
        data = _to_pdf_bytes(path)
    except PdfError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("Не переведён в PDF %s: %s", path, exc)
        raise _convert_error(path, exc) from exc
    if not data.startswith(b"%PDF-"):
        raise PdfError(f"Не удалось сделать PDF из «{os.path.basename(path)}».")
    with open(dest, "xb") as out:
        out.write(data)
    del data
    with open_pdf(dest):
        pass


def _stem(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0].strip() or "документ"
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).rstrip(" .") or "документ"
    return stem[:80]


def _kind(path: str) -> str:
    ext = suffix(path)
    if ext in WORD:
        return "документ Word"
    if ext in SLIDES:
        return "презентация PowerPoint"
    if ext in SHEETS:
        return "таблица Excel"
    if ext in IMAGES or ext in EXTRA_IMAGES:
        return "картинка"
    if ext == ".csv":
        return "таблица CSV"
    if ext in (".html", ".htm"):
        return "страница HTML"
    if ext == ".svg":
        return "рисунок SVG"
    if ext == ".txt":
        return "текстовый файл"
    return "файл"


def _convert_error(path: str, exc: Exception) -> PdfError:
    name = os.path.basename(path) or path
    low = (str(exc) + " " + str(getattr(exc, "__cause__", "") or "")).lower()
    if "password" in low or "encrypt" in low:
        return PdfError(f"Файл «{name}» защищён паролем. Снимите пароль и откройте снова.")
    return PdfError(f"Не удалось открыть «{name}»: файл повреждён или это не {_kind(path)}.")


def _office_encrypted(path: str) -> bool:
    if suffix(path) not in WORD + SLIDES + SHEETS:
        return False
    try:
        with zipfile.ZipFile(path) as package:
            names = set(package.namelist())
    except zipfile.BadZipFile:
        return False
    return "EncryptionInfo" in names or "EncryptedPackage" in names


def _to_pdf_bytes(path: str) -> bytes:
    ext = suffix(path)
    if ext in SLIDES:
        return _slides_pdf(path)
    if ext in WORD:
        width, height = _word_page(path)
        return _mupdf_bytes(path, filetype="docx", width=width, height=height)
    if ext in SHEETS:
        width, height = _sheet_page(path)
        return _mupdf_bytes(path, filetype="xlsx", width=width, height=height)
    if ext in IMAGES:
        return _image_pdf(path)
    if ext in EXTRA_IMAGES:
        return _mupdf_bytes(path)
    if ext == ".svg":
        return _mupdf_bytes(path, filetype="svg")
    if ext == ".csv":
        return _mupdf_bytes(path, stream=_csv_html(path).encode("utf-8"), filetype="html",
                            width=_A4_LAND[0], height=_A4_LAND[1])
    if ext in (".txt", ".html", ".htm"):
        raw = _read_bytes(path)
        text = _decode(raw)
        filetype = "html" if ext != ".txt" else "txt"
        width, height = _A4
        return _mupdf_bytes(path, stream=text.encode("utf-8"), filetype=filetype, width=width, height=height)
    raise PdfError(f"Файл «{os.path.basename(path)}» такого формата открыть нельзя.")


def _read_bytes(path: str) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except PermissionError as exc:
        name = os.path.basename(path) or path
        raise PdfError(f"Файл «{name}» сейчас нельзя прочитать: он открыт в другой программе без общего "
                       "доступа или нет прав на чтение. Закройте его там и попробуйте снова.") from exc
    except OSError as exc:
        name = os.path.basename(path) or path
        raise PdfError(f"Файл «{name}» не читается: {exc.strerror or exc}.") from exc


def _decode(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1251")


def _mupdf_bytes(path: str, *, filetype: str | None = None, stream: bytes | None = None,
                 width: float = 0, height: float = 0) -> bytes:
    kwargs = {}
    if filetype:
        kwargs["filetype"] = filetype
    if width and height:
        kwargs["width"] = width
        kwargs["height"] = height
    try:
        if stream is None:
            doc = pymupdf.open(path, **kwargs)
        else:
            doc = pymupdf.open(stream=stream, **kwargs)
    except Exception as exc:  # noqa: BLE001
        raise _convert_error(path, exc) from exc
    try:
        if doc.page_count < 1:
            raise PdfError(f"В файле «{os.path.basename(path)}» нет страниц.")
        data = doc.convert_to_pdf()
    except PdfError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _convert_error(path, exc) from exc
    finally:
        doc.close()
    return _finish(data, path)


def _finish(data: bytes, source: str) -> bytes:
    doc = pymupdf.open("pdf", data)
    try:
        return _document_bytes(doc, source)
    finally:
        doc.close()


def _document_bytes(doc: pymupdf.Document, source: str) -> bytes:
    meta = dict(doc.metadata or {})
    meta["title"] = _stem(source)
    meta["creator"] = "PDF-помощник"
    try:
        doc.set_metadata(meta)
    except (RuntimeError, ValueError):
        pass
    return doc.tobytes(garbage=3, deflate=True)


def _word_page(path: str) -> tuple[float, float]:
    """Размер листа из документа (в пунктах). Нет размера — обычный A4."""
    try:
        with zipfile.ZipFile(path) as package:
            root = ET.fromstring(package.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError, OSError):
        return _A4
    found = [el for el in root.iter(f"{{{_W}}}pgSz")]
    if not found:
        return _A4
    el = found[-1]
    try:
        width = int(el.get(f"{{{_W}}}w") or 0) / 20
        height = int(el.get(f"{{{_W}}}h") or 0) / 20
    except ValueError:
        return _A4
    if not 72 <= width <= 2000 or not 72 <= height <= 2000:
        return _A4
    return width, height


def _sheet_page(path: str) -> tuple[float, float]:
    """Лист книги — альбомный A4, если в первом листе не задан портрет."""
    try:
        with zipfile.ZipFile(path) as package:
            sheets = sorted(name for name in package.namelist() if name.startswith("xl/worksheets/sheet"))
            if not sheets:
                return _A4_LAND
            root = ET.fromstring(package.read(sheets[0]))
    except (zipfile.BadZipFile, ET.ParseError, OSError):
        return _A4_LAND
    setup = root.find(f"{{{_S}}}pageSetup")
    if setup is not None and setup.get("orientation") == "portrait":
        return _A4
    return _A4_LAND


def _csv_html(path: str) -> str:
    text = _decode(_read_bytes(path))
    sample = text[:8192]
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    body = ["<html><head><meta charset='utf-8'></head><body><table border='1'>"]
    for row in rows:
        if not any(cell.strip() for cell in row):
            continue
        cells = "".join(f"<td>{html.escape(cell)}</td>" for cell in row)
        body.append(f"<tr>{cells}</tr>")
    body.append("</table></body></html>")
    if len(body) == 3:
        body = ["<html><body><p>Пустая таблица</p></body></html>"]
    return "".join(body)


def _image_pdf(path: str) -> bytes:
    name = os.path.basename(path) or path
    doc = pymupdf.open()
    try:
        try:
            with Image.open(path) as im:
                count = getattr(im, "n_frames", 1) or 1
                for index in range(count):
                    try:
                        im.seek(index)
                    except EOFError:
                        break
                    frame = ImageOps.exif_transpose(im)
                    _add_image_page(doc, frame if frame is not im else frame.copy(), im.info)
        except Image.DecompressionBombError as exc:
            raise PdfError(f"Картинка «{name}» слишком большая. Уменьшите её и попробуйте снова.") from exc
        except (OSError, ValueError, SyntaxError) as exc:
            raise PdfError(f"Не удалось открыть картинку «{name}»: файл повреждён или это не изображение.") from exc
        if doc.page_count < 1:
            raise PdfError(f"В картинке «{name}» нет изображения.")
        return _document_bytes(doc, path)
    finally:
        doc.close()


def _add_image_page(doc: pymupdf.Document, frame: Image.Image, info: dict) -> None:
    # У экспортированного листа DPI задаёт физический размер даже после
    # ограничения растра. Прежний предел 20 дюймов нужен только без надёжного DPI.
    dpi = frame.info.get("dpi") or (info or {}).get("dpi")
    try:
        xdpi = float(dpi[0])
    except (TypeError, ValueError, IndexError):
        xdpi = 0
    if not 36 <= xdpi <= 1200:
        xdpi, limit = 96, 1440
    else:
        limit = 14400  # стандартный предел PDF без UserUnit
    scale = min(72.0 / xdpi, limit / max(frame.size))
    width, height = frame.width * scale, frame.height * scale
    if max(frame.size) > MAX_RENDER_SIDE:
        frame = frame.copy()
        frame.thumbnail((MAX_RENDER_SIDE, MAX_RENDER_SIDE), Image.Resampling.LANCZOS)
    if width < 1 or height < 1:
        return
    if frame.mode == "P":
        frame = frame.convert("RGBA" if "transparency" in frame.info else "RGB")
    elif frame.mode in ("RGBA", "LA"):
        frame = frame.convert("RGBA")
    elif frame.mode != "RGB":
        frame = frame.convert("RGB")
    page = doc.new_page(width=width, height=height)
    if frame.mode == "RGB":
        rgb = frame.tobytes()
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, frame.width, frame.height, rgb, False)
        xref = page.insert_image(page.rect, pixmap=pixmap)
        if doc.xref_get_key(xref, "Filter")[0] == "null":
            # Сжимаем кадр сейчас: иначе все распакованные кадры живут до записи PDF.
            packed = zlib.compress(rgb, level=1)
            if len(packed) < len(rgb):
                doc.update_stream(xref, packed, compress=False)
                doc.xref_set_key(xref, "Filter", "/FlateDecode")
    else:
        buf = io.BytesIO()
        frame.save(buf, "PNG")
        page.insert_image(page.rect, stream=buf.getvalue())


@lru_cache(maxsize=1)
def _inter() -> bytes:
    with open(resource("ui", "assets", "fonts", "Inter-Regular.ttf"), "rb") as fh:
        return fh.read()


def _slides_pdf(path: str) -> bytes:
    try:
        return _pptx_bytes(path)
    except PdfError:
        raise
    except Exception as exc:  # noqa: BLE001 — сломанная вёрстка слайда не должна терять текст
        log.warning("Слайды «%s» собраны как текст: %s", os.path.basename(path), exc)
        return _mupdf_bytes(path, filetype="pptx", width=_WIDE[0], height=_WIDE[1])


def _pptx_bytes(path: str) -> bytes:
    name = os.path.basename(path) or path
    font = _inter()
    with zipfile.ZipFile(path) as package:
        try:
            root = ET.fromstring(package.read("ppt/presentation.xml"))
        except KeyError as exc:
            raise PdfError(f"Не удалось открыть «{name}»: это не презентация PowerPoint.") from exc
        rels = _relationships(package, "ppt/presentation.xml")
        slides = []
        for el in root.iter(f"{{{_P}}}sldId"):
            rid = el.get(f"{{{_R}}}id")
            if rid and rid in rels:
                slides.append(rels[rid])
        size = root.find(f"{{{_P}}}sldSz")
        if size is not None:
            try:
                width = int(size.get("cx") or 0) / _EMU
                height = int(size.get("cy") or 0) / _EMU
            except ValueError:
                width, height = _WIDE
        else:
            width, height = _WIDE
        if not 72 <= width <= 2000 or not 72 <= height <= 2000:
            width, height = _WIDE
        if not slides:
            raise PdfError(f"В презентации «{name}» нет слайдов.")
        doc = pymupdf.open()
        try:
            for part in slides:
                page = doc.new_page(width=width, height=height)
                page.insert_font(fontname="FInter", fontbuffer=font)
                try:
                    slide = ET.fromstring(package.read(part))
                except KeyError:
                    continue
                tree = slide.find(f".//{{{_P}}}spTree")
                slide_rels = _relationships(package, part)
                if tree is not None:
                    _draw_shapes(page, tree, (0.0, 0.0, 1.0, 1.0), package, slide_rels)
            if doc.page_count < 1:
                raise PdfError(f"В презентации «{name}» нет слайдов.")
            return _document_bytes(doc, path)
        finally:
            doc.close()


def _relationships(package: zipfile.ZipFile, part: str) -> dict[str, str]:
    folder, leaf = posixpath.split(part)
    rels_part = posixpath.normpath(posixpath.join(folder, "_rels", leaf + ".rels"))
    try:
        root = ET.fromstring(package.read(rels_part))
    except KeyError:
        return {}
    found = {}
    for el in root.iter(f"{{{_REL}}}Relationship"):
        rid, target = el.get("Id"), el.get("Target")
        if not rid or not target or el.get("TargetMode") == "External":
            continue
        if target.startswith("/"):
            full = posixpath.normpath(target.lstrip("/"))
        else:
            full = posixpath.normpath(posixpath.join(folder, target))
        found[rid] = full
    return found


def _draw_shapes(page, container, transform, package, rels) -> None:
    cursor = {"y": 36.0}
    for child in list(container):
        if child.tag == f"{{{_P}}}grpSp":
            _draw_shapes(page, child, _group_transform(child, transform), package, rels)
        elif child.tag == f"{{{_P}}}pic":
            _draw_picture(page, child, transform, package, rels)
        elif child.tag in (f"{{{_P}}}sp", f"{{{_P}}}graphicFrame", f"{{{_P}}}cxnSp"):
            _draw_text(page, child, transform, cursor)


def _group_transform(group, parent):
    xfrm = group.find(f"{{{_P}}}grpSpPr/{{{_A}}}xfrm")
    if xfrm is None:
        return parent
    off = xfrm.find(f"{{{_A}}}off")
    ext = xfrm.find(f"{{{_A}}}ext")
    ch_off = xfrm.find(f"{{{_A}}}chOff")
    ch_ext = xfrm.find(f"{{{_A}}}chExt")
    if off is None or ext is None:
        return parent
    ox, oy = float(off.get("x") or 0), float(off.get("y") or 0)
    cw, ch = float(ext.get("cx") or 0), float(ext.get("cy") or 0)
    if ch_off is None:
        cox, coy = ox, oy
    else:
        cox, coy = float(ch_off.get("x") or 0), float(ch_off.get("y") or 0)
    if ch_ext is None:
        ccw, cch = cw or 1, ch or 1
    else:
        ccw, cch = float(ch_ext.get("cx") or 0) or 1, float(ch_ext.get("cy") or 0) or 1
    sx, sy = cw / ccw, ch / cch
    px, py, psx, psy = parent
    return (px + (ox - cox * sx) * psx, py + (oy - coy * sy) * psy, sx * psx, sy * psy)


def _box(el, transform):
    xfrm = None
    for path in (f"{{{_P}}}spPr/{{{_A}}}xfrm", f"{{{_P}}}grpSpPr/{{{_A}}}xfrm", f"{{{_P}}}xfrm"):
        xfrm = el.find(path)
        if xfrm is not None:
            break
    if xfrm is None:
        return None
    off, ext = xfrm.find(f"{{{_A}}}off"), xfrm.find(f"{{{_A}}}ext")
    if off is None or ext is None:
        return None
    x, y = float(off.get("x") or 0), float(off.get("y") or 0)
    w, h = float(ext.get("cx") or 0), float(ext.get("cy") or 0)
    px, py, sx, sy = transform
    x0, y0 = (px + x * sx) / _EMU, (py + y * sy) / _EMU
    return pymupdf.Rect(x0, y0, x0 + w * sx / _EMU, y0 + h * sy / _EMU)


def _shape_text(el) -> tuple[str, float]:
    lines = []
    for paragraph in el.iter(f"{{{_A}}}p"):
        parts = [node.text for node in paragraph.iter(f"{{{_A}}}t") if node.text]
        line = "".join(parts).strip()
        if line:
            lines.append(line)
    size = 18.0
    sz = next(el.iter(f"{{{_A}}}sz"), None)
    if sz is not None:
        try:
            size = max(8.0, min(48.0, int(sz.get("val") or 1800) / 100))
        except ValueError:
            size = 18.0
    return "\n".join(lines), size


def _draw_text(page, el, transform, cursor) -> None:
    text, size = _shape_text(el)
    if not text:
        return
    rect = _box(el, transform)
    if rect is not None:
        rect = rect & page.rect
    if rect is None or rect.is_empty or rect.width < 4 or rect.height < 4:
        y = cursor["y"]
        rect = pymupdf.Rect(36, y, page.rect.width - 36, min(page.rect.height - 18, y + size * 1.4 + 8))
        cursor["y"] = rect.y1 + 6
    for candidate in (size, max(8.0, size * 0.75), 12.0, 9.0):
        if page.insert_textbox(rect, text, fontname="FInter", fontsize=candidate, color=(0, 0, 0)) >= 0:
            return
    page.insert_text((rect.x0, min(page.rect.y1 - 4, rect.y0 + candidate)),
                     text.replace("\n", " "), fontname="FInter", fontsize=10, color=(0, 0, 0))


def _draw_picture(page, el, transform, package, rels) -> None:
    rect = _box(el, transform)
    if rect is None or rect.is_empty:
        return
    rect = rect & page.rect
    if rect.is_empty:
        return
    blip = next(el.iter(f"{{{_A}}}blip"), None)
    if blip is None:
        return
    rid = blip.get(f"{{{_R}}}embed")
    part = rels.get(rid or "")
    if not part:
        return
    try:
        data = package.read(part)
        page.insert_image(rect, stream=data, keep_proportion=True)
    except (KeyError, RuntimeError, ValueError, OSError):
        return
