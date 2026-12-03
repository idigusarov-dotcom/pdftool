import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from app.ui import updates
from e2e_lib import wait_until


def release(version="3.1.0", notes=""):
    page = f"{updates.GITHUB}/releases/tag/v{version}"
    installer = f"{updates.GITHUB}/releases/download/v{version}/PdfTool-{version}-mac-AppleSilicon.dmg"
    return updates.Release(version, notes, installer, page)


@pytest.fixture
def version(monkeypatch):
    monkeypatch.setattr(updates, "__version__", "3.0.0")
    monkeypatch.setattr(updates, "installed_info", lambda: {"id": "test-build", "date": "", "tag": "v3.0.0"})


@pytest.mark.parametrize("width,height", [(360, 270), (480, 340)])
def test_about_keeps_actions_in_view_and_paths_selectable(win, version, monkeypatch, width, height):
    path = "/Users/test/" + "мои-файлы-" * 64
    monkeypatch.setattr(updates, "data_dir", lambda: path)
    monkeypatch.setattr(updates, "log_file", lambda: path + "/журнал.log")
    dlg = updates.AboutDialog(win)
    dlg.setStyleSheet("QLabel, QLineEdit, QPlainTextEdit, QPushButton { font-size: 17px; }")
    dlg.resize(width, height)
    dlg.open()
    QApplication.processEvents()
    before = dlg.size()
    notes = ("Изменения в приложении\n" + "длинное-описание-" * 18 + "\n") * 16
    dlg.show_release(release(notes=notes))

    def contains_actions():
        return all(b.isVisible() and dlg.rect().contains(QRect(b.mapTo(dlg, QPoint()), b.size()))
                   for b in (dlg.check_button, dlg.close_button, dlg.download, dlg.copy_link))

    assert wait_until(QApplication.instance(), lambda: contains_actions() and dlg.size() == before
                      and not dlg.scroll.horizontalScrollBar().maximum(), timeout=3), (
        width, height, before.toTuple(), dlg.size().toTuple(), dlg.scroll.viewport().size().toTuple(),
        [(b.text(), b.sizeHint().toTuple()) for b in (dlg.check_button, dlg.close_button, dlg.download, dlg.copy_link)])
    assert dlg.notes.toPlainText() == notes and "3.1.0" in dlg.notes_title.text()
    assert dlg.notes.verticalScrollBar().maximum() > 0 and not dlg.notes.horizontalScrollBar().maximum()
    assert "3.0.0" in dlg.installed_version.text()
    folder = next(f for f in dlg.findChildren(QLineEdit) if f.accessibleName() == "Папка данных")
    dlg.scroll.ensureWidgetVisible(folder)
    folder.setFocus()
    QTest.keySequence(folder, QKeySequence(QKeySequence.SelectAll))
    assert folder.selectedText() == path and folder.toolTip() == path
    assert contains_actions()
    dlg.close_button.setFocus()
    dlg.show_release(release("3.2.0", "Следующий выпуск"))
    assert dlg.close_button.hasFocus()
    dlg.show_download(updates.GITHUB + "/releases/latest", "Открыть выпуски на GitHub")
    assert wait_until(QApplication.instance(), lambda: dlg.size() == before and contains_actions(), timeout=3)
    dlg.close()


def test_return_opens_focused_action_and_link_can_be_copied_after_browser_failure(win, version, monkeypatch):
    calls = []
    monkeypatch.setattr(updates.AboutDialog, "check", lambda dlg: calls.append("check"))
    monkeypatch.setattr(updates.QDesktopServices, "openUrl", lambda url: calls.append(url.toString()) or False)
    dlg = updates.AboutDialog(win)
    dlg.open()
    dlg.activateWindow()
    QApplication.processEvents()
    assert wait_until(QApplication.instance(), dlg.check_button.hasFocus, timeout=3)
    QTest.keyClick(dlg.check_button, Qt.Key_Return)
    assert calls == ["check"]
    result = release(notes="Что нового")
    dlg.show_release(result)
    assert wait_until(QApplication.instance(), dlg.download.hasFocus, timeout=3) and "Apple Silicon" in dlg.download.text()
    QTest.keyClick(dlg.download, Qt.Key_Return)
    assert calls == ["check", result.installer]
    assert wait_until(QApplication.instance(), dlg.address.hasFocus, timeout=3)
    assert dlg.address.selectedText() == result.installer
    dlg.copy_link.setFocus()
    QTest.keyClick(dlg.copy_link, Qt.Key_Space)
    assert QApplication.clipboard().text() == result.installer and "скопирована" in dlg.status.text()
    closed = []
    dlg.finished.connect(closed.append)
    QTest.keyClick(dlg.copy_link, Qt.Key_Escape)
    assert wait_until(QApplication.instance(), lambda: bool(closed), timeout=3)


def test_repeated_results_use_only_the_current_release(win, version):
    dlg = updates.AboutDialog(win)
    dlg.open()
    fresh = release(notes="Новые изменения")
    dlg.show_release(fresh)
    assert dlg.download_url == fresh.installer
    old = release("2.8.0", "Примечания старой версии")
    dlg.show_release(old)
    assert "2.8.0" in dlg.notes_title.text() and dlg.notes.toPlainText() == old.notes
    assert not dlg.download_url and dlg.download.isHidden() and dlg.copy_link.isHidden()
    installed = release("3.0.0")
    dlg.show_release(installed)
    assert dlg.download.text() == "Скачать эту версию снова" and dlg.download_url == installed.installer
    assert not dlg.notes.toPlainText() and dlg.notes.isHidden()
    missing = updates.Release(fresh.version, "", "", fresh.page, "Файл для этой системы пока отсутствует.")
    dlg.show_release(missing)
    assert dlg.download_url == fresh.page and missing.unavailable_reason in dlg.status.text()
    assert dlg.download.text() == "Открыть страницу выпуска"
    dlg.clear_release()
    assert not dlg.download_url and dlg.download.isHidden() and dlg.notes.isHidden() and dlg.address.isHidden()
    dlg.close()
