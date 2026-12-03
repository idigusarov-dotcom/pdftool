"""Полная сортировка PDF и CSV по меткам, включая страницы с несколькими причинами проверки."""
import csv
from pathlib import Path

import pymupdf as pdf
import pytest

from app.core import sorting
from app.core.pdfutil import PdfError, file_stamp


def _source(path):
    with pdf.open() as doc:
        for i in range(5):
            page = doc.new_page(width=240 + i * 10, height=300)
            page.insert_text((20, 50), f"ID{i}")
        doc[3].set_rotation(90)
        field = pdf.Widget()
        field.field_name = "Customer"
        field.field_type = pdf.PDF_WIDGET_TYPE_TEXT
        field.field_value = "Visible value"
        field.rect = pdf.Rect(20, 90, 150, 110)
        doc[4].add_widget(field)
        doc[1].insert_link({"kind": pdf.LINK_GOTO, "from": pdf.Rect(15, 20, 40, 35),
                            "page": 4, "to": pdf.Point(35, 60)})
        doc.set_toc([[1, "Customer details", 5, {"kind": pdf.LINK_GOTO, "page": 4,
                     "to": pdf.Point(25, 115), "zoom": 1.5, "bold": True}]])
        doc.set_page_labels([{"startpage": 0, "prefix": "Лист ", "style": "D", "firstpagenum": 8},
                             {"startpage": 3, "prefix": "Приложение ", "style": "r", "firstpagenum": 1}])
        doc.set_metadata({"producer": "Product", "creationDate": "D:20260105120000"})
        doc.set_xml_metadata("<metadata>123</metadata>")
        doc.embfile_add("appendix.txt", b"Original attachment")
        doc.save(path)


@pytest.mark.parametrize("descending,expected", [(False, [1, 4, 3, 0, 2]), (True, [3, 1, 4, 0, 2])])
def test_sort_full_pdf_and_csv_remain_consistent(tmp_path, descending, expected):
    src, dest, report = (tmp_path / n for n in ("source.pdf", "result.pdf", "order.csv"))
    _source(src)
    original = src.read_bytes()
    stamp = file_stamp(src)
    labels = [None, "012е\u0308", "  ", "Sheet 30", "12Ё"]
    issues = sorting.page_issues(labels, {1, 3})
    assert issues == {"missing": {0, 2}, "duplicate": {1, 4}, "unsure": {1, 3}}
    assert sorting.export_sorted(src, labels, dest, descending, {3: 90}, expected_stamp=stamp) == expected
    sorting.export_csv(labels, report, descending, unsure={1, 3}, source_path=src, expected_stamp=stamp)

    with pdf.open(src) as source, pdf.open(dest) as result:
        for i, old in enumerate(expected):
            page = result[i]
            assert page.get_text().split()[0] == f"ID{old}"
            assert page.get_label() == source[old].get_label()
            assert page.rotation == (180 if old == 3 else 0)
        assert result.is_form_pdf == 1
        assert [(w.field_name, w.field_value) for w in result[expected.index(4)].widgets()] == [("Customer", "Visible value")]
        assert result[expected.index(1)].get_links()[0]["page"] == expected.index(4)
        outline = result.get_toc(simple=False)[0][-1]
        assert outline["page"] == expected.index(4) and outline["to"] == pdf.Point(25, 115)
        assert outline["bold"] and outline["zoom"] == 1.5
        assert result.embfile_get("appendix.txt") == b"Original attachment"
        assert result.get_xml_metadata() == source.get_xml_metadata()
        assert result.metadata["producer"] == source.metadata["producer"]
    with report.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream, delimiter=";"))[1:]
        assert [int(r[2]) - 1 for r in rows] == expected
        for row, i in zip(rows, expected):
            assert row[3:] == ["да" if i in issues[key] else "" for key in ("duplicate", "missing", "unsure")]
    assert src.read_bytes() == original


def test_stale_sort_and_failed_csv_preserve_previous_outputs(tmp_path, monkeypatch):
    src, dest, report = (tmp_path / n for n in ("source.pdf", "out.pdf", "order.csv"))
    _source(src)
    stamp = file_stamp(src)
    dest.write_bytes(b"existing PDF")
    report.write_bytes(b"existing CSV")
    with pytest.raises(PdfError, match="Число страниц"):
        sorting.export_sorted(src, ["1", "2"], dest)
    with pdf.open(src) as doc:
        doc[0].insert_text((20, 100), "Changed")
        doc.save(tmp_path / "replacement.pdf")
    (tmp_path / "replacement.pdf").replace(src)
    with pytest.raises(PdfError, match="изменился"):
        sorting.export_sorted(src, [None] * 5, dest, expected_stamp=stamp)
    with pytest.raises(PdfError, match="изменился"):
        sorting.export_csv([None] * 5, report, source_path=src, expected_stamp=stamp)

    def rejected(path, output):
        assert Path(output) == report
        raise PermissionError("locked")

    monkeypatch.setattr(sorting.os, "replace", rejected)
    with pytest.raises(PermissionError):
        sorting.export_csv(["2", "7"], report)
    assert dest.read_bytes() == b"existing PDF" and report.read_bytes() == b"existing CSV"
    assert not list(tmp_path.glob("~pdftool.*"))


def test_converted_csv_is_protected_in_both_exports(tmp_path):
    from app.core.intake import ensure_pdf_path

    source = tmp_path / "Исходная таблица.csv"
    original = "ID;Value\n2;Первое\n1;Второе\n".encode("utf-8-sig")
    source.write_bytes(original)
    converted = ensure_pdf_path(str(source))
    with pdf.open(converted) as doc:
        labels = ["1"] * len(doc)
    for output in (str(source), converted):
        with pytest.raises(PdfError, match="поверх исходного"):
            sorting.export_sorted(converted, labels, output)
        with pytest.raises(PdfError, match="поверх исходного"):
            sorting.export_csv(labels, output, source_path=converted)
    assert source.read_bytes() == original
    with pdf.open(converted) as doc:
        assert len(doc) == len(labels)
