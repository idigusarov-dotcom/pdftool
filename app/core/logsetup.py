"""Журнал ошибок и данные программы в папке пользователя."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
import tempfile
from logging.handlers import RotatingFileHandler

log = logging.getLogger("pdftool")


# Путь в тексте журнала: «C:\…», «\\сервер\…», «/…», «~/…». С пробелами внутри — только до известного
# расширения (иначе не понять, где путь кончается); без расширения — до пробела.
_EXT = (r"pdf|png|jpe?g|jfif|tiff?|bmp|gif|webp|heic|csv|json|txt|html?|svg|log|ini|zip|"
        r"xlsx?|xlsm|xltx|docx?|docm|dotx|pptx|pptm|potx|ppsx|ttf|otf|py|pyc|tmp")
_START = r"(?<![\w.:/\\])(?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/)"
_PATH_RE = re.compile(
    rf"{_START}[^\n\r\t\"'<>|*?«»]*?\.(?:{_EXT})(?![\w])"
    rf"|{_START}[^\s\"'<>|*?«»]+",
    re.IGNORECASE)


def short_path(path: str) -> str:
    """Стабильный короткий код вместо полного пути: «файл-3f9a.pdf» (расширение сохраняется).

    Один и тот же путь всегда даёт один и тот же код, так что по журналу видно, что речь об одном файле,
    но имя папки пользователя и имена файлов в журнал не попадают. Файлы самой программы (.py) остаются
    под своим именем — без пути: это нужно, чтобы разобрать ошибку."""
    raw = path.rstrip("\\/")
    name = re.split(r"[\\/]", raw)[-1]
    ext = os.path.splitext(name)[1]
    if ext.lower() in (".py", ".pyc"):
        return name
    # «C:\\Users\\…» из repr() ошибки и «C:\Users\…» из сообщения — один и тот же файл, один код
    key = re.sub(r"[\\/]+", "/", raw)
    digest = hashlib.sha1(key.encode("utf-8", "surrogatepass")).hexdigest()[:4]
    return f"файл-{digest}{ext.lower() if len(ext) <= 6 else ''}"


# Имя файла без папки в кавычках «…» (так его пишут сообщения программы) — тоже код: в имени бывает фамилия.
_DOC_EXT = (r"pdf|png|jpe?g|jfif|tiff?|bmp|gif|webp|heic|csv|json|txt|html?|svg|zip|"
            r"xlsx?|xlsm|xltx|docx?|docm|dotx|pptx|pptm|potx|ppsx")
_QUOTED_NAME_RE = re.compile(rf"(?<=«)[^«»\n\\/]+?\.(?:{_DOC_EXT})(?=»)", re.IGNORECASE)


def hide_paths(text: str) -> str:
    text = _PATH_RE.sub(lambda m: short_path(m.group(0)), text)
    return _QUOTED_NAME_RE.sub(lambda m: short_path(m.group(0)), text)


class PathHidingFormatter(logging.Formatter):
    """Пишет в log.txt короткие коды вместо полных путей — и в сообщениях, и в трассировках ошибок."""

    def format(self, record):
        return hide_paths(super().format(record))


def data_dir() -> str:
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    d = os.path.join(base, "PdfTool")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        d = os.path.join(tempfile.gettempdir(), "PdfTool_logs")
        os.makedirs(d, exist_ok=True)
    return d


def log_file() -> str | None:
    return next((h.baseFilename for h in log.handlers if isinstance(h, RotatingFileHandler)), None)


def log_dir() -> str:
    path = log_file()
    return os.path.dirname(path) if path else data_dir()


def setup_logging() -> str | None:
    if log.handlers:
        return log_file()
    try:
        handler = RotatingFileHandler(os.path.join(data_dir(), "log.txt"), maxBytes=1_000_000,
                                      backupCount=3, encoding="utf-8")
    except OSError:
        # Папка может существовать, но сам log.txt может быть заблокирован или доступен лишь для чтения.
        try:
            folder = tempfile.mkdtemp(prefix="PdfTool-logs-")
            handler = RotatingFileHandler(os.path.join(folder, "log.txt"), maxBytes=1_000_000,
                                          backupCount=3, encoding="utf-8")
        except OSError:
            log.addHandler(logging.NullHandler())
            return None
    handler.setFormatter(PathHidingFormatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    return handler.baseFilename
