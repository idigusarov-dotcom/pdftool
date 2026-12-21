"""Точка входа: окно с вкладками, меню, журнал ошибок."""
from __future__ import annotations

import os
import sys
import traceback

from shiboken6 import isValid

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (QAbstractButton, QApplication, QButtonGroup, QDialog, QDialogButtonBox, QFileDialog, QFrame,
                               QGroupBox, QHBoxLayout, QLabel, QMainWindow, QMenu, QMessageBox, QPushButton,
                               QRadioButton, QScrollArea, QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from . import APP_NAME, DISPLAY_NAME, __version__
from .core.logsetup import data_dir, log, log_dir, log_file, setup_logging
from .ui import style
from .ui import stamp_output
from .ui.stamp_access import stamp_access_button
from .ui.chrome import Collapsible, DropZone, Toast, Workspace, pdf_paths, reachable
from .ui.helppage import HelpPage
from .ui.home import HomePage
from .ui.infra import last_dir, remember_dir, settings
from .ui.tab_batch import BatchTab
from .ui.tab_compress import CompressTab
from .ui.tab_fragment import FragmentTab
from .ui.tour import TourOverlay
from .ui.tab_image import ImageTab
from .ui.tab_pages import PagesTab
from .ui.tab_sign import SignTab
from .ui.tab_sort import SortTab
from .ui.tab_stamps import StampsTab
from .ui.tab_text import TextTab


IS_MAC = sys.platform == "darwin"
COMPACT_BELOW = 1180          # уже этого окна боковая панель показывает только значки
THEMES = [("system", "Как в системе"), ("light", "Светлая"), ("dark", "Тёмная")]

SCREENS = [("pages", "Страницы", "files", "Открыть документ, изменить порядок страниц или объединить файлы"),
           ("text", "Текст", "pencil", "Редактировать текст, рисовать и стирать на странице, заполнять формы"),
           ("image", "Картинка", "image", "Вставить изображение в PDF"),
           ("fragment", "Вырезать и перенести", "scissors", "Скопировать участок страницы (штамп, схему, надпись) в другой PDF"),
           ("compress", "Сжатие", "file-down", "Уменьшить размер PDF"),
           ("sort", "Сортировка", "list-ordered", "Упорядочить страницы по номерам или меткам"),
           ("batch", "Много файлов", "layers", "Перенос областей для нескольких пар PDF или сжатие пачки файлов"),
           ("sign", "Перенос областей", "copy", "Перенести одну и ту же область со страниц одного PDF на страницы другого"),
           ("help", "Справка", "book-open-check", "Как пользоваться программой"),
           ("stamps", "Штампы", "stamp", "Поставить штампы и сохранить их расположение для других PDF"),
           # «Главная» — последней, чтобы Ctrl+1…9 в меню Mac вели на те же экраны, что и раньше
           ("home", "Главная", "house", "Что нужно сделать: частые задачи и все инструменты")]
# Левая панель: частые задачи сверху, остальные — под «Ещё инструменты» (свёрнуто, пока не нужно).
NAV_MAIN = ["home", "sign", "fragment", "text", "pages", "batch"]
NAV_MORE = ["image", "stamps", "compress", "sort"]


class ScreenStack(QStackedWidget):
    """Экраны в прокручиваемых областях: на маленьком экране окно не растёт, а появляется прокрутка."""

    def __init__(self):
        super().__init__()
        self._screens: list[QWidget] = []

    def add_screen(self, w: QWidget):
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setWidget(w)
        self._screens.append(w)
        return self.addWidget(sa)

    def currentWidget(self):
        i = self.currentIndex()
        return self._screens[i] if 0 <= i < len(self._screens) else None

    def setCurrentWidget(self, w):
        self.setCurrentIndex(self._screens.index(w))

    def indexOf(self, w):
        return self._screens.index(w) if w in self._screens else super().indexOf(w)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{DISPLAY_NAME} — версия {__version__}")
        self.setAcceptDrops(True)
        self._toasts: list = []
        self._about_dialog = None
        self.stamp_picker = None
        self.stamp_placement = None
        self.tour = None
        self.sign = SignTab()
        self.sort = SortTab()
        self.image = ImageTab()
        self.pages = PagesTab()
        self.text = TextTab()
        self.pages.edit_text.connect(self.edit_document)
        self.compress = CompressTab()
        self.fragment = FragmentTab()
        self.stamps = StampsTab()
        self.batch = BatchTab(self.sign, lambda: self.show_screen(self.sign))
        self.batch.processingFinished.connect(self._finish_batch_close, Qt.QueuedConnection)
        for bar in (self.sign.tbar, self.sort.tbar):
            bar.changed.connect(self.templates_changed)
        self.helppage = HelpPage([(label, getattr(self, key)) for key, label, *_ in SCREENS
                                  if key not in ("help", "home")], self.start_tour)
        self.home = HomePage()
        self.home.chosen.connect(self.open_task)
        self.home.open_clicked.connect(self.choose_files)
        self.home.btn_drafts.clicked.connect(self.open_drafts)
        self.home.files.connect(self.open_files)

        # Каркас как в приложениях macOS: слева боковая панель на всю высоту (название, разделы),
        # справа — строка инструментов и сам экран.
        root = QWidget()
        root.setObjectName("Page")
        body = QHBoxLayout(root)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_sidebar())
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self._build_header())
        self.tabs = ScreenStack()   # имя «tabs» оставлено для совместимости со скриптами
        for key, *_ in SCREENS:
            w = {"help": self.helppage, "home": self.home}.get(key) or getattr(self, key)
            w.setObjectName("Page")
            self.tabs.add_screen(w)
            w.header.help_clicked.connect(self.start_tour)
        self.tabs.currentChanged.connect(self._screen_changed)
        right.addWidget(self.tabs, 1)
        body.addLayout(right, 1)
        self.setCentralWidget(root)
        self._actions()
        if IS_MAC:
            self._build_menubar()
            self.macify()
        self._step_timer = QTimer(self, singleShot=True, timeout=self.refresh_steps)
        for tab in self.all_tabs():
            tab.undo_stack.indexChanged.connect(self.schedule_refresh)
            tab.header.state_changed.connect(self.schedule_refresh)
        self._build_workspaces()
        self.resize(1366, 768)
        self.show_screen(self.home)
        self._screen_changed(self.tabs.currentIndex())

    # ---------- каркас ----------
    def _build_header(self):
        h = QFrame()
        h.setObjectName("Toolbar")
        lay = QHBoxLayout(h)
        lay.setContentsMargins(16, 6, 14, 6)
        lay.setSpacing(2)
        self.btn_undo = self._tool("undo-2", "Отменить последнее действие (Ctrl + Z)", self.undo)
        self.btn_redo = self._tool("redo-2", "Повторить (Ctrl + Shift + Z)" if IS_MAC else "Повторить (Ctrl + Y)", self.redo)
        self.btn_stamps = stamp_access_button(self, self.open_stamp_library, self.open_stamp_sets, self.edit_stamp_placement)
        self.btn_theme = self._tool("moon", "Тёмная / светлая тема", self.toggle_theme)
        self.btn_theme.hide()       # тема — в меню «Ещё»: в строке инструментов меньше значков
        self.btn_more = self._tool("ellipsis", "Ещё: тема, справка, журнал ошибок, о программе", None)
        m = QMenu(self)
        m.addAction("Тёмная / светлая тема", self.toggle_theme)
        m.addAction("Открыть папку с логами", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(log_dir())))
        m.addAction("Локальные черновики…", self.open_drafts)
        m.addAction("Справка", lambda: self.show_screen(self.helppage))
        m.addAction("Оформление…", self.preferences)
        m.addAction("О программе", self.about)
        self.btn_more.setMenu(m)
        self.btn_more.setPopupMode(QToolButton.InstantPopup)
        self.btn_help = self._tool("circle-help", "", None)
        self.btn_help.setToolTip("Показать, куда и зачем нажимать на этом экране")
        self.btn_help.setAccessibleName("Подсказки по этому экрану")
        self.btn_help.clicked.connect(self.start_tour)
        lay.addWidget(self.btn_undo)
        lay.addWidget(self.btn_redo)
        lay.addStretch()
        lay.addWidget(self.btn_stamps)
        for b in (self.btn_theme, self.btn_more, self.btn_help):
            lay.addWidget(b)
        for tab in self.all_tabs():
            tab.undo_stack.canUndoChanged.connect(self._sync_history_buttons)
            tab.undo_stack.canRedoChanged.connect(self._sync_history_buttons)
        return h

    def _sync_history_buttons(self):
        # При завершении Qt очищает историю вкладок уже после удаления контейнера экранов.
        if not isValid(self.tabs):
            return
        stack = getattr(self.current(), "undo_stack", None)
        self.btn_undo.setEnabled(stack is not None and stack.canUndo())
        self.btn_redo.setEnabled(stack is not None and stack.canRedo())

    def _tool(self, name, tip, slot):
        b = QToolButton()
        b.setIcon(style.icon(name))
        b.setProperty("icon_name", name)
        b.setIconSize(QSize(18, 18))
        b.setMinimumSize(34, 34)
        b.setFocusPolicy(Qt.StrongFocus)
        b.setToolTip(tip)
        b.setAccessibleName(style.key(tip))  # кнопка-значок: имя для экранного диктора и UI Automation
        if slot:
            b.clicked.connect(slot)
        return b

    def _build_sidebar(self):
        sb = QFrame()
        sb.setObjectName("Sidebar")
        sb.setFixedWidth(208)
        self.sidebar = sb
        v = QVBoxLayout(sb)
        v.setContentsMargins(10, 14, 10, 12)
        v.setSpacing(2)
        brand = QHBoxLayout()
        brand.setContentsMargins(6, 0, 0, 10)
        brand.setSpacing(9)
        logo = QLabel()
        logo.setPixmap(self._logo_pixmap())
        self._logo = logo
        brand.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        t = QLabel("PDF-помощник")
        t.setObjectName("AppTitle")
        ver = QLabel(f"версия {__version__}")
        ver.setObjectName("AppVersion")
        ver.setWordWrap(True)
        names.addWidget(t)
        names.addWidget(ver)
        self._brand_text = QWidget()
        self._brand_text.setLayout(names)
        brand.addWidget(self._brand_text, 1)
        v.addLayout(brand)
        self._section = QLabel("Частые задачи")
        self._section.setObjectName("SideSection")
        v.addWidget(self._section)
        self.nav_scroll = QScrollArea()
        self.nav_scroll.setFrameShape(QFrame.NoFrame)
        self.nav_scroll.setWidgetResizable(True)
        self.nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        nav_body = QWidget()
        nav_layout = QVBoxLayout(nav_body)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(2)
        self.nav_scroll.setWidget(nav_body)
        nav_body.setAutoFillBackground(False)
        self.nav_scroll.viewport().setAutoFillBackground(False)
        self._nav_reveal = QTimer(self, singleShot=True, timeout=self._reveal_navigation)
        v.addWidget(self.nav_scroll, 1)
        self.nav = {}
        self._nav_labels = {}
        grp = QButtonGroup(self)
        grp.setExclusive(True)
        index = {key: i for i, (key, *_r) in enumerate(SCREENS)}
        self.more_tools = QPushButton("Ещё инструменты")
        self.more_tools.setObjectName("SideMore")
        self.more_tools.setCheckable(True)
        self.more_tools.setCursor(Qt.PointingHandCursor)
        self.more_tools.setToolTip("Картинка, штампы, сжатие, сортировка")
        self.more_tools.setAccessibleName("Ещё инструменты")
        self.more_tools.toggled.connect(self.show_more_tools)
        self._special_section = self.more_tools     # совместимость: в узком окне — только значок
        order = NAV_MAIN + ["more"] + NAV_MORE + ["help"]
        for key in order:
            if key == "more":
                nav_layout.addWidget(self.more_tools)
                continue
            i = index[key]
            _key, label, ic, tip = SCREENS[i]
            b = QPushButton(label)
            b.setCheckable(True)
            b.setIcon(style.icon(ic, on_color=style.colors()["accent"]))
            b.setProperty("icon_name", ic)
            b.setProperty("icon_on", style.colors()["accent"])
            b.setIconSize(QSize(18, 18))
            b.setToolTip(tip)
            b.setAccessibleName(label)     # в узком окне текста нет — имя для экранного диктора и UI Automation
            self._nav_labels[key] = label
            b.setCursor(Qt.PointingHandCursor)
            if key == "text":
                b.clicked.connect(self.show_text_editor)
            elif key == "home":
                b.clicked.connect(lambda: self.show_screen(self.home))
            else:
                b.clicked.connect(lambda _=False, k=i: self.tabs.setCurrentIndex(k))
            grp.addButton(b)
            if key == "help":
                nav_layout.addStretch()
                v.addWidget(b)
            else:
                nav_layout.addWidget(b)
            self.nav[key] = b
        self._compact = None
        self.show_more_tools(settings().value("ui/more_tools", False, type=bool))
        return sb

    def show_more_tools(self, on: bool, remember: bool = True):
        """«Ещё инструменты» в левой панели: раскрыть или свернуть редкие экраны."""
        on = bool(on)
        with_signals = self.more_tools.blockSignals(True)
        self.more_tools.setChecked(on)
        self.more_tools.blockSignals(with_signals)
        for key in NAV_MORE:
            self.nav[key].setVisible(on)
        self.more_tools.setIcon(style.icon("chevron-down" if on else "chevron-right", style.colors()["muted"]))
        self.more_tools.setProperty("icon_name", "")
        if self._compact:
            self.more_tools.setIcon(style.icon("ellipsis" if not on else "chevron-down", style.colors()["muted"]))
        if remember:
            settings().setValue("ui/more_tools", on)

    def open_task(self, key: str):
        """Карточка на «Главной»."""
        if key == "text":
            self.show_text_editor()
        else:
            self.show_screen(getattr(self, key))

    def _build_workspaces(self):
        """Пока файлов нет, на экране только «откройте…» и одна строка подсказки (см. chrome.Workspace)."""
        for b in (self.batch.btn_add, self.batch.btn_import, self.batch.btn_compress):
            b.setProperty("always", True)
        self.workspaces = {
            self.sign: Workspace(self.sign, lambda: self.sign.acts is not None or self.sign.rec is not None,
                                 "Начните с двух файлов",
                                 "Откройте PDF-источник и PDF назначения — в плашках выше или перетащив оба файла "
                                 "в окно. Затем программа покажет пары страниц.", "copy"),
            self.sort: Workspace(self.sort, lambda: self.sort.doc is not None, "Откройте PDF со страницами",
                                 "После этого появятся список страниц, распознавание номеров и сохранение по порядку.",
                                 "list-ordered"),
            self.fragment: Workspace(self.fragment, lambda: self.fragment.src is not None or self.fragment.dst is not None,
                                     "Откройте два PDF", "Выберите источник в поле «Откуда», а получателя в поле "
                                     "«Куда». Их можно поменять местами или открыть один файл дважды.", "scissors",
                                     body=self.fragment.body, footer=self.fragment.footer),
            self.batch: Workspace(self.batch, lambda: bool(self.batch.items), "Добавьте пары файлов",
                                  "Для каждой пары — PDF-источник и PDF назначения. Чтобы просто уменьшить много PDF, нажмите "
                                  "«Сжать несколько PDF…».", "layers"),
            self.image: Workspace(self.image, lambda: self.image.doc is not None or bool(self.image.img_path),
                                  "Откройте PDF и картинку", "Картинка — PNG или JPEG (логотип, штамп, схема). "
                                  "Затем поставьте её мышью на страницу.", "image"),
        }

    def refresh_workspaces(self):
        for ws in getattr(self, "workspaces", {}).values():
            ws.update()

    def _logo_pixmap(self):
        from PySide6.QtGui import QPixmap
        pm = QPixmap(style.asset("icons", "app-logo.png"))
        if pm.isNull():
            return style.icon("file-text", style.colors()["accent"]).pixmap(QSize(30, 30))
        pm.setDevicePixelRatio(pm.width() / 30)
        return pm

    def set_compact(self, on: bool):
        """Узкое окно: боковая панель — только значки, чтобы экран помещался без прокрутки вбок."""
        if on == self._compact:
            return
        self._compact = on
        margin = 1 if on else 6
        self.sidebar.layout().setContentsMargins(margin, 14, margin, 12)
        self.sidebar.setProperty("compact", "true" if on else "false")
        self._brand_text.setVisible(not on)
        self._section.setVisible(not on)
        self.more_tools.setText("" if on else "Ещё инструменты")
        self.show_more_tools(self.more_tools.isChecked(), remember=False)
        for key, b in self.nav.items():
            b.setText("" if on else self._nav_labels[key])
        self.sidebar.style().unpolish(self.sidebar)
        self.sidebar.style().polish(self.sidebar)
        for b in self.nav.values():
            b.style().unpolish(b)
            b.style().polish(b)
        widest = max(button.minimumSizeHint().width() for button in (*self.nav.values(), self.more_tools))
        bar_width = self.nav_scroll.verticalScrollBar().sizeHint().width()
        self.sidebar.setFixedWidth(max(60 if on else 208, widest + 2 * margin + bar_width + 2))

    def _save_current(self):
        tab = self.current()
        if tab is self.pages and self.pages.modes.currentIndex() == 1:
            self.pages.btn_merge.click()
            return
        button = getattr(tab, "btn_save", None)
        if button is not None:
            button.click()

    def _actions(self):
        self.stamp_action = QAction("Вставить фрагмент или штамп…", self)
        self.stamp_action.setShortcut(QKeySequence("Ctrl+Shift+I"))
        self.stamp_action.triggered.connect(self.open_stamp_library)
        self.addAction(self.stamp_action)
        self.open_action = QAction("Открыть…", self)
        self.open_action.setShortcut(QKeySequence.Open)
        self.open_action.triggered.connect(self.choose_files)
        self.save_action = QAction("Сохранить копию PDF…", self)
        self.save_action.setShortcut(QKeySequence.Save)
        self.save_action.triggered.connect(self._save_current)
        if IS_MAC:          # на Mac сочетания клавиш живут в строке меню (⌘Z, ⇧⌘Z, ⌘?)
            return
        self.addAction(self.open_action)
        self.addAction(self.save_action)
        for seq, fn in ((QKeySequence.Undo, self.undo), (QKeySequence.Redo, self.redo),
                        (QKeySequence("Ctrl+Shift+Z"), self.redo), (QKeySequence.HelpContents, self.start_tour)):
            a = QAction(self)
            a.setShortcut(seq)
            a.triggered.connect(fn)
            self.addAction(a)

    def _build_menubar(self):
        """Системная строка меню macOS. «О программе», «Настройки…» (⌘,) и «Завершить» (⌘Q) Qt сам
        переносит в меню приложения."""
        mb = self.menuBar()
        app_m = mb.addMenu("Файл")
        app_m.addAction(self.open_action)
        app_m.addAction(self.save_action)
        app_m.addAction(self.stamp_action)
        app_m.addAction("Локальные черновики…", self.open_drafts)
        a = app_m.addAction("О программе «PDF-помощник»", self.about)
        a.setMenuRole(QAction.AboutRole)
        a = app_m.addAction("Настройки…", self.preferences)
        a.setMenuRole(QAction.PreferencesRole)
        a.setShortcut(QKeySequence.Preferences)
        a = app_m.addAction("Завершить PDF-помощник", self.close)
        a.setMenuRole(QAction.QuitRole)
        a.setShortcut(QKeySequence.Quit)
        app_m.addAction("Закрыть окно", self.close).setShortcut(QKeySequence.Close)
        ed = mb.addMenu("Правка")
        ed.addAction("Отменить", self.undo).setShortcut(QKeySequence.Undo)
        r = ed.addAction("Повторить", self.redo)
        r.setShortcuts([QKeySequence.Redo, QKeySequence("Ctrl+Y")])
        view = mb.addMenu("Вид")
        self._theme_group = QActionGroup(self)
        self._theme_actions = {}
        for code, title in THEMES:
            a = view.addAction(f"Тема: {title.lower()}")
            a.setCheckable(True)
            a.triggered.connect(lambda _=False, c=code: self.set_theme_mode(c))
            self._theme_group.addAction(a)
            self._theme_actions[code] = a
        view.addSeparator()
        for i, (key, label, *_rest) in enumerate(SCREENS):
            a = view.addAction(label, lambda k=i: self.tabs.setCurrentIndex(k))
            if key == "home":
                a.setShortcut(QKeySequence("Ctrl+0"))
            elif i < 9:
                a.setShortcut(QKeySequence(f"Ctrl+{i + 1}"))
        win = mb.addMenu("Окно")
        win.addAction("Свернуть", self.showMinimized).setShortcut(QKeySequence("Ctrl+M"))
        win.addAction("Увеличить", lambda: self.showNormal() if self.isMaximized() else self.showMaximized())
        hm = mb.addMenu("Справка")
        hm.addAction("Как пользоваться этим экраном", self.start_tour).setShortcut(QKeySequence.HelpContents)
        hm.addAction("Справка PDF-помощника", lambda: self.show_screen(self.helppage))
        hm.addAction("Открыть папку с журналом", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(log_dir())))
        self._sync_theme_actions()

    def macify(self):
        """Подписи «Ctrl» → «⌘» во всех надписях и подсказках (на Mac «Ctrl» в программе — это ⌘)."""
        for w in self.findChildren(QWidget):
            tip = w.toolTip()
            if "Ctrl" in tip:
                w.setToolTip(style.key(tip))
            if isinstance(w, (QLabel, QAbstractButton)) and "Ctrl" in w.text():
                w.setText(style.key(w.text()))
            if isinstance(w, QGroupBox) and "Ctrl" in w.title():
                w.setTitle(style.key(w.title()))

    def all_tabs(self):
        return [self.sign, self.batch, self.fragment, self.sort, self.image, self.pages, self.compress, self.text, self.stamps]

    def show_screen(self, w):
        self.tabs.setCurrentWidget(w)

    def current(self):
        return self.tabs.currentWidget()

    def undo(self):
        w = self.current()
        if getattr(w, "running", False):
            return w._busy()
        if hasattr(w, "undo_stack"):
            w.undo_stack.undo()

    def redo(self):
        w = self.current()
        if getattr(w, "running", False):
            return w._busy()
        if hasattr(w, "undo_stack"):
            w.undo_stack.redo()

    def _screen_changed(self, i):
        self.clear_toasts()          # уведомления прошлого экрана здесь уже не к месту
        for w in self.all_tabs() + [self.home]:      # предложение тура — только на текущем экране
            if w is not self.current():
                w.header.hide_offer()
        key = SCREENS[i][0]
        if key in NAV_MORE and not self.more_tools.isChecked():
            self.show_more_tools(True, remember=False)
        self.nav[key].setChecked(True)
        self._nav_reveal.start(0)
        self.refresh_workspaces()
        self.save_action.setEnabled(hasattr(self.current(), "btn_save"))
        self._sync_history_buttons()
        self.refresh_steps()
        if key == "help":
            self.helppage.refresh()
        QTimer.singleShot(300, self, lambda: self.offer_tour(key))

    def schedule_refresh(self, *_):
        if isValid(self._step_timer):
            self._step_timer.start(0)

    def refresh_steps(self):
        count = stamp_output.count_for_screen(self.current())
        self.btn_stamps.setText(f"Штампы ({count})" if count else "Штампы")
        self.refresh_workspaces()
        w = self.current()
        if hasattr(w, "step_index") and w.header.steps.items:
            w.header.steps.set_done(w.step_index())

    # ---------- подсказки ----------
    def offer_tour(self, key: str):
        """При первом открытии экрана предлагаем пошаговую подсказку (один раз) — строкой под заголовком
        экрана, а не всплывающим окном: так предложение не закрывает кнопки ни при каком размере окна."""
        if key == "help" or self.tour is not None or not self.isVisible():
            return
        s = settings()
        if s.value(f"tour/{key}", False, type=bool):
            return
        if SCREENS[self.tabs.currentIndex()][0] != key:
            return
        steps = self.tour_steps_for(self.current())
        if not steps:
            return
        s.setValue(f"tour/{key}", True)
        self.current().header.show_offer(len(steps))

    def tour_steps_for(self, w):
        """Шаги подсказки только по тому, что сейчас есть на экране (или в свёрнутом «Дополнительно»)."""
        steps = [st for st in w.tour_steps() if st.target is None or st.target.window() is self]
        return [st for st in steps if st.target is None or reachable(st.reveal_from or st.target, w)]

    def start_tour(self):
        if self.tour is not None:
            self.tour.close_tour()
        w = self.current()
        w.header.hide_offer()
        opened = {c: c.is_expanded() for c in w.findChildren(Collapsible)}
        panels = {self.fragment: self.fragment.page_tabs, self.sort: self.sort.panel_tabs}.get(w)
        initial_tab = panels.currentIndex() if panels is not None else None
        steps = self.tour_steps_for(w)
        self.tour = TourOverlay(self.centralWidget(), steps, SCREENS[self.tabs.currentIndex()][0])
        def done():
            self.tour = None
            for c, was in opened.items():   # вернуть «Дополнительно» как было
                c.set_expanded(was)
            if initial_tab is not None and panels.isTabVisible(initial_tab):
                panels.setCurrentIndex(initial_tab)
            self.current().header.help.setFocus()
        self.tour.finished.connect(done)
        return self.tour

    # ---------- уведомления ----------
    def toast(self, text: str, kind: str = "info", action=None, timeout_ms: int = 6000):
        t = Toast(self.centralWidget(), text, kind, action, timeout_ms)
        self._toasts.append(t)
        self.place_toasts()
        log.info("Уведомление: %s", text.replace("\n", " "))
        return t

    def _toast_bottom(self, host) -> int:
        """Нижний край стопки уведомлений: над кнопками внизу экрана («Сохранить…», «Обработать все»),
        чтобы уведомление не закрывало главную кнопку."""
        y = host.height() - 18
        w = self.current()
        if w is None:
            return y
        for b in w.findChildren(QPushButton):
            if b.isVisibleTo(w) and b.property("kind") == "primary":
                top = b.mapTo(host, b.rect().topLeft()).y()
                if top > host.height() * 0.55:          # только кнопки в нижней части экрана
                    y = min(y, top - 12)
        return y

    def clear_toasts(self):
        for t in list(self._toasts):
            t.close_now()

    def place_toasts(self):
        host = self.centralWidget()
        while len(self._toasts) > 3:            # не больше трёх сразу — старые убираем
            self._toasts[0].close_now()
        y = self._toast_bottom(host)
        for t in reversed(self._toasts):
            t.adjustSize()
            y -= t.height()
            t.move(host.width() - t.width() - 22, y)
            t.raise_()
            y -= 10

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.set_compact(self.width() < COMPACT_BELOW)
        self._nav_reveal.start(0)
        self.place_toasts()

    def _reveal_navigation(self):
        key = SCREENS[self.tabs.currentIndex()][0]
        if key != "help" and self.nav[key].isVisible():
            self.nav_scroll.ensureWidgetVisible(self.nav[key], 0, 4)

    # ---------- тема ----------
    def toggle_theme(self):
        """Кнопка «луна/солнце»: переключить на противоположную и запомнить выбор."""
        self.set_theme_mode("light" if style.is_dark() else "dark")

    def set_theme_mode(self, mode: str):
        """mode: system — как в системе (меняется вместе с ней), light, dark."""
        s = settings()
        s.setValue("ui/theme", mode)
        if mode != "system":
            s.setValue("ui/dark", mode == "dark")
        self.apply_theme_mode()

    def apply_theme_mode(self):
        dark = theme_is_dark()
        if dark != style.is_dark() or not QApplication.instance().styleSheet():
            style.apply_theme(QApplication.instance(), dark)
            self.retheme()
        self._sync_theme_actions()

    def _sync_theme_actions(self):
        acts = getattr(self, "_theme_actions", None)
        if acts:
            acts[theme_mode()].setChecked(True)

    def preferences(self):
        """Окно «Настройки»: оформление (как в системе / светлое / тёмное)."""
        for existing in self.findChildren(QDialog, "PreferencesDialog"):
            if existing.isVisible():
                existing.raise_()
                existing.activateWindow()
                return existing
        d = QDialog(self)
        d.setObjectName("PreferencesDialog")
        d.setAttribute(Qt.WA_DeleteOnClose)
        d.setWindowTitle("Настройки")
        v = QVBoxLayout(d)
        v.setContentsMargins(20, 18, 20, 14)
        v.setSpacing(10)
        t = QLabel("Оформление")
        t.setObjectName("AppTitle")
        v.addWidget(t)
        cur = theme_mode()
        radios = {}
        for code, title in THEMES:
            r = QRadioButton(title)
            r.setChecked(code == cur)
            r.toggled.connect(lambda on, c=code: on and self.set_theme_mode(c))
            radios[code] = r
            v.addWidget(r)
        hint = QLabel("«Как в системе» — тема меняется вместе с настройкой\n"
                      + ("«Внешний вид» в Системных настройках macOS." if IS_MAC else "Windows (светлый/тёмный режим)."))
        hint.setWordWrap(True)
        hint.setObjectName("Muted")
        v.addWidget(hint)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(d.reject)
        bb.button(QDialogButtonBox.Close).setText("Закрыть")
        v.addWidget(bb)
        d.radios = radios
        d.resize(380, d.sizeHint().height())
        d.open()
        radios[cur].setFocus()
        return d

    def retheme(self):
        self.btn_theme.setProperty("icon_name", "sun" if style.is_dark() else "moon")
        for b in self.findChildren(QToolButton) + self.findChildren(QPushButton):
            n = b.property("icon_name")
            if b.property("icon_on"):
                b.setProperty("icon_on", style.colors()["accent"])
            if n:
                b.setIcon(style.icon(n, "#ffffff" if b.property("kind") == "primary" else None,
                                     on_color=b.property("icon_on")))
        self._logo.setPixmap(self._logo_pixmap())
        self.home.retheme()
        self.show_more_tools(self.more_tools.isChecked(), remember=False)
        for ws in self.workspaces.values():
            ws.hint.retheme()
        for w in self.all_tabs() + [self.helppage, self.home]:
            w.header.retheme()
            if hasattr(w, "refresh_marks"):
                w.refresh_marks()
        self.batch.fill()
        for dz in self.findChildren(DropZone):
            dz.retheme()
        for c in self.findChildren(Collapsible):
            c.set_expanded(c.is_expanded())
        from PySide6.QtGui import QColor
        from .ui.widgets import PageView
        for v in self.findChildren(PageView):
            v.setBackgroundBrush(QColor(style.colors()["page"]))

    # ---------- перетаскивание файлов на окно ----------
    def dragEnterEvent(self, e):
        from .core.intake import DROP_EXTS
        if pdf_paths(e.mimeData(), DROP_EXTS):
            e.acceptProposedAction()

    def dropEvent(self, e):
        from .core.intake import DROP_EXTS
        ps = pdf_paths(e.mimeData(), DROP_EXTS)
        if ps:
            e.acceptProposedAction()
            self.open_files(ps)

    def choose_files(self):
        from .core.intake import OPEN_FILTER, is_supported
        paths, _ = QFileDialog.getOpenFileNames(self, "Открыть", last_dir(), OPEN_FILTER)
        if paths:
            remember_dir(paths[0])
            if (self.current() is self.pages and self.pages.modes.currentIndex() == 1
                    and all(is_supported(path) for path in paths)):
                self.pages.add_files(paths)
            else:
                self.open_files(paths)

    def open_files(self, paths: list[str]):
        """Файлы, открытые через систему (перетащили на значок в Dock, «Открыть с помощью»).

        На экране «Штампы» картинка пополняет библиотеку, на других экранах
        картинка или PDF вместе с картинкой открывают инструмент «Картинка».
        Word, Excel, презентация и текст становятся PDF на текущем экране
        (со «Справки» и «Главной» — на «Страницах»)."""
        from .core.intake import is_image, is_pdf, is_supported, legacy_message
        from .ui.widgets import error
        files = [p for p in paths if os.path.isfile(p)]
        ready, notes = [], []
        for path in files:
            if is_supported(path):
                ready.append(path)
            else:
                message = legacy_message(path)
                if message:
                    notes.append(message)
        for message in notes[:3]:
            error(self, message)
        if not ready:
            return
        self.raise_()
        self.activateWindow()
        pictures = [p for p in ready if is_image(p)]
        # Одна картинка или картинка вместе с PDF — вставка, как раньше.
        # Документ Word, таблица или презентация открываются как PDF.
        if self.current() is not self.stamps and pictures and all(is_pdf(p) for p in ready if not is_image(p)):
            self.show_screen(self.image)
            self.image.accept_files(ready)
            return
        w = self.current()
        if not hasattr(w, "accept_files"):
            w = self.pages
        self.show_screen(w)
        w.accept_files(ready)

    def show_text_editor(self):
        if (self.current() is self.pages and self.pages.modes.currentIndex() == 0
                and self.pages.grid.count() and self.text.doc is None):
            self.pages.open_text()
        else:
            self.show_screen(self.text)

    def edit_document(self, path, page, layout=None):
        if self.sender() is self.pages:
            from .core.pdfutil import PdfError, human_error
            from .ui.stamp_target import open_pages_in_text
            try:
                opened = open_pages_in_text(self.pages, self.text, path, page, layout)
            except (OSError, PdfError) as exc:
                self.toast(human_error(exc), "error")
                return
        else:
            opened = self.text.open(path, page, layout)
        if opened:
            self.show_screen(self.text)

    def templates_changed(self):
        for bar in (self.sign.tbar, self.sort.tbar):
            bar.reload()
        self.batch.refresh_templates()

    def open_stamp_library(self):
        from .ui.stamp_library import StampPickerDialog
        if self.stamp_picker is None:
            self.stamp_picker = StampPickerDialog(self, self._stamp_chosen, action="Вставить штамп")
            self.stamp_picker.accepted.connect(self._place_chosen_stamp)
        self._stamp_screen = self.current()
        self._chosen_stamp = None
        self.stamp_picker.open()

    def _stamp_chosen(self, png, name):
        self._chosen_stamp = (png, name)

    def _place_chosen_stamp(self):
        chosen, self._chosen_stamp = self._chosen_stamp, None
        if chosen is None or self._stamp_screen is not self.current():
            return
        if self.current() is self.stamps:
            self.stamps.choose_stamp(*chosen, repeat=True)
        else:
            self._open_stamp_placement(chosen=chosen)

    def open_stamp_sets(self):
        if self.current() is self.stamps:
            self.stamps.open_sets()
        else:
            self._open_stamp_placement(sets=True)

    def edit_stamp_placement(self):
        if self.current() is self.stamps:
            self.stamps.view.setFocus()
        else:
            self._open_stamp_placement()

    def _open_stamp_placement(self, *, chosen=None, sets=False):
        from .core.pdfutil import Cancelled, PdfError, human_error
        from .ui.stamp_placement import StampPlacementDialog
        from .ui.stamp_target import for_screen, from_pdf
        from .ui.widgets import ask_open_pdf, prepare_document
        if self.stamp_placement is not None:
            self.stamp_placement.raise_()
            return
        screen = self.current()
        dialog = None
        try:
            protected = ()
            if screen is self.batch:
                from .ui.batch_stamp_target import for_batch, protected_paths
                target = for_batch(screen)
                if target is None:
                    protected = protected_paths(screen)
            else:
                target = for_screen(screen)
            owner = screen if target is not None and screen is not self.batch else None
            if target is None and chosen:
                path = ask_open_pdf(self, "Выберите документ для вставки штампа")
                if not path:
                    return
                target = from_pdf(prepare_document(self, path))
            dialog = StampPlacementDialog(self, target, owner, protected_inputs=protected)
            dialog.prepare()
            if chosen:
                dialog.tab.choose_stamp(*chosen, repeat=True)
        except (Cancelled, PdfError, OSError, RuntimeError) as exc:
            if dialog is not None:
                dialog.release_document()
                dialog.deleteLater()
            if not isinstance(exc, Cancelled):
                self.toast(human_error(exc), "error")
            return
        self.stamp_placement = dialog
        dialog.finished.connect(self._close_stamp_placement)
        dialog.open()
        if sets:
            dialog.open_sets()

    def _close_stamp_placement(self, result):
        dialog, self.stamp_placement = self.stamp_placement, None
        if result == QDialog.Accepted and dialog.owner is not None:
            self.toast("Расстановка применена. Сохраните PDF в текущем инструменте.", "ok")
        dialog.release_document()
        dialog.deleteLater()
        self.schedule_refresh()

    def open_drafts(self):
        from .ui.draft_editor import DraftLibrary
        dialog = DraftLibrary(self)
        dialog.exec()
        dialog.deleteLater()

    def about(self):
        from .ui.updates import AboutDialog
        if self._about_dialog is None:
            self._about_dialog = AboutDialog(self)
            self._about_dialog.finished.connect(self._about_closed)
            self._about_dialog.open()
        else:
            self._about_dialog.raise_()
            self._about_dialog.activateWindow()

    def _about_closed(self):
        self._about_dialog = None

    def _finish_batch_close(self):
        if self.batch.closing_after_batch and not self.batch.running:
            self.batch.closing_after_batch = False
            self.close()

    def closeEvent(self, e):
        if self.batch.closing_after_batch:
            e.ignore()
            return
        if self.batch.running:
            ans = QMessageBox.question(self, "Идёт обработка пакета",
                                       "Пакет ещё обрабатывается. Остановить и закрыть программу?\n"
                                       "Готовые файлы останутся, недоделанный не сохранится.",
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                e.ignore()
                return
            if self.batch.running:  # модальный вопрос мог дождаться завершения пакета
                self.batch.closing_after_batch = True
                e.ignore()
                self.batch.cancel()
                return
        names = {getattr(self, key): title for key, title, *_ in SCREENS if key not in ("home", "help")}
        dirty = [names[t] for t in self.all_tabs() if t.is_dirty()]
        if dirty:
            ans = QMessageBox.question(
                self, "Есть несохранённые изменения",
                "Изменения не сохранены на экранах:\n• " + "\n• ".join(dirty) + "\n\nВсё равно закрыть программу?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                e.ignore()
                return
        self._step_timer.stop()
        for tab in (self.pages, self.sort, self.sign):
            if tab.loader is not None:
                tab.loader.stop()
                tab.loader = None
        e.accept()


def install_excepthook():
    def hook(etype, value, tb):
        text = "".join(traceback.format_exception(etype, value, tb))
        log.error("Необработанная ошибка:\n%s", text)
        try:
            path = log_file()
            details = f"\n\nЖурнал ошибок: {path}" if path else ""
            QMessageBox.critical(None, "Ошибка",
                                 "Что-то пошло не так, но ваши файлы не изменены.\n\n"
                                 f"Причина: {value}{details}")
        except Exception:  # noqa: BLE001
            pass
    sys.excepthook = hook


def theme_mode() -> str:
    """Выбор темы. Если пользователь раньше переключал тему кнопкой (старый ключ ui/dark) — уважаем это."""
    s = settings()
    m = s.value("ui/theme", "", type=str)
    if m in ("system", "light", "dark"):
        return m
    if s.contains("ui/dark"):
        return "dark" if s.value("ui/dark", False, type=bool) else "light"
    return "system"


def theme_is_dark() -> bool:
    m = theme_mode()
    return style.system_dark() if m == "system" else m == "dark"


class PdfApp(QApplication):
    """Приложение, которое принимает файлы от системы (macOS: перетаскивание на значок в Dock,
    «Открыть с помощью»). Файлы, пришедшие до создания окна, ждут в очереди."""

    def __init__(self, argv):
        self.window = None
        self.pending: list[str] = []
        super().__init__(argv)
        self._open_timer = QTimer(self)
        self._open_timer.setSingleShot(True)
        self._open_timer.timeout.connect(self._open_pending)

    def event(self, e):
        if e.type() == QEvent.FileOpen:
            p = e.file() or e.url().toLocalFile()
            if p:
                self.pending.append(os.path.normpath(p))
                if self.window is not None:
                    self._open_timer.start(0)
            return True
        return super().event(e)

    def set_window(self, w):
        self.window = w
        if self.pending:
            self._open_timer.start(0)

    def _open_pending(self):
        if self.activeModalWidget() is not None:
            self._open_timer.start(250)
            return
        paths, self.pending = self.pending, []
        self.window.open_files(paths)


def setup_app(app):
    """Версия, шрифт и тема — до создания окна."""
    app.setApplicationVersion(__version__)
    app.setFont(style.ui_font(style.load_fonts()))
    style.apply_theme(app, theme_is_dark())


def _follow_system_theme(app, w):
    try:
        app.styleHints().colorSchemeChanged.connect(lambda *_: theme_mode() == "system" and w.apply_theme_mode())
    except AttributeError:   # Qt < 6.5
        pass


def fit_to_screen(w) -> str:
    """Окно 1366×768 не помещается на ноутбуке 1366×768 (панель задач) или при масштабе 125–150%:
    низ с кнопкой «Сохранить» уходил под панель задач, заголовок — за верх экрана. Если окно больше
    свободной части экрана — разворачиваем его, иначе ставим по центру."""
    scr = w.screen() or QApplication.primaryScreen()
    if scr is None:
        return "no-screen"
    s = scr.availableGeometry()
    fg = w.frameGeometry()
    if fg.width() > s.width() or fg.height() > s.height():
        w.showMaximized()
        return "maximized"
    fg.moveCenter(s.center())
    w.move(fg.topLeft())
    return "centered"


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--self-test":   # проверка сборки (CI, поддержка)
        from .selftest import run
        return run(sys.argv[2] if len(sys.argv) > 2 else os.getcwd())
    setup_logging()
    log.info("Запуск %s %s", APP_NAME, __version__)
    install_excepthook()
    app = PdfApp(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(DISPLAY_NAME)
    app.setOrganizationName("AkvaTehStroy")
    setup_app(app)
    if not IS_MAC:     # на Mac значок в Dock берётся из PdfTool.app
        from PySide6.QtGui import QIcon
        app.setWindowIcon(QIcon(style.asset("icons", "app-logo.png")))
    w = MainWindow()
    _follow_system_theme(app, w)
    w.show()
    fit_to_screen(w)
    app.set_window(w)
    QTimer.singleShot(500, lambda: w.offer_tour(SCREENS[w.tabs.currentIndex()][0]))   # первый запуск
    args = [a for a in sys.argv[1:] if not a.startswith("-") and os.path.isfile(a)]
    if args:       # «Открыть с помощью» на Windows передаёт файлы в командной строке
        QTimer.singleShot(0, lambda: w.open_files(args))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
