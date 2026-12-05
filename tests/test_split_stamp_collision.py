"""Во время записи части другой процесс может занять её предлагаемое имя."""
import errno
import os
from pathlib import Path

import pymupdf as pdf
import pytest
from PIL import Image

from app.core import pages, stamps
from app.core.ink import to_png_bytes
from app.core.pdfutil import Cancelled, NRect


@pytest.mark.parametrize("supports_links", [True, False])
def test_split_preserves_competing_files_and_publishes_complete_stamped_part(tmp_path, monkeypatch, supports_links):
    source, stamped = tmp_path / "source.pdf", tmp_path / "stamped.pdf"
    parts = tmp_path / "parts"
    parts.mkdir()
    with pdf.open() as doc:
        doc.new_page(width=120, height=150).insert_text((10, 25), "First")
        doc.new_page(width=120, height=150).insert_text((10, 25), "Second")
        doc.save(source)
    png = to_png_bytes(Image.new("RGB", (20, 20), "red"))
    stamps.apply_stamps(source, stamped, [stamps.StampPlacement(0, NRect(.4, .4, .6, .6), png)])
    if not supports_links and os.name != "nt":
        def no_hardlinks(*_):
            raise OSError(errno.ENOTSUP, "hard links unavailable")

        monkeypatch.setattr(pages.os, "link", no_hardlinks)

    occupied = parts / "source_стр1.pdf"
    next_name = parts / "source_стр1_2.pdf"
    next_name.write_bytes(b"previous export")

    def competing_writer():
        if not occupied.exists():
            occupied.write_bytes(b"concurrent writer")

    outputs = pages.split(str(stamped), [[0], [1]], str(parts), original=str(source), before_publish=competing_writer)
    assert [Path(path).name for path in outputs] == ["source_стр1_3.pdf", "source_стр2.pdf"]
    assert occupied.read_bytes() == b"concurrent writer" and next_name.read_bytes() == b"previous export"
    with pdf.open(outputs[0]) as doc:
        assert len(doc) == 1 and doc[0].get_text().strip() == "First"
        assert doc[0].get_pixmap().pixel(60, 75) == (255, 0, 0)
    with pdf.open(outputs[1]) as doc:
        assert doc[0].get_text().strip() == "Second"
    assert len(list(parts.iterdir())) == 4


def test_cancel_after_competing_publication_leaves_only_the_other_file(tmp_path):
    source = tmp_path / "source.pdf"
    with pdf.open() as doc:
        doc.new_page()
        doc.save(source)
    parts = tmp_path / "parts"
    parts.mkdir()
    occupied = parts / "source_стр1.pdf"

    def compete_then_cancel():
        if occupied.exists():
            raise Cancelled()
        occupied.write_bytes(b"first writer")

    with pytest.raises(Cancelled):
        pages.split(str(source), [[0]], str(parts), before_publish=compete_then_cancel)
    assert list(parts.iterdir()) == [occupied] and occupied.read_bytes() == b"first writer"
