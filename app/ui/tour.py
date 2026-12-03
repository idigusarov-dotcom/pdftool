"""Пошаговая подсказка: затемнение, «прожектор» на нужном элементе и пояснение с кнопками."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from . import style


@dataclass
class Step:
    target: Optional[QWidget]          # None — пояснение по центру без прожектора
    title: str
    text: str
    prepare: Optional[Callable[[], None]] = None   # например, раскрыть «Дополнительно»
    reveal_from: Optional[QWidget] = None          # видимая панель, из которой prepare откроет цель


def _parse_rgba(s: str) -> QColor:
    if s.startswith("rgba"):
        r, g, b, a = [int(x) for x in s[5:-1].split(",")]
        return QColor(r, g, b, a)
    return QColor(s)


class TourOverlay(QWidget):
    finished = Signal()

    def __init__(self, host: QWidget, steps: list[Step], name: str = ""):
        super().__init__(host)
        self.host, self.steps, self.name = host, steps, name
        self.i = 0
        self.reveal_timer = QTimer(self, singleShot=True)
        self.reveal_timer.timeout.connect(self._reveal)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.StrongFocus)
        self.bubble = QFrame(self)
        self.bubble.setObjectName("TourBubble")
        v = QVBoxLayout(self.bubble)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(8)
        self.count = QLabel()
        self.count.setObjectName("TourCount")
        self.title = QLabel()
        self.title.setObjectName("TourTitle")
        self.title.setWordWrap(True)
        self.text = QLabel()
        self.text.setObjectName("TourText")
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.RichText)
        v.addWidget(self.count)
        v.addWidget(self.title)
        v.addWidget(self.text)
        h = QHBoxLayout()
        self.b_close = QPushButton("Закрыть")
        self.b_close.setProperty("kind", "ghost")
        self.b_close.setToolTip("Закончить подсказку (Esc)")
        self.b_back = QPushButton("Назад")
        self.b_back.setToolTip("Предыдущий шаг (стрелка влево)")
        self.b_next = QPushButton("Далее")
        self.b_next.setProperty("kind", "primary")
        self.b_next.setToolTip("Следующий шаг (стрелка вправо или Enter)")
        self.b_close.clicked.connect(self.close_tour)
        self.b_back.clicked.connect(self.back)
        self.b_next.clicked.connect(self.next)
        h.addWidget(self.b_close)
        h.addStretch()
        h.addWidget(self.b_back)
        h.addWidget(self.b_next)
        v.addLayout(h)
        self.bubble.setFixedWidth(380)
        host.installEventFilter(self)
        QApplication.instance().installEventFilter(self)   # горячие клавиши программы на время подсказки
        self.setGeometry(host.rect())
        self.show()
        self.raise_()
        self.setFocus()
        self.go(0)

    # ---------- навигация ----------
    def go(self, i: int):
        self.i = max(0, min(i, len(self.steps) - 1))
        st = self.steps[self.i]
        if st.prepare:
            st.prepare()
        self.count.setText(f"Шаг {self.i + 1} из {len(self.steps)}")
        self.title.setText(style.key(st.title))
        self.text.setText(style.key(st.text))
        self.b_back.setEnabled(self.i > 0)
        self.b_next.setText("Готово" if self.i == len(self.steps) - 1 else "Далее")
        self.reveal_timer.start(0)
        self._reveal()

    def _reveal(self):
        """Прокрутить экран так, чтобы подсвеченный элемент был виден (маленькое окно/крупный шрифт)."""
        st = self.steps[self.i] if self.steps else None
        t = st.target if st else None
        if not self.isVisible():
            return
        if t is not None and not t.isVisible() and st.reveal_from is not None and st.reveal_from.isVisible():
            st.prepare()
        if t is not None and t.isVisible():
            p = t.parentWidget()
            while p is not None and p is not self.host:
                if isinstance(p, QScrollArea) and p.widget() is not None and p.widget().isAncestorOf(t):
                    p.ensureWidgetVisible(t, 20, 20)
                p = p.parentWidget()
        self.relayout()

    def next(self):
        if self.i >= len(self.steps) - 1:
            return self.close_tour()
        self.go(self.i + 1)

    def back(self):
        self.go(self.i - 1)

    def close_tour(self):
        self.reveal_timer.stop()
        self.host.removeEventFilter(self)
        QApplication.instance().removeEventFilter(self)
        self.hide()
        self.deleteLater()
        self.finished.emit()

    # ---------- геометрия ----------
    def target_rect(self) -> QRect:
        t = self.steps[self.i].target
        if t is None or not t.isVisible():
            return QRect()
        tl = t.mapTo(self.host, QPoint(0, 0))
        r = QRect(tl, t.size()).adjusted(-6, -6, 6, 6)
        p = t.parentWidget()
        while p is not None and p is not self.host:
            if isinstance(p, QScrollArea) and p.viewport().isAncestorOf(t):
                visible = QRect(p.viewport().mapTo(self.host, QPoint()), p.viewport().size())
                r = r.intersected(visible)
            p = p.parentWidget()
        return r.intersected(self.rect().adjusted(4, 4, -4, -4))

    def relayout(self):
        if not self.isVisible():
            return
        self.setGeometry(self.host.rect())
        self.bubble.adjustSize()
        bw, bh = self.bubble.width(), self.bubble.sizeHint().height()
        W, H = self.width(), self.height()
        r = self.target_rect()
        m = 14
        if r.isNull():
            x, y = (W - bw) // 2, (H - bh) // 2
        else:
            x, y = self.best_spot(r, bw, bh, W, H)
        self.bubble.setGeometry(x, y, bw, bh)
        self.bubble.raise_()
        self.update()

    @staticmethod
    def best_spot(r: QRect, bw: int, bh: int, W: int, H: int, m: int = 14) -> tuple[int, int]:
        """Место для пояснения рядом с целью, но не поверх неё: сначала со сторон, потом по углам окна.
        Если цель занимает почти всё окно, выбираем место, где пояснение закрывает её меньше всего."""
        cands = [(r.center().x() - bw // 2, r.bottom() + m),        # снизу
                 (r.center().x() - bw // 2, r.top() - m - bh),      # сверху
                 (r.right() + m, r.center().y() - bh // 2),         # справа
                 (r.left() - m - bw, r.center().y() - bh // 2),     # слева
                 (W - bw - 16, H - bh - 16), (16, H - bh - 16),     # углы
                 (W - bw - 16, 16), (16, 16)]
        best, best_area = None, None
        for cx, cy in cands:
            cx = max(8, min(cx, W - bw - 8))
            cy = max(8, min(cy, H - bh - 8))
            hit = QRect(cx, cy, bw, bh).intersected(r)
            area = 0 if hit.isEmpty() else hit.width() * hit.height()
            if area == 0:
                return cx, cy
            if best_area is None or area < best_area:
                best, best_area = (cx, cy), area
        return best

    def eventFilter(self, obj, e):
        if e.type() == QEvent.Shortcut and self.isVisible():
            # Ctrl+O, Ctrl+Z, Delete… во время подсказки не срабатывают: иначе поверх затемнения
            # открывается окно выбора файла или незаметно меняется работа под подсказкой
            return True
        step = self.steps[self.i]
        if e.type() == QEvent.Hide and obj is step.target and step.reveal_from is not None:
            # Узкая компоновка может перенести текущую цель на соседнюю вкладку.
            self.reveal_timer.start(0)
        if e.type() in (QEvent.Resize, QEvent.Move):
            # После смены панели QScrollArea может пересчитать расположение
            # цели уже после первого ensureWidgetVisible. Обновляем подсветку
            # по фактическому перемещению, включая вложенные области прокрутки.
            if obj is self.host or obj is step.target:
                self.reveal_timer.start(0)
        return False

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRect(QRectF(self.rect()))
        r = self.target_rect()
        if not r.isNull():
            hole = QPainterPath()
            hole.addRoundedRect(QRectF(r), 10, 10)
            path = path.subtracted(hole)
        p.fillPath(path, _parse_rgba(style.colors()["dim"]))
        if not r.isNull():
            p.setPen(QPen(QColor(style.colors()["accent"]), 3))
            p.drawRoundedRect(QRectF(r), 10, 10)

    def mousePressEvent(self, e):
        e.accept()   # клики мимо подсказки не проходят в программу

    def focusNextPrevChild(self, forward):
        if not self.isVisible():
            return super().focusNextPrevChild(forward)
        buttons = [b for b in (self.b_close, self.b_back, self.b_next) if b.isEnabled()]
        current = QApplication.focusWidget()
        if current in buttons:
            index = (buttons.index(current) + (1 if forward else -1)) % len(buttons)
        else:
            index = 0 if forward else -1
        buttons[index].setFocus(Qt.TabFocusReason if forward else Qt.BacktabFocusReason)
        return True

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key_Escape:
            self.close_tour()
        elif k in (Qt.Key_Right, Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.next()
        elif k == Qt.Key_Left:
            self.back()
