"""Выбор элементов набора для одной вставки."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QVBoxLayout

from .widgets import big_button


class _StampList(QListWidget):
    """Щелчок по строке ставит флажок и при нажатии на текст, и на сам индикатор."""
    def mousePressEvent(self, event):
        self._pressed = self.itemAt(event.position().toPoint()) if event.button() == Qt.LeftButton else None
        if self._pressed is not None:
            self._was_checked = self._pressed.checkState() == Qt.Checked
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        item = self.itemAt(event.position().toPoint())
        if item is not None and item is getattr(self, "_pressed", None) and event.button() == Qt.LeftButton:
            item.setCheckState(Qt.Unchecked if self._was_checked else Qt.Checked)
        self._pressed = None


class StampSubsetDialog(QDialog):
    def __init__(self, parent, items, selected):
        super().__init__(parent)
        self.setWindowTitle("Состав вставки")
        outer = QVBoxLayout(self)
        note = QLabel("Отметьте штампы для этой вставки. Самая ранняя из отмеченных страниц "
                      "попадёт на стартовую страницу PDF.")
        note.setWordWrap(True)
        outer.addWidget(note)
        actions = QHBoxLayout()
        self.btn_all = big_button("Выбрать все", lambda: self.mark(Qt.Checked))
        self.btn_none = big_button("Снять все", lambda: self.mark(Qt.Unchecked))
        for button in (self.btn_all, self.btn_none):
            button.setAutoDefault(False)
            actions.addWidget(button)
        actions.addStretch()
        outer.addLayout(actions)
        self.list = _StampList()
        self.list.setAccessibleName("Штампы для этой вставки")
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        selected = None if selected is None else set(selected)
        for index, (name, page) in enumerate(items):
            label = f"{name} · стр. {page + 1}"
            item = QListWidgetItem(label)
            item.setSizeHint(QSize(0, max(32, self.list.fontMetrics().height() + 12)))
            item.setToolTip(label)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if selected is None or index in selected else Qt.Unchecked)
            self.list.addItem(item)
        self.list.setCurrentRow(0)
        outer.addWidget(self.list, 1)
        footer = QHBoxLayout()
        footer.addStretch()
        cancel = big_button("Отмена", self.reject)
        cancel.setAutoDefault(False)
        footer.addWidget(cancel)
        self.btn_done = big_button("Готово", self.accept, primary=True)
        self.btn_done.setDefault(True)
        footer.addWidget(self.btn_done)
        outer.addLayout(footer)
        self.list.setFocus()
        self.resize(QSize(420, 350).boundedTo(parent.screen().availableSize() - QSize(20, 54)))

    def mark(self, state):
        for row in range(self.list.count()):
            self.list.item(row).setCheckState(state)

    def selected_rows(self):
        return tuple(i for i in range(self.list.count()) if self.list.item(i).checkState() == Qt.Checked)
