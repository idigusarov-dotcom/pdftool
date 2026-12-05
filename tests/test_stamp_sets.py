import io
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pymupdf as pdf
import pytest
from PIL import Image

from app.core import stamp_sets, stamps
from app.core.pdfutil import Cancelled, NRect, PdfError


def png(color):
    out = io.BytesIO()
    Image.new("RGBA", (16, 8), color).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def library(tmp_path, monkeypatch):
    root = tmp_path / "Наборы с пробелами"
    monkeypatch.setenv("PDFTOOL_STAMPS", str(root))
    return root


def test_round_trip_after_deleting_individual_stamps_and_deduplication(library, monkeypatch):
    rect = NRect(.12, .23, .6, .7)
    original = stamps.save_stamp("Печать", png("blue"))
    placement = stamps.StampPlacement(4, rect, original.path.read_bytes())
    later = stamps.StampPlacement(1, rect, png("green"))
    draws = (placement, later, placement)
    names = ("Печать", "Надпись", "Копия печати")
    sizes = {4: (280, 360), 1: (400, 200)}
    stored = stamp_sets.save_set(" Бланк ", draws, names, sizes)
    other = stamp_sets.save_set("Ещё один", [placement], ["Печать"], sizes)
    stamps.remove_stamp(original.id)
    assert not original.path.exists()
    assert (stored.name, stored.count, stored.pages, stored.first_page, stored.last_page) == (
        "Бланк", 3, (1, 4), 1, 4)
    with monkeypatch.context() as patch:
        patch.setattr(stamps, "_check_png", lambda _: pytest.fail("список не должен декодировать PNG"))
        assert stamp_sets.list_sets() == [stored, other]
    with closing(sqlite3.connect(library / "sets" / "library.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM images").fetchone() == (2,)
    restored = stamp_sets.load_set(stored.id)
    assert restored.placements == draws and restored.names == names and restored.page_sizes == sizes
    assert restored.placements[0].png is restored.placements[2].png
    stamp_sets.remove_set(stored.id)
    assert stamp_sets.load_set(other.id).placements == (placement,)
    with pytest.raises(PdfError, match="не найден"):
        stamp_sets.load_set(stored.id)
    stamp_sets.remove_set(other.id)
    assert stamp_sets.list_sets() == []
    with closing(sqlite3.connect(library / "sets" / "library.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM images").fetchone() == (0,)


def test_cancelled_save_is_atomic_and_names_are_unique(library):
    item = stamps.StampPlacement(0, NRect(0, 0, 1, 1), png("red"))
    args = ([item], ["Логотип"], {0: (300, 120)})
    with pytest.raises(Cancelled):
        stamp_sets.save_set("Макет", *args, progress=lambda done, total: done != total)
    assert stamp_sets.list_sets() == []

    def save(name):
        try:
            return stamp_sets.save_set(name, *args)
        except PdfError as exc:
            assert "уже есть" in str(exc)
    with ThreadPoolExecutor(max_workers=2) as pool:
        saved = list(pool.map(save, ("Макет", " макет ")))
    assert sum(entry is not None for entry in saved) == 1
    entry, = stamp_sets.list_sets()
    with pytest.raises(Cancelled):
        stamp_sets.load_set(entry.id, progress=lambda done, total: done != total)
    assert stamp_sets.load_set(entry.id).placements == (item,)
    with pytest.raises(PdfError, match="название набора"):
        stamp_sets.save_set("   ", *args)
    with pytest.raises(PdfError, match="поставьте"):
        stamp_sets.save_set("Пустой", [], [], {})


def test_failed_write_preserves_existing_sets_and_removes_new_images(library):
    sizes = {0: (300, 200)}
    original = stamps.StampPlacement(0, NRect(.1, .2, .3, .4), png("red"))
    saved = stamp_sets.save_set("Сохранённый", [original], ["Логотип"], sizes)
    database = library / "sets" / "library.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""CREATE TRIGGER reject_item BEFORE INSERT ON items
                      BEGIN SELECT RAISE(ABORT, 'test write failure'); END""")
    new = stamps.StampPlacement(0, original.rect, png("green"))
    with pytest.raises(PdfError, match="библиотеку"):
        stamp_sets.save_set("Прерванный", [new], ["Новый"], sizes)
    assert stamp_sets.list_sets() == [saved]
    assert stamp_sets.load_set(saved.id).placements == (original,)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT COUNT(*) FROM images").fetchone() == (1,)
        assert db.execute("SELECT COUNT(*) FROM layouts").fetchone() == (1,)


def test_apply_to_rotated_target_preserves_size_layer_order_and_page_gaps(library, tmp_path):
    red, green = png("red"), png((0, 255, 0))
    draws = [stamps.StampPlacement(3, NRect(.8, .25, 1., .45), red),
             stamps.StampPlacement(5, NRect(.1, .2, .5, .4), red),
             stamps.StampPlacement(3, NRect(.8, .25, .9, .35), green)]
    sizes = {3: (200, 100), 5: (120, 200)}
    saved = stamp_sets.save_set("Две страницы", draws, ["A", "B", "C"], sizes)
    restored = stamp_sets.load_set(saved.id)
    source, output = tmp_path / "Документ.pdf", tmp_path / "Расставлено.pdf"
    with pdf.open() as doc:
        for i in range(5):
            page = doc.new_page(width=320, height=100)
            if i == 1:
                page.set_rotation(90)
        doc.save(source)
    with pdf.open(source) as doc:
        target_sizes = {i: (page.rect.width, page.rect.height) for i, page in enumerate(doc)}
    result = restored.for_document(target_sizes, first_page=1)
    assert [s.page for s in result] == [1, 3, 1]
    rect = result[0].rect
    assert (rect.x0, rect.y0, rect.x1, rect.y1) == pytest.approx((.6, .25, 1., .3125))
    assert result[0].png == red and result[2].png == green
    assert stamps.apply_stamps(source, output, result) == 3
    with pdf.open(output) as doc:
        assert doc[1].rotation == 90
        image = doc[1].get_pixmap()
        assert image.pixel(68, 86) == (255, 0, 0)
        assert image.pixel(85, 86) == (0, 255, 0)
        assert doc[2].get_pixmap().pixel(38, 29) == (255, 255, 255)
        assert doc[3].get_pixmap().pixel(38, 29) == (255, 0, 0)
    assert restored.for_document(sizes, first_page=3) == tuple(draws)
    with pytest.raises(PdfError, match="страница 6"):
        restored.for_document(target_sizes, first_page=3)
    assert restored.placements == tuple(draws)


def test_oversized_layout_fits_sheet_without_stretching():
    result = stamp_sets.on_page(NRect(.1, .2, .9, .6), (600, 400), (100, 100))
    assert (result.x0, result.x1) == (0, 1)
    assert result.y0 == pytest.approx(.2)
    assert result.y1 - result.y0 == pytest.approx(160 / 480)


def test_damaged_and_invalid_sets_return_explanatory_errors(library):
    good = stamps.StampPlacement(0, NRect(.1, .2, .8, .6), png("red"))
    sizes = {0: (300, 200)}
    with pytest.raises(PdfError, match="область|Область"):
        stamp_sets.save_set("Оттиск", [stamps.StampPlacement(0, NRect(0, 0, float("nan"), 1), good.png)], ["A"], sizes)
    with pytest.raises(PdfError, match="размер"):
        stamp_sets.save_set("Оттиск", [good], ["A"], {})
    assert not library.exists()
    saved = stamp_sets.save_set("Оттиск", [good], ["A"], sizes)
    database = library / "sets" / "library.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE images SET png=?", (png("blue"),))
    with pytest.raises(PdfError, match="повреждено"):
        stamp_sets.load_set(saved.id)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("PRAGMA user_version=999")
    with pytest.raises(PdfError, match="не поддерживается"):
        stamp_sets.list_sets()


def test_update_replaces_layers_keeps_id_and_collects_only_unused_images(library, monkeypatch):
    rect = NRect(.1, .2, .5, .4)
    red = stamps.StampPlacement(0, rect, png("red"))
    blue = stamps.StampPlacement(1, rect, png("blue"))
    green = stamps.StampPlacement(1, rect, png("green"))
    sizes = {0: (300, 180), 1: (400, 200)}
    original = stamp_sets.save_set("Бланк", [red, blue], ["Красный", "Синий"], sizes)
    other = stamp_sets.save_set("Архив", [red], ["Печать"], sizes)
    changed = stamp_sets.update_set(original.id, "БЛАНК", [green, green], ["Фон", "Копия"], sizes,
                                    expected_revision=original.revision)
    assert changed.id == original.id and changed.revision == original.revision + 1
    assert (changed.name, changed.pages, changed.count) == ("БЛАНК", (1,), 2)
    contents = stamp_sets.load_set(changed.id)
    assert (contents.name, contents.revision) == (changed.name, changed.revision)
    assert contents.placements == (green, green) and contents.names == ("Фон", "Копия")
    assert stamp_sets.load_set(other.id).placements == (red,)
    with closing(sqlite3.connect(library / "sets" / "library.sqlite3")) as db:
        assert {row[0] for row in db.execute("SELECT png FROM images")} == {red.png, green.png}
    with monkeypatch.context() as patch:
        patch.setattr(stamps, "_check_png", lambda _: pytest.fail("названия не требуют чтения PNG"))
        with pytest.raises(PdfError, match="уже есть"):
            stamp_sets.rename_set(changed.id, "АРХИВ", expected_revision=changed.revision)
        assert stamp_sets.list_set_items(changed.id, expected_revision=changed.revision) == (("Фон", 1), ("Копия", 1))
        renamed = stamp_sets.rename_set(changed.id, "Заказ", expected_revision=changed.revision)
    assert stamp_sets.list_sets() == [other, renamed]
    with pytest.raises(stamp_sets.StampSetConflict):
        stamp_sets.list_set_items(renamed.id, expected_revision=changed.revision)
    with pytest.raises(stamp_sets.StampSetConflict):
        stamp_sets.load_set(renamed.id, expected_revision=changed.revision)
    assert stamp_sets.load_set(renamed.id, expected_revision=renamed.revision).placements == (green, green)


def test_competing_edits_cannot_overwrite_a_newer_revision_or_recreate_deleted_set(library):
    rect = NRect(.2, .3, .4, .45)
    sizes = {0: (400, 200)}
    original = stamp_sets.save_set("Шаблон", [stamps.StampPlacement(0, rect, png("red"))], ["Печать"], sizes)

    def update(color):
        try:
            return stamp_sets.update_set(original.id, color, [stamps.StampPlacement(0, rect, png(color))],
                                         [color], sizes, expected_revision=original.revision)
        except stamp_sets.StampSetConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        saved = list(pool.map(update, ("blue", "green")))
    winner, = (entry for entry in saved if entry is not None)
    assert stamp_sets.list_sets() == [winner]
    image = stamp_sets.load_set(winner.id).placements[0].png
    assert image == png(winner.name)
    with pytest.raises(stamp_sets.StampSetConflict):
        stamp_sets.remove_set(winner.id, expected_revision=original.revision)
    with pytest.raises(stamp_sets.StampSetConflict):
        stamp_sets.rename_set(winner.id, "Старая копия", expected_revision=original.revision)
    stamp_sets.remove_set(winner.id, expected_revision=winner.revision)
    assert update("blue") is None
    assert stamp_sets.list_sets() == []


def test_failed_updates_restore_header_layers_images_and_revision(library):
    rect = NRect(0, .1, .4, .5)
    sizes = {0: (500, 300)}
    first = stamps.StampPlacement(0, rect, png("red"))
    second = stamps.StampPlacement(0, rect, png("blue"))
    entry = stamp_sets.save_set("Первый", [first], ["Старый"], sizes)
    reserved = stamp_sets.save_set("Второй", [first], ["Копия"], sizes)
    initial = stamp_sets.load_set(entry.id)
    args = ([second], ["Новый"], sizes)
    with pytest.raises(PdfError, match="уже есть"):
        stamp_sets.update_set(entry.id, " второй ", *args, expected_revision=entry.revision)
    with pytest.raises(Cancelled):
        stamp_sets.update_set(entry.id, "Замена", *args, expected_revision=entry.revision,
                              progress=lambda done, total: done != total)
    database = library / "sets" / "library.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""CREATE TRIGGER reject_update BEFORE INSERT ON items
                      BEGIN SELECT RAISE(ABORT, 'test write failure'); END""")
    with pytest.raises(PdfError, match="библиотеку"):
        stamp_sets.update_set(entry.id, "Замена", *args, expected_revision=entry.revision)
    assert stamp_sets.load_set(entry.id) == initial
    assert stamp_sets.list_sets() == [reserved, entry]
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT png FROM images").fetchall() == [(first.png,)]


def test_v1_layouts_open_without_migration_and_upgrade_on_successful_write(library):
    item = stamps.StampPlacement(3, NRect(.1, .2, .3, .4), png("red"))
    sizes = {3: (300, 180)}
    old = stamp_sets.save_set("Старое расположение", [item], ["Подпись"], sizes)
    database = library / "sets" / "library.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("ALTER TABLE layouts DROP COLUMN revision")
        db.execute("PRAGMA user_version=1")
    assert stamp_sets.list_sets() == [old]
    assert stamp_sets.list_set_items(old.id, expected_revision=1) == (("Подпись", 3),)
    assert stamp_sets.load_set(old.id, expected_revision=1).placements == (item,)
    with pytest.raises(Cancelled):
        stamp_sets.update_set(old.id, "Доработка", [item], ["Копия"], sizes, expected_revision=1,
                              progress=lambda done, total: done != total)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert "revision" not in {row[1] for row in db.execute("PRAGMA table_info(layouts)")}
    new = stamp_sets.rename_set(old.id, "Новое расположение", expected_revision=1)
    assert new.id == old.id and new.revision == 2
    reopened = stamp_sets.load_set(old.id)
    assert (reopened.name, reopened.revision, reopened.placements) == (new.name, 2, (item,))
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)


def test_load_selected_items_reads_only_selected_images_in_z_order(library, monkeypatch):
    a = stamps.StampPlacement(1, NRect(0, .1, .3, .4), png("red"))
    b = stamps.StampPlacement(0, NRect(0, .1, .3, .4), png("blue"))
    sizes = {0: (300, 180), 1: (400, 200)}
    stored = stamp_sets.save_set("Набор", [a, b, a], ["Снизу", "Синий", "Сверху"], sizes)
    checked = []
    monkeypatch.setattr(stamps, "_check_png", checked.append)
    subset = stamp_sets.load_set(stored.id, expected_revision=stored.revision, indices=(2, 0))
    assert checked == [a.png]
    assert subset.names == ("Снизу", "Сверху") and subset.placements == (a, a)
    assert subset.page_sizes == {1: sizes[1]}
    for bad_indices in ((), (-1,), (1, 1), (False,), (3,)):
        with pytest.raises(PdfError, match="штамп"):
            stamp_sets.load_set(stored.id, indices=bad_indices)
