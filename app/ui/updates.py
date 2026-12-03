"""О программе и проверка опубликованных выпусков по запросу пользователя."""
from __future__ import annotations

import json
import platform
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPushButton, QPlainTextEdit, QVBoxLayout

from .. import DISPLAY_NAME, __version__
from ..build_info import installed_info
from ..core.logsetup import data_dir, log_file

REPO = "idigusarov-dotcom/pdftool"
GITHUB = f"https://github.com/{REPO}"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"


def system_arch() -> str:
    arch = platform.machine().lower()
    if sys.platform == "darwin" and arch == "x86_64":
        try:
            translated = subprocess.run(["/usr/sbin/sysctl", "-in", "sysctl.proc_translated"],
                                        capture_output=True, timeout=1, check=False)
            if translated.stdout.strip() == b"1":
                return "arm64"
        except (OSError, subprocess.SubprocessError):
            pass
    return arch


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    installer: str
    page: str


def parse_release(data: dict, system: str, arch: str) -> Release:
    tag = data.get("tag_name", "")
    if not isinstance(tag, str) or not re.fullmatch(r"v\d+\.\d+\.\d+", tag) or data.get("draft") or data.get("prerelease"):
        raise ValueError("Не удалось определить опубликованную версию.")
    version = tag[1:]
    name = None
    if system == "win32" and arch in ("amd64", "x86_64", "arm64", "aarch64"):
        name = "PdfTool.exe"  # Windows 11 ARM64 поддерживает запуск приложений x64.
    elif system == "darwin":
        chip = {"arm64": "AppleSilicon", "aarch64": "AppleSilicon", "x86_64": "Intel"}.get(arch)
        if chip:
            name = f"PdfTool-{version}-mac-{chip}.dmg"
    # URL строится только для точного имени опубликованного файла в нашем репозитории.
    assets = data.get("assets") or []
    url = ""
    if name and any(isinstance(asset, dict) and asset.get("name") == name for asset in assets):
        url = f"{GITHUB}/releases/download/{tag}/{name}"
    body = data.get("body")
    return Release(version, body.strip()[:4000] if isinstance(body, str) else "", url, f"{GITHUB}/releases/tag/{tag}")


def version_status(release: Release, version: str, local_tag: str) -> tuple[str, bool]:
    local = tuple(map(int, version.split("-")[0].split(".")))
    remote = tuple(map(int, release.version.split(".")))
    if remote > local or (remote == local and "-" in version):
        return f"Доступна версия {release.version}.", True
    if remote == local and local_tag != f"v{release.version}":
        return f"Доступна официальная сборка той же версии {release.version}.", True
    if remote < local:
        return f"Вы используете версию новее опубликованной {release.version}.", False
    return "У вас последняя опубликованная версия.", False


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("О программе")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setMinimumWidth(360)
        self.resize(450, self.minimumSizeHint().height())
        self.build = installed_info()
        self.network = None
        self.download_url = ""
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"<b>{DISPLAY_NAME}</b>"))
        try:
            date = datetime.fromisoformat(self.build["date"]).astimezone().strftime("%d.%m.%Y %H:%M")
        except (ValueError, KeyError):
            date = ""
        version_line = f"Версия {__version__} · Сборка {self.build['id']}"
        layout.addWidget(self._label(version_line + (f"\n{date}" if date else "")))
        layout.addWidget(self._label(f"Журнал: {log_file() or 'недоступен'}\nПапка данных: {data_dir()}"))
        layout.addWidget(self._label("Шрифт Inter (SIL OFL 1.1), иконки Lucide (ISC)."))
        self.check_button = QPushButton("Проверить обновления")
        self.check_button.clicked.connect(self.check)
        layout.addWidget(self.check_button)
        self.status = self._label("")
        layout.addWidget(self.status)
        self.notes = QPlainTextEdit()
        self.notes.setAccessibleName("Изменения в опубликованной версии")
        self.notes.setReadOnly(True)
        self.notes.setMaximumHeight(150)
        self.notes.hide()
        layout.addWidget(self.notes)
        self.download = QPushButton()
        self.download.clicked.connect(self.open_download)
        self.download.hide()
        layout.addWidget(self.download)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)

    def _label(self, text):
        label = QLabel(text)
        label.setTextFormat(Qt.PlainText)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setWordWrap(True)
        return label

    def check(self):
        if not self.check_button.isEnabled():
            return
        self.check_button.setEnabled(False)
        self.status.setText("Проверяем опубликованные версии на GitHub…")
        self.download.hide()
        self.notes.hide()
        if self.network is None:
            self.network = QNetworkAccessManager(self)
        request = QNetworkRequest(QUrl(LATEST))
        request.setRawHeader(b"User-Agent", f"PdfTool/{__version__}".encode("ascii"))
        request.setRawHeader(b"Accept", b"application/vnd.github+json")
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.SameOriginRedirectPolicy)
        request.setTransferTimeout(12000)
        reply = self.network.get(request)
        # Общий предел охватывает и соединения, продолжающие присылать данные по одному байту.
        QTimer.singleShot(15000, reply, reply.abort)
        reply.finished.connect(self.request_finished)

    def request_finished(self):
        reply = self.sender()
        try:
            if reply.error() != QNetworkReply.NoError:
                status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
                if status in (403, 429):
                    message = "GitHub временно ограничил число запросов. Попробуйте позже."
                elif status == 404:
                    message = "Опубликованные версии пока отсутствуют."
                else:
                    message = "Не удалось связаться с GitHub. Проверьте подключение и повторите попытку."
                self.status.setText(message)
                return
            data = json.loads(bytes(reply.readAll()))
            if not isinstance(data, dict):
                raise ValueError
            self.show_release(parse_release(data, sys.platform, system_arch()))
        except (ValueError, TypeError):
            self.status.setText("GitHub вернул неожиданный ответ. Повторите проверку позже.")
        finally:
            reply.deleteLater()
            self.check_button.setEnabled(True)

    def show_release(self, release):
        message, available = version_status(release, __version__, self.build.get("tag", ""))
        self.status.setText(message)
        if release.notes or available:
            self.notes.setPlainText(release.notes or "У этого выпуска пока нет описания изменений.")
            self.notes.show()
        if available:
            self.download_url = release.installer or release.page
            self.download.setText("Скачать для этого компьютера" if release.installer else "Открыть страницу выпуска")
            self.download.show()
        if self.isVisible():
            self.adjustSize()

    def open_download(self):
        if self.download_url and not QDesktopServices.openUrl(QUrl(self.download_url)):
            self.status.setText("Не удалось открыть браузер. Адрес загрузки:\n" + self.download_url)
