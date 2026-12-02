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


def test_read_best_prefers_confident_number_over_more_ink(monkeypatch):
    """Сдвинутая зона с кучей чернил не должна перебивать уверенный номер в зоне пользователя."""
    from app.core.digits import DigitResult, read_best

    page = np.full((80, 160, 3), 255, np.uint8)
    wide, narrow = NRect(0.0, 0.0, 0.75, 1.0), NRect(0.75, 0.0, 1.0, 1.0)

    def fake_read(crop, mode="blue", sensitivity=0.5, max_digits=4):
        if crop.shape[1] > 80:
            return DigitResult("99", 0.15, 2)
        return DigitResult("27", 0.97, 2)

    monkeypatch.setattr("app.core.digits.read_number", fake_read)
    assert read_best(page, [wide, narrow]).text == "27"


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
        assert d.metadata["title"] == "Пример документа" and d.metadata["author"] == "Тестов"


def test_merge_keeps_first_file_properties_not_the_last(tmp_path):
    a = _doc(str(tmp_path / "а.pdf"))
    b = _doc(str(tmp_path / "б.pdf"), n=1)
    changed = str(tmp_path / "б2.pdf")
    with pymupdf.open(b) as doc:
        doc.set_metadata({"title": "Второй файл", "author": "Другой автор"})
        doc.save(changed)
    out = str(tmp_path / "out.pdf")
    pages.merge([a, changed], out)
    with pymupdf.open(out) as doc:
        assert doc.metadata["title"] == "Пример документа"
        assert doc.metadata["author"] == "Тестов"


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


def test_review_pair_keeps_screen_when_second_file_fails(win, tmp_path):
    from app.ui.tab_sign import C_ACT
    s = win.sign
    win.show_screen(s)
    acts = _doc(str(tmp_path / "и.pdf"))
    receipts = _doc(str(tmp_path / "н.pdf"))
    s.open_acts(acts)
    s.open_receipts(receipts)
    before = list(s.job.mapping)
    s.table.cellWidget(0, C_ACT).setCurrentIndex(3)
    changed = list(s.job.mapping)
    assert changed != before
    old_acts, old_rec = s.acts, s.rec
    empty = tmp_path / "пусто.pdf"
    empty.write_bytes(b"")
    assert s.load_pair(_doc(str(tmp_path / "новые.pdf"), n=2), str(empty)) is False
    assert s.acts is old_acts and not old_acts.is_closed
    assert s.rec is old_rec and not old_rec.is_closed
    assert s.acts_path == acts and s.rec_path == receipts
    assert list(s.job.mapping) == changed
    s.undo_stack.undo()
    assert list(s.job.mapping) == before


def test_image_and_fragment_close_previous_pdf(win, tmp_path):
    first, second, third = (_doc(str(tmp_path / name)) for name in ("а.pdf", "б.pdf", "в.pdf"))
    image = win.image
    win.show_screen(image)
    image.open_pdf(first)
    old = image.doc
    image.open_pdf(second)
    assert old.is_closed and image.path == second and not image.doc.is_closed
    frag = win.fragment
    win.show_screen(frag)
    frag.open_src(first)
    frag.open_dst(second)
    old_src, old_dst = frag.src, frag.dst
    frag.open_src(third)
    assert old_src.is_closed and not frag.src.is_closed and not old_dst.is_closed
    frag.open_dst(first)
    assert old_dst.is_closed and not frag.dst.is_closed and not frag.src.is_closed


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


# ---------- «Много файлов»: битые файлы не попадают в очередь молча ----------
def test_batch_rejects_unreadable_files_on_add(win, tmp_path):
    good_a, good_b = _doc(str(tmp_path / "а.pdf")), _doc(str(tmp_path / "б.pdf"))
    broken = tmp_path / "битый.pdf"
    broken.write_bytes(b"")
    fake = tmp_path / "не pdf.pdf"
    fake.write_text("просто текст", encoding="utf-8")
    b = win.batch
    n = len(win.toasts_seen)
    b.accept_files([str(broken), str(fake)])
    assert not b.items
    errs = [t for k, t in win.toasts_seen[n:] if k == "error"]
    assert errs and not any("Пара добавлена" in t for _, t in win.toasts_seen[n:])
    b.add_pair(good_a, str(broken))
    assert not b.items
    b.accept_files([good_a, good_b])
    assert len(b.items) == 1


# ---------- несохранённая работа: вопрос перед открытием другого файла ----------
def _answer(monkeypatch, yes):
    from PySide6.QtWidgets import QMessageBox
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(
        lambda *a, **k: (asked.append(a[2] if len(a) > 2 else ""), QMessageBox.Yes if yes else QMessageBox.No)[1]))
    return asked


def test_sign_asks_before_dropping_manual_pairs(win, tmp_path, monkeypatch):
    from app.ui.tab_sign import C_ACT
    s = win.sign
    win.show_screen(s)
    s.open_acts(_doc(str(tmp_path / "и.pdf")))
    s.open_receipts(_doc(str(tmp_path / "н.pdf")))
    s.table.cellWidget(0, C_ACT).setCurrentIndex(3)
    pairs = list(s.job.mapping)
    assert s.is_dirty()
    asked = _answer(monkeypatch, yes=False)
    assert s.open_receipts(_doc(str(tmp_path / "другое.pdf"), n=2)) is False
    assert asked and s.job.mapping == pairs and s.rec_path.endswith("н.pdf")
    _answer(monkeypatch, yes=True)
    assert s.open_receipts(_doc(str(tmp_path / "другое2.pdf"), n=2)) is True
    assert len(s.job.mapping) == 2


def test_fragment_asks_before_dropping_placements(win, tmp_path, monkeypatch):
    from e2e_lib import app, pump
    t = win.fragment
    win.show_screen(t)
    t.open_src(_doc(str(tmp_path / "откуда.pdf")))
    t.open_dst(_doc(str(tmp_path / "куда.pdf")))
    t.view_src.set_nrect(NRect(0.1, 0.08, 0.5, 0.15))
    pump(app, 0.3)
    t.recut()
    t.place_current()
    assert len(t.placed) == 1
    asked = _answer(monkeypatch, yes=False)
    t.open_dst(_doc(str(tmp_path / "другой.pdf")))
    assert asked and len(t.placed) == 1


def test_image_asks_before_dropping_position(win, tmp_path, monkeypatch):
    from PIL import Image
    img = tmp_path / "лого.png"
    Image.new("RGB", (40, 20), (200, 30, 30)).save(img)
    t = win.image
    win.show_screen(t)
    first = _doc(str(tmp_path / "п.pdf"))
    t.open_pdf(first)
    t.open_image(str(img))
    assert t.is_dirty()
    asked = _answer(monkeypatch, yes=False)
    t.open_pdf(_doc(str(tmp_path / "другой.pdf")))
    assert asked and t.path == first


def test_fragment_frame_off_page_is_not_placed(win, tmp_path):
    from e2e_lib import app, pump
    t = win.fragment
    win.show_screen(t)
    t.open_src(_doc(str(tmp_path / "откуда.pdf")))
    t.open_dst(_doc(str(tmp_path / "куда.pdf")))
    t.view_src.set_nrect(OUTSIDE)
    pump(app, 0.3)
    t.recut()
    n = len(win.toasts_seen)
    t.place_current()
    assert not t.placed
    assert any(k == "error" and "ничего не найдено" in x for k, x in win.toasts_seen[n:])


# ---------- страница вне документа (файл заменили, пока он был открыт) ----------
def test_out_of_range_pages_give_clear_error(tmp_path):
    from PIL import Image
    from app.core import fragment, imageinsert
    from app.core.pdfutil import PdfError
    one = _doc(str(tmp_path / "одна.pdf"), n=1)
    three = _doc(str(tmp_path / "три.pdf"))
    with pytest.raises(PdfError, match="нет страницы 6"):
        imageinsert.insert_image(one, Image.new("RGBA", (10, 10)), NRect(.1, .1, .3, .3), [5], str(tmp_path / "o1.pdf"))
    with pytest.raises(PdfError, match="нет страницы 10"):
        fragment.apply(three, [fragment.Placement(one, 9, NRect(.1, .1, .5, .2), 0, NRect(.5, .5, .9, .6))],
                       str(tmp_path / "o2.pdf"))
    with pytest.raises(PdfError, match="нет страницы 8"):
        fragment.apply(one, [fragment.Placement(three, 0, NRect(.1, .1, .5, .2), 7, NRect(.5, .5, .9, .6))],
                       str(tmp_path / "o3.pdf"))
    with pytest.raises(PdfError, match="нет страницы 11"):
        sig.preview_page(sig.TransferJob(three, three, [0, 1, 2]), 10)


# ---------- шаблоны: разные имена — разные файлы ----------
def test_template_names_with_same_file_name_do_not_overwrite(tpl_dir):
    from app.core import templates as tp
    names = ["a/b", "a:b", "a_b", "CON", "x\ny", "  ", ".."]
    for i, n in enumerate(names):
        tp.save(tp.Template(name=n, src_rect=NRect(.1, .1, .2 + i / 100, .2), dst_rect=sig.DEFAULT_DST_RECT))
    got = {t.name: t for t in tp.load_all()}
    assert set(got) == set(names)
    assert abs(got["a:b"].src_rect.x1 - 0.21) < 1e-6 and abs(got["a/b"].src_rect.x1 - 0.20) < 1e-6
    tp.save(tp.Template(name="a:b", src_rect=NRect(.1, .1, .9, .2), dst_rect=sig.DEFAULT_DST_RECT))   # перезапись своего
    assert len(tp.load_all()) == len(names) and abs(tp.get("a:b").src_rect.x1 - 0.9) < 1e-6
    tp.rename("a/b", "a|b")
    assert {t.name for t in tp.load_all()} == set(names) - {"a/b"} | {"a|b"}
    tp.delete("a:b")
    assert tp.get("a:b") is None and tp.get("a_b") is not None and tp.get("a|b") is not None


# ---------- контраст уведомления об ошибке в обеих темах ----------
@pytest.mark.parametrize("dark", [False, True])
def test_error_toast_contrast(dark):
    import re
    from app.ui import style
    old = style._state["dark"]
    style._state["dark"] = dark
    try:
        q = style.qss()
    finally:
        style._state["dark"] = old
    bg = re.search(r'#Toast\[kind="error"\] \{ background: ([^;]+);', q).group(1).strip()
    fg = re.search(r'#Toast\[kind="error"\] QLabel, #Toast\[kind="error"\] QPushButton \{ color: ([^;]+);', q).group(1).strip()

    def lum(h):
        h = {"white": "#ffffff"}.get(h, h)
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    a, b = sorted((lum(bg), lum(fg)), reverse=True)
    assert (a + 0.05) / (b + 0.05) >= 4.5, (bg, fg)


def test_windows_reserved_superscript_names():
    from app.core.pdfutil import windows_name_problem
    assert windows_name_problem("COM¹.pdf") and windows_name_problem("lpt³.PDF")
    assert not windows_name_problem("COM10.pdf") and not windows_name_problem("Обычный.pdf")
