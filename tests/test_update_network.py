"""Ручная проверка обновлений через настоящий HTTP-сервер в loopback."""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import shiboken6

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent, QUrl
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.ui import updates


@pytest.fixture
def github(monkeypatch):
    handlers, requests = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers))
            try:
                handlers.pop(0)(self)
            except (BrokenPipeError, ConnectionResetError):
                pass  # клиент ограничил или отменил загрузку

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.05), daemon=True)
    thread.start()
    monkeypatch.setattr(updates, "LATEST", f"http://127.0.0.1:{server.server_port}/release")
    try:
        yield handlers, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def dialog():
    app = QApplication.instance() or QApplication([])
    dlg = updates.AboutDialog()
    dlg.show()
    app.processEvents()
    yield dlg
    if shiboken6.isValid(dlg):
        dlg.close()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _wait(condition):
    deadline = time.monotonic() + 6
    while not condition() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert condition()


def _success(req):
    body = json.dumps({"tag_name": "v99.0.0", "body": "Release notes", "assets": []}).encode()
    req.send_response(200)
    req.send_header("Content-Length", str(len(body)))
    req.end_headers()
    req.wfile.write(body)


@pytest.mark.parametrize("with_length", [True, False])
def test_oversize_stops_before_server_finishes_and_retry_succeeds(github, dialog, monkeypatch, with_length):
    handlers, requests = github
    monkeypatch.setattr(updates, "MAX_RELEASE_BYTES", 512)
    release = threading.Event()

    def too_large(req):
        req.send_response(200)
        if with_length:
            req.send_header("Content-Length", "80000000")
        req.end_headers()
        if not with_length:
            req.wfile.write(b"x" * 2048)
            req.wfile.flush()
        release.wait(5)

    handlers.extend([too_large, _success])
    try:
        assert dialog.network is None and not requests
        dialog.check_button.click()
        dialog.check()  # пока идёт запрос, повторное нажатие его не дублирует
        _wait(dialog.check_button.isEnabled)
        assert "слишком большой" in dialog.status.text()
        assert dialog.download.isVisible() and dialog.download_url == updates.GITHUB + "/releases/latest"
        dialog.check_button.click()
        assert not dialog.download_url and not dialog.download.isVisible()
        _wait(dialog.check_button.isEnabled)
        assert "99.0.0" in dialog.status.text()
        assert dialog.notes.toPlainText() == "Release notes"
        assert len(requests) == 2 and requests[0][1].get("Accept-Encoding") == "identity"
    finally:
        release.set()


def test_total_timeout_applies_to_a_slow_stream(github, dialog, monkeypatch):
    handlers, requests = github
    monkeypatch.setattr(updates, "TOTAL_TIMEOUT_MS", 350)
    monkeypatch.setattr(updates, "IDLE_TIMEOUT_MS", 4000)
    finish = threading.Event()

    def trickle(req):
        req.send_response(200)
        req.end_headers()
        while not finish.wait(.02):
            req.wfile.write(b"x")
            req.wfile.flush()

    handlers.append(trickle)
    try:
        dialog.check_button.click()
        _wait(dialog.check_button.isEnabled)
        assert len(requests) == 1 and "вовремя" in dialog.status.text()
        assert dialog.download_url == updates.GITHUB + "/releases/latest"
    finally:
        finish.set()


def test_closing_dialog_aborts_an_active_request(github, dialog):
    handlers, requests = github
    finish, started = threading.Event(), threading.Event()

    def blocked(req):
        req.send_response(200)
        req.end_headers()
        started.set()
        finish.wait(5)

    handlers.append(blocked)
    try:
        dialog.check_button.click()
        _wait(started.is_set)
        finished = []
        reply = dialog._reply
        reply.finished.connect(lambda: finished.append(reply.error()))
        dialog.close()
        _wait(lambda: bool(finished))
        assert finished == [QNetworkReply.OperationCanceledError] and len(requests) == 1
    finally:
        finish.set()


def test_invalid_or_truncated_response_offers_the_release_page(github, dialog):
    handlers, _ = github

    def truncated(req):
        req.send_response(200)
        req.send_header("Content-Length", "500")
        req.end_headers()
        req.wfile.write(b'{"tag_name":')

    def unexpected(req):
        req.send_response(200)
        req.end_headers()
        req.wfile.write(b"[" * 1500 + b"]" * 1500)

    handlers.extend([truncated, unexpected])
    for _ in range(2):
        dialog.check_button.click()
        _wait(dialog.check_button.isEnabled)
        assert dialog.download_url == updates.GITHUB + "/releases/latest"
        assert not dialog.notes.isVisible()


def test_failed_api_can_be_retried_after_a_same_origin_redirect(github, dialog):
    handlers, requests = github

    def unavailable(req):
        req.send_error(503)

    def redirect(req):
        req.send_response(301)
        req.send_header("Location", "/latest")
        req.end_headers()
        req.wfile.write(b"Moved")

    handlers.extend([unavailable, redirect, _success])
    dialog.check_button.click()
    _wait(dialog.check_button.isEnabled)
    assert "временно недоступен" in dialog.status.text()
    assert dialog.download_url == updates.GITHUB + "/releases/latest"
    dialog.check_button.click()
    _wait(dialog.check_button.isEnabled)
    assert dialog.download_url == updates.GITHUB + "/releases/tag/v99.0.0"
    assert [path for path, _ in requests] == ["/release", "/release", "/latest"]


@pytest.mark.parametrize("change", ["port", "host", "scheme"])
def test_redirect_cannot_send_another_request_to_a_different_origin(github, dialog, change):
    handlers, _ = github
    target = QUrl(updates.LATEST)
    if change == "port":
        target.setPort(1)
    elif change == "host":
        target.setHost("localhost")
    else:
        target.setScheme("https")

    def redirect(req):
        req.send_response(302)
        req.send_header("Location", target.toString())
        req.end_headers()

    handlers.append(redirect)
    completed = []
    dialog.check_button.click()
    dialog.network.finished.connect(lambda reply: completed.append(reply.url().toString()))
    _wait(dialog.check_button.isEnabled)
    assert completed == [updates.LATEST]
    assert "другой адрес" in dialog.status.text()


def test_response_budget_is_shared_by_the_whole_redirect_chain(github, dialog, monkeypatch):
    handlers, requests = github
    monkeypatch.setattr(updates, "MAX_RELEASE_BYTES", 96)

    def redirect(req):
        req.send_response(302)
        req.send_header("Location", "/latest")
        req.send_header("Content-Length", "64")
        req.end_headers()
        req.wfile.write(b"x" * 64)

    handlers.extend([redirect, _success])
    dialog.check_button.click()
    _wait(dialog.check_button.isEnabled)
    assert [path for path, _ in requests] == ["/release", "/latest"]
    assert "слишком большой" in dialog.status.text()
