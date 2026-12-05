import io
import os
from pathlib import Path

import pymupdf as pdf
import pytest
from PIL import Image

from app.core.pdfutil import Cancelled, NRect, PdfError
from app.core.stamps import StampPlacement
from app.ui import stamp_output, stamp_target


def document(path, count=2):
    with pdf.open() as doc:
        for i in range(count):
            page = doc.new_page(width=200, height=200)
            page.insert_text((15, 20), f"Sheet {i + 1}")
        doc.save(path)
    return str(path)


def placement(page=0, color="red", rect=NRect(.1, .2, .3, .4)):
    stream = io.BytesIO()
    Image.new("RGB", (12, 12), color).save(stream, "PNG")
    return StampPlacement(page, rect, stream.getvalue())


def put(tab, *items):
    target = stamp_target.for_screen(tab)
    stamp_output.accept(tab, target, items, [f"Штамп {i+1}" for i in range(len(items))])
    return target


@pytest.mark.parametrize(("tool", "opener"), [
    ("sign", "open_receipts"), ("fragment", "open_dst"), ("image", "open_pdf"),
    ("text", "open"), ("sort", "open"), ("compress", "open"), ("pages", "open"),
])
def test_ordinary_save_includes_stamps_without_other_edits(tool, opener, win, tmp_path):
    source = document(tmp_path / "исходный.pdf")
    path = tmp_path / "сохранённый.pdf"
    original = Path(source).read_bytes()
    tab = getattr(win, tool)
    win.show_screen(tab)
    getattr(tab, opener)(source)
    red = placement(1)
    target = put(tab, red)
    assert stamp_output.current(tab, target) == ((red,), ("Штамп 1",))
    assert tab.is_dirty()
    tab.save(str(path))
    assert path.is_file(), win.toasts_seen
    with pdf.open(path) as output:
        assert output[0].get_pixmap().pixel(40, 60) == (255, 255, 255)
        assert output[1].get_pixmap().pixel(40, 60) == (255, 0, 0)
    assert Path(source).read_bytes() == original and not tab.is_dirty()


def test_image_edits_and_reopened_stamp_placement_share_undo_and_save(win, tmp_path):
    tab = win.image
    tab.open_pdf(document(tmp_path / "исходный.pdf", 1))
    red = placement()
    target = put(tab, red)
    picture = tmp_path / "рисунок.png"
    Image.new("RGB", (24, 24), "green").save(picture)
    tab.open_image(str(picture))
    tab.view.set_nrect(NRect(.5, .5, .7, .7))
    blue = placement(0, "blue", NRect(.7, .1, .9, .3))
    put(tab, red, blue)
    tab.undo_stack.undo()
    assert stamp_output.current(tab, target)[0] == (red,)
    tab.undo_stack.redo()
    assert stamp_output.current(tab, target)[0] == (red, blue)
    path = tmp_path / "готово.pdf"
    tab.save(str(path))
    with pdf.open(path) as output:
        image = output[0].get_pixmap()
        assert [image.pixel(x, y) for x, y in ((40, 60), (120, 120), (160, 40))] == [
            (255, 0, 0), (0, 128, 0), (0, 0, 255)]
    tab.open_pdf(document(tmp_path / "другой.pdf", 1))
    assert not stamp_output.count_for_screen(tab)


def test_reordered_pages_and_merge_have_independent_layers_and_dirty_state(win, tmp_path):
    first, other = (document(tmp_path / name) for name in ("один.pdf", "два.pdf"))
    tab = win.pages
    tab.open(first)
    tab.grid.item(0).setSelected(True)
    tab.rotate(90)
    red = placement(1)
    put(tab, red)
    tab.add_files([other, first])
    put(tab, placement(2, "blue"))
    merged = tmp_path / "объединённый.pdf"
    tab.do_merge(str(merged))
    with pdf.open(merged) as output:
        assert len(output) == 4 and output[2].get_pixmap().pixel(40, 60) == (0, 0, 255)
    assert tab.is_dirty()  # Расстановка первого режима ещё не сохранена.
    tab.modes.setCurrentIndex(0)
    one = tmp_path / "страницы.pdf"
    tab.save(str(one))
    with pdf.open(one) as output:
        assert output[0].rotation == 90 and output[1].get_pixmap().pixel(40, 60) == (255, 0, 0)
    assert not tab.is_dirty()
    tab.rotate(90)
    before = one.read_bytes()
    tab.save(str(one))
    assert one.read_bytes() == before and any("расстановк" in msg for _, msg in win.toasts_seen)
    assert stamp_output.changed_target(tab, stamp_target.for_screen(tab))
    tab.undo_stack.undo()
    assert stamp_output.current(tab, stamp_target.for_screen(tab))[0] == (red,)
    tab.rotate(90)
    put(tab)  # Новая основа и пустая расстановка — осознанное удаление прежних штампов.
    tab.save(str(one))
    with pdf.open(one) as output:
        assert output[0].rotation == 180 and output[1].get_pixmap().pixel(40, 60) == (255, 255, 255)


def test_cancel_invalid_output_and_changed_source_never_replace_previous_file(win, tmp_path, monkeypatch):
    tab = win.image
    source = document(tmp_path / "основа.pdf")
    tab.open_pdf(source)
    asset = tmp_path / "рисунок.png"
    asset.write_bytes(placement().png)
    tab.open_image(str(asset))
    put(tab, placement())
    old = b"previous result"
    out = tmp_path / "выход.pdf"
    out.write_bytes(old)
    with pytest.raises(PdfError, match="поверх"):
        stamp_output.write(tab, asset, source=source)
    assert asset.read_bytes() == placement().png

    def cancel(*args, **kwargs):
        raise Cancelled()

    with pytest.raises(Cancelled):
        stamp_output.write(tab, out, lambda target: Path(target).write_bytes(Path(source).read_bytes()),
                           source=source, run=cancel)
    assert out.read_bytes() == old

    replace = os.replace
    with monkeypatch.context() as patch:
        def busy(src, dst):
            if Path(dst) == out:
                raise PermissionError("result is locked")
            return replace(src, dst)

        patch.setattr(os, "replace", busy)
        with pytest.raises(PdfError, match="Не удалось сохранить"):
            stamp_output.write(tab, out, source=source, run=lambda fn, *args: fn(*args))
        assert out.read_bytes() == old

    def change_source(fn, *args):
        fn(*args)
        saved = os.stat(source)
        os.utime(source, ns=(saved.st_atime_ns, saved.st_mtime_ns + 5_000_000_000))

    with pytest.raises(PdfError, match="изменил"):
        stamp_output.write(tab, out, source=source, run=change_source)
    assert out.read_bytes() == old
    with pytest.raises(PdfError, match="изменил"):
        stamp_output.write(tab, out, source=source, run=lambda fn, *args: pytest.fail("запись началась"))


def test_single_file_in_merge_and_extract_selected_page(win, tmp_path):
    source = document(tmp_path / "листы.pdf", 3)
    tab = win.pages
    win.show_screen(tab)
    tab.add_files([source])
    assert not tab.btn_merge.isEnabled()
    put(tab, placement(1))
    assert tab.btn_merge.isEnabled()
    merged = tmp_path / "один.pdf"
    tab.do_merge(str(merged))
    with pdf.open(merged) as output:
        assert len(output) == 3 and output[1].get_pixmap().pixel(40, 60) == (255, 0, 0)
    tab.open(source)
    put(tab, placement(0, "blue"), placement(2))
    tab.grid.clearSelection()
    tab.grid.item(2).setSelected(True)
    one = tmp_path / "один лист.pdf"
    tab.save(str(one), selected_only=True)
    with pdf.open(one) as output:
        assert len(output) == 1 and output[0].get_pixmap().pixel(40, 60) == (255, 0, 0)
    assert tab.is_dirty()  # Извлечение одной страницы не сохраняет весь документ.
