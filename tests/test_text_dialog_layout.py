"""Живой просмотр и кнопки правки на небольших экранах."""
import pymupdf as pdf
import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtTest import QTest

from app.core import textedit
from app.ui.tab_text import EditDialog


@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_large_edge_edit_is_visible_and_field_does_not_cover_it(win, tmp_path, rotation):
    path = str(tmp_path / "страница.pdf")
    with pdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        page.insert_text((598, 782), "A", fontsize=9)
        page.set_rotation(rotation)
        doc.save(path)
    tab = win.text
    win.show_screen(tab)
    assert tab.open(path)
    tab.mode.setCurrentIndex(tab.mode.findData("add"))
    dlg = EditDialog(tab, textedit.Target((0, 0, 490, 320)))
    tab.place(dlg, dlg.target)
    dlg.open()
    dlg.resize(480, 345)
    dlg.input.setPlainText("Hello!")
    dlg.refresh_preview()
    dlg.options_toggle.click()
    QTest.qWait(20)
    p = dlg.page_editor
    ink = p.mapFromScene(tab.view.preview_item.sceneBoundingRect()).boundingRect()
    assert p.viewport().rect().contains(ink)
    assert not dlg.input.geometry().intersects(ink)
    assert dlg.input.isVisible()
    # Все параметры доступны, кнопки подтверждения и просмотра не прокручиваются.
    scroll = dlg.details_scroll
    assert scroll.verticalScrollBar().maximum() > 0
    scroll.ensureWidgetVisible(dlg.align, 2, 2)
    assert scroll.viewport().rect().contains(dlg.align.mapTo(scroll.viewport(), dlg.align.rect().center()))
    dlg.message.setText("Ошибка оформления. " * 12)
    QTest.qWait(20)
    scroll.ensureWidgetVisible(dlg.message, 2, 2)
    assert scroll.viewport().rect().contains(dlg.message.mapTo(scroll.viewport(), dlg.message.rect().center()))
    assert dlg.rect().contains(QRect(dlg.apply_button.mapTo(dlg, QPoint(0, 0)), dlg.apply_button.size()))
    # Увеличение и возврат к рамке не меняют PDF и текст в поле.
    fit = p.transform().m11()
    p.zoom_in()
    assert p.transform().m11() > fit and dlg.input.isVisible()
    assert not dlg.input.geometry().intersects(p.viewport().geometry())
    p.fit()
    assert p.transform().m11() == pytest.approx(fit)
    assert dlg.input.toPlainText() == "Hello!" and not tab.edits
    dlg.reject()
