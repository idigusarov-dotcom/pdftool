"""Именованные наборы поставленных штампов для повторного применения в других PDF."""
from __future__ import annotations

import hashlib
import math
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from itertools import groupby
from uuid import uuid4

from . import stamps
from .pdfutil import Cancelled, NRect, PdfError
from .stamps import StampPlacement


@dataclass(frozen=True)
class StampSet:
    id: str
    name: str
    count: int
    pages: tuple[int, ...]

    @property
    def first_page(self):
        return self.pages[0]

    @property
    def last_page(self):
        return self.pages[-1]


@dataclass(frozen=True)
class StampSetContents:
    placements: tuple[StampPlacement, ...]
    names: tuple[str, ...]
    page_sizes: dict[int, tuple[float, float]]

    def for_document(self, page_sizes, first_page: int) -> tuple[StampPlacement, ...]:
        """Первая занятая страница набора попадает на first_page, промежутки сохраняются."""
        if type(first_page) is not int or first_page < 0:
            raise PdfError("Укажите первую страницу для набора.")
        offset = first_page - min(self.page_sizes)
        result = []
        for item in self.placements:
            target = item.page + offset
            if target not in page_sizes:
                raise PdfError(f"Для набора нужна страница {target + 1}. "
                               "Выберите более раннюю начальную страницу или другой документ.")
            rect = on_page(item.rect, self.page_sizes[item.page], page_sizes[target])
            result.append(StampPlacement(target, rect, item.png))
        return tuple(result)


def _size(size):
    if not isinstance(size, (list, tuple)) or len(size) != 2 or not all(
        type(v) in (float, int) and math.isfinite(v) and v > 0 for v in size
    ):
        raise PdfError("Не удалось определить размер страницы для набора штампов.")
    return tuple(size)


def _check_rect(rect):
    if not isinstance(rect, NRect):
        raise PdfError("Неверная область штампа.")
    coords = (rect.x0, rect.y0, rect.x1, rect.y1)
    if not all(type(v) in (float, int) for v in coords) or not (
            0 <= rect.x0 < rect.x1 <= 1 and 0 <= rect.y0 < rect.y1 <= 1):
        raise PdfError("Область штампа должна находиться внутри страницы.")


def on_page(rect: NRect, source_size, destination_size) -> NRect:
    """Сохранить отступы в долях и размер в пунктах, вписав оттиск в видимый лист."""
    sw, sh = _size(source_size)
    dw, dh = _size(destination_size)
    _check_rect(rect)
    if sw == dw and sh == dh:
        return NRect(rect.x0, rect.y0, rect.x1, rect.y1)
    width = (rect.x1 - rect.x0) * sw / dw
    height = (rect.y1 - rect.y0) * sh / dh
    scale = max(1., width, height)
    if not math.isfinite(scale):
        raise PdfError("Не удалось пересчитать размер штампа для этой страницы.")
    width, height = width / scale, height / scale
    x = min(rect.x0, 1. - width)
    y = min(rect.y0, 1. - height)
    return NRect(x, y, x + width, y + height)


_SCHEMA = (
    "CREATE TABLE layouts (id TEXT PRIMARY KEY, name TEXT NOT NULL, folded TEXT NOT NULL UNIQUE)",
    "CREATE TABLE images (digest TEXT PRIMARY KEY, png BLOB NOT NULL)",
    """CREATE TABLE items (
        layout TEXT NOT NULL REFERENCES layouts(id) ON DELETE CASCADE,
        position INTEGER NOT NULL, page INTEGER NOT NULL, name TEXT NOT NULL,
        width REAL NOT NULL, height REAL NOT NULL,
        x0 REAL NOT NULL, y0 REAL NOT NULL, x1 REAL NOT NULL, y1 REAL NOT NULL,
        image TEXT NOT NULL REFERENCES images(digest), PRIMARY KEY(layout, position))""",
    "CREATE INDEX used_images ON items(image)",
    "PRAGMA user_version=1",
)


@contextmanager
def _library(root, *, write=False):
    path = stamps._folder(root) / "sets" / "library.sqlite3"
    if not write and not path.exists():
        yield None
        return
    try:
        if write:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        uri = path.absolute().as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=1.5)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            version, = db.execute("PRAGMA user_version").fetchone()
            if version == 0:
                if not write:  # Первое сохранение в другом окне ещё не опубликовано.
                    yield None
                    return
                for sql in _SCHEMA:
                    db.execute(sql)
            elif version != 1:
                raise PdfError("Эта версия библиотеки наборов штампов не поддерживается.")
            yield db
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise PdfError("Библиотека наборов штампов занята. Повторите попытку.") from exc
        raise PdfError(f"Не удалось открыть или изменить библиотеку наборов штампов: {exc}") from exc


def _progress(callback, done, total):
    if callback and callback(done, total) is False:
        raise Cancelled()


def list_sets(*, root=None) -> list[StampSet]:
    with _library(root) as db:
        if db is None:
            return []
        rows = db.execute("""SELECT layouts.id, layouts.name, items.page, count(*)
            FROM layouts JOIN items ON items.layout = layouts.id
            GROUP BY layouts.id, items.page ORDER BY layouts.folded, items.page""")
        result = []
        for (uid, name), group in groupby(rows, key=lambda row: row[:2]):
            if not isinstance(uid, str) or not isinstance(name, str) or not name.strip():
                raise PdfError("Повреждена запись в библиотеке наборов штампов.")
            pages = []
            count = 0
            for _, _, page, copies in group:
                if type(page) is not int or page < 0:
                    raise PdfError(f"В наборе «{name}» повреждён номер страницы.")
                pages.append(page)
                count += copies
            result.append(StampSet(uid, name, count, tuple(pages)))
        return result


def save_set(name, placements, names, page_sizes, *, root=None, progress=None) -> StampSet:
    try:
        name = stamps._name(name)
    except PdfError as exc:
        raise PdfError("Введите название набора в одну строку длиной до 120 символов.") from exc
    placements, names = tuple(placements), tuple(names)
    if not placements:
        raise PdfError("Сначала поставьте хотя бы один штамп.")
    if len(placements) != len(names):
        raise PdfError("Для каждого штампа требуется название.")
    uid = uuid4().hex
    rows = []
    images = {}
    pages = set()
    for pos, (item, label) in enumerate(zip(placements, names)):
        if not isinstance(item, StampPlacement) or type(item.page) is not int or item.page < 0:
            raise PdfError("Неверная страница штампа.")
        if item.page not in page_sizes:
            raise PdfError(f"Не указан размер страницы {item.page + 1}.")
        width, height = _size(page_sizes[item.page])
        _check_rect(item.rect)
        if not isinstance(item.png, bytes):
            raise PdfError("Для штампа требуется изображение PNG.")
        images.setdefault(item.png, None)
        pages.add(item.page)
        rows.append((uid, pos, item.page, stamps._name(label), width, height,
                     item.rect.x0, item.rect.y0, item.rect.x1, item.rect.y1))
    for i, png in enumerate(images):
        _progress(progress, i, len(images))
        stamps._check_png(png)
        images[png] = hashlib.sha256(png).hexdigest()

    with _library(root, write=True) as db:
        if db.execute("SELECT 1 FROM layouts WHERE folded=?", (name.casefold(),)).fetchone():
            raise PdfError(f"Набор «{name}» уже есть. Введите другое название.")
        db.execute("INSERT INTO layouts VALUES (?,?,?)", (uid, name, name.casefold()))
        db.executemany("INSERT OR IGNORE INTO images VALUES (?,?)",
                       ((digest, png) for png, digest in images.items()))
        db.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (row + (images[item.png],) for row, item in zip(rows, placements)))
        _progress(progress, len(images), len(images))
    return StampSet(uid, name, len(rows), tuple(sorted(pages)))


def load_set(set_id, *, root=None, progress=None) -> StampSetContents:
    with _library(root) as db:
        if db is None or not db.execute("SELECT 1 FROM layouts WHERE id=?", (set_id,)).fetchone():
            raise PdfError("Набор штампов не найден. Обновите список.")
        rows = db.execute("""SELECT page, name, width, height, x0, y0, x1, y1, image
            FROM items WHERE layout=? ORDER BY position""", (set_id,)).fetchall()
        if not rows:
            raise PdfError("В сохранённом наборе отсутствуют штампы.")
        images = {}
        digests = dict.fromkeys(row[-1] for row in rows)
        for i, digest in enumerate(digests):
            _progress(progress, i, len(digests))
            stored = db.execute("SELECT png FROM images WHERE digest=?", (digest,)).fetchone()
            if stored is None or not isinstance(stored[0], bytes) or hashlib.sha256(stored[0]).hexdigest() != digest:
                raise PdfError("Изображение в наборе штампов повреждено.")
            stamps._check_png(stored[0])
            images[digest] = stored[0]
        placements, names, sizes = [], [], {}
        for page, label, width, height, x0, y0, x1, y1, digest in rows:
            if type(page) is not int or page < 0:
                raise PdfError("В наборе повреждён номер страницы.")
            size = _size((width, height))
            if page in sizes and size != sizes[page]:
                raise PdfError("В наборе повреждён размер страницы.")
            sizes[page] = size
            rect = NRect(x0, y0, x1, y1)
            _check_rect(rect)
            placements.append(StampPlacement(page, rect, images[digest]))
            names.append(stamps._name(label))
        _progress(progress, len(digests), len(digests))
    return StampSetContents(tuple(placements), tuple(names), sizes)


def remove_set(set_id, *, root=None):
    with _library(root, write=True) as db:
        if not db.execute("DELETE FROM layouts WHERE id=?", (set_id,)).rowcount:
            raise PdfError("Набор штампов не найден. Обновите список.")
        db.execute("DELETE FROM images WHERE NOT EXISTS (SELECT 1 FROM items WHERE items.image=images.digest)")
