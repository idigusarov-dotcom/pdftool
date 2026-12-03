"""Проверка обновлений только по команде, выбор выпуска для конкретной платформы."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication
from app import build_info
from app.ui import updates

app = QApplication.instance() or QApplication([])


def release_data():
    names = ["PdfTool.exe", "PdfTool-1.10.0-mac-AppleSilicon.dmg", "PdfTool-1.10.0-mac-Intel.dmg"]
    return {"tag_name": "v1.10.0", "body": "Что нового", "assets": [
        {"name": name, "state": "uploaded", "size": 42,
         "browser_download_url": "https://example.invalid/unsafe.exe"} for name in names]}


@pytest.mark.parametrize("system,arch,ending", [
    ("win32", "amd64", "PdfTool.exe"), ("darwin", "arm64", "AppleSilicon.dmg"),
    ("darwin", "x86_64", "Intel.dmg"), ("linux", "x86_64", None), ("darwin", "unknown", None)])
def test_release_assets(system, arch, ending):
    release = updates.parse_release(release_data(), system, arch)
    if ending:
        assert release.installer.startswith(updates.GITHUB + "/releases/download/v1.10.0/")
        assert release.installer.endswith(ending)
    else:
        assert release.installer == ""
    assert release.page == updates.GITHUB + "/releases/tag/v1.10.0"
    assert release.notes == "Что нового"


def test_release_version_and_tag_handling():
    data = release_data()
    release = updates.parse_release(data, "darwin", "arm64")
    assert updates.version_status(release, "1.9.4", "")[1]
    assert updates.version_status(release, "1.10.0", "")[1]
    assert not updates.version_status(release, "1.10.0", "v1.10.0")[1]
    assert not updates.version_status(release, "1.11.0", "")[1]
    data["tag_name"] = "vhttps://example.org"
    with pytest.raises(ValueError):
        updates.parse_release(data, "darwin", "arm64")
    data.update(tag_name="v1.10.0", prerelease=True)
    with pytest.raises(ValueError):
        updates.parse_release(data, "darwin", "arm64")


def test_build_info_in_frozen_and_source(tmp_path, monkeypatch):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "222")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", f"v{build_info.__version__}")
    built = build_info.package_info(tmp_path)
    assert built["date"] and built["id"].startswith("222.2") and built["tag"] == f"v{build_info.__version__}"
    (tmp_path / "app" / "build.json").write_text(json.dumps(built), encoding="utf-8")
    monkeypatch.setattr(build_info.sys, "frozen", True, raising=False)
    monkeypatch.setattr(build_info.sys, "_MEIPASS", tmp_path, raising=False)
    assert build_info.installed_info() == built


def test_about_check_and_retry(monkeypatch):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(429 if len(requests) == 1 else 200)
            self.end_headers()
            self.wfile.write(json.dumps(release_data()).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(updates, "LATEST", f"http://127.0.0.1:{server.server_port}/release")
        dlg = updates.AboutDialog()
        assert dlg.network is None and not requests
        for expected in ("ограничил", "1.10.0"):
            dlg.check_button.click()
            assert not dlg.check_button.isEnabled()
            loop = QEventLoop()
            dlg.network.finished.connect(loop.quit)
            QTimer.singleShot(5000, loop, loop.quit)
            loop.exec()
            assert expected in dlg.status.text()
            assert dlg.check_button.isEnabled()
        assert not dlg.download.isHidden() and dlg.notes.toPlainText() == "Что нового"
        assert requests == ["/release", "/release"]
        dlg.close()
    finally:
        server.shutdown()
        server.server_close()
