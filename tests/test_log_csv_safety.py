"""CSV для Excel без исполнения формул; в log.txt — короткие коды вместо путей. Только выдуманные данные."""
import csv
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402

from app.core import logsetup  # noqa: E402
from app.core.logsetup import PathHidingFormatter, hide_paths, short_path  # noqa: E402
from app.core.sorting import csv_cell, export_csv  # noqa: E402


@pytest.mark.parametrize("value", ["=1+2", "=HYPERLINK(\"http://x\")", "@SUM(A1)", "\tx", "\r=1",
                                   "+SUM(A1:A2)", "-2+3+cmd|' /C calc'!A0", "+1!A", "-A1", "+\"x\""])
def test_csv_dangerous_cells_get_quote(value):
    assert csv_cell(value) == "'" + value


@pytest.mark.parametrize("value", ["", "12", "12а", "кв. 5", "-", "-5", "+3,5", "-0.25",
                                   "+7 (999) 123-45-67", "+7 999 123 45 67", "-12-3", "1+1", "a=b"])
def test_csv_safe_cells_unchanged(value):
    assert csv_cell(value) == value


def test_export_csv_writes_protected_cells(tmp_path):
    out = tmp_path / "порядок.csv"
    export_csv(["=1+2", "15", "+7 (900) 000-00-00", "@x"], str(out))
    with open(out, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, delimiter=";"))
    values = {r[2]: r[1] for r in rows[1:]}
    assert values == {"1": "'=1+2", "2": "15", "3": "+7 (900) 000-00-00", "4": "'@x"}


@pytest.mark.parametrize("text, hidden", [
    ("Сжатие /home/user/Мои документы/скан 1.pdf (medium)", "/home/user"),
    (r"Не открылся C:\Users\Пользователь\Desktop\тест файл.PDF: ошибка", "Пользователь"),
    ("No such file or directory: '/Users/test/x y/z.png'", "/Users/test"),
    (r"\\server\share\док.pdf готово", "server"),
    ("~/Desktop/список.csv", "Desktop"),
    ("Не удалось записать «Петров кв 7.pdf».", "Петров"),
    ("/var/folders/ab/T/папка", "folders"),
])
def test_log_paths_become_short_codes(text, hidden):
    out = hide_paths(text)
    assert hidden not in out
    assert "файл-" in out


def test_short_code_is_stable_and_keeps_extension():
    a = short_path(r"C:\Users\Пользователь\Desktop\скан.pdf")
    assert a == short_path(r"C:\Users\Пользователь\Desktop\скан.pdf")
    assert a != short_path(r"C:\Users\Пользователь\Desktop\скан2.pdf")
    assert a.startswith("файл-") and a.endswith(".pdf") and len(a) == len("файл-0000.pdf")
    assert short_path("/a/b/c.PNG").endswith(".png")
    # путь из repr() ошибки на Windows (двойные «\\») даёт тот же код
    assert short_path("C:\\\\Users\\\\Пользователь\\\\Desktop\\\\скан.pdf") == a
    # файлы программы в трассировке остаются под своим именем, но без папки
    assert hide_paths('File "C:\\Users\\Пользователь\\AppData\\Local\\Temp\\_MEI1\\app\\core\\pdfutil.py", line 3') \
        == 'File "pdfutil.py", line 3'


def test_plain_text_untouched():
    for text in ("Пакет: пара 3", "1/2 страницы", "и/или", "http://example.com/a.pdf", "Запуск PdfTool 1.5.1"):
        assert hide_paths(text) == text


def test_log_file_and_traceback_have_no_full_paths(tmp_path, monkeypatch):
    path = str(tmp_path / "Папка пользователя" / "скан для проверки.pdf")
    log = logging.getLogger("pdftool.test_hide")
    handler = logging.FileHandler(tmp_path / "log.txt", encoding="utf-8")
    handler.setFormatter(PathHidingFormatter("%(levelname)s %(message)s"))
    log.addHandler(handler)
    try:
        log.warning("Не открылся %s: %s", path, "ошибка")
        try:
            open(path, "rb")
        except OSError:
            log.exception("Открытие")
    finally:
        log.removeHandler(handler)
        handler.close()
    text = (tmp_path / "log.txt").read_text(encoding="utf-8")
    assert str(tmp_path) not in text and "Папка пользователя" not in text and "скан для проверки" not in text
    assert text.count(short_path(path)) == 2


def test_setup_logging_uses_path_hiding(tmp_path, monkeypatch):
    monkeypatch.setattr(logsetup, "data_dir", lambda: str(tmp_path))
    log = logsetup.log
    saved = list(log.handlers)
    for h in saved:
        log.removeHandler(h)
    try:
        assert logsetup.setup_logging()
        assert isinstance(log.handlers[0].formatter, PathHidingFormatter)
    finally:
        for h in list(log.handlers):
            log.removeHandler(h)
            h.close()
        for h in saved:
            log.addHandler(h)
