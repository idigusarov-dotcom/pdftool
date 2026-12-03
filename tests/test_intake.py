"""Открытие не-PDF: Word, презентация, таблица и картинка становятся обычным PDF.

Синтетические файлы собираются здесь же. В репозиторий чужие документы не кладём.
Проверяется и перевод, и сохранение тем же путём, что кнопка «Сохранить» на «Страницах».
"""
import os
import sys
import zipfile

os.environ.setdefault("PDFTOOL_SETTINGS", "PdfToolTestIntake")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pymupdf  # noqa: E402
import pytest  # noqa: E402
from PIL import Image  # noqa: E402

from app.core.intake import ensure_pdf_path, legacy_message  # noqa: E402
from app.core.pdfutil import PdfError, open_pdf, safe_output_path  # noqa: E402
from app.core import pages  # noqa: E402


def _zip(path, parts):
    with zipfile.ZipFile(path, "w") as package:
        for name, body in parts.items():
            package.writestr(name, body if isinstance(body, bytes) else body.encode("utf-8"))
    return path


def _docx(path):
    return _zip(path, {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>""",
        "_rels/.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>""",
        "word/_rels/document.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>""",
        "word/document.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:body>
<w:p><w:r><w:t>Акт номер АКВАТЕХ-15</w:t></w:r></w:p>
<w:tbl><w:tr>
<w:tc><w:p><w:r><w:t>Квартира</w:t></w:r></w:p></w:tc>
<w:tc><w:p><w:r><w:t>27</w:t></w:r></w:p></w:tc>
</w:tr></w:tbl>
<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>
</w:body></w:document>""",
    })


def _xlsx(path):
    return _zip(path, {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
</Types>""",
        "_rels/.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>""",
        "xl/_rels/workbook.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>
</Relationships>""",
        "xl/workbook.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="Квартиры" sheetId="1" r:id="rId1"/><sheet name="Склад" sheetId="2" r:id="rId2"/></sheets>
</workbook>""",
        "xl/sharedStrings.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<si><t>Квартира</t></si><si><t>Подвал-9</t></si>
</sst>""",
        "xl/worksheets/sheet1.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>27</v></c></row>
</sheetData></worksheet>""",
        "xl/worksheets/sheet2.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
<row r="1"><c r="A1" t="s"><v>1</v></c><c r="B1"><v>3</v></c></row>
</sheetData></worksheet>""",
    })


def _slide(text):
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<p:cSld><p:spTree>
<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
<p:grpSpPr/>
<p:sp>
<p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>
<p:spPr><a:xfrm><a:off x="457200" y="274638"/><a:ext cx="8229600" cy="1143000"/></a:xfrm></p:spPr>
<p:txBody><a:bodyPr/><a:p><a:r><a:rPr sz="2400"/><a:t>{text}</a:t></a:r></a:p></p:txBody>
</p:sp>
</p:spTree></p:cSld></p:sld>"""


def _pptx(path, png):
    return _zip(path, {
        "[Content_Types].xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Default Extension="png" ContentType="image/png"/>
<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>
<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
<Override PartName="/ppt/slides/slide2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
</Types>""",
        "_rels/.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>
</Relationships>""",
        "ppt/_rels/presentation.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>
</Relationships>""",
        "ppt/presentation.xml": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<p:sldIdLst><p:sldId id="256" r:id="rId1"/><p:sldId id="257" r:id="rId2"/></p:sldIdLst>
<p:sldSz cx="12192000" cy="6858000"/>
</p:presentation>""",
        "ppt/slides/_rels/slide1.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/mark.png"/>
</Relationships>""",
        "ppt/slides/_rels/slide2.xml.rels": """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>""",
        "ppt/slides/slide1.xml": _slide("Смета объекта").replace(
            "</p:sp>\n</p:spTree>",
            """</p:sp>
<p:pic>
<p:nvPicPr><p:cNvPr id="3" name="mark"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>
<p:blipFill><a:blip r:embed="rId1"/></p:blipFill>
<p:spPr><a:xfrm><a:off x="457200" y="1800000"/><a:ext cx="800000" cy="500000"/></a:xfrm></p:spPr>
</p:pic>
</p:spTree>"""),
        "ppt/slides/slide2.xml": _slide("Вторая страница 8"),
        "ppt/media/mark.png": png,
    })


def _png(path, color=(12, 160, 48)):
    Image.new("RGB", (80, 40), color).save(path)
    return path


def _text_of(path):
    with pymupdf.open(path) as doc:
        return "\n".join(page.get_text() for page in doc)


def _has_color(path, color, tolerance=24):
    with pymupdf.open(path) as doc:
        for page in doc:
            pix = page.get_pixmap(dpi=48, alpha=False)
            data = pix.samples
            for i in range(0, len(data), 3):
                if all(abs(data[i + channel] - color[channel]) <= tolerance for channel in range(3)):
                    return True
    return False


def _export(src, out):
    """Тот же шаг, что «Сохранить» на экране «Страницы»: новый PDF, исходник не трогаем."""
    before = open(src, "rb").read()
    pdf = ensure_pdf_path(src)
    with open_pdf(pdf) as doc:
        count = doc.page_count
    pages.rebuild(pdf, list(range(count)), {}, out)
    assert open(src, "rb").read() == before
    head = open(out, "rb").read(5)
    assert head == b"%PDF-"
    with open_pdf(out) as doc:
        assert doc.is_pdf and doc.page_count == count
    return out


def test_word_exports_text_and_table(tmp_path):
    src = str(tmp_path / "Акт номер.docx")
    _docx(src)
    out = str(tmp_path / "акт.pdf")
    _export(src, out)
    text = _text_of(out)
    assert "АКВАТЕХ-15" in text
    assert "Квартира" in text and "27" in text
    suggested = safe_output_path(ensure_pdf_path(src), "изменён")
    assert os.path.dirname(suggested) == str(tmp_path)
    assert suggested.endswith("Акт номер_изменён.pdf")


def test_spreadsheet_exports_both_sheets(tmp_path):
    src = str(tmp_path / "книга.xlsx")
    _xlsx(src)
    out = str(tmp_path / "книга.pdf")
    _export(src, out)
    text = _text_of(out)
    assert "Квартира" in text and "27" in text
    assert "Подвал-9" in text and "3" in text


def test_presentation_keeps_each_slide(tmp_path):
    mark = _png(str(tmp_path / "mark.png"), (200, 20, 20))
    src = str(tmp_path / "смета.pptx")
    _pptx(src, open(mark, "rb").read())
    out = str(tmp_path / "смета.pdf")
    _export(src, out)
    with pymupdf.open(out) as doc:
        assert doc.page_count == 2
        assert "Смета объекта" in doc[0].get_text()
        assert "Вторая страница 8" in doc[1].get_text()
        assert doc[0].get_images()
    assert _has_color(out, (200, 20, 20))


def test_image_exports_its_pixels(tmp_path):
    color = (12, 160, 48)
    src = str(tmp_path / "схема.png")
    _png(src, color)
    out = str(tmp_path / "схема.pdf")
    _export(src, out)
    assert _has_color(out, color, tolerance=0)
    with pymupdf.open(out) as doc:
        assert doc.page_count == 1 and doc[0].get_images()


def test_jpeg_webp_and_windows_text(tmp_path):
    color = (10, 20, 200)
    jpg = str(tmp_path / "фото.jpg")
    Image.new("RGB", (60, 30), color).save(jpg, "JPEG", quality=95)
    out = str(tmp_path / "фото.pdf")
    _export(jpg, out)
    assert _has_color(out, color, tolerance=12)

    webp = str(tmp_path / "знак.webp")
    Image.new("RGB", (40, 20), (180, 40, 10)).save(webp, "WEBP", lossless=True)
    web_out = str(tmp_path / "знак.pdf")
    _export(webp, web_out)
    assert _has_color(web_out, (180, 40, 10), tolerance=8)

    txt = str(tmp_path / "заметка.txt")
    open(txt, "wb").write("Квартира 27\n".encode("cp1251"))
    text_out = str(tmp_path / "заметка.pdf")
    _export(txt, text_out)
    assert "Квартира" in _text_of(text_out) and "27" in _text_of(text_out)

    table = str(tmp_path / "список.csv")
    open(table, "w", encoding="utf-8").write("Дом;Квартира\n5;27\n")
    csv_out = str(tmp_path / "список.pdf")
    _export(table, csv_out)
    body = _text_of(csv_out)
    assert "Дом" in body and "Квартира" in body and "27" in body


def test_old_word_format_explains_what_to_save(tmp_path):
    src = str(tmp_path / "договор.doc")
    open(src, "wb").write(b"not a real doc")
    message = legacy_message(src)
    assert ".docx" in message and "договор.doc" in message
    with pytest.raises(PdfError) as caught:
        ensure_pdf_path(src)
    assert ".docx" in str(caught.value)


def test_pdf_is_not_rewritten(tmp_path):
    src = str(tmp_path / "уже.pdf")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Как было")
    doc.save(src)
    doc.close()
    assert ensure_pdf_path(src) == src


def test_window_opens_word_and_saves(win, tmp_path):
    src = str(tmp_path / "Акт номер.docx")
    _docx(src)
    before = open(src, "rb").read()
    win.open_files([src])
    assert win.current() is win.pages
    assert win.pages.doc is not None
    assert "АКВАТЕХ-15" in win.pages.doc[0].get_text()
    assert "Акт номер.docx" in win.pages.dz.t.text()
    out = str(tmp_path / "сохранённый.pdf")
    win.pages.save(out)
    assert open(src, "rb").read() == before
    assert open(out, "rb").read(5) == b"%PDF-"
    assert "АКВАТЕХ-15" in _text_of(out) and "27" in _text_of(out)


def test_picture_with_pdf_still_goes_to_image_tool(win, tmp_path):
    src = str(tmp_path / "лист.pdf")
    doc = pymupdf.open()
    doc.new_page()
    doc.save(src)
    doc.close()
    png = _png(str(tmp_path / "штамп.png"))
    win.open_files([src, png])
    assert win.current() is win.image
    assert win.image.doc is not None and win.image.img is not None
