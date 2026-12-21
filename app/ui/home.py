"""Главная: первый экран. Четыре частые задачи крупно, остальные инструменты — под «Все инструменты»."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..core.intake import DROP_EXTS
from . import style
from .chrome import Collapsible, FileOpenButton, PdfDropFrame, ScreenHeader

# (экран, название, одна строка — что делает, значок)
MAIN_TASKS = [
    ("sign", "Перенести области", "С каждой страницы одного PDF — на соответствующую страницу другого", "copy"),
    ("text", "Исправить текст", "Изменить строку, заполнить форму, рисовать и стирать на скане", "pencil"),
    ("pages", "Страницы", "Повернуть, удалить, объединить или разделить", "files"),
    ("batch", "Много файлов сразу", "Перенос областей для нескольких пар или сжатие пачки PDF", "layers"),
]
MORE_TASKS = [
    ("image", "Картинка", "Вставить изображение (логотип, штамп, схему) в PDF", "image"),
    ("fragment", "Вырезать и перенести", "Скопировать участок страницы в PDF или сохранить как штамп", "scissors"),
    ("stamps", "Штампы", "Поставить отдельный штамп или сохранённый набор на страницы PDF", "stamp"),
    ("compress", "Сжатие", "Уменьшить размер PDF для почты", "file-down"),
    ("sort", "Сортировка", "Упорядочить страницы по номерам или меткам", "list-ordered"),
]


class TaskCard(QPushButton):
    """Крупная кнопка задачи: значок, название и одна строка пояснения."""

    def __init__(self, key, title, text, icon_name, small=False):
        super().__init__()
        self.key, self._icon = key, icon_name
        self.setObjectName("HomeCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(f"{title}: {text}")
        self.setAccessibleName(title)
        self.setAccessibleDescription(text)
        h = QHBoxLayout(self)
        h.setContentsMargins(16, 12 if small else 16, 16, 12 if small else 16)
        h.setSpacing(14)
        self.ico = QLabel()
        self.ico.setFixedSize(QSize(28, 28) if small else QSize(34, 34))
        h.addWidget(self.ico, 0, Qt.AlignTop)
        v = QVBoxLayout()
        v.setSpacing(2)
        # не self.text/self.title: text() — метод кнопки, его читают проверки доступности
        self.heading = QLabel(title)
        self.heading.setObjectName("HomeCardTitle")
        self.desc = QLabel(text)
        self.desc.setObjectName("Muted")
        self.desc.setWordWrap(True)
        v.addWidget(self.heading)
        v.addWidget(self.desc)
        h.addLayout(v, 1)
        for w in (self.ico, self.heading, self.desc):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setMinimumHeight(64 if small else 86)
        self.retheme()

    def retheme(self):
        size = self.ico.width()
        self.ico.setPixmap(style.icon(self._icon, style.colors()["accent"]).pixmap(QSize(size, size)))

    def sizeHint(self):
        return self.layout().sizeHint()

    def minimumSizeHint(self):
        return QSize(200, self.minimumHeight())


class HomePage(PdfDropFrame):
    chosen = Signal(str)        # ключ экрана из SCREENS
    open_clicked = Signal()

    def __init__(self):
        super().__init__(exts=DROP_EXTS)
        self.setObjectName("Home")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 16)
        lay.setSpacing(14)
        self.header = ScreenHeader("Что нужно сделать?",
                                   "Выберите задачу или перетащите файл в окно. Word, Excel, PowerPoint и картинки "
                                   "сами станут PDF. Исходные файлы никогда не меняются.",
                                   [])
        lay.addWidget(self.header)
        start = QHBoxLayout()
        self.btn_open = FileOpenButton("Открыть файл…")
        self.btn_open.setProperty("kind", "primary")
        self.btn_open.setIcon(style.icon("folder-open", "white"))
        self.btn_open.setToolTip("Открыть файл на экране «Страницы» (Ctrl + O). "
                                 "PDF, Word, Excel, PowerPoint и картинки")
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.setMinimumHeight(40)
        self.btn_open.clicked.connect(self.open_clicked)
        start.addWidget(self.btn_open)
        self.btn_drafts = QPushButton("Черновики…")
        self.btn_drafts.setToolTip("Продолжить работу или создать локальный черновик документа")
        start.addWidget(self.btn_drafts)
        drop = QLabel("или перетащите файл сюда — документ откроется на «Страницах»")
        drop.setObjectName("Muted")
        start.addWidget(drop, 1)
        lay.addLayout(start)
        grid = QGridLayout()
        grid.setSpacing(12)
        self.cards = {}
        for i, (key, title, text, icon_name) in enumerate(MAIN_TASKS):
            card = TaskCard(key, title, text, icon_name)
            card.clicked.connect(lambda _=False, k=key: self.chosen.emit(k))
            grid.addWidget(card, i // 2, i % 2)
            self.cards[key] = card
        lay.addLayout(grid)
        self.more = Collapsible("Все инструменты")
        more = QGridLayout()
        more.setSpacing(10)
        for i, (key, title, text, icon_name) in enumerate(MORE_TASKS):
            card = TaskCard(key, title, text, icon_name, small=True)
            card.clicked.connect(lambda _=False, k=key: self.chosen.emit(k))
            more.addWidget(card, i // 2, i % 2)
            self.cards[key] = card
        self.more.add(more)
        lay.addWidget(self.more)
        lay.addStretch(1)
        tip = QLabel("Подсказка: кнопка «Как пользоваться» на любом экране покажет, куда нажимать. "
                     "Отменить действие — Ctrl + Z.")
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        lay.addWidget(tip)

    def retheme(self):
        for card in self.cards.values():
            card.retheme()
        self.btn_open.setIcon(style.icon("folder-open", "white"))

    def step_index(self) -> int:
        return 0

    def tour_steps(self):
        from .tour import Step
        steps = [Step(self.btn_open, "Открыть файл", "Откройте документ — он появится на экране «Страницы». "
                      "Файл можно просто перетащить в окно. Word, Excel, PowerPoint и картинки "
                      "программа сама переводит в PDF.")]
        for key, title, text, _ in MAIN_TASKS:
            steps.append(Step(self.cards[key], title, text + "."))
        steps.append(Step(self.cards["stamps"], "Штампы", "Добавьте изображение или надпись в свою библиотеку. "
                          "Штамп из «Вырезать и перенести» тоже появится здесь.",
                          prepare=lambda: self.more.set_expanded(True)))
        steps.append(Step(self.cards["sort"], "Все инструменты",
                          "Здесь остальные инструменты. В левой панели «Вырезать и перенести» видно сразу.",
                          prepare=lambda: self.more.set_expanded(True)))
        return steps
