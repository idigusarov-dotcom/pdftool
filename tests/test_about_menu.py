"""Окно обновления доступно через штатные меню, без фонового обращения к GitHub."""
from PySide6.QtGui import QAction

from app import __version__
from app.main import IS_MAC
from app.ui.updates import AboutDialog
from e2e_lib import app, wait_until


def test_about_from_menu_reopens_and_stays_offline(win):
    action = next(a for a in win.btn_more.menu().actions() if a.text() == "О программе")
    action.trigger()
    dialog = win._about_dialog
    assert isinstance(dialog, AboutDialog) and dialog.parentWidget() is win
    assert wait_until(app, dialog.isVisible)
    if IS_MAC:
        native_about = next(a for a in win.menuBar().findChildren(QAction) if a.menuRole() == QAction.AboutRole)
        native_about.trigger()
    else:
        action.trigger()
    assert win._about_dialog is dialog and dialog.network is None
    assert app.applicationVersion() == __version__
    dialog.reject()
    assert win._about_dialog is None
    action.trigger()
    assert win._about_dialog is not dialog and win._about_dialog.network is None
    win._about_dialog.close()
