import io
from concurrent.futures import ThreadPoolExecutor

import pymupdf as pdf
import pytest
from PIL import Image

from app.core import stamps
from app.core.pdfutil import Cancelled, NRect, PdfError


def logo():
    # Разные края ловят поворот/зеркалирование, прозрачная полоса проверяет фон PDF.
    image = Image.new("RGBA", (8, 4), (0, 0, 0, 0))
    image.paste((255, 0, 0, 255), (0, 0, 2, 4))
    image.paste((0, 0, 255, 128), (6, 0, 8, 4))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def test_stamp_library_survives_source_removal_and_rename(tmp_path, monkeypatch):
    root = tmp_path / "library"
    monkeypatch.setenv("PDFTOOL_STAMPS", str(root))
    source = tmp_path / "Логотип.png"
    source.write_bytes(logo())
    stamp = stamps.import_stamp(source)
    source.unlink()
    with Image.open(stamp.path) as image:
        assert image.getpixel((3, 2))[3] == 0 and image.getpixel((7, 2)) == (0, 0, 255, 128)
    with pytest.raises(PdfError, match="уже есть"):
        stamps.save_stamp("  ЛОГОТИП  ", logo())
    second = stamps.save_stamp("Образец", logo())
    with pytest.raises(PdfError, match="уже есть"):
        stamps.rename_stamp(stamp.id, second.name)
    renamed = stamps.rename_stamp(stamp.id, "Проверено / QA")
    assert renamed.id == stamp.id and renamed.path == stamp.path
    assert stamps.list_stamps(root=root) == [second, renamed]
    stamps.remove_stamp(second.id)
    assert stamps.list_stamps() == [renamed] and not second.path.exists()
    with pytest.raises(PdfError, match="не найден"):
        stamps.remove_stamp("../library")
    assert renamed.path.is_file()


def test_bad_png_or_failed_write_does_not_publish_a_stamp(tmp_path, monkeypatch):
    buf = io.BytesIO()
    Image.new("RGBA", (6, 3)).save(buf, "PNG")
    for data in (b"", b"not an image", logo()[:40], logo()[:-1], buf.getvalue()):
        with pytest.raises(PdfError):
            stamps.save_stamp("Ошибка", data, root=tmp_path)
    stamp = stamps.save_stamp("Сохранённый", logo(), root=tmp_path)
    original = stamps._write

    def fail(path, data):
        if path.name == "image.png":
            original(path, data)
        else:
            raise OSError("no space left")

    monkeypatch.setattr(stamps, "_write", fail)
    with pytest.raises(OSError):
        stamps.save_stamp("Прерванный", logo(), root=tmp_path)
    with pytest.raises(OSError):
        stamps.rename_stamp(stamp.id, "Не записан", root=tmp_path)
    assert stamps.list_stamps(root=tmp_path) == [stamp]
    assert list(tmp_path.iterdir()) == [stamp.path.parent]


def test_import_normalizes_jpeg_orientation_and_size(tmp_path):
    source = tmp_path / "photo.jpg"
    image = Image.new("RGB", (3500, 700), (255, 24, 173))
    exif = image.getexif()
    exif[274] = 6
    image.save(source, exif=exif)
    stamp = stamps.import_stamp(source, "Фото", root=tmp_path / "stamps")
    with Image.open(stamp.path) as restored:
        assert restored.format == "PNG" and restored.mode == "RGBA"
        assert restored.size == (600, 3000)
        assert restored.getpixel((300, 1500)) == pytest.approx((255, 24, 173, 255), abs=3)


def test_stamps_reject_overlarge_ihdr_without_decoding(tmp_path):
    import struct
    import zlib

    data = bytearray(logo())
    data[16:24] = struct.pack(">II", 6000, 6000)
    data[29:33] = struct.pack(">I", zlib.crc32(data[12:29]))
    with pytest.raises(PdfError, match="большое"):
        stamps.save_stamp("Размер", bytes(data), root=tmp_path)
    assert stamps.list_stamps(root=tmp_path) == []


def test_concurrent_duplicate_names_keep_one_png(tmp_path):
    def save(name):
        try:
            return stamps.save_stamp(name, logo(), root=tmp_path)
        except PdfError as exc:
            assert "уже есть" in str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, ("Seal", "seal")))
    assert sum(stamp is not None for stamp in results) == 1
    assert len(stamps.list_stamps(root=tmp_path)) == 1


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("unit", [1, 2])
def test_export_pixels_cover_display_area_in_order(tmp_path, rotation, unit):
    source, out = tmp_path / "source.pdf", tmp_path / "export.pdf"
    with pdf.open() as doc:
        for _ in range(2):
            page = doc.new_page(width=150, height=100)
            page.draw_rect(page.rect, fill=(0, 1, 0), color=None)
            page.set_cropbox((10, 8, 138, 90))
            doc.xref_set_key(page.xref, "UserUnit", str(unit))
            page.set_rotation(rotation)
        doc.save(source)
    original = source.read_bytes()
    rect = NRect(.15, .25, .75, .78)
    first = stamps.StampPlacement(1, rect, logo())
    overlay = stamps.StampPlacement(1, NRect(.18, .48, .40, .60), logo())
    assert stamps.apply_stamps(source, out, [first, overlay]) == 2
    assert source.read_bytes() == original
    with pdf.open(out) as doc:
        assert len(doc) == 2 and doc[1].rotation == rotation
        pix = doc[1].get_pixmap()
        def pixel(px, py):
            return pix.pixel(int(px * pix.width), int(py * pix.height))
        assert pixel(.20, .35) == (255, 0, 0)
        assert pixel(.45, .35) == (0, 255, 0)
        assert pixel(.70, .35) == pytest.approx((0, 127, 128), abs=2)
        assert pixel(.21, .55) == (255, 0, 0)
        assert pixel(.38, .55) == pytest.approx((0, 127, 128), abs=2)
        assert pixel(.82, .45) == (0, 255, 0)
        assert doc[0].get_pixmap().pixel(20, 20) == (0, 255, 0)


def test_cancel_and_bad_placement_keep_existing_files(tmp_path):
    source, out = tmp_path / "source.pdf", tmp_path / "export.pdf"
    with pdf.open() as doc:
        doc.new_page()
        doc.save(source)
    initial = source.read_bytes()
    out.write_bytes(b"previous result")
    placement = stamps.StampPlacement(0, NRect(.1, .1, .25, .4), logo())
    with pytest.raises(PdfError):
        stamps.apply_stamps(source, source, [placement])
    with pytest.raises(PdfError):
        stamps.apply_stamps(source, source, [])
    with pytest.raises(Cancelled):
        stamps.apply_stamps(source, out, [], lambda done, total: done < total)
    with pytest.raises(PdfError):
        stamps.apply_stamps(source, out, [placement, stamps.StampPlacement(5, placement.rect, placement.png)])
    with pytest.raises(Cancelled):
        stamps.apply_stamps(source, out, [placement] * 3, lambda done, total: done < 2)
    # Запрос на отмену поступает, пока MuPDF сжимает уже готовый документ.
    calls_at_end = []
    def cancel_after_write(done, total):
        if done == total:
            calls_at_end.append(done)
        return len(calls_at_end) < 2
    with pytest.raises(Cancelled):
        stamps.apply_stamps(source, out, [placement], cancel_after_write)
    assert source.read_bytes() == initial and out.read_bytes() == b"previous result"
    assert sorted(tmp_path.iterdir()) == sorted((source, out))
    assert stamps.apply_stamps(source, out, []) == 0
    assert out.read_bytes() == initial


@pytest.mark.parametrize("with_stamp", [False, True])
def test_protect_converted_document_and_source_aliases(tmp_path, with_stamp):
    from app.core.intake import ensure_pdf_path

    source = tmp_path / "Таблица.csv"
    source.write_text("ID;Title\n1;Draft\n", encoding="utf-8-sig")
    original = source.read_bytes()
    converted = ensure_pdf_path(str(source))
    placements = [stamps.StampPlacement(0, NRect(.1, .1, .3, .3), logo())] if with_stamp else []
    alias = tmp_path / "alias.pdf"
    alias.hardlink_to(source)
    with pdf.open(converted) as doc:
        assert len(doc) == 1
    for out in (source, converted, alias):
        with pytest.raises(PdfError, match="поверх исходного"):
            stamps.apply_stamps(converted, out, placements)
    assert source.read_bytes() == alias.read_bytes() == original
    with pdf.open(converted) as doc:
        assert len(doc) == 1


@pytest.mark.parametrize("with_stamp", [False, True])
def test_stamp_export_requires_document_seen_when_opened(tmp_path, with_stamp):
    from app.core.pdfutil import file_stamp

    source, out = tmp_path / "doc.pdf", tmp_path / "out.pdf"
    with pdf.open() as doc:
        doc.new_page()
        doc.save(source)
    expected = file_stamp(source)
    placements = [stamps.StampPlacement(0, NRect(.1, .1, .3, .3), logo())] if with_stamp else []
    out.write_bytes(b"previous")
    def record_external_save(done, total):
        if done == total:
            # Как при дописывании инкрементальной ревизии другой программой.
            with source.open("ab") as stream:
                stream.write(b"\n% external change\n")
    with pytest.raises(PdfError, match="изменился"):
        stamps.apply_stamps(source, out, placements, record_external_save, expected_stamp=expected)
    with pytest.raises(PdfError, match="изменился"):
        stamps.apply_stamps(source, out, placements, expected_stamp=expected)
    source.unlink()
    with pytest.raises(PdfError, match="недоступен"):
        stamps.apply_stamps(source, out, placements, expected_stamp=expected)
    assert out.read_bytes() == b"previous"
