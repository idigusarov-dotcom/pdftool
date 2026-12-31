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


class StampSetConflict(PdfError):
    """Другая запись успела изменить или удалить открытый набор."""


@dataclass(frozen=True)
class StampSet:
    id: str
    name: str
    count: int
    pages: tuple[int, ...]
    revision: int = 1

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
    name: str = ""
    revision: int = 1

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
            result.append(StampPlacement(target, rect, item.png, getattr(item, "angle", 0) or 0))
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
    """CREATE TABLE layouts (id TEXT PRIMARY KEY, name TEXT NOT NULL, folded TEXT NOT NULL UNIQUE,
       revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0))""",
    "CREATE TABLE images (digest TEXT PRIMARY KEY, png BLOB NOT NULL)",
    """CREATE TABLE items (
        layout TEXT NOT NULL REFERENCES layouts(id) ON DELETE CASCADE,
        position INTEGER NOT NULL, page INTEGER NOT NULL, name TEXT NOT NULL,
        width REAL NOT NULL, height REAL NOT NULL,
        x0 REAL NOT NULL, y0 REAL NOT NULL, x1 REAL NOT NULL, y1 REAL NOT NULL,
        image TEXT NOT NULL REFERENCES images(digest), angle REAL NOT NULL DEFAULT 0,
        PRIMARY KEY(layout, position))""",
    "CREATE INDEX used_images ON items(image)",
)


@contextmanager
def _library(root, *, write=False):
    path = stamps._folder(root) / "sets" / "library.sqlite3"
    if not write and not path.exists():
        yield None, 0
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
                    yield None, 0
                    return
                for sql in _SCHEMA:
                    db.execute(sql)
                db.execute("PRAGMA user_version=3")
                version = 3
            elif version == 1 and write:
                db.execute("ALTER TABLE layouts ADD COLUMN revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0)")
                _ensure_angle_column(db)
                db.execute("PRAGMA user_version=3")
                version = 3
            elif version == 2 and write:
                _ensure_angle_column(db)
                db.execute("PRAGMA user_version=3")
                version = 3
            elif version not in (1, 2, 3):
                raise PdfError("Эта версия библиотеки наборов штампов не поддерживается.")
            yield db, version
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise PdfError("Библиотека наборов штампов занята. Повторите попытку.") from exc
        raise PdfError(f"Не удалось открыть или изменить библиотеку наборов штампов: {exc}") from exc


def _ensure_angle_column(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(items)")}
    if "angle" not in columns:
        db.execute("ALTER TABLE items ADD COLUMN angle REAL NOT NULL DEFAULT 0")


def _progress(callback, done, total):
    if callback and callback(done, total) is False:
        raise Cancelled()


def list_sets(*, root=None) -> list[StampSet]:
    with _library(root) as (db, version):
        if db is None:
            return []
        return _summaries(db, version)


def _revision_field(version):
    # У всех наборов, сохранённых до появления редактора, начальная ревизия 1.
    return "1" if version == 1 else "layouts.revision"


def _check_revision(revision):
    if type(revision) is not int or revision < 1:
        raise PdfError("Некорректная версия набора штампов.")


def _summaries(db, version, uid=None):
    condition = "WHERE layouts.id=?" if uid is not None else ""
    rows = db.execute(f"""SELECT layouts.id, layouts.name, {_revision_field(version)}, items.page, count(*)
        FROM layouts JOIN items ON items.layout = layouts.id {condition}
        GROUP BY layouts.id, items.page ORDER BY layouts.folded, items.page""", (uid,) if uid is not None else ())
    result = []
    for (uid, name, revision), group in groupby(rows, key=lambda row: row[:3]):
        if not isinstance(uid, str) or not isinstance(name, str) or not name.strip():
            raise PdfError("Повреждена запись в библиотеке наборов штампов.")
        _check_revision(revision)
        pages = []
        count = 0
        for _, _, _, page, copies in group:
            if type(page) is not int or page < 0:
                raise PdfError(f"В наборе «{name}» повреждён номер страницы.")
            pages.append(page)
            count += copies
        result.append(StampSet(uid, name, count, tuple(pages), revision))
    return result


def _set_name(name):
    try:
        return stamps._name(name)
    except PdfError as exc:
        raise PdfError("Введите название набора в одну строку длиной до 120 символов.") from exc


def _check_name(db, uid, name):
    if db.execute("SELECT 1 FROM layouts WHERE folded=? AND id!=?", (name.casefold(), uid)).fetchone():
        raise PdfError(f"Набор «{name}» уже есть. Введите другое название.")


def _metadata(db, version, uid, expected):
    row = None
    if db is not None:
        row = db.execute(f"SELECT name, {_revision_field(version)} FROM layouts WHERE id=?", (uid,)).fetchone()
    if row is None:
        if expected is not None:
            raise StampSetConflict("Набор штампов не найден. Возможно, его удалили в другом окне. Обновите список.")
        raise PdfError("Набор штампов не найден. Обновите список.")
    name, revision = row
    _check_revision(revision)
    if expected is not None and revision != expected:
        raise StampSetConflict("Набор уже изменён в другом окне. Откройте его заново или сохраните свою копию.")
    return _set_name(name), revision


def _update_header(db, version, uid, name, expected):
    _metadata(db, version, uid, expected)
    _check_name(db, uid, name)
    db.execute("UPDATE layouts SET name=?, folded=?, revision=revision+1 WHERE id=?", (name, name.casefold(), uid))


def _remove_unused_images(db):
    db.execute("DELETE FROM images WHERE NOT EXISTS (SELECT 1 FROM items WHERE items.image=images.digest)")


def save_set(name, placements, names, page_sizes, *, root=None, progress=None) -> StampSet:
    return _write_set(uuid4().hex, None, name, placements, names, page_sizes, root, progress)


def update_set(set_id, name, placements, names, page_sizes, *, expected_revision, root=None, progress=None) -> StampSet:
    _check_revision(expected_revision)
    return _write_set(set_id, expected_revision, name, placements, names, page_sizes, root, progress)


def _write_set(uid, expected, name, placements, names, page_sizes, root, progress):
    name = _set_name(name)
    placements, names = tuple(placements), tuple(names)
    if not placements:
        raise PdfError("Сначала поставьте хотя бы один штамп.")
    if len(placements) != len(names):
        raise PdfError("Для каждого штампа требуется название.")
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
        angle = float(getattr(item, "angle", 0) or 0)
        if not math.isfinite(angle):
            raise PdfError("Неверный угол штампа.")
        rows.append((uid, pos, item.page, stamps._name(label), width, height,
                     item.rect.x0, item.rect.y0, item.rect.x1, item.rect.y1, angle))
    for i, png in enumerate(images):
        _progress(progress, i, len(images))
        stamps._check_png(png)
        images[png] = hashlib.sha256(png).hexdigest()

    with _library(root, write=True) as (db, version):
        if expected is None:
            _check_name(db, uid, name)
            db.execute("INSERT INTO layouts (id, name, folded) VALUES (?,?,?)", (uid, name, name.casefold()))
            revision = 1
        else:
            _update_header(db, version, uid, name, expected)
            db.execute("DELETE FROM items WHERE layout=?", (uid,))
            revision = expected + 1
        db.executemany("INSERT OR IGNORE INTO images VALUES (?,?)",
                       ((digest, png) for png, digest in images.items()))
        db.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (row[:10] + (images[item.png], row[10]) for row, item in zip(rows, placements)))
        if expected is not None:
            _remove_unused_images(db)
        _progress(progress, len(images), len(images))
    return StampSet(uid, name, len(rows), tuple(sorted(pages)), revision)


def rename_set(set_id, name, *, expected_revision, root=None) -> StampSet:
    _check_revision(expected_revision)
    name = _set_name(name)
    with _library(root, write=True) as (db, version):
        _update_header(db, version, set_id, name, expected_revision)
        entries = _summaries(db, version, set_id)
        if not entries:
            raise PdfError("В сохранённом наборе отсутствуют штампы.")
        return entries[0]


def list_set_items(set_id, *, expected_revision, root=None) -> tuple[tuple[str, int], ...]:
    """Названия и номера страниц в порядке наложения без чтения изображений."""
    _check_revision(expected_revision)
    with _library(root) as (db, version):
        _metadata(db, version, set_id, expected_revision)
        rows = db.execute("SELECT name, page FROM items WHERE layout=? ORDER BY position", (set_id,))
        result = []
        for label, page in rows:
            if type(page) is not int or page < 0:
                raise PdfError("В наборе повреждён номер страницы.")
            result.append((stamps._name(label), page))
        if not result:
            raise PdfError("В сохранённом наборе отсутствуют штампы.")
        return tuple(result)


def load_set(set_id, *, root=None, progress=None, expected_revision=None, indices=None) -> StampSetContents:
    if expected_revision is not None:
        _check_revision(expected_revision)
    with _library(root) as (db, version):
        name, revision = _metadata(db, version, set_id, expected_revision)
        angle_sql = "angle" if version >= 3 else "0"
        rows = db.execute(f"""SELECT page, name, width, height, x0, y0, x1, y1, image, {angle_sql}
            FROM items WHERE layout=? ORDER BY position""", (set_id,)).fetchall()
        if not rows:
            raise PdfError("В сохранённом наборе отсутствуют штампы.")
        if indices is not None:
            selected = set()
            for index in indices:
                if type(index) is not int or not 0 <= index < len(rows) or index in selected:
                    raise PdfError("Ошибка выбора штампов. Обновите список набора.")
                selected.add(index)
            if not selected:
                raise PdfError("Выберите хотя бы один штамп из набора.")
            rows = [row for index, row in enumerate(rows) if index in selected]
        images = {}
        digests = dict.fromkeys(row[8] for row in rows)
        for i, digest in enumerate(digests):
            _progress(progress, i, len(digests))
            stored = db.execute("SELECT png FROM images WHERE digest=?", (digest,)).fetchone()
            if stored is None or not isinstance(stored[0], bytes) or hashlib.sha256(stored[0]).hexdigest() != digest:
                raise PdfError("Изображение в наборе штампов повреждено.")
            stamps._check_png(stored[0])
            images[digest] = stored[0]
        placements, names, sizes = [], [], {}
        for page, label, width, height, x0, y0, x1, y1, digest, angle in rows:
            if type(page) is not int or page < 0:
                raise PdfError("В наборе повреждён номер страницы.")
            size = _size((width, height))
            if page in sizes and size != sizes[page]:
                raise PdfError("В наборе повреждён размер страницы.")
            sizes[page] = size
            rect = NRect(x0, y0, x1, y1)
            _check_rect(rect)
            placements.append(StampPlacement(page, rect, images[digest], float(angle or 0)))
            names.append(stamps._name(label))
        _progress(progress, len(digests), len(digests))
    return StampSetContents(tuple(placements), tuple(names), sizes, name, revision)


def apply_set_many(paths, set_id, first_page: int = 0, progress=None, *, root=None) -> list[tuple[str, str, str]]:
    """Ставит сохранённый набор на каждый PDF и пишет копию рядом с исходным, как пакетное сжатие."""
    from .pdfutil import human_error, open_pdf, safe_output_path

    contents = load_set(set_id, root=root)
    results = []
    for index, path in enumerate(paths):
        def update(done, total, current=index):
            if progress:
                progress(current, len(paths))

        try:
            update(0, 1)
            with open_pdf(path) as doc:
                sizes = {i: (doc[i].rect.width, doc[i].rect.height) for i in range(len(doc))}
            placements = contents.for_document(sizes, first_page)
            out = safe_output_path(path, "со_штампами")
            stamps.apply_stamps(path, out, placements, update)
        except Cancelled:
            results.extend((p, "", "Остановлено") for p in paths[index:])
            break
        except (OSError, PdfError, RuntimeError, ValueError) as exc:
            results.append((path, "", human_error(exc)))
        else:
            results.append((path, out, f"штампов: {len(placements)}"))
    return results


def remove_set(set_id, *, expected_revision=None, root=None):
    with _library(root, write=True) as (db, version):
        if expected_revision is not None:
            _check_revision(expected_revision)
            _metadata(db, version, set_id, expected_revision)
        if not db.execute("DELETE FROM layouts WHERE id=?", (set_id,)).rowcount:
            raise PdfError("Набор штампов не найден. Обновите список.")
        _remove_unused_images(db)
