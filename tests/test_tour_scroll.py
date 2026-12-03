"""Подсветка остаётся в видимой части после перестройки прокручиваемой панели."""
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea, QWidget

from app.ui.tour import Step, TourOverlay
from e2e_lib import wait_until


def test_target_moved_after_reveal_stays_visible(win):
    host = QWidget(win)
    host.resize(470, 400)
    scroller = QScrollArea(host)
    scroller.setGeometry(20, 40, 420, 220)
    content = QWidget()
    content.resize(390, 800)
    scroller.setWidget(content)
    target = QPushButton("Зона номера", content)
    target.setGeometry(15, 60, 140, 36)
    host.show()
    tour = TourOverlay(host, [Step(target, "Зона номера", "Обведите номер на странице.")])
    app = QApplication.instance()
    viewport = scroller.viewport()
    try:
        # Дождаться первой прокрутки перед окончательной раскладкой панели.
        assert wait_until(app, lambda: tour.bubble.isVisible() and not tour.reveal_timer.isActive(), timeout=3)
        target.move(15, 580)
        assert wait_until(app, lambda: viewport.rect().contains(
            QRect(target.mapTo(viewport, QPoint()), target.size())), timeout=3)
        assert scroller.verticalScrollBar().value() > 0
        target.resize(260, 370)
        visible = QRect(viewport.mapTo(host, QPoint()), viewport.size())
        assert wait_until(app, lambda: visible.contains(tour.target_rect())
                          and tour.target_rect().height() == visible.height(), timeout=3)
    finally:
        tour.close_tour()
        host.close()
