"""О программе и проверка опубликованных выпусков по запросу пользователя."""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QTextOption
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from .. import DISPLAY_NAME, __version__
from ..build_info import installed_info
from ..core.logsetup import data_dir, log_file
from . import style

REPO = "idigusarov-dotcom/pdftool"
GITHUB = f"https://github.com/{REPO}"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
MAX_RELEASE_BYTES = 1024 * 1024
IDLE_TIMEOUT_MS = 12_000
TOTAL_TIMEOUT_MS = 15_000


def system_arch() -> str:
    arch = platform.machine().lower()
    if sys.platform == "win32":
        # 32-разрядный процесс под WOW64 может видеть только собственную архитектуру.
        native = os.environ.get("PROCESSOR_ARCHITEW6432", "").lower()
        if native in ("arm64", "aarch64") or (arch in ("x86", "i386", "i686") and native == "amd64"):
            return native
    if sys.platform == "darwin" and arch in ("x86_64", "amd64"):
        try:
            translated = subprocess.run(["/usr/sbin/sysctl", "-in", "sysctl.proc_translated"],
                                        capture_output=True, timeout=1, check=False)
            if translated.returncode == 0 and translated.stdout.strip() == b"1":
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
    unavailable_reason: str = ""


def _system_version(system):
    if system == sys.platform == "darwin":
        value = platform.mac_ver()[0]
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", value):
            return tuple(map(int, value.split(".")))
    if system == sys.platform == "win32" and hasattr(sys, "getwindowsversion"):
        return sys.getwindowsversion().platform_version
    return ()


def _installer_name(version, system, arch, os_version):
    arch = arch.lower()
    if system == "win32":
        if arch in ("arm64", "aarch64"):
            if not os_version or os_version < (10, 0, 22000):
                return "", "Для запуска этой сборки x64 на ARM требуется Windows 11 или новее."
        elif arch not in ("amd64", "x86_64"):
            return "", "Для этой архитектуры Windows установщик не опубликован."
        if os_version and os_version < (10, 0, 17763):
            return "", "Для этой сборки требуется Windows 10 версии 1809 или новее."
        return "PdfTool.exe", ""
    if system == "darwin":
        if os_version and os_version < (12,):
            return "", "Для этой сборки требуется macOS 12 Monterey или новее."
        chip = {"arm64": "AppleSilicon", "aarch64": "AppleSilicon", "x86_64": "Intel", "amd64": "Intel"}.get(arch)
        if chip:
            return f"PdfTool-{version}-mac-{chip}.dmg", ""
    return "", "Для этой платформы установщик не опубликован."


def parse_release(data: dict, system: str, arch: str, *, os_version=None) -> Release:
    if not isinstance(data, dict):
        raise ValueError("GitHub вернул некорректное описание выпуска.")
    tag = data.get("tag_name")
    if (not isinstance(tag, str) or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag)
            or data.get("draft") or data.get("prerelease")):
        raise ValueError("Не удалось определить опубликованную версию.")
    version = tag[1:]
    if os_version is None:
        os_version = _system_version(system)
    name, reason = _installer_name(version, system, arch, os_version)
    # URL строится только для точного имени опубликованного файла в нашем репозитории.
    assets = data.get("assets", [])
    if not isinstance(assets, list):
        raise ValueError("GitHub вернул некорректный список файлов выпуска.")
    url = ""
    if name:
        if any(isinstance(asset, dict) and asset.get("name") == name and asset.get("state") == "uploaded"
               and type(asset.get("size")) is int and asset["size"] > 0 for asset in assets):
            url = f"{GITHUB}/releases/download/{tag}/{name}"
        else:
            reason = "Готовый установщик для вашего компьютера пока отсутствует. Проверьте обновления позже."
    body = data.get("body")
    notes = body.strip()[:4000] if isinstance(body, str) else ""
    return Release(version, notes, url, f"{GITHUB}/releases/tag/{tag}", reason)


def version_status(release: Release, version: str, local_tag: str) -> tuple[str, bool]:
    match = re.fullmatch(r"([0-9]+\.[0-9]+\.[0-9]+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?", version)
    if not match:
        return f"Опубликована версия {release.version}. Не удалось сравнить её с установленной версией.", False
    local = tuple(map(int, match[1].split(".")))
    remote = tuple(map(int, release.version.split(".")))
    if remote > local or (remote == local and match[2]):
        return f"Опубликована версия {release.version}.", True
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
        self.build = installed_info()
        self.network = None
        self.download_url = ""
        self._link_status = ""
        layout = QVBoxLayout(self)
        title = QLabel(DISPLAY_NAME)
        title.setObjectName("ScreenTitle")
        layout.addWidget(title)
        self.installed_version = self._label(f"Установленная версия {__version__}")
        layout.addWidget(self.installed_version)

        self.scroll = QScrollArea()
        self.scroll.setAccessibleName("Сведения о выпуске и приложении")
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidgetResizable(True)
        body = QWidget()
        content = QVBoxLayout(body)
        content.setContentsMargins(0, 4, 6, 4)
        self.scroll.setWidget(body)
        layout.addWidget(self.scroll, 1)

        self.status = self._label("")
        content.addWidget(self.status)
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        self.address.setAccessibleName("Ссылка для открытия в браузере")
        self.address.hide()
        content.addWidget(self.address)
        self.notes_title = self._label("")
        self.notes_title.setObjectName("HomeCardTitle")
        self.notes_title.hide()
        content.addWidget(self.notes_title)
        self.notes = QPlainTextEdit()
        self.notes.setAccessibleName("Изменения в опубликованной версии")
        self.notes.setReadOnly(True)
        self.notes.setTabChangesFocus(True)
        self.notes.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.notes.setMinimumHeight(90)
        self.notes.setMaximumHeight(150)
        self.notes.hide()
        content.addWidget(self.notes)

        try:
            date = datetime.fromisoformat(self.build["date"]).astimezone().strftime("%d.%m.%Y %H:%M")
        except (ValueError, TypeError, KeyError, OSError, OverflowError):
            date = ""
        build = f"Сборка {self.build['id']}"
        if date:
            build += f" · {date}"
        if self.build.get("tag"):
            build += f"\nТег выпуска {self.build['tag']}"
        content.addWidget(self._label(build))
        paths = QFormLayout()
        paths.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        try:
            folder = data_dir()
        except OSError:
            folder = "недоступна"
        for caption, path in (("Журнал", log_file() or "недоступен"), ("Папка данных", folder)):
            field = QLineEdit(path)
            field.setAccessibleName(caption)
            field.setReadOnly(True)
            field.setCursorPosition(0)
            field.setToolTip(path)
            paths.addRow(caption, field)
        content.addLayout(paths)
        license_info = self._label("Шрифт Inter (SIL OFL 1.1), иконки Lucide (ISC).")
        license_info.setObjectName("Muted")
        content.addWidget(license_info)
        content.addStretch()

        links = QHBoxLayout()
        self.download = QPushButton()
        self.download.setProperty("kind", "primary")
        self.download.clicked.connect(self.open_download)
        links.addWidget(self.download, 1)
        self.copy_link = QPushButton(style.icon("copy"), "")
        self.copy_link.setAccessibleName("Скопировать ссылку")
        self.copy_link.setToolTip("Скопировать ссылку")
        self.copy_link.clicked.connect(self.copy_download_link)
        links.addWidget(self.copy_link)
        layout.addLayout(links)
        self.clear_release()

        actions = QHBoxLayout()
        self.check_button = QPushButton("Проверить обновления")
        self.check_button.clicked.connect(self.check)
        actions.addWidget(self.check_button)
        actions.addStretch()
        close = QDialogButtonBox(QDialogButtonBox.Close)
        self.close_button = close.button(QDialogButtonBox.Close)
        self.close_button.setText("Закрыть")
        close.rejected.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        for button in (self.check_button, self.download, self.copy_link, self.close_button):
            button.setFocusPolicy(Qt.StrongFocus)
        self.check_button.setFocus()
        screen = parent.screen() if parent is not None else self.screen()
        self.resize(QSize(480, 395).boundedTo(screen.availableGeometry().size() - QSize(20, 52)))

    def _label(self, text):
        label = QLabel(text)
        label.setTextFormat(Qt.PlainText)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        return label

    def check(self):
        if not self.check_button.isEnabled() or getattr(self, "_reply", None) is not None:
            return
        if self.check_button.hasFocus():
            self.status.setFocus(Qt.OtherFocusReason)
        self.check_button.setEnabled(False)
        self.clear_release()
        self.status.setText("Проверяем опубликованные версии на GitHub…")
        if self.network is None:
            self.network = QNetworkAccessManager(self)
            self.finished.connect(self._cancel_request)
            self._deadline = QTimer(self, singleShot=True)
            self._deadline.timeout.connect(self._timeout)
        self._request_error = ""
        self._redirects = 0
        self._bytes_left = MAX_RELEASE_BYTES
        self._deadline.start(TOTAL_TIMEOUT_MS)
        self._get_release(QUrl(LATEST))

    def _get_release(self, url):
        request = QNetworkRequest(url)
        request.setRawHeader(b"User-Agent", f"PdfTool/{__version__}".encode("ascii"))
        request.setRawHeader(b"Accept", b"application/vnd.github+json")
        request.setRawHeader(b"Accept-Encoding", b"identity")
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        request.setTransferTimeout(IDLE_TIMEOUT_MS)
        reply = self.network.get(request)
        self._reply = reply
        self._body = bytearray()
        reply.setReadBufferSize(min(MAX_RELEASE_BYTES + 1, 64 * 1024))
        reply.metaDataChanged.connect(self._receive)
        reply.readyRead.connect(self._receive)
        reply.finished.connect(self.request_finished)

    def _cancel_request(self):
        reply = self._reply
        if reply is not None:
            self._reply = None
            self._deadline.stop()
            self._body.clear()
            reply.abort()
            self.check_button.setEnabled(True)

    def _timeout(self):
        if self._reply is not None:
            self._request_error = "GitHub не ответил вовремя. Повторите проверку позже."
            self._reply.abort()

    def _receive(self):
        reply = self.sender()
        if reply is self._reply:
            self._read_reply(reply)

    def _read_reply(self, reply):
        if self._request_error or not reply.isOpen():
            return
        length = reply.header(QNetworkRequest.ContentLengthHeader)
        available = reply.bytesAvailable()
        if ((length is not None and length > self._bytes_left)
                or available > self._bytes_left - len(self._body)):
            self._request_error = "GitHub прислал слишком большой ответ. Откройте страницу выпусков."
            if reply.isRunning():
                reply.abort()
        elif available:
            self._body.extend(bytes(reply.read(available)))

    def _show_check_error(self, message):
        self.status.setText(message)
        self.show_download(f"{GITHUB}/releases/latest", "Открыть выпуски на GitHub")

    def _follow_redirect(self, reply, target):
        # Qt 6.9 может завершить HTTP/1.0 redirect без автоматического перехода.
        origin = QUrl(LATEST)
        target = reply.url().resolved(target)
        default_port = 443 if origin.scheme() == "https" else 80
        if (not target.isValid() or target.userInfo() or target.scheme() != origin.scheme()
                or target.host() != origin.host() or target.port(default_port) != origin.port(default_port)):
            self._request_error = "GitHub предложил перейти на другой адрес. Откройте страницу выпусков."
            return False
        if self._redirects >= 5:
            self._request_error = "GitHub вернул слишком много перенаправлений. Откройте страницу выпусков."
            return False
        self._redirects += 1
        self._bytes_left -= len(self._body)
        reply.deleteLater()
        self._get_release(target)
        return True

    def request_finished(self):
        reply = self.sender()
        if reply is not self._reply:
            reply.deleteLater()
            return
        self._read_reply(reply)
        status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
        target = reply.attribute(QNetworkRequest.RedirectionTargetAttribute)
        if (not self._request_error and reply.error() == QNetworkReply.NoError
                and status in (301, 302, 303, 307, 308) and target and self._follow_redirect(reply, target)):
            return
        self._deadline.stop()
        try:
            if self._request_error:
                self._show_check_error(self._request_error)
                return
            if reply.error() != QNetworkReply.NoError or status != 200:
                if status == 429:
                    message = "GitHub временно ограничил число запросов. Попробуйте позже."
                elif status == 403:
                    message = "GitHub ограничил доступ к сведениям о выпуске. Попробуйте позже."
                elif status == 404:
                    message = "GitHub API не нашёл опубликованный выпуск."
                elif status is not None and 500 <= status <= 599:
                    message = "Сервис GitHub временно недоступен. Повторите проверку позже."
                elif reply.error() == QNetworkReply.TimeoutError:
                    message = "GitHub не ответил вовремя. Повторите проверку позже."
                else:
                    message = "Не удалось связаться с GitHub. Проверьте подключение и повторите попытку."
                self._show_check_error(message)
                return
            data = json.loads(self._body)
            if not isinstance(data, dict):
                raise ValueError
            self.show_release(parse_release(data, sys.platform, system_arch()))
        except (ValueError, TypeError, RecursionError):
            self._show_check_error("GitHub вернул неожиданный ответ. Повторите проверку позже.")
        finally:
            self._body.clear()
            self._reply = None
            reply.deleteLater()
            self.check_button.setEnabled(True)

    def show_release(self, release):
        self.clear_release()
        message, available = version_status(release, __version__, self.build.get("tag", ""))
        same_release = __version__.split("+", 1)[0] == release.version and self.build.get("tag") == f"v{release.version}"
        if (available or same_release) and release.unavailable_reason:
            message += "\n" + release.unavailable_reason
        self.status.setText(message)
        if release.notes or available:
            self.notes_title.setText(f"Изменения в версии {release.version}")
            self.notes_title.show()
            self.notes.setPlainText(release.notes or "У этого выпуска пока нет описания изменений.")
            self.notes.show()
        if available or same_release:
            if not release.installer:
                self.show_download(release.page, "Открыть страницу выпуска")
            elif same_release and not available:
                self.show_download(release.installer, "Скачать эту версию снова")
            else:
                label = f"Скачать версию {release.version}"
                for suffix, target in (("AppleSilicon.dmg", "Apple Silicon"), ("Intel.dmg", "Mac с Intel"),
                                       (".exe", "Windows")):
                    if release.installer.endswith(suffix):
                        label = f"Скачать для {target}"
                        break
                self.show_download(release.installer, label)
        if self.focusWidget() in (None, self.check_button, self.status, self.download):
            self.scroll.verticalScrollBar().setValue(0)

    def clear_release(self):
        self.download_url = self._link_status = ""
        self.download.hide()
        self.copy_link.hide()
        self.address.hide()
        self.address.clear()
        self.notes_title.hide()
        self.notes_title.clear()
        self.notes.hide()
        self.notes.clear()

    def show_download(self, url, label):
        self.download_url = url
        self._link_status = self.status.text()
        self.download.setText(label)
        self.download.setToolTip(url)
        self.download.show()
        self.copy_link.show()
        focus = QApplication.focusWidget()
        if self.isActiveWindow() and (focus in (None, self.check_button)
                                      or (focus is self.status and not self.status.hasSelectedText())):
            self.download.setFocus(Qt.OtherFocusReason)

    def copy_download_link(self):
        if self.download_url:
            QApplication.clipboard().setText(self.download_url)
            self.status.setText(self._link_status + "\nСсылка скопирована.")
            self.scroll.verticalScrollBar().setValue(0)

    def open_download(self):
        if not self.download_url:
            return
        try:
            opened = QDesktopServices.openUrl(QUrl(self.download_url))
        except (OSError, RuntimeError):
            opened = False
        if opened:
            self.status.setText(self._link_status)
            self.address.hide()
        else:
            self.status.setText("Не удалось открыть браузер. Скопируйте ссылку в адресную строку.")
            self.address.setText(self.download_url)
            self.address.show()
            self.address.setFocus(Qt.OtherFocusReason)
            self.address.selectAll()
            self.scroll.ensureWidgetVisible(self.address)
