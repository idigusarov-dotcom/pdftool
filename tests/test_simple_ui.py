"""Упрощённый первый экран: «Главная», «Ещё инструменты», пустые экраны без лишних кнопок.
Все функции остаются доступны. Данные выдуманные."""
import os

import pymupdf
import pytest

FONT = os.path.join(os.path.dirname(__file__), "..", "app", "ui", "assets", "fonts", "Inter-Regular.ttf")


def _pdf(path, n=2):
    with pymupdf.open() as doc:
        for i in range(n):
            doc.new_page().insert_text((72, 100), f"Документ № {i + 31} (образец)", fontfile=FONT,
                                       fontname="inter", fontsize=14)
        doc.save(path)
    return path


def _pump():
    from PySide6.QtWidgets import QApplication
    for _ in range(3):
        QApplication.processEvents()


def test_first_screen_is_calm_home(win):
    from app.main import NAV_MAIN, NAV_MORE, SCREENS
    from app.ui.home import MAIN_TASKS, MORE_TASKS
    assert win.current() is win.home
    home = win.home
    # четыре крупные задачи, остальное свёрнуто
    assert [k for k, *_ in MAIN_TASKS] == ["sign", "text", "pages", "batch"]
    assert all(home.cards[k].isVisible() for k, *_ in MAIN_TASKS)
    assert not home.more.is_expanded() and not any(home.cards[k].isVisible() for k, *_ in MORE_TASKS)
    # в левой панели сразу видно только частое
    visible = [k for k, b in win.nav.items() if b.isVisible()]
    assert visible == NAV_MAIN + ["help"]
    assert not win.btn_theme.isVisible()
    # ни один экран не потерялся: каждый есть в панели и (кроме справки и «Главной») на «Главной»
    keys = {k for k, *_ in SCREENS}
    assert set(win.nav) == keys and set(NAV_MAIN + NAV_MORE + ["help"]) == keys
    assert {k for k, *_ in MAIN_TASKS + MORE_TASKS} == keys - {"help", "home"}


@pytest.mark.parametrize("key", ["sign", "text", "pages", "batch", "image", "fragment", "stamps", "compress", "sort"])
def test_home_cards_open_their_screens(win, key):
    win.home.more.set_expanded(True)
    win.home.cards[key].click()
    assert win.current() is getattr(win, key)
    assert win.nav[key].isChecked() and win.nav[key].isVisible()     # «Ещё инструменты» раскрылось само
    win.nav["home"].click()
    assert win.current() is win.home


def test_more_tools_toggle_is_remembered(win):
    from app.main import NAV_MORE
    from app.ui.infra import settings
    win.more_tools.click()
    assert all(win.nav[k].isVisible() for k in NAV_MORE)
    assert settings().value("ui/more_tools", False, type=bool)
    win.more_tools.click()
    assert not any(win.nav[k].isVisible() for k in NAV_MORE)
    assert not settings().value("ui/more_tools", True, type=bool)


@pytest.mark.parametrize("width", [1024, 1280])
@pytest.mark.parametrize("height", [720, 800])
def test_home_fits_without_scrolling(win, width, height):
    win.resize(width, height)
    _pump()
    area = win.tabs.widget(win.tabs.currentIndex())
    assert win.current() is win.home
    assert area.horizontalScrollBar().maximum() == 0 and area.verticalScrollBar().maximum() == 0
    for card in win.home.cards.values():
        if card.isVisible():
            assert card.width() >= card.minimumSizeHint().width()
    if width < 1180:   # узкое окно: в панели только значки, но у всех есть имя для диктора
        assert win.more_tools.text() == "" and win.more_tools.accessibleName()
        assert all(b.accessibleName() for b in win.nav.values())


def test_empty_screens_show_one_hint_then_workspace(win, tmp_path):
    sign = win.sign
    win.show_screen(sign)
    _pump()
    ws = win.workspaces[sign]
    assert ws.hint.isVisible() and not sign.table.isVisible() and not sign.btn_save.isVisible()
    assert not sign.advanced.isVisible() and sign.dz_acts.isVisible() and sign.dz_rec.isVisible()
    # подсказка по экрану не ведёт к спрятанным кнопкам
    tour = win.start_tour()
    assert all(st.target is None or st.target.isVisibleTo(sign) for st in tour.steps)
    tour.close_tour()
    _pump()
    assert sign.open_acts(_pdf(str(tmp_path / "акты.pdf")))
    _pump()
    assert not ws.hint.isVisible() and sign.table.isVisible() and sign.btn_save.isVisible()
    assert sign.advanced.isVisible() and sign.btn_recognize.isVisible()
    # «Пакет»: добавить пары и «Сжать несколько PDF» видны сразу
    win.show_screen(win.batch)
    _pump()
    b = win.batch
    assert b.btn_add.isVisible() and b.btn_import.isVisible() and b.btn_compress.isVisible()
    assert not b.btn_run.isVisible() and not b.table.isVisible()


def test_pages_split_is_folded_but_reachable(win, tmp_path):
    path = _pdf(str(tmp_path / "договор.pdf"), 4)
    win.open_files([path])
    _pump()
    pages = win.pages
    assert win.current() is pages and pages.grid.count() == 4
    assert not pages.split_box.is_expanded() and not pages.ed_ranges.isVisible()
    tour = win.start_tour()
    titles = [st.title for st in tour.steps]
    assert "Разделить файл" in titles
    tour.go(titles.index("Разделить файл"))
    _pump()
    assert pages.ed_ranges.isVisible()
    tour.close_tour()
    _pump()
    assert not pages.split_box.is_expanded()


def test_drop_on_home_opens_pages_with_windows_style_path(win, tmp_path):
    folder = tmp_path / "Папка с пробелами"
    folder.mkdir()
    path = _pdf(str(folder / "акт образец.pdf"))
    odd = os.path.join(str(tmp_path), ".", "Папка с пробелами", "акт образец.pdf")
    if os.name == "nt":
        odd = odd.replace("\\", "/")
    win.home.files.emit([odd])
    _pump()
    assert win.current() is win.pages and win.pages.grid.count() == 2
    assert os.path.samefile(win.pages.path, path)


def test_shortcuts_and_menu_keep_working(win, tmp_path, monkeypatch):
    from PySide6.QtGui import QKeySequence
    from app.main import SCREENS
    # Windows/Linux — действия окна, Mac — строка меню
    actions = list(win.actions())
    for menu in win.menuBar().findChildren(type(win.btn_more.menu())):
        actions += menu.actions()
    acts = {s.toString() for a in actions for s in a.shortcuts()}
    assert QKeySequence(QKeySequence.Open).toString() in acts
    assert QKeySequence(QKeySequence.Undo).toString() in acts
    # тема — в меню «⋯»
    menu = win.btn_more.menu()
    theme = next(a for a in menu.actions() if "тема" in a.text().lower())
    from app.ui import style
    dark = style.is_dark()
    theme.trigger()
    assert style.is_dark() != dark
    theme.trigger()
    assert style.is_dark() == dark
    # порядок прежних экранов (Ctrl+1…9 в меню Mac) не изменился, «Главная» — последней
    assert [k for k, *_ in SCREENS][:9] == ["pages", "text", "image", "fragment", "compress", "sort", "batch",
                                           "sign", "help"]
    assert SCREENS[-1][0] == "home"
