"""Ластик и кисть над PDF. Проверки пикселей записанного слоя и соседних объектов."""
import numpy as np
import pymupdf as pdf
import pytest

from app.core import retouch as rt, textedit
from app.core.page_retouch import PageRenderer
from app.core.pdfutil import NRect, file_stamp


def _stroke(r, x, y, d=1, rgb=(244, 30, 65)):
    point = rt.page_point(x + .5, y + .5, r.box, r.page_px)
    return rt.Stroke(rt.PAINT if rgb else rt.ERASE, d / 2 / r.page_px[0], (point,), (*rgb, 255) if rgb else None)


def _edit(page, r, layer):
    rect, overlay = r.patch(layer)
    return textedit.Edit(page.number, "retouch", textedit.Target(rect), "", page_rotation=page.rotation,
                         overlay=overlay)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("unit", [1, 2.5])
def test_one_pixel_positions_after_rotation_and_crop(tmp_path, rotation, unit):
    src, dest = str(tmp_path / "source.pdf"), str(tmp_path / "copy.pdf")
    with pdf.open() as doc:
        page = doc.new_page(width=320, height=270)
        doc.xref_set_key(page.xref, "MediaBox", "[-70 -48 250 222]")
        doc.xref_set_key(page.xref, "CropBox", "[-49.5 -19 198.5 169]")
        doc.xref_set_key(page.xref, "UserUnit", str(unit))
        page.set_rotation(rotation)
        doc.save(src)
    with pdf.open(src) as doc:
        page = doc[0]
        area = pdf.Rect(19.45, 23.91, 120.18, 163.77)
        r = PageRenderer(page, NRect.from_points(area, page.rect))
        w, h = r.page_px
        edits = []
        # Несимметричный узор и отдельная точка с рамкой 1 × 1.
        for points in ([(0, 3), (18, 4), (w-4, h-2)], [(4, h-1)]):
            layer = r.render([_stroke(r, x, y) for x, y in points])
            edits.append(_edit(page, r, layer))
    textedit.save(src, dest, edits, file_stamp(src), layout=((0, 90),))
    with pdf.open(dest) as doc:
        page = doc[0]
        assert page.rotation == (rotation + 90) % 360
        page.set_rotation(rotation)
        pix = page.get_pixmap(matrix=pdf.Matrix(r.scale, r.scale), clip=area)
        output = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
        expected = np.full_like(output, 255)
        for x, y in [(0, 3), (18, 4), (w-4, h-2), (4, h-1)]:
            expected[r.top - pix.y + y, r.left - pix.x + x] = (244, 30, 65)
        np.testing.assert_array_equal(output, expected)


def test_paper_outside_selection_restore_and_empty_mask():
    with pdf.open() as doc:
        page = doc.new_page(width=160, height=90)
        page.draw_rect(page.rect, color=None, fill=(.93, .86, .73))
        # Вся рамка закрыта чернилами. Бумагу видно только за краями выделения.
        page.draw_rect((60, 35, 88, 52), color=None, fill=(.04, .09, .66))
        r = PageRenderer(page, NRect.from_points(pdf.Rect(61, 36, 87, 51), page.rect))
        paper = page.get_pixmap().pixel(20, 20)
        assert r.crop[..., 0].max() < 15
        erase = _stroke(r, 55, 33, 40, None)
        layer = r.render([erase])
        assert tuple(layer[33, 55]) == (*paper, 255)
        assert not layer[0, 0].any()
        restore = rt.Stroke(rt.RESTORE, erase.radius, erase.points)
        assert r.patch(r.render([restore], layer)) is None


def test_transparent_gap_does_not_flatten_annotation_or_change_form():
    with pdf.open() as doc:
        page = doc.new_page(width=180, height=150)
        page.set_rotation(90)
        note = page.add_rect_annot(pdf.Rect(65, 50, 85, 100))
        note.set_colors(fill=(1, 1, 0))
        note.update()
        widget = pdf.Widget()
        widget.field_type = pdf.PDF_WIDGET_TYPE_TEXT
        widget.field_name = "name"
        widget.rect = pdf.Rect(97, 50, 119, 90)
        widget.fill_color = (1, 1, 1)
        page.add_widget(widget)
        page = doc.reload_page(page)
        r = PageRenderer(page, NRect(0, 0, 1, 1), dpi=72)
        layer = r.render([_stroke(r, 12, 12, 9), _stroke(r, 135, 160, 9)])
        textedit.apply(page, _edit(page, r, layer))
        page = doc.reload_page(page)
        assert [a.type[1] for a in page.annots()] == ["Square"]
        assert tuple(next(page.widgets()).fill_color) == (1, 1, 1)
        assert page.get_pixmap().pixel(12, 12) == (244, 30, 65)


def test_local_preview_matches_final_erase_paint_and_restore():
    with pdf.open() as doc:
        page = doc.new_page(width=175, height=126)
        for x in range(175):
            v = .65 + x / 550
            page.draw_rect((x, 0, x+1, 126), color=None, fill=(v, v, v-.1))
        page.draw_line((15, 75), (170, 45), color=(.02, .10, .45), width=3)
        r = PageRenderer(page, NRect(.13, .11, .87, .87))
        layer = r.auto
        points = ((.32, .4), (.48, .55), (.79, .53))
        for stroke in (rt.Stroke(rt.ERASE, .025, points),
                       rt.Stroke(rt.PAINT, .01, points, (13, 16, 145, 105)),
                       rt.Stroke(rt.RESTORE, .012, ((.48, .55),))):
            x0, y0, preview = r.preview(stroke, layer)
            layer = r.render((stroke,), layer)
            h, w = preview.shape[:2]
            expected = r.visible(layer, np.s_[:, :])[y0:y0+h, x0:x0+w]
            np.testing.assert_array_equal(preview, expected)
