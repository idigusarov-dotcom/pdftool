"""Вставка и новый текст видны поверх полей формы и залитых аннотаций — как в окне программы.
Только выдуманные страницы: серый «скан», белое поле формы, белый прямоугольник, надпись с заливкой."""
import io
import shutil
import subprocess

import numpy as np
import pymupdf as pdf
import pytest
from PIL import Image

from app.core import textedit as text
from app.core.pdfutil import insert_png, uncover

RED = (220, 30, 30)
W, H = 595, 842
AREA = pdf.Rect(150, 300, 450, 520)          # где лежат поле/аннотация
SPOT = pdf.Rect(220, 380, 380, 440)          # куда вставляем


def _png(color=RED, size=(120, 50)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def _forms_doc(path, rotate=0):
    """Стр. 1 — белое текстовое поле со значением; 2 — белый Square; 3 — FreeText с заливкой;
    4 — флажок с фоном; 5 — заметка (Text) и скрытый Square: их трогать нельзя."""
    doc = pdf.open()
    for i in range(5):
        page = doc.new_page(width=W, height=H)
        page.draw_rect(page.rect, color=None, fill=(.8, .78, .75))          # тонированная бумага
        page.insert_text((60, 100), "Scan page %d" % (i + 1), fontsize=20)
        if i == 0:
            w = pdf.Widget()
            w.field_type, w.field_name, w.rect = pdf.PDF_WIDGET_TYPE_TEXT, "amount", AREA
            w.fill_color, w.field_value, w.text_fontsize = (1, 1, 1), "Value 1234", 14
            page.add_widget(w)
            far = pdf.Widget()                       # поле в стороне: остаётся как было
            far.field_type, far.field_name, far.rect = pdf.PDF_WIDGET_TYPE_TEXT, "far", pdf.Rect(40, 700, 200, 730)
            far.fill_color, far.field_value = (1, 1, 1), "Far"
            page.add_widget(far)
        elif i == 1:
            a = page.add_rect_annot(AREA)
            a.set_colors(stroke=(0, 0, 1), fill=(1, 1, 1))
            a.update()
        elif i == 2:
            page.add_freetext_annot(AREA, "Note text", fontsize=14, fill_color=(1, 1, 1)).update()
        elif i == 3:
            w = pdf.Widget()
            w.field_type, w.field_name, w.rect = pdf.PDF_WIDGET_TYPE_CHECKBOX, "agree", AREA
            w.fill_color, w.field_value = (1, 1, 1), True
            page.add_widget(w)
        else:
            page.add_text_annot(SPOT.tl + (5, 5), "comment")
            hidden = page.add_rect_annot(AREA)
            hidden.set_colors(fill=(1, 1, 1))
            hidden.set_flags(pdf.PDF_ANNOT_IS_HIDDEN)
            hidden.update()
        if rotate:
            page.set_rotation(rotate)
    doc.save(path)
    doc.close()


def _mupdf(path, pno, dpi=36):
    with pdf.open(path) as doc:
        pix = doc[pno].get_pixmap(dpi=dpi, colorspace=pdf.csRGB)
        return np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3).astype(int)


def _poppler(path, pno, dpi=36):
    if not shutil.which("pdftoppm"):
        return None
    out = subprocess.run(["pdftoppm", "-f", str(pno + 1), "-l", str(pno + 1), "-r", str(dpi), "-png", path],
                         capture_output=True, timeout=60).stdout
    return np.asarray(Image.open(io.BytesIO(out)).convert("RGB")).astype(int)


def _pdfium(path, pno, dpi=36):
    try:
        import pypdfium2
    except ImportError:
        return None
    doc = pypdfium2.PdfDocument(path)
    try:
        img = doc[pno].render(scale=dpi / 72, may_draw_forms=True).to_pil().convert("RGB")
    finally:
        doc.close()
    return np.asarray(img).astype(int)


def _at(img, page_rect, point, rot_size):
    s = img.shape[1] / rot_size[0]
    return tuple(img[int(point.y * s), int(point.x * s)])


def _close(a, b, tol=40):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _insert(src, out, rotate=0):
    doc = pdf.open(src)
    for page in doc:
        disp = SPOT * page.rotation_matrix if page.rotation else SPOT
        insert_png(page, disp.normalize(), _png())
    doc.save(out)
    doc.close()


@pytest.mark.parametrize("rotate", [0, 90])
def test_insert_visible_over_fields_and_filled_annots(tmp_path, rotate):
    src, out = str(tmp_path / "forms.pdf"), str(tmp_path / "out.pdf")
    _forms_doc(src, rotate)
    _insert(src, out)
    with pdf.open(out) as doc:
        size = (doc[0].rect.width, doc[0].rect.height)
        disp = (SPOT * doc[0].rotation_matrix).normalize() if rotate else SPOT
        centre = pdf.Point((disp.x0 + disp.x1) / 2, (disp.y0 + disp.y1) / 2)
        p0 = doc[0]
        fields = {w.field_name: w for w in p0.widgets()}
        assert fields["amount"].field_value == "Value 1234"              # значение поля на месте
        assert fields["amount"].fill_color in (None, [])                 # фон убран только у перекрытого поля
        assert fields["far"].fill_color == [1.0, 1.0, 1.0]
        p3 = doc[3]
        box = next(p3.widgets())
        assert box.field_value not in (False, "Off", "")                   # флажок остался отмечен
        assert [a.type[1] for a in doc[1].annots()] == []                # прямоугольник вклеен в страницу
        assert [a.type[1] for a in doc[2].annots()] == []
        kinds = sorted(a.type[1] for a in doc[4].annots())
        assert kinds == ["Square", "Text"]                               # заметку и скрытое не трогаем
        assert "Note text" in doc[2].get_text()                          # текст надписи остался виден
    for render in (_mupdf, _poppler, _pdfium):
        for pno in range(5):
            img = render(out, pno)
            if img is None:
                continue
            assert _close(_at(img, None, centre, size), RED), (render.__name__, pno)


def test_page_looks_the_same_outside_insert(tmp_path):
    """Вне вставки — как было: белое поле остаётся белым (заливка ушла в страницу), аннотации — как были."""
    src, out = str(tmp_path / "forms.pdf"), str(tmp_path / "out.pdf")
    _forms_doc(src)
    _insert(src, out)
    for pno in (0, 1, 2, 3, 4):
        a, b = _mupdf(src, pno, 50), _mupdf(out, pno, 50)
        s = 50 / 72
        mask = np.ones(a.shape[:2], bool)
        mask[int(SPOT.y0 * s) - 2:int(SPOT.y1 * s) + 2, int(SPOT.x0 * s) - 2:int(SPOT.x1 * s) + 2] = False
        assert (np.abs(a - b).max(-1)[mask] > 40).sum() < 20, pno


def test_field_value_still_editable_after_save(tmp_path):
    src, out = str(tmp_path / "forms.pdf"), str(tmp_path / "out.pdf")
    _forms_doc(src)
    _insert(src, out)
    with pdf.open(out) as doc:
        page = doc[0]
        w = next(w for w in page.widgets() if w.field_name == "amount")
        w.field_value = "Value 99"
        w.update()
        assert next(w for w in page.widgets() if w.field_name == "amount").field_value == "Value 99"
        assert doc.is_form_pdf


def test_text_added_over_white_field_is_visible(tmp_path):
    src, out = str(tmp_path / "forms.pdf"), str(tmp_path / "text.pdf")
    _forms_doc(src)
    stamp = text.file_stamp(src)
    rect = pdf.Rect(160, 440, 440, 500)
    edits = [text.Edit(p, "add", text.Target(rect=tuple(rect)), "HELLO", font="Inter", size=30, color=0xd01010)
             for p in (0, 1, 2)]
    text.save(src, out, edits, stamp)
    for render in (_mupdf, _poppler, _pdfium):
        for pno in (0, 1, 2):
            img = render(out, pno, 72)
            if img is None:
                continue
            crop = img[int(rect.y0):int(rect.y1), int(rect.x0):int(rect.x1)]
            red = ((crop[..., 0] > 150) & (crop[..., 1] < 90) & (crop[..., 2] < 90)).sum()
            assert red > 150, (render.__name__, pno, red)
    with pdf.open(out) as doc:
        assert next(w for w in doc[0].widgets() if w.field_name == "amount").field_value == "Value 1234"


def test_uncover_ignores_far_objects(tmp_path):
    src = str(tmp_path / "forms.pdf")
    _forms_doc(src)
    with pdf.open(src) as doc:
        assert uncover(doc[1], pdf.Rect(10, 10, 40, 40)) == 0
        assert [a.type[1] for a in doc[1].annots()] == ["Square"]


def test_unusual_field_appearance_is_regenerated_without_background(tmp_path):
    """Фон нарисован не прямоугольником, а контуром — внешний вид пересоздаётся без заливки, значение на месте."""
    src, out = str(tmp_path / "forms.pdf"), str(tmp_path / "out.pdf")
    _forms_doc(src)
    with pdf.open(src) as doc:
        page = doc[0]
        w = next(w for w in page.widgets() if w.field_name == "amount")
        ap = int(doc.xref_get_key(w.xref, "AP/N")[1].split()[0])
        doc.update_stream(ap, b"q 1 1 1 rg 0 0 m 300 0 l 300 220 l 0 220 l h f "
                              b"BT 0 0 0 rg /Helv 14 Tf 2 100 Td (Value 1234) Tj ET Q")
        doc.save(str(tmp_path / "odd.pdf"))
    _insert(str(tmp_path / "odd.pdf"), out)
    with pdf.open(out) as doc:
        page = doc[0]
        w = next(w for w in page.widgets() if w.field_name == "amount")
        assert w.field_value == "Value 1234"
        assert "Value 1234" in page.get_text()
    centre = pdf.Point((SPOT.x0 + SPOT.x1) / 2, (SPOT.y0 + SPOT.y1) / 2)
    for render in (_mupdf, _poppler, _pdfium):
        img = render(out, 0)
        if img is not None:
            assert _close(_at(img, None, centre, (W, H)), RED), render.__name__
