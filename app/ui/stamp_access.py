"""Общий вход в библиотеку из рабочего инструмента и черновика."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMenu, QToolButton

from . import style


def stamp_access_button(parent, open_library, open_sets, edit_placements=None):
    button = QToolButton(parent)
    button.setObjectName("StampAccess")
    button.setText("Штампы")
    button.setIcon(style.icon("stamp"))
    button.setProperty("icon_name", "stamp")
    button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    button.setFocusPolicy(Qt.StrongFocus)
    button.setAccessibleName("Штампы и шаблоны")
    button.setToolTip(style.key("Вставить сохранённый фрагмент или штамп (Ctrl + Shift + I)"))
    menu = QMenu(button)
    menu.addAction("Выбрать фрагмент или штамп…", open_library)
    menu.addAction("Наборы штампов…", open_sets)
    if edit_placements:
        menu.addAction("Расстановка в документе…", edit_placements)
    button.setMenu(menu)
    button.setPopupMode(QToolButton.MenuButtonPopup)
    button.clicked.connect(open_library)
    return button
