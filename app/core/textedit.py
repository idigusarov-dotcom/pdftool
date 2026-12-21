"""Правки в координатах неповёрнутой PDF-страницы. Предпросмотр и запись используют один алгоритм."""
from __future__ import annotations

import hashlib
import re
import zlib
from dataclasses import dataclass, field, replace
from functools import lru_cache

import pymupdf as pdf

from .pages import reorder_pages
from .pdfutil import Cancelled, PdfError, check_output_path, file_stamp, open_pdf, page_derotation, page_user_unit, save_doc, uncover
from .resources import resource
from .scan_space import ScanInk


@dataclass(frozen=True)
class Target:
    rect: tuple
    text: str = ""
    font: str = "Inter"
    size: float = 12
    color: int = 0
    baseline: float | None = None
    horizontal: bool = True
    # Узкая полоса пересекает знаки строки, не захватывая выносные элементы соседней.
    cuts: tuple = ()
    # Точка опоры и направление строки в неповёрнутых координатах. Нужны, чтобы замена
    # легла вдоль строки, которая на экране горизонтальна, а в PDF идёт не вдоль оси X.
    origin: tuple | None = None
    writing: tuple = (1, 0)


@dataclass(frozen=True)
class Edit:
    page: int
    mode: str
    target: Target
    text: str
    font: str = "Как в документе"
    size: float = 12
    color: int = 0
    align: int = 0
    font_data: bytes | None = None
    # Линии «Рисовать» в режиме исправления скана: каждая — точки (x, y) без поворота страницы.
    strokes: tuple = ()
    # При расширении меняется область набора, а удаляется только исходное выделение.
    text_rect: tuple | None = None
    # Ориентация листа в момент набора определяет переносы и направление текста.
    page_rotation: int | None = None
    # Ретушь выделения — только RGB мазков и маска прозрачности в формате PNG.
    overlay: tuple[bytes, bytes] | None = field(default=None, repr=False)


class TextOverflow(PdfError):
    """Текст выходит за доступную область при заданном кегле."""


def bounds(page):
    return page.rect * page_derotation(page)


def _reads_across(page, direction) -> bool:
    """Строку можно править как строку: она идёт вдоль оси X файла или слева направо на экране.

    dir == (1, 0) — направление в неповёрнутом PDF, его правят и на повёрнутом листе.
    Строка, вставленная так, чтобы читаться горизонтально при /Rotate 90, 180 или 270,
    имеет другой dir, но на экране это обычная строка — её тоже можно заменить.
    """
    if tuple(direction) == (1, 0):
        return True
    dx, dy = direction
    m = page.rotation_matrix
    vx = m.a * dx + m.c * dy
    vy = m.b * dx + m.d * dy
    return abs(vx - 1) <= 1e-3 and abs(vy) <= 1e-3


def spans(page):
    flags = pdf.TEXTFLAGS_RAWDICT & ~pdf.TEXT_PRESERVE_IMAGES
    result = []
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        for line in block.get("lines", ()):
            for s in line["spans"]:
                chars = s["chars"]
                text = "".join(c["c"] for c in chars)
                if not text.strip():
                    continue
                cuts = []
                for char in chars:
                    box = pdf.Rect(char["bbox"])
                    if box.is_empty:
                        continue
                    y = (box.y0 + box.y1) / 2
                    cuts.append(((box.x0 + box.x1) / 2, y))
                direction = tuple(line["dir"])
                result.append(Target(tuple(s["bbox"]), text, s["font"], s["size"], s["color"],
                                     s["origin"][1], _reads_across(page, direction), tuple(cuts),
                                     tuple(s["origin"]), direction))
    return result


def _font_key(name):
    return name.split("+")[-1].replace("-", "").replace(" ", "").lower()


@lru_cache(maxsize=4)
def _inter(bold):
    filename = "Inter-SemiBold.ttf" if bold else "Inter-Regular.ttf"
    with open(resource("ui", "assets", "fonts", filename), "rb") as stream:
        buf = stream.read()
    return pdf.Font(fontbuffer=buf), buf


@lru_cache(maxsize=4)
def _custom_font(data):
    try:
        return pdf.Font(fontbuffer=data)
    except (ValueError, RuntimeError) as exc:
        raise PdfError("Не удалось прочитать файл шрифта.") from exc


def choose_font(page, edit):
    wanted = edit.target.font if edit.font == "Как в документе" else edit.font
    required = set(edit.text) - {"\n"}
    key = _font_key(wanted)

    def covers(font):
        return all(font.has_glyph(ord(c)) for c in required)

    if edit.font_data is not None:
        font = _custom_font(edit.font_data)
        if not covers(font):
            raise PdfError("Выбранный шрифт не содержит всех введённых символов.")
        return font, edit.font_data, font.name
    if edit.font == "Как в документе":
        for xref, _, _, base, *_ in page.get_fonts():
            if xref and _font_key(base) == key:
                _, _, _, buf = page.parent.extract_font(xref)
                if buf:
                    try:
                        font = pdf.Font(fontbuffer=buf)
                    except (RuntimeError, ValueError):
                        continue
                    if covers(font):
                        return font, buf, font.name
    aliases = {"helvetica": "helv", "timesroman": "tiro", "courier": "cour",
               "helveticabold": "hebo", "helveticaoblique": "heit", "timesbold": "tibo",
               "timesitalic": "tiit", "timesbolditalic": "tibi", "helveticaboldoblique": "hebi",
               "courierbold": "cobo", "courieroblique": "coit", "courierboldoblique": "cobi"}
    if key in aliases and all(c.isascii() or 0xa0 <= ord(c) <= 0xff for c in required):
        alias = aliases[key]
        return pdf.Font(alias), None, alias
    font, buf = _inter("bold" in key or "semibold" in key)
    if not covers(font):
        raise PdfError("В выбранном шрифте нет одного из символов. Выберите другой шрифт.")
    return font, buf, font.name


def line_limits(page, target, neighbours):
    r = pdf.Rect(target.rect)
    left, right = bounds(page).x0, bounds(page).x1
    y = (r.y0 + r.y1) / 2
    for other in neighbours:
        box = pdf.Rect(other.rect)
        if box.y0 < y < box.y1:
            if box.x0 >= r.x1 - .2:
                right = min(right, box.x0)
            if box.x1 <= r.x0 + .2:
                left = max(left, box.x1)
    # Учитываем вертикальные границы ячеек, даже когда соседняя ячейка пуста.
    for path in page.get_drawings():
        for item in path["items"]:
            if item[0] == "l":
                a, b = item[1:3]
                xs = [a.x] if abs(a.x - b.x) < .5 and min(a.y, b.y) <= y <= max(a.y, b.y) else []
            elif item[0] == "re" and item[1].y0 <= y <= item[1].y1:
                xs = (item[1].x0, item[1].x1)
            else:
                continue
            for x in xs:
                if x >= r.x1 - .1:
                    right = min(right, x)
                if x <= r.x0 + .1:
                    left = max(left, x)
    return left, right


def _display_limits(page, box, y, neighbours):
    """Левый и правый край строки в координатах экрана (строка там горизонтальна)."""
    rotation = ~page_derotation(page)
    left, right = page.rect.x0, page.rect.x1
    for other in neighbours:
        ob = (pdf.Rect(other.rect) * rotation).normalize()
        if ob.y0 < y < ob.y1:
            if ob.x0 >= box.x1 - .2:
                right = min(right, ob.x0)
            if ob.x1 <= box.x0 + .2:
                left = max(left, ob.x1)
    for path in page.get_drawings():
        for item in path["items"]:
            if item[0] == "l":
                a, b = item[1] * rotation, item[2] * rotation
                xs = [a.x] if abs(a.x - b.x) < .5 and min(a.y, b.y) <= y <= max(a.y, b.y) else []
            elif item[0] == "re":
                rr = (item[1] * rotation).normalize()
                xs = (rr.x0, rr.x1) if rr.y0 <= y <= rr.y1 else []
            else:
                continue
            for x in xs:
                if x >= box.x1 - .1:
                    right = min(right, x)
                if x <= box.x0 + .1:
                    left = max(left, x)
    return left, right


class _LineGeometry:
    """Соседние строки и границы ячеек неизменны, пока редактируется одна строка."""

    def __init__(self, page, target, targets):
        self.neighbours = list(targets) if targets is not None else spans(page)
        if target not in self.neighbours:
            raise PdfError("Текст страницы изменился. Выберите строку заново.")
        self.neighbours.remove(target)
        rect = pdf.Rect(target.rect)
        boxes = [pdf.Rect(t.rect) for t in self.neighbours]
        self.cuts = [pdf.Rect(cx-.02, cy-.02, cx+.02, cy+.02) for cx, cy in target.cuts]
        if self.cuts:
            extent = pdf.Rect(self.cuts[0])
            for cut in self.cuts[1:]:
                extent.include_rect(cut)
            if any(cut.intersects(box) for box in boxes if extent.intersects(box) for cut in self.cuts):
                raise PdfError("В этой области строки перекрываются. Выделите область вручную.")
        if page.rotation % 360 and tuple(target.writing) != (1, 0):
            rotation = ~page_derotation(page)
            rect = (rect * rotation).normalize()
            boxes = [(box * rotation).normalize() for box in boxes]
        self.obstacles = [box for box in boxes if not box.is_empty and not box.is_infinite and not rect.intersects(box)]
        self.limits = None
        self.display_y = None

    def overlaps(self, ink):
        if ink.is_empty or ink.is_infinite:
            return False
        # Rect.intersects пересоздаёт прямоугольник для каждой надписи при каждом вводе.
        return any(box.x0 < ink.x1 and ink.x0 < box.x1 and box.y0 < ink.y1 and ink.y0 < box.y1
                   for box in self.obstacles)

    def available(self, page, target, box=None, display_y=None):
        if self.limits is None or display_y != self.display_y:
            self.limits = (line_limits(page, target, self.neighbours) if box is None else
                           _display_limits(page, box, display_y, self.neighbours))
            self.display_y = display_y
        return self.limits


def _line_ink(font, text, size, x, baseline):
    """Фактические контуры символов, включая акценты и боковые выносы курсива."""
    glyphs = {char: font.glyph_bbox(ord(char)) for char in set(text)}
    x0 = x1 = pen = x
    y0 = y1 = baseline
    for char, advance in zip(text, font.char_lengths(text, fontsize=size)):
        rect = glyphs[char]
        x0 = min(x0, pen + rect.x0 * size)
        x1 = max(x1, pen + rect.x1 * size)
        y0 = min(y0, baseline - rect.y1 * size)
        y1 = max(y1, baseline - rect.y0 * size)
        pen += advance
    return pdf.Rect(x0, y0, max(x1, pen), y1)


def _place_upright(page, edit, font, size, geometry):
    """Куда поставить замену строки, которая на экране горизонтальна, а в PDF — нет.

    Считает место в координатах экрана (как для обычной строки) и возвращает точку
    в неповёрнутых координатах и рамку чернил там же."""
    derotation = page_derotation(page)
    rotation = ~derotation
    box = (pdf.Rect(edit.target.rect) * rotation).normalize()
    if edit.target.origin:
        y = (pdf.Point(edit.target.origin) * rotation).y
    else:
        y = box.y1 - size * 0.2
    left, right = geometry.available(page, edit.target, box, y)
    width = font.text_length(edit.text, fontsize=size)
    x = (box.x0, (box.x0 + box.x1 - width) / 2, box.x1 - width)[edit.align]
    ink_disp = _line_ink(font, edit.text, size, x, y)
    page_box = page.rect
    if ("\n" in edit.text or ink_disp.x0 < left - .1 or ink_disp.x1 > right + .1
            or ink_disp.y0 < page_box.y0 - .1 or ink_disp.y1 > page_box.y1 + .1
            or geometry.overlaps(ink_disp)):
        raise TextOverflow("Текст не помещается. Уменьшите размер или выберите область для абзаца.")
    point = pdf.Point(x, y) * derotation
    ink = (ink_disp * derotation).normalize()
    return (point.x, point.y), ink


def _protect(page, areas):
    for annot in page.annots() or ():
        if annot.type[0] == pdf.PDF_ANNOT_REDACT:
            raise PdfError("На странице есть неприменённые пометки удаления. Завершите их перед правкой.")
    protected = [w.rect for w in page.widgets() or ()]
    protected.extend(link["from"] * page_derotation(page) for link in page.get_links())
    if any(a.intersects(p) for a in areas for p in protected):
        raise PdfError("Область пересекает ссылку или поле формы. Уточните выделение.")


def pack_color(rgb):
    """(r, g, b) в долях 0..1 → целое, как у цвета текста в правке."""
    channels = [max(0, min(255, int(round(float(c) * 255)))) for c in rgb]
    return (channels[0] << 16) | (channels[1] << 8) | channels[2]


def _draw_pen(page, edit):
    """Линия поверх страницы цветом, взятым с ручки или маркера. Бумагу не закрашивает."""
    lines = [tuple(line) for line in edit.strokes if line]
    if not lines:
        raise PdfError("Нечего рисовать.")
    width = float(edit.size)
    if not 0.4 <= width <= 24:
        raise PdfError("Толщина линии должна быть от 0,4 до 24 пунктов.")
    rgb = tuple(((edit.color >> shift) & 255) / 255 for shift in (16, 8, 0))
    limit = bounds(page)
    slack = pdf.Rect(limit.x0 - 1, limit.y0 - 1, limit.x1 + 1, limit.y1 + 1)
    for line in lines:
        for x, y in line:
            if not slack.contains(pdf.Point(x, y)):
                raise PdfError("Линия выходит за страницу.")
    for line in lines:
        if len(line) == 1:
            page.draw_circle(pdf.Point(line[0]), width / 2, color=rgb, fill=rgb, width=0, overlay=True)
        else:
            page.draw_polyline([pdf.Point(p) for p in line], color=rgb, width=width,
                               lineCap=1, lineJoin=1, closePath=False, overlay=True)


def apply(page, edit):
    if edit.mode == "retouch":
        from .page_retouch import insert_patch
        if edit.overlay is None:
            raise PdfError("Пустая область правки.")
        insert_patch(page, edit.target.rect, edit.overlay)
        return
    if edit.mode == "pen":
        _draw_pen(page, edit)
        return
    if edit.mode == "field":
        for field in page.widgets() or ():
            if field.field_name == edit.target.text and field.rect == pdf.Rect(edit.target.rect):
                set_field(field, edit.text)
                return
        raise PdfError("Поле формы изменилось.")
    layout, areas, ink, name = prepare_text(page, edit)
    shape = layout(page) if edit.text else None
    if areas:
        _protect(page, areas)
        _clear_text(page, edit, areas)
        if shape is not None:
            shape = layout(page)
    if shape is not None:
        # белый фон поля формы или залитая аннотация иначе закрыли бы новый текст
        uncover(page, ink)
        shape.commit()
    return name


def _clear_text(page, edit, areas):
    for a in areas:
        page.add_redact_annot(a, fill=paper_color(page, a) if edit.mode == "scan" else False, cross_out=False)
    jpegs = _jpeg_images(page) if edit.mode == "scan" else {}
    page.apply_redactions(images=2 if edit.mode == "scan" else 0, graphics=0, text=0)
    if jpegs:
        _rejpeg_patched(page, jpegs)


def prepare_text(page, edit, *, targets=None, font_info=None, scan_ink=None, line_geometry=None):
    """Геометрия из исходной страницы; layout набирает тем же шрифтом на странице назначения."""
    r = pdf.Rect(edit.target.rect)
    box = pdf.Rect(edit.text_rect or r)
    if r.is_empty or box.is_empty or not bounds(page).contains(r) or not bounds(page).contains(box):
        raise PdfError("Область выходит за страницу.")
    font, buf, fontname = font_info or choose_font(page, edit)
    size = edit.size
    if not 1 <= size <= 400:
        raise PdfError("Размер текста должен быть от 1 до 400 пунктов.")
    rgb = tuple(((edit.color >> shift) & 255) / 255 for shift in (16, 8, 0))
    areas = []
    text_at = None
    text_rotate = 0
    if edit.mode == "line":
        if not edit.target.horizontal:
            raise PdfError("Для повёрнутой строки используйте выделение области.")
        geometry = line_geometry or _LineGeometry(page, edit.target, targets)
        areas = geometry.cuts
        if edit.text and edit.text_rect is None and page.rotation % 360 and tuple(edit.target.writing) != (1, 0):
            text_at, ink = _place_upright(page, edit, font, size, geometry)
            text_rotate = page.rotation % 360
        elif edit.text and edit.text_rect is None:
            left, right = geometry.available(page, edit.target)
            width = font.text_length(edit.text, fontsize=size)
            x = (r.x0, (r.x0 + r.x1 - width) / 2, r.x1 - width)[edit.align]
            y = edit.target.baseline
            ink = _line_ink(font, edit.text, size, x, y)
            if ("\n" in edit.text or ink.x0 < left - .1 or ink.x1 > right + .1
                    or ink.y0 < 0 or ink.y1 > bounds(page).y1
                    or geometry.overlaps(ink)):
                raise TextOverflow("Текст не помещается. Уменьшите размер или выберите область для абзаца.")
            text_at = (x, y)
    elif edit.mode in ("block", "scan"):
        if edit.mode == "block" and any(r.intersects(pdf.Rect(t.rect)) and
                                        not r.contains(pdf.Rect(t.rect)) for t in (targets if targets is not None else spans(page))):
            raise PdfError("Выделите строки абзаца целиком.")
        areas = [r]
    elif edit.mode != "add":
        raise PdfError("Неизвестная операция с текстом.")

    if edit.text_rect and any(box.intersects(pdf.Rect(t.rect)) and not r.intersects(pdf.Rect(t.rect))
                              for t in (targets if targets is not None else spans(page))):
        raise TextOverflow("Расширенная рамка перекрывает соседний текст.")
    if edit.mode == "scan" and edit.text and edit.text_rect:
        scan_ink = scan_ink or ScanInk(page, edit.target.rect, paper_color(page, r))
        if scan_ink.intersects(box * ~page_derotation(page)):
            raise TextOverflow("Расширенная рамка заходит на соседнюю надпись или рисунок на скане.")

    # После удаления текста MuPDF может пересоздать таблицу шрифтов страницы.
    if buf:
        fontname = "PT" + hashlib.sha256(buf).hexdigest()[:16]

    if text_at is None:
        # insert_textbox переносит широкое слово по буквам, но принимает даже букву шире всей рамки.
        width = box.height if page.rotation % 180 else box.width
        letters = {ch for ch in edit.text if not ch.isspace()}
        if any(font.text_length(ch, fontsize=size) > width + .001 for ch in letters):
            raise TextOverflow("Текст не помещается в рамку. Увеличьте область или уменьшите размер.")

    def layout(output):
        if buf:
            output.insert_font(fontname=fontname, fontbuffer=buf)
        shape = output.new_shape()
        # Координаты spans и кегль — физические пункты. Shape набирает в единицах PDF.
        unit = page_user_unit(output)
        if text_at is not None:
            shape.insert_text(pdf.Point(text_at) / unit, edit.text, fontname=fontname, fontsize=size / unit, color=rgb,
                              rotate=text_rotate)
        elif shape.insert_textbox(box / unit, edit.text, fontname=fontname, fontsize=size / unit,
                                  color=rgb, align=edit.align, rotate=page.rotation) < 0:
            raise TextOverflow("Текст не помещается в рамку. Увеличьте область или уменьшите размер.")
        return shape

    return layout, areas, ink if text_at is not None else box, font.name



def _expansion_barriers(page, rotation):
    """Границы ячеек и интерактивные зоны в видимых координатах страницы."""
    for widget in page.widgets() or ():
        yield widget.rect * rotation
    for link in page.get_links():
        yield link["from"]  # PyMuPDF возвращает ссылки уже в видимой ориентации
    for path in page.get_drawings():
        stroked = "s" in path["type"] and path.get("stroke_opacity", 1) != 0
        half = max(.05, (path.get("width") or 0) / 2)
        for item in path["items"]:
            if item[0] == "re":
                r = item[1]
                if not stroked:
                    # Линию таблицы иногда рисуют узкой залитой полоской.
                    if min(r.width, r.height) <= 2 and path.get("fill_opacity", 1) != 0:
                        yield r * rotation
                    continue
                edges = ((r.tl, r.tr), (r.tr, r.br), (r.bl, r.br), (r.tl, r.bl))
            elif item[0] == "l" and stroked:
                edges = (item[1:3],)
            else:
                continue
            for a, b in edges:
                if abs(a.x - b.x) < .5 or abs(a.y - b.y) < .5:
                    edge = pdf.Rect(a, b).normalize() + (-half, -half, half, half)
                    yield edge * rotation


class TextPreview:
    """Чистая копия одной страницы; скан очищается один раз за сеанс ввода."""

    def __init__(self, source, edit, *, targets=None):
        self.source = source
        self.scan_ink = None
        self.targets = targets
        if self.targets is None and edit.mode in ("line", "block"):
            self.targets = spans(source)
        self.line_geometry = _LineGeometry(source, edit.target, self.targets) if edit.mode == "line" else None
        with pdf.open() as base:
            base.insert_pdf(source.parent, from_page=source.number, to_page=source.number)
            blank = replace(edit, text="", font="Inter", font_data=None, text_rect=None)
            _, areas, _, _ = prepare_text(source, blank, targets=self.targets, line_geometry=self.line_geometry)
            if areas:
                _protect(source, areas)  # копирование одной страницы исключает ссылки на другие страницы
                _clear_text(base[0], blank, areas)
            self.background = base.tobytes(garbage=1)

    def render(self, edit, scale):
        layout, _, ink, name = prepare_text(self.source, edit, targets=self.targets, scan_ink=self.scan_ink,
                                           line_geometry=self.line_geometry)
        with pdf.open("pdf", self.background) as doc:
            page = doc[0]
            if edit.text:
                shape = layout(page)
                uncover(page, ink)
                shape.commit()
            clip = ((pdf.Rect(edit.target.rect) | ink) * ~page_derotation(page)) + (-3, -3, 3, 3)
            return page.get_pixmap(matrix=pdf.Matrix(scale, scale), clip=clip), name

    def fit_size(self, edit):
        # Ищем наибольший допустимый размер с точностью поля ввода 0,01 пт.
        font_info = choose_font(self.source, edit)
        with pdf.open("pdf", self.background) as doc:
            page = doc[0]
            low, high, best = 100, round(edit.size * 100), None
            while low <= high:
                mid = (low + high) // 2
                candidate = replace(edit, size=mid / 100)
                try:
                    prepare_text(self.source, candidate, targets=self.targets, font_info=font_info,
                                 scan_ink=self.scan_ink, line_geometry=self.line_geometry)[0](page)
                except TextOverflow:
                    high = mid - 1
                else:
                    best, low = candidate.size, mid + 1
        if best is None:
            raise TextOverflow("Текст не помещается даже при размере 1 пт. Расширьте рамку.")
        return best

    def expand_box(self, edit):
        # Ищем минимальное расширение вниз, затем вправо или по обеим осям в видимой ориентации.
        src = self.source
        derotation = page_derotation(src)
        rotation = ~derotation
        box = pdf.Rect(edit.text_rect or edit.target.rect) * rotation
        original = pdf.Rect(edit.target.rect)
        if self.targets is None:
            self.targets = spans(src)
        font_info = choose_font(src, edit)
        obstacles = [pdf.Rect(t.rect) * rotation for t in self.targets
                     if not original.intersects(pdf.Rect(t.rect))]
        if edit.mode in ("line", "block"):
            obstacles.extend(_expansion_barriers(src, rotation))
        initial = original * rotation
        room = pdf.Rect(src.rect)
        for r in obstacles:
            if r.x0 < box.x1 and r.x1 > box.x0:
                if r.y0 >= box.y1:
                    room.y1 = min(room.y1, r.y0)
                elif r.y1 <= box.y0:
                    room.y0 = max(room.y0, r.y1)
            if r.y0 < box.y1 and r.y1 > box.y0:
                if r.x0 >= box.x1:
                    room.x1 = min(room.x1, r.x0)
                elif r.x1 <= box.x0:
                    room.x0 = max(room.x0, r.x1)
        if edit.mode == "scan" and self.scan_ink is None:
            self.scan_ink = ScanInk(src, edit.target.rect, paper_color(src, original))

        def overlaps(area):
            return (any(area.intersects(r) and not initial.contains(area & r) for r in obstacles)
                    or (self.scan_ink is not None and self.scan_ink.intersects(area)))

        with pdf.open("pdf", self.background) as doc:
            page = doc[0]
            limits = (pdf.Rect(box.x0, box.y0, box.x1, room.y1),
                      pdf.Rect(box.x0, box.y0, room.x1, box.y1),
                      pdf.Rect(box.x0, box.y0, room.x1, room.y1),
                      room)
            for limit in limits:
                def grown(f):
                    return pdf.Rect(*(a + f * (b - a) for a, b in zip(box, limit)))

                def candidate(f):
                    return replace(edit, text_rect=tuple((grown(f) * derotation) & bounds(src)))

                def fits(f):
                    try:
                        prepare_text(src, candidate(f), targets=self.targets, font_info=font_info,
                                     scan_ink=self.scan_ink, line_geometry=self.line_geometry)[0](page)
                    except TextOverflow:
                        return False
                    return True

                # Увеличиваем рамку до ближайшего края соседнего текста.
                hi = 1.0
                if overlaps(limit):
                    lo = 0.0
                    for _ in range(14):
                        mid = (lo + hi) / 2
                        if overlaps(grown(mid)):
                            hi = mid
                        else:
                            lo = mid
                    hi = lo
                if hi == 0 or not fits(hi):
                    continue
                lo = 0.0
                for _ in range(14):
                    mid = (lo + hi) / 2
                    if fits(mid):
                        hi = mid
                    else:
                        lo = mid
                return candidate(hi).text_rect
        raise TextOverflow("Для расширения недостаточно места. Уменьшите размер или выберите другую область.")

def _image_key(page, xref):
    try:
        return tuple(sorted((tuple(round(v, 2) for v in m) for _, m in page.get_image_rects(xref, transform=True))))
    except (RuntimeError, ValueError):
        return None


def _jpeg_bytes(doc, xref):
    """Исходные байты JPEG картинки. Бывает и «Flate поверх JPEG» (/Filter [/FlateDecode /DCTDecode]):
    такой файл дают некоторые сканеры. None — если там не JPEG, который можно открыть как есть."""
    raw = doc.xref_stream_raw(xref)
    kind, filters = doc.xref_get_key(xref, "Filter")
    names = [n for n in re.findall(r"/(\w+)", filters)] if kind in ("array", "name") else []
    if names == ["DCTDecode"]:
        return raw
    if names == ["FlateDecode", "DCTDecode"] and doc.xref_get_key(xref, "DecodeParms")[0] == "null":
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return None
    return None


def _jpeg_images(page):
    """JPEG-картинки страницы до затирания: xref -> (ширина, высота, где стоит)."""
    doc, found = page.parent, {}
    images = page.get_images(full=True)
    for item in images:
        xref, smask, w, h = item[:4]
        if smask or "DCTDecode" not in doc.xref_get_key(xref, "Filter")[1] or _jpeg_bytes(doc, xref) is None:
            continue
        # У единственной непосредственно нарисованной картинки нет двойника, для которого
        # понадобились бы матрицы размещения. Не декодируем весь скан для получения MD5.
        if len(images) == 1 and item[-1] == 0:
            try:
                box = page.get_image_bbox(item)
                if box.is_valid and not box.is_empty and not box.is_infinite:
                    found[xref] = (w, h, ())
                    continue
            except (RuntimeError, ValueError):
                pass
        key = _image_key(page, xref)
        if key:
            found[xref] = (w, h, key)
    return found


def _rejpeg_patched(page, jpegs):
    """MuPDF после затирания участка скана пишет картинку без сжатия с потерями (Flate): +2–3 МБ на страницу
    и другой цветовой профиль. Пережимаем её обратно в JPEG с таблицами квантования исходника и возвращаем
    исходное цветовое пространство: размер как у исходной страницы, цвет бумаги не сдвигается. Затёртые
    пиксели остаются затёртыми — старый текст из файла не достать."""
    import io
    from PIL import Image, JpegImagePlugin
    doc = page.parent
    items = page.get_images(full=True)
    gone = {x: v for x, v in jpegs.items() if x not in {it[0] for it in items}}   # заменённые MuPDF
    for item in items:
        xref, smask, w, h = item[:4]
        if xref in jpegs or smask or doc.xref_get_key(xref, "Filter")[1] not in ("null", "/FlateDecode"):
            continue
        same = [x for x, (ow, oh, _) in gone.items() if (ow, oh) == (w, h)]
        if len(same) > 1 and hasattr(page, "_image_info"):
            page._image_info = None        # PyMuPDF кэширует положения картинок до затирания
            key = _image_key(page, xref)
            same = [x for x in same if gone[x][2] == key]
        if len(same) != 1:
            continue
        orig = same[0]
        try:
            src = Image.open(io.BytesIO(_jpeg_bytes(doc, orig)))
            if src.mode not in ("L", "RGB") or src.size != (w, h) or not getattr(src, "quantization", None):
                continue
            pix = pdf.Pixmap(doc, xref)
            if pix.alpha or pix.n != len(src.mode) or (pix.w, pix.h) != (w, h):
                continue
            try:
                img = Image.frombytes(src.mode, (w, h), pix.samples_mv)
            except TypeError:  # старые версии Pillow требуют bytes
                img = Image.frombytes(src.mode, (w, h), pix.samples)
            buf = io.BytesIO()
            sampling = JpegImagePlugin.get_sampling(src)
            img.save(buf, "JPEG", qtables=src.quantization, optimize=True,
                     subsampling=sampling if sampling >= 0 else 0)
        except (OSError, ValueError, RuntimeError, SyntaxError):
            continue      # оставляем то, что записал MuPDF
        cs = doc.xref_get_key(orig, "ColorSpace")
        doc.update_stream(xref, buf.getvalue(), compress=False)
        doc.xref_set_key(xref, "Filter", "/DCTDecode")
        doc.xref_set_key(xref, "DecodeParms", "null")
        if cs[0] in ("xref", "name"):
            doc.xref_set_key(xref, "ColorSpace", cs[1])


def paper_color(page, rect, margin=6):
    """Цвет бумаги вокруг участка скана: белая заплатка на тонированном скане заметна."""
    import numpy as np
    area = (pdf.Rect(rect) + (-margin, -margin, margin, margin)) & bounds(page)
    if area.is_empty:
        return (1, 1, 1)
    rotation = ~page_derotation(page)
    clip = area * rotation
    inner = pdf.Rect(rect) * rotation
    scale = min(2.0, 600 / max(clip.width, clip.height, 1))
    pix = page.get_pixmap(matrix=pdf.Matrix(scale, scale).prerotate(0), clip=clip, alpha=False,
                          colorspace=pdf.csRGB)
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * 3]
    rgb = rgb.reshape(pix.height, pix.width, 3).astype(float)
    ys, xs = np.mgrid[0:pix.height, 0:pix.width]
    px, py = (pix.x + xs + .5) / scale, (pix.y + ys + .5) / scale
    ring = ~((px >= inner.x0) & (px <= inner.x1) & (py >= inner.y0) & (py <= inner.y1))
    sample = rgb[ring] if ring.any() else rgb.reshape(-1, 3)
    light = sample.mean(axis=1)
    paper = sample[light >= np.percentile(light, 60)]       # буквы и пыль — темнее бумаги
    return tuple(float(v) / 255 for v in np.median(paper, axis=0))


def ink_color(page, point, radius=8):
    """Цвет ручки или маркера вокруг точки.

    Участок читается так же, как цвет бумаги: картинка страницы в RGB и тот же учёт поворота.
    Бумага — светлые и почти не цветные пиксели. Штрих — то, что темнее или цветнее.
    Если под точкой только бумага, возвращает None. Цвет — в долях 0..1, как у paper_color.
    """
    import numpy as np
    p = pdf.Point(point)
    area = pdf.Rect(p.x - radius, p.y - radius, p.x + radius, p.y + radius) & bounds(page)
    if area.is_empty or min(area.width, area.height) < 0.4:
        return None
    rotation = ~page_derotation(page)
    clip = area * rotation
    if clip.is_empty or min(clip.width, clip.height) < 0.4:
        return None
    scale = min(4.0, 480 / max(clip.width, clip.height, 1))
    pix = page.get_pixmap(matrix=pdf.Matrix(scale, scale).prerotate(0), clip=clip, alpha=False,
                          colorspace=pdf.csRGB)
    if pix.width < 2 or pix.height < 2:
        return None
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * 3]
    rgb = rgb.reshape(pix.height, pix.width, 3).astype(float)
    light = rgb.mean(axis=2)
    sat = rgb.max(axis=2) - rgb.min(axis=2)
    paperish = (light >= 185) & (sat <= 48)
    ys, xs = np.mgrid[0:pix.height, 0:pix.width]
    centre = p * rotation
    cy, cx = centre.y * scale - pix.y - .5, centre.x * scale - pix.x - .5
    near = (ys - cy) ** 2 + (xs - cx) ** 2 <= (3.5 * scale) ** 2
    ink_near = near & ~paperish
    if int(ink_near.sum()) >= 4:
        chosen = ink_near
    elif int((~paperish).sum()) >= 0.55 * paperish.size:
        chosen = ~paperish
    else:
        return None
    paper = rgb[paperish]
    paper_med = np.median(paper, axis=0) if len(paper) else np.array([255.0, 255.0, 255.0])
    sel = rgb[chosen]
    dist = np.sqrt(((sel - paper_med) ** 2).sum(axis=1))
    if float(np.median(dist)) < 16:
        return None
    core = sel[dist >= np.median(dist)]
    if len(core) == 0:
        return None
    return tuple(float(v) / 255 for v in np.median(core, axis=0))


def replay_edit(page, edit):
    final_rotation = page.rotation
    if edit.page_rotation is None or edit.page_rotation == final_rotation:
        apply(page, edit)
        return
    page.set_rotation(edit.page_rotation)
    try:
        apply(page, edit)
    finally:
        page.set_rotation(final_rotation)


def arrange(doc, layout):
    if layout is None:
        return
    order = [number for number, _ in layout]
    reorder_pages(doc, order)
    for index, (_, rotation) in enumerate(layout):
        if rotation:
            page = doc[index]
            page.set_rotation((page.rotation + rotation) % 360)


def draft(path, edits, stamp, layout=None, progress=None):
    if file_stamp(path) != stamp:
        raise PdfError("Исходный файл изменился на диске. Откройте его заново.")
    doc = open_pdf(path)
    try:
        arrange(doc, layout)
        for i, edit in enumerate(edits):
            if progress and progress(i, len(edits)) is False:
                raise Cancelled()
            replay_edit(doc[edit.page], edit)
        if progress and progress(len(edits), len(edits)) is False:
            raise Cancelled()
        return doc
    except Exception:
        doc.close()
        raise


def save(path, out, edits, stamp, layout=None, progress=None):
    check_output_path(out, (path,))
    with draft(path, edits, stamp, layout, progress) as doc:
        save_doc(doc, out, inputs=(path,))


def set_field(field, value):
    if field.field_flags & pdf.PDF_FIELD_IS_READ_ONLY:
        raise PdfError("Поле доступно только для чтения.")
    if field.field_type == pdf.PDF_WIDGET_TYPE_CHECKBOX:
        field.field_value = field.on_state() if value == "1" else "Off"
    elif field.field_type == pdf.PDF_WIDGET_TYPE_TEXT:
        if field.text_maxlen and len(value) > field.text_maxlen:
            raise PdfError(f"В поле помещается до {field.text_maxlen} символов.")
        field.field_value = value
    elif field.field_type in (pdf.PDF_WIDGET_TYPE_COMBOBOX, pdf.PDF_WIDGET_TYPE_LISTBOX):
        if value not in field.choice_values:
            raise PdfError("Выберите значение из списка формы.")
        field.field_value = value
    else:
        raise PdfError("Этот тип поля доступен только для просмотра.")
    field.update()


def recognize(page, rect):
    """Распознанный текст участка скана; строки — в порядке сверху вниз, как на странице."""
    from .ocr import recognize as run
    return run(page, rect)
