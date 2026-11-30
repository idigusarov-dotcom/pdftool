"""«Око Саурона» (QA перед большим обновлением): регрессии на найденные «щели».
Все файлы — выдуманные, создаются здесь же."""
import json
import os
import sys
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pymupdf  # noqa: E402
import pytest  # noqa: E402

from app.core import pages, signatures as sig  # noqa: E402
from app.core.pdfutil import MAX_RENDER_SIDE, NRect, render_page  # noqa: E402

OUTSIDE = NRect(1.2, 1.2, 1.5, 1.4)      # рамку утащили за край страницы
TINY = NRect(0.5, 0.5, 0.5004, 0.5003)   # «щелчок» вместо рамки


def _doc(path, n=3, size=(595, 842), toc=True):
    d = pymupdf.open()
    for i in range(n):
        p = d.new_page(width=size[0], height=size[1])
        p.insert_text((72, 100), f"Страница {i + 1}", fontname="helv")
    if toc:
        d.set_toc([[1, "Раздел 1", 1], [2, "Пункт 1.1", 2], [1, "Раздел 2", 3]][:n])
    d.set_metadata({"title": "Пример документа", "author": "Тестов"})
    d.embfile_add("вложение.txt", "выдуманное вложение".encode("utf-8"))
    d.save(path)
    d.close()
    return path


# ---------- память на огромной странице ----------
def test_render_page_caps_huge_pages(tmp_path):
    p = str(tmp_path / "огромная.pdf")
    d = pymupdf.open()
    d.new_page(width=14400, height=10000)          # 5 × 3,5 м: при 200 dpi было бы 40000 px
    d.new_page()                                   # обычная A4
    d.save(p)
    with pymupdf.open(p) as d:
        big = render_page(d, 0, 200)
        assert max(big.shape[:2]) <= MAX_RENDER_SIDE
        assert abs(big.shape[1] / big.shape[0] - 1.44) < 0.01      # пропорции те же
        a4 = render_page(d, 1, 200)
        assert a4.shape[:2] == (round(842 * 200 / 72), round(595 * 200 / 72))  # обычные страницы не трогаем


# ---------- рамка за краем страницы ----------
@pytest.mark.parametrize("rect", [OUTSIDE, TINY])
def test_transfer_frame_outside_page_is_empty_not_crash(tmp_path, rect):
    src = _doc(str(tmp_path / "источник.pdf"))
    dst = _doc(str(tmp_path / "назначение.pdf"))
    job = sig.TransferJob(src, dst, [0, 1, 2], src_rect=rect)
    with pymupdf.open(src) as d:
        cut = sig.preview_cut(job, d, 0, rect)
    assert not sig.has_ink(cut)
    rep = sig.apply_transfer(job, str(tmp_path / "out.pdf"))
    assert rep["placed"] == [] and rep["empty_ink"] == [0, 1, 2]


def test_extract_ink_and_ocr_accept_empty_area():
    from app.core.digits import read_best
    from app.core.ink import extract_ink
    assert extract_ink(np.zeros((0, 5, 3), np.uint8)).shape == (0, 5, 4)
    page = np.full((200, 100, 3), 255, np.uint8)
    assert read_best(page, [OUTSIDE, TINY]).text == ""


# ---------- «Страницы»: закладки, свойства, вложения не теряются ----------
def test_rebuild_keeps_bookmarks_metadata_attachments(tmp_path):
    src = _doc(str(tmp_path / "с закладками.pdf"))
    out = str(tmp_path / "out.pdf")
    pages.rebuild(src, [2, 0], {0: 90}, out)       # 3-я страница первой, 2-я удалена
    with pymupdf.open(out) as d, pymupdf.open(src) as s:
        assert d.get_toc() == [[1, "Раздел 1", 2], [1, "Раздел 2", 1]]   # порядок закладок — как в исходнике
        assert d.metadata["title"] == "Пример документа" and d.metadata["author"] == "Тестов"
        assert d.embfile_names() == s.embfile_names()
        assert d.embfile_get(0) == s.embfile_get(0)
        assert d[1].rotation == 90


def test_rebuild_child_bookmark_without_parent(tmp_path):
    src = _doc(str(tmp_path / "в.pdf"))
    out = str(tmp_path / "out.pdf")
    pages.rebuild(src, [1], {}, out)                # остался только «Пункт 1.1» (уровень 2)
    with pymupdf.open(out) as d:
        assert d.get_toc() == [[1, "Пункт 1.1", 1]]


def test_merge_keeps_bookmarks_and_attachments(tmp_path):
    a = _doc(str(tmp_path / "а.pdf"))
    b = _doc(str(tmp_path / "б.pdf"), n=2)
    out = str(tmp_path / "out.pdf")
    pages.merge([a, b], out)
    with pymupdf.open(out) as d:
        toc = d.get_toc()
        assert [t[2] for t in toc] == [1, 2, 3, 4, 5]
        assert len(d.embfile_names()) == 2 and len(set(d.embfile_names())) == 2


def test_split_keeps_bookmarks(tmp_path):
    src = _doc(str(tmp_path / "делить.pdf"))
    outs = pages.split(src, [[2]], str(tmp_path))
    with pymupdf.open(outs[0]) as d:
        assert d.get_toc() == [[1, "Раздел 2", 1]]


# ---------- шаблоны ----------
@pytest.fixture
def tpl_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFTOOL_TEMPLATES", str(tmp_path / "tpl"))
    return tmp_path / "tpl"


def test_template_very_long_names(tpl_dir):
    from app.core import templates as tp
    a, b = "Шаблон " + "очень длинное название " * 10 + "А", "Шаблон " + "очень длинное название " * 10 + "Б"
    for n in (a, b):
        t = tp.Template(name=n, src_rect=sig.DEFAULT_SRC_RECT, dst_rect=sig.DEFAULT_DST_RECT)
        p = tp.save(t)
        assert len(os.path.basename(p).encode("utf-8")) < 200
    assert {t.name for t in tp.load_all()} == {a, b}
    assert tp.get(a) is not None and tp.get(b) is not None


def test_template_reserved_superscript_names(tpl_dir):
    from app.core import templates as tp
    assert os.path.basename(tp._fname("COM¹")).startswith("_")
    assert os.path.basename(tp._fname("Обычный")) == "Обычный.json"


@pytest.mark.parametrize("content", ["[1, 2, 3]", "{не json", '{"format": "PdfTool-template"}', "\udcff"])
def test_template_import_bad_files_give_clear_error(tpl_dir, tmp_path, content):
    from app.core import templates as tp
    p = tmp_path / "плохой.json"
    if content == "\udcff":
        p.write_bytes(b"\xff\xfe\x00 not utf8")
    else:
        p.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError) as e:
        tp.import_from(str(p))
    msg = str(e.value)
    assert "шаблон" in msg.lower() and "attribute" not in msg and "Errno" not in msg


# ---------- «Перенос областей»: отмена и устаревшее распознавание ----------
@pytest.fixture
def slow_reading(monkeypatch):
    """Распознавание, которое ждёт команды: можно успеть нажать «Отмена» или открыть другой файл."""
    from app.core import numbers
    from app.core.digits import DigitResult
    gate = threading.Event()

    def read_document(path, zones, mode="blue", sensitivity=0.5, progress=None, temps=None, role="", detected=None):
        gate.wait(30)
        with pymupdf.open(path) as d:
            n = len(d)
        return [DigitResult(str(10 + (i * 7) % n), 0.99, 1) for i in range(n)]
    monkeypatch.setattr(numbers, "read_document", read_document)
    return gate


@pytest.fixture
def hook_errors(monkeypatch):
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: errors.append(a[1]))
    return errors


def _finish(gate):
    from PySide6.QtCore import QThreadPool
    from e2e_lib import app, pump
    gate.set()
    QThreadPool.globalInstance().waitForDone(30000)
    pump(app, 0.3)


def test_sign_recognize_cancel_keeps_pairs(win, tmp_path, slow_reading, hook_errors):
    from PySide6.QtWidgets import QProgressDialog
    s = win.sign
    win.show_screen(s)
    s.open_acts(_doc(str(tmp_path / "и.pdf")))
    s.open_receipts(_doc(str(tmp_path / "н.pdf")))
    s.job.mapping[:] = [None, None, None]          # пользователь сам снял пары
    n = len(win.toasts_seen)
    s.recognize()
    dlg = s.findChildren(QProgressDialog)[-1]
    dlg.canceled.emit()                              # как нажатие кнопки «Отмена»
    dlg.cancel()
    _finish(slow_reading)
    assert s.job.mapping == [None, None, None]
    assert not [t for _, t in win.toasts_seen[n:] if "Сопоставлено" in t]
    assert not hook_errors


def test_sign_recognize_result_for_old_file_is_dropped(win, tmp_path, slow_reading, hook_errors):
    s = win.sign
    win.show_screen(s)
    s.open_acts(_doc(str(tmp_path / "и.pdf")))
    s.open_receipts(_doc(str(tmp_path / "н.pdf")))
    s.recognize()
    s.open_receipts(_doc(str(tmp_path / "другое.pdf"), n=2))   # пока читались номера — открыли другой файл
    _finish(slow_reading)
    assert len(s.job.mapping) == 2
    assert not hook_errors, hook_errors


def test_sign_hint_when_nothing_matched_in_blue_mode(win, tmp_path, monkeypatch):
    from app.core import numbers
    from app.core.digits import DigitResult
    monkeypatch.setattr(numbers, "read_document", lambda path, *a, **k: [DigitResult("", 0.0, 0)] * 3)
    from e2e_lib import recognize
    s = win.sign
    win.show_screen(s)
    s.open_acts(_doc(str(tmp_path / "и.pdf")))
    s.open_receipts(_doc(str(tmp_path / "н.pdf")))
    msg = recognize(win, s)
    assert "Любая" in msg


def test_sign_frame_dragged_off_page_ui(win, tmp_path, hook_errors):
    from e2e_lib import app, pump
    s = win.sign
    win.show_screen(s)
    s.open_acts(_doc(str(tmp_path / "и.pdf")))
    s.open_receipts(_doc(str(tmp_path / "н.pdf")))
    s.view_act.set_nrect(OUTSIDE)
    pump(app, 0.5)
    n = len(win.toasts_seen)
    s.save(str(tmp_path / "out.pdf"))
    pump(app, 0.3)
    texts = [t for _, t in win.toasts_seen[n:]]
    assert not hook_errors, hook_errors
    assert texts and not any("index" in t or "out of bounds" in t for t in texts), texts


def test_sign_reopen_closes_previous_document(win, tmp_path):
    s = win.sign
    win.show_screen(s)
    s.open_acts(_doc(str(tmp_path / "и.pdf")))
    old = s.acts
    s.open_acts(_doc(str(tmp_path / "и2.pdf")))
    assert old.is_closed and not s.acts.is_closed


# ---------- тур: горячие клавиши программы не срабатывают под подсказкой ----------
def test_tour_blocks_app_shortcuts(win, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeySequence
    from PySide6.QtTest import QTest
    from e2e_lib import app, pump
    from PySide6.QtWidgets import QFileDialog
    calls = []
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(lambda *a, **k: (calls.append("dialog"), ([], ""))[1]))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (calls.append("save"), ("", ""))[1]))
    t = win.pages
    win.show_screen(t)
    t.open(_doc(str(tmp_path / "стр.pdf")))
    win.start_tour()
    pump(app, 0.3)
    tour = win.findChildren(__import__("app.ui.tour", fromlist=["TourOverlay"]).TourOverlay)[-1]
    assert tour.isVisible()
    idx = t.undo_stack.index()
    for key in ("Ctrl+O", "Ctrl+Z", "Ctrl+S"):
        QTest.keySequence(win, QKeySequence(key))
        pump(app, 0.1)
    assert not calls and t.undo_stack.index() == idx
    QTest.keyClick(tour, Qt.Key_Escape)
    pump(app, 0.3)
    assert not tour.isVisible()
    QTest.keySequence(win, QKeySequence("Ctrl+O"))      # после тура — снова работают
    pump(app, 0.1)
    assert "dialog" in calls


# ---------- старые/испорченные настройки рамок ----------
@pytest.mark.parametrize("value", [["nan", "0", "1", "1"], "abc", "1234", [5, 5, 6, 6], [0.3, 0.3, 0.3, 0.3], [1, 2]])
def test_load_rect_rejects_garbage(win, value):
    from app.ui.infra import load_rect, settings
    default = NRect(0.1, 0.2, 0.3, 0.4)
    settings().setValue("sauron/rect", value)
    assert load_rect("sauron/rect", default) == default


def test_load_rect_keeps_good_and_partly_outside(win):
    from app.ui.infra import load_rect, save_rect, settings
    for r in (NRect(0.1, 0.2, 0.3, 0.4), NRect(0.9, 0.9, 1.2, 1.1)):
        save_rect("sauron/rect", r)
        got = load_rect("sauron/rect", None)
        assert got is not None and abs(got.x1 - r.x1) < 1e-6


def test_ocr_zero_or_outside_area_is_empty(tmp_path):
    from app.core import textedit
    p = _doc(str(tmp_path / "ocr.pdf"), n=1)
    with pymupdf.open(p) as d:
        assert textedit.recognize(d[0], pymupdf.Rect(100, 100, 100, 100)) == ""
        assert textedit.recognize(d[0], pymupdf.Rect(5000, 5000, 5100, 5100)) == ""
