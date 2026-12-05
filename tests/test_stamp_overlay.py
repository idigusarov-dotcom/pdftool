import pymupdf
import pytest
from PIL import Image
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QSpinBox

from app.core.ink import to_png_bytes
from app.core.pdfutil import NRect
from app.core.stamps import StampPlacement
from app.ui import stamp_output, stamp_target
from app.ui.widgets import PageView
from e2e_lib import app, wait_until


GREEN = (12, 144, 81)
ORANGE = (225, 93, 18)
WHITE = (255, 255, 255)
BASE = NRect(.56, .32, .86, .52)
TOP = NRect(.65, .38, .77, .46)


def source(path):
    with pymupdf.open() as pdf:
        pdf.new_page(width=280, height=200)
        pdf.new_page(width=200, height=280).set_rotation(90)
        pdf.save(path)
    return str(path)


def apply_layers(tab):
    placements = [StampPlacement(1, rect, to_png_bytes(Image.new("RGB", (20, 10), color)))
                  for rect, color in ((BASE, GREEN), (TOP, ORANGE))]
    stamp_output.accept(tab, stamp_target.for_screen(tab), placements, ("Логотип", "Отметка"))


def position(view, x, y):
    bounds = view.page_item.boundingRect()
    return view.page_item.mapToScene(QPointF(bounds.width() * x, bounds.height() * y))


def pixel(view, x, y):
    center = position(view, x, y)
    image = QImage(5, 5, QImage.Format_RGB32)
    image.fill(Qt.white)
    with QPainter(image) as painter:
        view.scene().render(painter, QRectF(0, 0, 5, 5),
                            QRectF(center.x() - 2.5, center.y() - 2.5, 5, 5), Qt.IgnoreAspectRatio)
    return image.pixelColor(2, 2).getRgb()[:3]


def expect(view, color):
    assert wait_until(app, lambda: view.page_item is not None and pixel(view, .71, .42) == color,
                      timeout=3), (view.page_item, pixel(view, .71, .42) if view.page_item else None, color)


def test_image_overlay_matches_pdf_and_keeps_page_clickable(win, tmp_path):
    tab = win.image
    win.show_screen(tab)
    path = source(tmp_path / "Две страницы.pdf")
    tab.open_pdf(path)
    tab.spin.setValue(2)
    apply_layers(tab)
    view = tab.view
    expect(view, ORANGE)
    out = str(tmp_path / "Со штампами.pdf")
    tab.save(out)
    with pymupdf.open(out) as pdf:
        assert pdf[1].rotation == 90
        image = pdf[1].get_pixmap()
        for x, y, color in ((.53, .42, WHITE), (.58, .42, GREEN), (.71, .42, ORANGE),
                            (.83, .42, GREEN), (.88, .42, WHITE), (.71, .34, GREEN), (.71, .54, WHITE)):
            assert pixel(view, x, y) == image.pixel(int(image.width * x), int(image.height * y)) == color
    point = view.mapFromScene(position(view, .71, .42))
    assert view.itemAt(point) is view.page_item
    tab.undo_stack.undo()
    expect(view, WHITE)
    tab.undo_stack.redo()
    expect(view, ORANGE)
    tab.spin.setValue(1)
    expect(view, WHITE)
    tab.spin.setValue(2)
    expect(view, ORANGE)
    start = view.mapFromScene(position(view, .71, .42))
    end = view.mapFromScene(position(view, .82, .50))
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=start)
    QTest.mouseMove(view.viewport(), end, delay=10)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=end)
    drawn = view.get_nrect()
    assert drawn is not None
    assert (drawn.x0, drawn.y0, drawn.x1, drawn.y1) == pytest.approx((.71, .42, .82, .50), abs=.012)


def test_stamp_over_active_image_preserves_handle_and_matches_export(win, tmp_path):
    tab = win.image
    win.show_screen(tab)
    tab.open_pdf(source(tmp_path / "Листы.pdf"))
    tab.spin.setValue(2)
    blue = (15, 70, 190)
    picture = tmp_path / "Синий фон.png"
    Image.new("RGB", (84, 50), blue).save(picture)
    tab.open_image(str(picture))
    view = tab.view
    view.set_nrect(NRect(.33, .14, .82, .62), view.box.pixmap)
    expect(view, blue)
    png = to_png_bytes(Image.new("RGB", (24, 16), ORANGE))
    foreground = StampPlacement(1, NRect(.55, .28, .88, .68), png)
    stamp_output.accept(tab, stamp_target.for_screen(tab), [foreground], ["Отметка"])
    expect(view, ORANGE)
    assert pixel(view, .48, .42) == blue
    box = view.box
    handle = box.mapToScene(box.rect().bottomRight() - QPointF(box.HANDLE / 2, box.HANDLE / 2))
    assert view.itemAt(view.mapFromScene(handle)) is box
    tab.undo_stack.undo()
    expect(view, blue)
    tab.undo_stack.redo()
    expect(view, ORANGE)
    out = str(tmp_path / "Картинка со штампом.pdf")
    tab.save(out)
    with pymupdf.open(out) as pdf:
        image = pdf[1].get_pixmap()
        for x, color in ((.48, blue), (.71, ORANGE), (.94, WHITE)):
            assert pixel(view, x, .42) == image.pixel(int(image.width * x), int(image.height * .42)) == color


@pytest.mark.parametrize("tool", ["fragment", "sign"])
def test_stamp_visible_only_on_destination_and_before_restores_original(win, tmp_path, tool):
    tab = getattr(win, tool)
    win.show_screen(tab)
    donor = source(tmp_path / "Источник.pdf")
    dest = source(tmp_path / "Результат.pdf")
    if tool == "fragment":
        tab.open_src(donor)
        tab.open_dst(dest)
        tab.sp_src.setValue(2)
        tab.sp_dst.setValue(2)
        donor_view, destination_view = tab.view_src, tab.view_dst
    else:
        assert tab.open_receipts(dest)
        assert tab.open_acts(donor)
        tab.set_mapping([0, 1])
        assert wait_until(app, lambda: tab.view_rec.displayed_page == 0, timeout=3)
        tab.table.setCurrentCell(1, 0)
        donor_view, destination_view = tab.view_act, tab.view_rec
    apply_layers(tab)
    expect(destination_view, ORANGE)
    expect(donor_view, WHITE)
    if tool == "fragment":
        QTest.mousePress(tab.btn_before, Qt.LeftButton)
        expect(destination_view, WHITE)
        QTest.mouseRelease(tab.btn_before, Qt.LeftButton)
        expect(destination_view, ORANGE)
        tab.sp_dst.setValue(1)
        expect(destination_view, WHITE)
        tab.sp_dst.setValue(2)
    else:
        tab.table.setCurrentCell(0, 0)
        expect(destination_view, WHITE)
        tab.table.setCurrentCell(1, 0)
    expect(destination_view, ORANGE)
    expect(donor_view, WHITE)
    tab.undo_stack.undo()
    expect(destination_view, WHITE)
    tab.undo_stack.redo()
    expect(destination_view, ORANGE)


def test_text_overlay_follows_page_and_returns_when_layout_restored(win, tmp_path):
    tab = win.text
    win.show_screen(tab)
    assert tab.open(source(tmp_path / "Текст.pdf"), 1)
    apply_layers(tab)
    expect(tab.view, ORANGE)
    point = tab.view.mapFromScene(position(tab.view, .71, .42))
    assert tab.view.itemAt(point) is tab.view.page_item
    tab.page_num.setValue(1)
    expect(tab.view, WHITE)
    tab.page_num.setValue(2)
    expect(tab.view, ORANGE)
    tab.rotate_current(90)
    expect(tab.view, WHITE)
    tab.undo_stack.undo()
    expect(tab.view, ORANGE)


@pytest.mark.parametrize(("tool", "dialog_name"), [
    ("pages", "PagesPreview"), ("compress", "CompressPreview"), ("sign", "ReceiptPreview"),
])
def test_result_preview_renders_stamps_on_the_output_page(win, tmp_path, tool, dialog_name):
    tab = getattr(win, tool)
    win.show_screen(tab)
    path = source(tmp_path / "Две страницы.pdf")
    if tool == "sign":
        tab.open_receipts(path)
    else:
        tab.open(path)
    if tool == "compress":
        tab.page_spin.setValue(2)
    apply_layers(tab)
    tab.preview()
    dialog = tab.findChild(QDialog, dialog_name)
    assert dialog.isVisible()
    view = dialog.findChild(PageView)
    if tool != "compress":
        expect(view, WHITE)
        dialog.findChild(QSpinBox).setValue(2)
    expect(view, ORANGE)
    assert pixel(view, .58, .42) == GREEN
    dialog.reject()
    if tool == "pages":
        app.processEvents()
        tab.grid.setCurrentRow(1)
        tab.rotate(90)
        tab.preview(1)
        dialog = app.activeModalWidget()
        view = dialog.findChild(PageView)
        expect(view, WHITE)
        view.stamp_overlay.refresh()
        assert not view.stamp_overlay.visible
        dialog.reject()


def test_sorted_preview_matches_export_with_different_source_and_table_positions(win, tmp_path, monkeypatch):
    tab = win.sort
    win.show_screen(tab)
    path = tmp_path / "Разные метки.pdf"
    with pymupdf.open() as pdf:
        for label in ("Third", "First", "Second"):
            pdf.new_page(width=280, height=200).insert_text((20, 20), label)
        pdf.save(path)
    # При открытии строки идут в исходном порядке, а экспорт уже учитывает найденные метки.
    monkeypatch.setattr("app.core.sorting.guess_all", lambda doc: ["3", "1", "2"])
    tab.open(str(path))
    tab.table.setCurrentCell(2, 1)
    assert tab.table.item(2, 0).data(Qt.UserRole) == 2
    apply_layers(tab)  # вторая страница отсортированного PDF — третий лист оригинала
    expect(tab.view, ORANGE)
    assert pixel(tab.view, .58, .42) == GREEN
    tab.table.setCurrentCell(1, 1)
    expect(tab.view, WHITE)
    tab.table.setCurrentCell(2, 1)
    expect(tab.view, ORANGE)
    tab.btn_order.click()
    assert tab.table.currentRow() == 1
    expect(tab.view, ORANGE)
    out = str(tmp_path / "Отсортированные листы.pdf")
    tab.save(out)
    with pymupdf.open(out) as pdf:
        assert [p.get_text().strip() for p in pdf] == ["First", "Second", "Third"]
        colors = [p.get_pixmap().pixel(198, 84) for p in pdf]
        assert colors == [WHITE, ORANGE, WHITE]
    # Те же исходный лист и рамки, но другая схема экспорта делает старую расстановку неактуальной.
    tab.direction.setCurrentIndex(1)
    expect(tab.view, WHITE)
    tab.undo_stack.undo()
    expect(tab.view, ORANGE)
