"""Выделение и размещение фрагмента с клавиатуры."""
from PySide6.QtCore import QRectF, Qt

from ..core.pdfutil import NRect
from .widgets import PageView


class FragmentPageView(PageView):
    _directions = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0),
                   Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}

    def __init__(self, *, source: bool):
        super().__init__(color="#e53935" if source else "#1565c0")
        self.source = source
        self.setResizeAnchor(PageView.AnchorViewCenter)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("Выделение на странице источника" if source else "Размещение на странице результата")
        hint = "Стрелки перемещают рамку. Shift + стрелки меняют её размер."
        if source:
            hint = "Нажмите Enter, чтобы создать рамку в центре страницы. " + hint
        self.setToolTip(hint)
        self.setAccessibleDescription(hint)

    def view_position(self):
        if self._auto_fit:
            return None
        return self.transform(), self.mapToScene(self.viewport().rect().center())

    def restore_position(self, position):
        if position is None:
            self.fit()
            return
        transform, center = position
        self._auto_fit = False
        self.setTransform(transform)
        self.centerOn(center)

    def keyPressEvent(self, event):
        key, modifiers = event.key(), event.modifiers() & ~Qt.KeypadModifier
        if (self.source and self.page_item and self.box is None and not modifiers
                and key in (Qt.Key_Return, Qt.Key_Enter)):
            self.set_nrect(NRect(.4, .4, .6, .6))
        elif self.box and key in self._directions and modifiers in (Qt.NoModifier, Qt.ShiftModifier):
            self._adjust_box(*self._directions[key], resize=modifiers == Qt.ShiftModifier)
        else:
            super().keyPressEvent(event)
            return
        self.ensureVisible(self.box, 8, 8)
        event.accept()

    def _adjust_box(self, dx, dy, *, resize):
        box = self.box
        rect = box.scene_rect()
        page_w, page_h = self._size()
        w, h = rect.width(), rect.height()
        # Рамку после перетаскивания мышью можно застать за краем страницы.
        fit = min(1.0, page_w / w, page_h / h)
        w, h = w * fit, h * fit
        x = max(0.0, min(rect.x(), page_w - w))
        y = max(0.0, min(rect.y(), page_h - h))
        step = 4.0 / self.transform().m11()  # четыре экранных пикселя при любом масштабе
        if not resize:
            x = max(0.0, min(x + dx * step, page_w - w))
            y = max(0.0, min(y + dy * step, page_h - h))
        elif box.keep_aspect:
            growth = dx * step / w if dx else dy * step / h
            scale = min(max(1 + growth, 4 / w, 4 / h), (page_w - x) / w, (page_h - y) / h)
            w, h = w * scale, h * scale
        else:
            w = min(max(4.0, w + dx * step), page_w - x)
            h = min(max(4.0, h + dy * step), page_h - y)
        if QRectF(x, y, w, h) != rect:
            box.setPos(x, y)
            box.setRect(0, 0, w, h)
            self.rectChanged.emit("main")
