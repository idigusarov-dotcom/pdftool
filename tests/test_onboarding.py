"""Обучение и тексты интерфейса: нейтральные формулировки, короткие туры, подсказки не закрывают кнопки.
Данные только выдуманные."""
import ast
import os
import re

import pymupdf
import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
FONT = os.path.join(ROOT, "app", "ui", "assets", "fonts", "Inter-Regular.ttf")
SIZES = [(1024, 720), (1280, 720), (1280, 800)]

# Предметная область одной организации в интерфейсе не нужна: программа — обычный PDF-редактор.
DOMAIN = re.compile(r"подпис|расписк|квартир|жильц|бланк|акваТех|\bакт(?:ы|ов|а|ам|ами|ах)?\b|\bкв\.", re.I)
# Служебные строки, которые пользователь не видит: внутреннее имя (от него зависит папка настроек)
# и распознавание старых имён файлов («Акты.pdf» + «Расписки.pdf» → пара в правильном порядке).
ALLOWED = {("app/__init__.py", "PDF-помощник АкваТехСтрой")}
ALLOWED_RE = (r"(?:^|[^а-яё])(?:акт", r"(?:^|[^а-яё])(?:расписк", r"\bкв(?:артир")


def _strings(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docs.add(id(first.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            yield node.lineno, node.value


def test_no_domain_words_in_interface():
    hits = []
    for base, _, files in os.walk(os.path.join(ROOT, "app")):
        for f in files:
            if not f.endswith(".py"):
                continue
            path = os.path.join(base, f)
            rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
            for line, s in _strings(path):
                if DOMAIN.search(s) and (rel, s) not in ALLOWED and not s.startswith(ALLOWED_RE):
                    hits.append(f"{rel}:{line}: {s[:80]}")
    assert not hits, "\n".join(hits)


def test_tours_and_help_are_neutral_and_short(win):
    from app.ui.helppage import HelpPage  # noqa: F401
    screens = win.all_tabs() + [win.home]
    for w in screens:
        steps = w.tour_steps()
        assert 4 <= len(steps) <= 10, (type(w).__name__, len(steps))
        for st in steps:
            assert not DOMAIN.search(st.title + " " + st.text), (type(w).__name__, st.title)
            assert len(st.text) <= 260, (type(w).__name__, st.title, len(st.text))   # шаг читается за секунды
    for t in [b.text() for b in win.findChildren(__import__("PySide6.QtWidgets", fromlist=["QAbstractButton"])
                                                  .QAbstractButton)]:
        assert not DOMAIN.search(t), t
    assert not DOMAIN.search(win.windowTitle())


def _pdf(path, n=3, title="Документ"):
    with pymupdf.open() as doc:
        for i in range(n):
            page = doc.new_page()
            page.insert_text((72, 100), f"{title} № {i + 1} (образец)", fontfile=FONT, fontname="inter",
                             fontsize=14)
        doc.save(path)
    return str(path)


def _pump():
    from PySide6.QtWidgets import QApplication
    for _ in range(4):
        QApplication.processEvents()


def _rect(w, host):
    from PySide6.QtCore import QPoint, QRect
    return QRect(w.mapTo(host, QPoint(0, 0)), w.size())


def _load(win, tmp_path):
    src = _pdf(tmp_path / "Источник (образец).pdf", title="Документ")
    dst = _pdf(tmp_path / "Назначение (образец).pdf", title="Форма")
    win.sign.open_acts(src)
    win.sign.open_receipts(dst)
    win.pages.open(src)
    win.sort.open(src)
    win.compress.open(src)
    win.fragment.open_src(src)
    win.fragment.open_dst(dst)
    win.image.open_pdf(src)
    win.text.open(src)
    win.batch.append_pair(src, dst)
    win.batch.fill()
    _pump()


@pytest.mark.parametrize("size", SIZES)
def test_first_visit_offer_never_covers_buttons(win, size):
    from PySide6.QtWidgets import QAbstractButton
    win.resize(*size)
    for w in win.all_tabs() + [win.home]:
        win.show_screen(w)
        _pump()
        w.header.show_offer(5)
        _pump()
        offer = _rect(w.header.offer, win.centralWidget())
        assert w.header.offer.isVisible() and not win._toasts
        own = set(w.header.offer.findChildren(QAbstractButton))
        for b in w.findChildren(QAbstractButton):
            if b in own or not b.isVisible():
                continue
            assert not offer.intersects(_rect(b, win.centralWidget())), (type(w).__name__, b.text())
        w.header.hide_offer()


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("loaded", [False, True])
def test_tour_bubble_never_covers_its_target(win, tmp_path, size, loaded):
    win.resize(*size)
    _pump()
    if loaded:
        _load(win, tmp_path)
    for w in win.all_tabs() + [win.home]:
        win.show_screen(w)
        _pump()
        tour = win.start_tour()
        for i in range(len(tour.steps)):
            tour.go(i)
            _pump()
            r = tour.target_rect()
            if r.isNull():
                continue
            host = tour.rect()
            # цель почти во всё окно (большая таблица) — закрыть её частично допустимо, но минимально
            if r.width() * r.height() > 0.5 * host.width() * host.height():
                continue
            assert not tour.bubble.geometry().intersects(r), (type(w).__name__, size, loaded, tour.steps[i].title)
        tour.close_tour()
        _pump()


def test_best_spot_avoids_target_even_when_sides_do_not_fit():
    from PySide6.QtCore import QRect
    from app.ui.tour import TourOverlay
    W, H, bw, bh = 1024, 640, 380, 190
    for r in [QRect(300, 200, 700, 300), QRect(10, 10, 1000, 300), QRect(600, 300, 400, 330)]:
        x, y = TourOverlay.best_spot(r, bw, bh, W, H)
        assert not QRect(x, y, bw, bh).intersects(r), r
        assert 0 <= x and x + bw <= W and 0 <= y and y + bh <= H
    # цель почти во всё окно: места без пересечения нет — берётся вариант, где закрыто меньше всего
    r = QRect(150, 80, 760, 500)
    x, y = TourOverlay.best_spot(r, bw, bh, W, H)
    area = QRect(x, y, bw, bh).intersected(r)
    assert area.width() * area.height() < bw * bh // 2


def test_numbers_from_text_are_not_tied_to_one_document_type(tmp_path):
    """«Из текста PDF» находит обычные номера («№ 7», «No. 12», «Номер: 3»), а не только один вид документа."""
    from app.core import sorting
    values = ["Документ № 7", "Order No. 12", "Номер: 3", "без номера"]
    path = tmp_path / "Нумерованные страницы (пример).pdf"
    with pymupdf.open() as doc:
        for v in values:
            doc.new_page().insert_text((72, 100), v, fontfile=FONT, fontname="inter", fontsize=14)
        doc.save(str(path))
    with pymupdf.open(str(path)) as doc:
        assert sorting.guess_all(doc) == ["7", "12", "3", None]
