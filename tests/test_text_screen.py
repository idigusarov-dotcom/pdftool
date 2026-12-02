"""«Текст»: распознавание сканов, клавиатура при правке строк, пути и цвет заплатки. Данные выдуманные."""
import os

import pymupdf as pdf
import pytest

import ocr_samples as samples
from app.core import ocr
from app.core import textedit as text
from app.core.pdfutil import PdfError


@pytest.mark.parametrize("condition, max_cer", [("clean_300", 0.02), ("skew_7", 0.05),
                                                ("shadow", 0.05), ("speckle", 0.15)])
def test_ocr_on_degraded_scans(condition, max_cer):
    """До предобработки: skew_7 — CER 0.10–0.18, тень — 0.06–0.11, пыль — 0.31–0.57."""
    with pdf.open() as doc:
        page, rect = samples.scan_page(doc, condition=condition)
        result = text.recognize(page, rect)
    reference = "\n".join(samples.LINES)
    assert samples.cer(reference, result) <= max_cer, result
    assert samples.line_order_ok(samples.LINES, result), result


@pytest.mark.parametrize("rotation", [0, 90])
def test_ocr_lines_keep_positions(rotation):
    with pdf.open() as doc:
        page, rect = samples.scan_page(doc, condition="skew_3", rotation=rotation)
        lines = ocr.recognize_lines(page, rect)
    assert len(lines) == len(samples.LINES)
    area = pdf.Rect(rect) + (-2, -2, 2, 2)
    centres = []
    for line in lines:
        box = pdf.Rect(line.rect)
        assert area.contains(box), (line.text, box, rect)
        centres.append((box.y0 + box.y1) / 2 if rotation == 0 else (box.x0 + box.x1) / 2)
        assert line.height > 4
    # Строки идут сверху вниз (на повёрнутой странице — вдоль страницы) и не налезают друг на друга.
    assert centres == sorted(centres) or centres == sorted(centres, reverse=True)
    assert min(abs(a - b) for a, b in zip(centres, centres[1:])) > 8


@pytest.mark.parametrize("rotation", [90, 270])
def test_rotated_edge_is_read_and_keeps_paper_colour(rotation):
    """Край листа с /Rotate 90/270 не пересекает page.rect, но это не пустое место."""
    paper = (232 / 255, 220 / 255, 190 / 255)
    with pdf.open() as doc:
        page = doc.new_page(width=595, height=842)
        page.draw_rect(page.rect, color=None, fill=paper)
        page.set_rotation(rotation)
        vis = page.rect
        if rotation == 90:
            shown = pdf.Rect(vis.x0 + 4, vis.y0 + 4, vis.x0 + vis.width * 0.2, vis.y1 - 4)
        else:
            shown = pdf.Rect(vis.x1 - vis.width * 0.2, vis.y0 + 4, vis.x1 - 4, vis.y1 - 4)
        area = shown * page.derotation_matrix
        assert (pdf.Rect(area) & page.rect).is_empty
        got = text.paper_color(page, area)
    for channel, expected in zip(got, paper):
        assert abs(channel - expected) < 0.04

    import io
    from PIL import Image, ImageDraw, ImageFont
    face = ImageFont.truetype(samples.INTER, 48)
    image = Image.new("RGB", (420, 80), "white")
    ImageDraw.Draw(image).text((8, 12), "EDGEWORD", fill="black", font=face)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    with pdf.open() as doc:
        page = doc.new_page(width=595, height=842)
        page.set_rotation(rotation)
        vis = page.rect
        if rotation == 90:
            shown = pdf.Rect(12, 40, vis.width * 0.22, vis.height - 40)
        else:
            shown = pdf.Rect(vis.width * 0.78, 40, vis.width - 12, vis.height - 40)
        area = (shown * page.derotation_matrix).normalize()
        assert (pdf.Rect(area) & page.rect).is_empty
        page.insert_image(pdf.Rect(area), stream=buf.getvalue(), rotate=rotation)
        lines = ocr.recognize_lines(page, tuple(area))
    assert [line.text for line in lines] == ["EDGEWORD"]


def test_blank_ocr_region_is_empty_text():
    """Однотонный участок не должен показывать ошибку NumPy."""
    import numpy as np
    assert ocr._otsu(np.full((24, 24), 232, np.float32)) == 0
    with pdf.open() as doc:
        page = doc.new_page()
        page.draw_rect(pdf.Rect(0, 0, 220, 90), fill=(0.91, 0.86, 0.75))
        assert ocr.recognize(page, (12, 12, 200, 70)) == ""


def test_scan_patch_takes_paper_colour():
    paper = (0.93, 0.89, 0.78)
    with pdf.open() as doc:
        page = doc.new_page(width=300, height=160)
        page.draw_rect(page.rect, color=None, fill=paper)
        page.insert_text((30, 70), "Квитанция № 15", fontsize=20)
        page.insert_image(page.rect, stream=page.get_pixmap(dpi=144).tobytes("png"))
        page.add_redact_annot(page.rect)
        page.apply_redactions(images=0, graphics=2, text=0)     # остаётся только картинка — «скан»
        target = text.Target((25, 45, 200, 80))
        text.apply(page, text.Edit(0, "scan", target, ""))
        r, g, b = page.get_pixmap(clip=(100, 60, 102, 62)).pixel(0, 0)
    assert abs(r / 255 - paper[0]) < .03 and abs(g / 255 - paper[1]) < .03 and abs(b / 255 - paper[2]) < .03


def _sheet(path):
    with pdf.open() as doc:
        page = doc.new_page(width=400, height=300)
        for y, value in [(40, "Акт № 3"), (80, "Иванова Т. С."), (80, "кв. 12"), (120, "Итого 500")]:
            page.insert_text((20 if value != "кв. 12" else 220, y), value, fontsize=12,
                             fontfile=samples.INTER, fontname="inter")
        doc.save(path)


def when_dialog(action, previous=None):
    """Выполнить action, как только откроется (новое) окно правки."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from app.ui.tab_text import EditDialog
    timer = QTimer(interval=10)

    def poll():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, EditDialog) and dialog is not previous and dialog.isVisible():
            timer.stop()
            action(dialog)
    timer.timeout.connect(poll)
    timer.start()
    return timer


def _labeled_page(path, rotation):
    with pdf.open() as doc:
        page = doc.new_page(width=400, height=300)
        page.insert_text((20, 40), "TOP-LEFT", fontsize=12)
        page.insert_text((220, 40), "TOP-RIGHT", fontsize=12)
        page.insert_text((20, 200), "BOT-LEFT", fontsize=12)
        page.insert_text((220, 200), "BOT-RIGHT", fontsize=12)
        page.set_rotation(rotation)
        doc.save(path)


def test_reading_order_follows_visible_rows(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from app.core import textedit as editor
    from app.ui.tab_text import reading_order
    expected = {
        90: ["BOT-LEFT", "TOP-LEFT", "BOT-RIGHT", "TOP-RIGHT"],
        180: ["BOT-RIGHT", "BOT-LEFT", "TOP-RIGHT", "TOP-LEFT"],
    }
    for rotation, names in expected.items():
        path = str(tmp_path / f"rot{rotation}.pdf")
        _labeled_page(path, rotation)
        with pdf.open(path) as doc:
            order = [t.text for t in reading_order(editor.spans(doc[0]), doc[0])]
        assert order == names, rotation


def test_tab_on_rotated_page_follows_visible_rows(win, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    path = str(tmp_path / "повёрнут.pdf")
    _labeled_page(path, 90)
    tab = win.text
    win.show_screen(tab)
    assert tab.open(path)
    view = tab.view
    view.setFocus()
    QTest.keyClick(view, Qt.Key_Tab)
    assert view.current.text == "BOT-LEFT"
    QTest.keyClick(view, Qt.Key_Tab)
    assert view.current.text == "TOP-LEFT"
    nxt = tab.neighbour(view.current, 1)
    assert nxt.text == "BOT-RIGHT"


def test_tab_enter_escape_and_marks(win, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    path = str(tmp_path / "лист.pdf")
    _sheet(path)
    tab = win.text
    win.show_screen(tab)
    assert tab.open(path)
    view = tab.view
    view.setFocus()
    QTest.keyClick(view, Qt.Key_Tab)
    assert view.current.text == "Акт № 3"
    QTest.keyClick(view, Qt.Key_Tab)
    QTest.keyClick(view, Qt.Key_Tab)
    assert view.current.text == "кв. 12"            # в строке — слева направо
    QTest.keyClick(view, Qt.Key_Backtab)
    assert view.current.text == "Иванова Т. С."

    seen = []

    timers = []

    def type_and_tab(dialog):
        seen.append(dialog.input.toPlainText())
        if len(seen) == 1:
            dialog.input.setPlainText("Петрова Т. С.")
            timers.append(when_dialog(type_and_tab, dialog))
            QTest.keyClick(dialog.input, Qt.Key_Tab)          # применить и к следующей строке
        elif len(seen) == 2:
            dialog.input.setPlainText("кв. 14")
            QTest.keyClick(dialog.input, Qt.Key_Return)       # применить и закрыть

    timers.append(when_dialog(type_and_tab))
    QTest.keyClick(view, Qt.Key_Return)
    assert seen == ["Иванова Т. С.", "кв. 12"]
    words = tab.doc[0].get_text()
    assert "Петрова Т. С." in words and "кв. 14" in words and "Иванова" not in words
    assert len(view.marks) == 2 and len(tab.edits) == 2

    def escape(dialog):
        dialog.input.setPlainText("не применять")
        QTest.keyClick(dialog.input, Qt.Key_Escape)

    timers.append(when_dialog(escape))
    tab.edit(view.targets[0])
    assert "не применять" not in tab.doc[0].get_text() and len(tab.edits) == 2
    win.undo()
    assert len(tab.edits) == 1 and len(view.marks) == 1
    win.redo()
    assert len(tab.edits) == 2


def test_click_outside_text_explains(win, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    path = str(tmp_path / "лист.pdf")
    _sheet(path)
    tab = win.text
    win.show_screen(tab)
    tab.open(path)
    w, h = tab.view._size()
    pos = tab.view.mapFromScene(w * 0.9, h * 0.9)
    QTest.mouseClick(tab.view.viewport(), Qt.LeftButton, pos=pos)
    assert "нет строки текста" in tab.hint.text()


def test_same_file_other_spelling_keeps_edits(win, tmp_path, monkeypatch):
    from app.ui import tab_text
    path = str(tmp_path / "лист.pdf")
    _sheet(path)
    tab = win.text
    assert tab.open(path)
    tab.change([text.Edit(0, "line", tab.view.targets[0], "Акт № 4")])
    asked = []
    monkeypatch.setattr(tab_text.QMessageBox, "question", lambda *a: asked.append(a) or tab_text.QMessageBox.No)
    variant = os.path.join(str(tmp_path), ".", "лист.pdf")
    if os.name == "nt":
        variant = variant.replace("\\", "/").upper()
    assert tab.open(variant, 0)
    assert not asked and len(tab.edits) == 1
    assert tab_text.same_path(path, os.path.join(str(tmp_path), "x", "..", "лист.pdf"))
    assert not tab_text.same_path(path, str(tmp_path / "другой.pdf")) and not tab_text.same_path("", path)


def test_vanished_field_gives_plain_message(win, tmp_path):
    from app.ui import tab_text
    path = str(tmp_path / "форма.pdf")
    with pdf.open() as doc:
        page = doc.new_page()
        field = pdf.Widget()
        field.field_name, field.field_type = "Квартира", pdf.PDF_WIDGET_TYPE_TEXT
        field.rect = pdf.Rect(20, 20, 200, 44)
        page.add_widget(field)
        doc.save(path)
    tab = win.text
    tab.open(path)
    tab.mode.setCurrentIndex(tab.mode.findData("field"))
    with pytest.raises(PdfError, match="больше не найдено"):
        tab_text.EditDialog(tab, text.Target((1, 1, 5, 5), "Нет такого"))


PAPER = (0.93, 0.89, 0.78)
PEN = (0.12, 0.20, 0.62)
MARKER = (0.86, 0.16, 0.42)
YELLOW = (0.96, 0.78, 0.08)


def _near(got, expected, tol=0.04):
    assert got is not None, expected
    assert all(abs(a - b) < tol for a, b in zip(got, expected)), (got, expected)


def _marked_page():
    """Скан: бумага и пятна ручки, маркера и жёлтого штриха. Векторы сняты, остаётся картинка."""
    doc = pdf.open()
    page = doc.new_page(width=360, height=220)
    page.draw_rect(page.rect, color=None, fill=PAPER)
    page.draw_rect(pdf.Rect(36, 36, 96, 110), color=None, fill=PEN)
    page.draw_rect(pdf.Rect(130, 36, 210, 110), color=None, fill=MARKER)
    page.draw_rect(pdf.Rect(240, 36, 330, 110), color=None, fill=YELLOW)
    page.draw_polyline([pdf.Point(40, 160), pdf.Point(200, 160)], color=PEN, width=2.4)
    stream = page.get_pixmap(dpi=120).tobytes("png")
    page.insert_image(page.rect, stream=stream)
    page.add_redact_annot(page.rect)
    page.apply_redactions(images=0, graphics=2, text=0)
    return doc


def _pixel(page, x, y):
    box = pdf.Rect(x - 1, y - 1, x + 1, y + 1)
    pix = page.get_pixmap(clip=box, dpi=72, colorspace=pdf.csRGB, alpha=False)
    return pix.pixel(pix.width // 2, pix.height // 2)


def test_ink_color_copies_pen_marker_and_ignores_paper():
    with _marked_page() as doc:
        page = doc[0]
        _near(text.ink_color(page, (66, 70)), PEN)
        _near(text.ink_color(page, (170, 70)), MARKER)
        _near(text.ink_color(page, (285, 70)), YELLOW)
        _near(text.ink_color(page, (120, 160)), PEN)          # тонкая линия, не заливка
        assert text.ink_color(page, (20, 190)) is None
        assert text.ink_color(page, (20, 70)) is None


@pytest.mark.parametrize("rotation", [90, 270])
def test_ink_color_on_rotated_edge(rotation):
    """Край листа с /Rotate 90/270 не пересекает page.rect, но штрих там всё равно читается."""
    with pdf.open() as doc:
        page = doc.new_page(width=595, height=842)
        page.draw_rect(page.rect, color=None, fill=PAPER)
        page.set_rotation(rotation)
        vis = page.rect
        if rotation == 90:
            shown = pdf.Rect(vis.x0 + 4, vis.y0 + 4, vis.x0 + vis.width * 0.2, vis.y1 - 4)
        else:
            shown = pdf.Rect(vis.x1 - vis.width * 0.2, vis.y0 + 4, vis.x1 - 4, vis.y1 - 4)
        area = shown * page.derotation_matrix
        assert (pdf.Rect(area) & page.rect).is_empty
        box = pdf.Rect(area)
        inner = pdf.Rect(box.x0 + box.width * 0.35, box.y0 + box.height * 0.35,
                         box.x0 + box.width * 0.65, box.y0 + box.height * 0.65)
        page.draw_rect(inner, color=None, fill=PEN)
        center = ((inner.x0 + inner.x1) / 2, (inner.y0 + inner.y1) / 2)
        _near(text.ink_color(page, center), PEN)


def test_drawn_stroke_keeps_sampled_colour_on_top_of_paper(tmp_path):
    source, out = map(str, (tmp_path / "скан.pdf", tmp_path / "скан_текст.pdf"))
    with _marked_page() as doc:
        doc.save(source)
    with pdf.open(source) as doc:
        page = doc[0]
        sampled = text.ink_color(page, (66, 70))
        _near(sampled, PEN)
        text.apply(page, text.Edit(0, "scan", text.Target((30, 170, 250, 210)), ""))
        paper_px = _pixel(page, 80, 178)
        text.apply(page, text.Edit(0, "pen", text.Target((40, 182, 230, 198)), "",
                                   size=8, color=text.pack_color(sampled),
                                   strokes=(((50, 190), (220, 190)),)))
        stroke_px = _pixel(page, 130, 190)
        dot = text.ink_color(page, (66, 70))
    _near(tuple(c / 255 for c in paper_px), PAPER, tol=0.05)
    assert stroke_px == tuple((text.pack_color(sampled) >> shift) & 255 for shift in (16, 8, 0))
    _near(dot, PEN)     # исходный штрих на скане не перекрасился
    text.save(source, out, [text.Edit(0, "pen", text.Target((40, 182, 230, 198)), "",
                                      size=8, color=text.pack_color(sampled),
                                      strokes=(((50, 190), (220, 190)),))],
              text.file_stamp(source))
    with pdf.open(out) as doc:
        assert _pixel(doc[0], 130, 190) == stroke_px
        assert text.ink_color(doc[0], (20, 190)) is None


def test_pen_stroke_on_rotated_page_uses_sampled_colour():
    with pdf.open() as doc:
        page = doc.new_page(width=400, height=300)
        page.draw_rect(page.rect, color=None, fill=PAPER)
        page.draw_rect(pdf.Rect(30, 30, 90, 80), color=None, fill=MARKER)
        page.set_rotation(90)
        sampled = text.ink_color(page, (60, 55))
        _near(sampled, MARKER)
        a = pdf.Point(120, 80) * page.derotation_matrix
        b = pdf.Point(240, 80) * page.derotation_matrix
        text.apply(page, text.Edit(0, "pen", text.Target(tuple(pdf.Rect(a, b))), "",
                                   size=10, color=text.pack_color(sampled),
                                   strokes=(((a.x, a.y), (b.x, b.y)),)))
        pix = page.get_pixmap(clip=pdf.Rect(150, 74, 180, 86), dpi=72, colorspace=pdf.csRGB)
        got = pix.pixel(pix.width // 2, pix.height // 2)
    assert got == tuple((text.pack_color(sampled) >> shift) & 255 for shift in (16, 8, 0))


def _view_pos(view, x, y):
    w, h = view._size()
    shown = pdf.Point(x, y) * view.page.rotation_matrix
    return view.mapFromScene(shown.x * w / view.page.rect.width, shown.y * h / view.page.rect.height)


def _drag(view, start, end):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=_view_pos(view, *start))
    QTest.mouseMove(view.viewport(), pos=_view_pos(view, (start[0] + end[0]) / 2, (start[1] + end[1]) / 2))
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=_view_pos(view, *end))


def test_scan_screen_samples_colour_then_draws(win, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from app.ui import tab_text

    source, out = map(str, (tmp_path / "скан.pdf", tmp_path / "линии.pdf"))
    with _marked_page() as doc:
        doc.save(source)
    tab = win.text
    win.show_screen(tab)
    assert tab.open(source)
    tab.mode.setCurrentIndex(tab.mode.findData("scan"))
    assert tab.scan_tools.isVisible() and tab.btn_pick.isVisible() and not tab.btn_draw.isEnabled()
    tab.mode.setCurrentIndex(tab.mode.findData("line"))
    assert not tab.scan_tools.isVisible()
    tab.mode.setCurrentIndex(tab.mode.findData("scan"))

    tab.btn_pick.click()
    assert tab.view.tool == "pick"
    QTest.mouseClick(tab.view.viewport(), Qt.LeftButton, pos=_view_pos(tab.view, 20, 190))
    assert tab.ink_rgb is None and "нет штриха" in tab.hint.text()

    QTest.mouseClick(tab.view.viewport(), Qt.LeftButton, pos=_view_pos(tab.view, 170, 70))
    _near(tab.ink_rgb, MARKER)
    assert tab.btn_draw.isChecked() and tab.view.tool == "draw"
    assert "Цвет взят" in tab.hint.text() and "Цвет ручки" in tab.ink_label.text()

    tab.pen_width.setValue(8)
    _drag(tab.view, (50, 190), (220, 190))
    assert len(tab.edits) == 1 and tab.edits[0].mode == "pen"
    assert _pixel(tab.doc[0], 130, 190) == tuple(
        (text.pack_color(tab.ink_rgb) >> shift) & 255 for shift in (16, 8, 0))
    win.undo()
    assert tab.edits == [] and text.ink_color(tab.doc[0],  (20, 190)) is None

    _drag(tab.view, (50, 190), (220, 190))
    drawn = _pixel(tab.doc[0], 130, 190)
    monkeypatch.setattr(tab_text, "ask_save", lambda *_: out)
    tab.btn_save.click()
    with pdf.open(out) as doc:
        assert _pixel(doc[0], 130, 190) == drawn
    with pdf.open(source) as doc:
        assert _pixel(doc[0], 130, 190) != drawn
        _near(text.ink_color(doc[0], (170, 70)), MARKER)


def test_scan_cover_still_opens_the_text_dialog(win, tmp_path):
    source = str(tmp_path / "скан.pdf")
    with _marked_page() as doc:
        doc.save(source)
    tab = win.text
    win.show_screen(tab)
    assert tab.open(source)
    tab.mode.setCurrentIndex(tab.mode.findData("scan"))
    tab.btn_cover.click()
    seen = []

    def close(dialog):
        seen.append(dialog.windowTitle())
        dialog.reject()

    when_dialog(close)
    _drag(tab.view, (40, 130), (160, 175))
    assert seen == ["Исправить скан"] and tab.edits == []
