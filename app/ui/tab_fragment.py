"""Экран «Вырезать и перенести»: любой фрагмент страницы PDF A (подпись, печать, надпись) — на страницу PDF B."""
from __future__ import annotations

import os
from dataclasses import dataclass, replace

import numpy as np
from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QUndoGroup, QUndoStack
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QMessageBox, QRadioButton, QScrollArea, QSlider, QSpinBox, QSplitter, QTabBar,
                               QVBoxLayout, QWidget)

from ..core import fragment as fr
from ..core import image_export, pages
from ..core.ink import FRAGMENT_MODES
from ..core.logsetup import log
from ..core.intake import file_label, opened_from
from ..core.pdfutil import Cancelled, NRect, PdfError, safe_output_path
from . import stamp_output
from .stamp_overlay import StampOverlay
from .chrome import DropZone, ScreenHeader
from .export_formats import FRAGMENT_FILTER, RESULT_FILTER, RESULT_HINT, result_pdf
from .fragment_view import FragmentPageView
from .fragment_review import fragment_page_pixmap, open_fragment_review, review_stamp
from .infra import UndoMixin, confirm_discard, settings
from .thumbs import PageStrip
from .widgets import (angle_bar, ask_open_pdf, ask_save, big_button, card, error, info, np_to_pixmap, open_document,
                      open_folder, zoom_bar)

PREVIEW_DPI = 150
VIEW_DPI = 90
SIDE_BY_SIDE_WIDTH = 1080   # доступная ширина самого экрана в логических пикселях
TOOLS_TAB_WIDTH = 730


class _TransferHistory(QUndoGroup):
    """История своя у каждого получателя. Кнопки и сочетания клавиш следуют за активной."""

    def __init__(self, first):
        super().__init__(first.parent())
        self.addStack(first)
        self.other = QUndoStack(self)
        self.setActiveStack(first)

    def swap(self):
        stack, self.other = self.other, self.activeStack()
        self.setActiveStack(stack)

    # Методы UndoMixin и общей расстановки штампов.
    def push(self, command):
        self.activeStack().push(command)

    def clear(self):
        self.activeStack().clear()

    def setClean(self):
        self.activeStack().setClean()

    def index(self):
        return self.activeStack().index()

    def count(self):
        return self.activeStack().count()


@dataclass
class _Direction:
    """Состояние неактивного направления без дублирования документов и растров."""
    state: dict
    src_page: int
    dst_page: int
    src_view: tuple | None
    dst_view: tuple | None
    all_pages: bool
    selected_pages: bool
    ranges: str
    row: int
    stamps: dict
    saved_stamps: dict
    saved: bool
    last_export: tuple | None


class _PreviewLabel(QLabel):
    doubleClicked = Signal()

    def mouseDoubleClickEvent(self, e):
        self.doubleClicked.emit()


class _PageSplitter(QSplitter):
    def sizeHint(self):
        size = super().sizeHint()
        # Панели растягиваются на свободное место. Высота прокручиваемых настроек
        # и размер растра не должны отодвигать кнопку сохранения за пределы окна.
        size.setHeight(self.minimumSizeHint().height())
        return size


class FragmentTab(QWidget, UndoMixin):
    def __init__(self, *, fixed_document=False):
        super().__init__()
        self.fixed_document = fixed_document
        self.check_fragment_export = None
        self.init_undo()
        if not fixed_document:
            self.undo_stack = _TransferHistory(self.undo_stack)
        self._other: _Direction | None = None
        self.src = self.dst = None
        self.src_path = self.dst_path = ""
        self._source_generation = 0
        self.placed: list[fr.Placement] = []
        self.cur_rgba: np.ndarray | None = None
        self.cur_frac = (0.0, 0.0, 1.0, 1.0)
        self.cur_retouch: tuple = ()      # ручные правки текущего фрагмента (мазки ластика / кисти)
        self._ink = None                  # (файл, страница, где чернила на «Откуда») — для масштаба на «Куда»
        self._active_png = None
        self._retouch_page = None         # страница-источник, к которой относятся правки
        self._loading = False
        self._saved = False
        self._last_export = None
        self._before_overlay = None
        self._compact = None
        self._tools_tab = None
        self._last_page_tab = 0
        self._short = None
        self._split_sizes = [420, 255, 420]
        s = settings()
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 16)
        root.setSpacing(12)
        self.body_scroll = QScrollArea()
        self.body_scroll.setFrameShape(QFrame.NoFrame)
        self.body_scroll.setWidgetResizable(True)
        self.body = QWidget()
        self.body_scroll.setWidget(self.body)
        root.addWidget(self.body_scroll, 1)
        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.header = ScreenHeader(
            "Вырезать и перенести",
            "Скопируйте рисунок, схему или текст из одного PDF на страницу другого. Фон можно убрать.",
            ["Откройте оба PDF", "Выделите и поставьте", "Сохраните результат"])
        lay.addWidget(self.header)
        top = QHBoxLayout()
        top.setSpacing(12)
        self.dz_src = DropZone("Откуда", "Перетащите файл, из которого вырезать (или нажмите)")
        self.dz_src.clicked.connect(self.open_src)
        self.dz_src.files.connect(self.accept_files if fixed_document else lambda ps: self.open_src(ps[0]))
        self.dz_dst = DropZone("Куда", "Перетащите файл, в который вставить (или нажмите)")
        self.dz_dst.clicked.connect(self.open_dst)
        self.dz_dst.files.connect(lambda ps: self.open_dst(ps[0]))
        top.addWidget(self.dz_src, 1)
        self.btn_swap = big_button("Поменять местами", self.swap_documents, icon_name="arrow-left-right",
                                   tip="Поменять источник и получателя. Правки и отмена сохраняются "
                                       "отдельно для каждого направления.")
        self.btn_swap.setAccessibleName("Поменять местами источник и получателя")
        self.btn_swap.setEnabled(False)
        self.btn_swap.setVisible(not fixed_document)
        top.addWidget(self.btn_swap)
        top.addWidget(self.dz_dst, 1)
        lay.addLayout(top)

        work = QWidget()
        work_layout = QVBoxLayout(work)
        work_layout.setContentsMargins(0, 0, 0, 0)
        self.page_tabs = QTabBar()
        self.page_tabs.setFocusPolicy(Qt.StrongFocus)
        self.page_tabs.addTab("Источник")
        self.page_tabs.addTab("Результат")
        self.page_tabs.addTab("Настройки")
        self.page_tabs.setAccessibleName("Просмотр страниц переноса")
        work_layout.addWidget(self.page_tabs)
        split = self.split = _PageSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        # --- откуда ---
        g1, v1 = card("Откуда", "Обведите фрагмент мышью или создайте рамку клавишей Enter")
        self.view_src = FragmentPageView(source=True)
        self.view_src.rectChanged.connect(self.src_rect_changed)
        v1.addWidget(self.view_src, 1)
        zb = zoom_bar(self.view_src)
        zb.addWidget(QLabel("Страница:"))
        self.sp_src = QSpinBox()
        self.sp_src.setAccessibleName("Страница источника")
        self.sp_src.setMinimum(1)
        self.sp_src.setToolTip("Страница, с которой вырезать")
        self.sp_src.valueChanged.connect(self.show_src)
        zb.addWidget(self.sp_src)
        v1.addLayout(zb)
        self.strip_src = PageStrip()
        self.strip_src.pageSelected.connect(lambda i: self.sp_src.setValue(i + 1))
        v1.addWidget(self.strip_src)
        self.card_src = g1
        split.addWidget(g1)
        # --- настройки ---
        mid = QFrame()
        mid.setObjectName("Card")
        mv = QVBoxLayout(mid)
        mv.setContentsMargins(14, 12, 14, 12)
        mv.setSpacing(6)
        mv.addWidget(QLabel("Что вырезать:"))
        self.cb_mode = QComboBox()
        self.cb_mode.setAccessibleName("Что вырезать")
        for k, v in FRAGMENT_MODES.items():
            self.cb_mode.addItem(v, k)
        self.cb_mode.setCurrentIndex(max(0, self.cb_mode.findData(s.value("frag/mode", "none"))))
        self.cb_mode.setToolTip("Синие чернила — надписи синей ручкой.\n"
                                "Чёрные — чёрная ручка, карандаш (линии страницы убираются).\n"
                                "Цветной штамп — синие, фиолетовые, красные оттиски (чёрный текст не берётся).\n"
                                "Всё, кроме белого — и оттиск, и текст под ним.\n"
                                "Без удаления фона — прямоугольник как есть, вместе с бумагой.")
        self.cb_mode.currentIndexChanged.connect(self.settings_changed)
        self.cb_mode.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cb_mode.setMinimumContentsLength(14)
        mv.addWidget(self.cb_mode)
        mv.addWidget(QLabel("Чувствительность:"))
        self.sl_sens = QSlider(Qt.Horizontal)
        self.sl_sens.setAccessibleName("Чувствительность выделения чернил")
        self.sl_sens.setRange(0, 100)
        self.sl_sens.setValue(int(s.value("frag/sens", 50)))
        self.sl_sens.setToolTip("Больше — берёт бледные штрихи; меньше — меньше лишних точек")
        self.sl_sens.valueChanged.connect(self.settings_changed)
        mv.addWidget(self.sl_sens)
        self.chk_keep = QCheckBox("Сохранить настоящий цвет")
        self.chk_keep.setChecked(str(s.value("frag/keep", "true")) == "true")
        self.chk_keep.setToolTip("Для штампов и цветных надписей — оставить их цвет.\n"
                                 "Если снять — всё станет одного цвета «синей ручки».")
        self.chk_keep.toggled.connect(self.settings_changed)
        mv.addWidget(self.chk_keep)
        mv.addWidget(QLabel("Так вырезалось:"))
        self.lbl_prev = _PreviewLabel()
        self.lbl_prev.doubleClicked.connect(self.open_retouch)
        self.lbl_prev.setObjectName("InkPreview")
        self.lbl_prev.setMinimumSize(200, 90)
        self.lbl_prev.setAlignment(Qt.AlignCenter)
        self.lbl_prev.setToolTip("Вырезанный фрагмент на клетчатом фоне: клетки — это прозрачность.\n"
                                 "Двойной щелчок — ластик, возврат чернил, кисть и пипетка")
        mv.addWidget(self.lbl_prev)
        self.btn_retouch = big_button("Доработать вручную…", self.open_retouch, icon_name="eraser",
                                      tip="Стереть лишнее, вернуть чернила, убрать жёлтые пятна или дорисовать кистью")
        self.btn_retouch.setEnabled(False)
        mv.addWidget(self.btn_retouch)
        self.btn_stamp = big_button("Сохранить как штамп…", self.save_stamp, icon_name="stamp",
                                    tip="Добавить выделенный фрагмент в библиотеку штампов")
        self.btn_stamp.setEnabled(False)
        mv.addWidget(self.btn_stamp)
        self.btn_fragment = big_button("Фрагмент в файл…", self.export_fragment, icon_name="download",
                                       tip="Вырезка с ручными правками. PNG и TIFF сохраняют прозрачность, "
                                           "JPEG добавляет белый фон.")
        self.btn_fragment.setEnabled(False)
        mv.addWidget(self.btn_fragment)
        self.lbl_retouch = QLabel()
        self.lbl_retouch.setObjectName("Muted")
        self.lbl_retouch.setVisible(False)
        mv.addWidget(self.lbl_retouch)
        self.btn_place = big_button("Поставить и взять ещё", self.place_current, icon_name="plus",
                                    tip="Закрепить этот фрагмент на месте и вырезать следующий")
        mv.addWidget(self.btn_place)
        rowl = QHBoxLayout()
        rowl.addWidget(QLabel("Уже поставлено:"))
        rowl.addStretch()
        mv.addLayout(rowl)
        self.lst = QListWidget()
        self.lst.setAccessibleName("Закреплённые фрагменты")
        self.lst.setToolTip("Закреплённые фрагменты. Выделите и нажмите «Убрать», чтобы удалить")
        self.lst.setMaximumHeight(90)
        mv.addWidget(self.lst, 1)
        self.btn_placed_stamp = big_button("", lambda: self.save_stamp(placed=True), icon_name="stamp", ghost=True,
                                           tip="Сохранить выбранный закреплённый фрагмент как штамп")
        self.btn_placed_stamp.setEnabled(False)
        self.lst.currentRowChanged.connect(lambda row: self.btn_placed_stamp.setEnabled(0 <= row < len(self.placed)))
        rowl.addWidget(self.btn_placed_stamp)
        self.btn_remove = big_button("", self.remove_placed, icon_name="x", ghost=True,
                                     tip="Убрать выделенный фрагмент из списка")
        rowl.addWidget(self.btn_remove)
        self.card_mid = mid
        tools_scroll = self.tools_scroll = QScrollArea()
        tools_scroll.setFrameShape(QFrame.NoFrame)
        tools_scroll.setWidgetResizable(True)
        tools_scroll.setWidget(mid)
        tools_scroll.setMinimumWidth(mid.minimumSizeHint().width() + tools_scroll.verticalScrollBar().sizeHint().width())
        tools_scroll.setMaximumWidth(300)
        split.addWidget(tools_scroll)
        # --- куда ---
        g2, v2 = card("Куда", "Переместите фрагмент мышью или стрелками. Shift + стрелки меняют размер")
        self.view_dst = FragmentPageView(source=False)
        self.stamp_overlay = StampOverlay(self, self.view_dst, over_box_images=True)
        self.view_dst.rectChanged.connect(self.dst_rect_changed)
        v2.addWidget(self.view_dst, 1)
        zb2 = zoom_bar(self.view_dst)
        zb2.addWidget(QLabel("Страница:"))
        self.sp_dst = QSpinBox()
        self.sp_dst.setAccessibleName("Страница результата")
        self.sp_dst.setMinimum(1)
        self.sp_dst.setToolTip("Страница, на которую поставить фрагмент")
        self.sp_dst.valueChanged.connect(self.show_dst)
        zb2.addWidget(self.sp_dst)
        self.btn_natural = big_button("1:1", self.natural_size, ghost=True,
                                      tip="Вернуть натуральный размер (как на исходной странице)")
        zb2.addWidget(self.btn_natural)
        self.btn_before = big_button("До", ghost=True, tip="Удерживайте, чтобы увидеть страницу без вставок")
        self.btn_before.pressed.connect(self._show_before)
        self.btn_before.released.connect(self._hide_before)
        self.btn_before.setEnabled(False)
        zb2.addWidget(self.btn_before)
        v2.addLayout(zb2)
        v2.addLayout(angle_bar(self.view_dst, lambda: self.commit("поворот фрагмента")))
        self.strip_dst = PageStrip()
        self.strip_dst.pageSelected.connect(lambda i: self.sp_dst.setValue(i + 1))
        v2.addWidget(self.strip_dst)
        self.card_dst = g2
        split.addWidget(g2)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(2, 1)
        work_layout.addWidget(split, 1)
        lay.addWidget(work, 1)
        where = QHBoxLayout()
        where.addWidget(QLabel("Куда:"))
        self.r_cur = QRadioButton("только эта страница")
        self.r_cur.setChecked(True)
        self.r_all = QRadioButton("все страницы")
        self.r_sel = QRadioButton("страницы:")
        self.ed_pages = QLineEdit()
        self.ed_pages.setAccessibleName("Номера страниц результата")
        self.ed_pages.setPlaceholderText("например 1-3, 5")
        self.ed_pages.setMaximumWidth(160)
        for w in (self.r_cur, self.r_all, self.r_sel, self.ed_pages):
            where.addWidget(w)
        where.addStretch()
        self.r_cur.setToolTip("Фрагмент встанет только на показанную страницу")
        self.r_all.setToolTip("Фрагмент встанет на каждую страницу файла «Куда»")
        self.r_sel.setToolTip("Фрагмент встанет на перечисленные страницы")
        for choice in (self.r_cur, self.r_all, self.r_sel):
            choice.toggled.connect(self._target_changed)
        self.ed_pages.textChanged.connect(lambda: self._target_changed(self.r_sel.isChecked()))
        self.sp_dst.valueChanged.connect(lambda: self._target_changed(self.r_cur.isChecked()))
        lay.addLayout(where)

        self.footer = QWidget()
        bottom = QHBoxLayout(self.footer)
        bottom.setContentsMargins(0, 0, 0, 0)
        self.btn_undo = big_button("", self.undo_stack.undo, icon_name="undo-2", ghost=True,
                                   tip="Отменить последнее изменение (Ctrl + Z)")
        self.btn_redo = big_button("", self.undo_stack.redo, icon_name="redo-2", ghost=True,
                                   tip="Повторить изменение (Ctrl + Shift + Z)")
        for button, signal in ((self.btn_undo, self.undo_stack.canUndoChanged),
                               (self.btn_redo, self.undo_stack.canRedoChanged)):
            button.setEnabled(False)
            signal.connect(button.setEnabled)
            bottom.addWidget(button)
        bottom.addStretch(1)
        self.btn_review = big_button("Открыть результат", self.review_last_export, icon_name="eye",
                                     tip="Проверить последний сохранённый PDF")
        self.btn_review.setEnabled(False)
        bottom.addWidget(self.btn_review)
        self.btn_save = big_button("Сохранить результат…", self.save, primary=True, icon_name="save",
                                   tip="Документ «Куда» с фрагментами и штампами. " + RESULT_HINT)
        bottom.addWidget(self.btn_save)
        root.addWidget(self.footer)
        self.page_tabs.currentChanged.connect(self._layout_pages)
        self.split.splitterMoved.connect(self._remember_split_sizes)
        self._layout_pages()
        self._timer = QTimer(self, singleShot=True, interval=200, timeout=self.recut)
        self.reset_undo()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = event.size().width()
        if self._compact != (width < SIDE_BY_SIDE_WIDTH) or self._tools_tab != (width < TOOLS_TAB_WIDTH):
            self._layout_pages()

    def showEvent(self, event):
        super().showEvent(event)
        self.window().installEventFilter(self)
        self._fit_height(self.window().height())

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Resize and watched is self.window():
            self._fit_height(event.size().height())
        return super().eventFilter(watched, event)

    def _fit_height(self, height):
        short = height < 680
        if self._short == short:
            return
        self._short = short
        margins = (12, 8, 12, 8) if short else (24, 18, 24, 16)
        self.layout().setContentsMargins(*margins)
        self.layout().setSpacing(6 if short else 12)
        self.body.layout().setSpacing(6 if short else 12)
        self.header.sub.setVisible(not short)
        self.header.steps.setVisible(not short)
        for zone in (self.dz_src, self.dz_dst):
            zone.s.setVisible(not short)
            zone.layout().setContentsMargins(14, 3 if short else 10, 14, 3 if short else 10)
        for view in (self.view_src, self.view_dst):
            view.setMinimumHeight(112 if short else 140)
        for card in (self.card_src, self.card_dst):
            card.findChild(QLabel, "Hint").setVisible(not short)

    def _layout_pages(self, *_):
        was_side_by_side = self._compact is False
        self._compact = self.width() < SIDE_BY_SIDE_WIDTH
        self._tools_tab = self.width() < TOOLS_TAB_WIDTH
        with QSignalBlocker(self.page_tabs):
            if was_side_by_side and self._compact:
                focus = self.focusWidget()
                if focus is not None:
                    if self.card_src.isAncestorOf(focus):
                        self.page_tabs.setCurrentIndex(0)
                    elif self.card_dst.isAncestorOf(focus):
                        self.page_tabs.setCurrentIndex(1)
            if not self._tools_tab and self.page_tabs.currentIndex() == 2:
                self.page_tabs.setCurrentIndex(self._last_page_tab)
            self.page_tabs.setTabVisible(2, self._tools_tab)
        self.page_tabs.setVisible(self._compact)
        tab = self.page_tabs.currentIndex()
        if tab in (0, 1):
            self._last_page_tab = tab
        self.card_src.setVisible(not self._compact or tab == 0)
        self.card_dst.setVisible(not self._compact or tab == 1)
        self.tools_scroll.setVisible(not self._tools_tab or tab == 2)
        self.tools_scroll.setMaximumWidth(16777215 if self._tools_tab else 300)
        self.btn_swap.setText("" if self._tools_tab else "Поменять местами")
        self._file_titles()
        self.split.setSizes(self._split_sizes)
        self.btn_save.setText("Сохранить…" if self._tools_tab else "Сохранить результат…")
        self.btn_review.setText("Результат" if self._tools_tab else "Открыть результат")
        self.btn_review.setAccessibleName("Открыть результат")
        self.r_cur.setText("Эта страница" if self._tools_tab else "только эта страница")
        self.r_all.setText("Все" if self._tools_tab else "все страницы")
        self.r_sel.setText("Список" if self._tools_tab else "страницы:")

    def _remember_split_sizes(self, *_):
        sizes = self.split.sizes()
        if not self._compact:
            self._split_sizes = sizes
        elif not self._tools_tab:
            self._split_sizes[1] = sizes[1]

    def _show_before(self):
        if self.dst is None or self._before_overlay is not None:
            return
        original = fragment_page_pixmap(self.dst, self.sp_dst.value() - 1, VIEW_DPI)
        self._before_overlay = self.view_dst.scene().addPixmap(original)
        self._before_overlay.setZValue(100)
        self._before_overlay.setTransformationMode(Qt.SmoothTransformation)

    def _hide_before(self):
        if self._before_overlay is not None:
            self.view_dst.scene().removeItem(self._before_overlay)
            self._before_overlay = None

    # ---------- состояние ----------
    def _pl_tuple(self, p: fr.Placement):
        return (p.src_path, p.src_page, p.src_rect, p.dst_page, p.dst_rect, p.mode, p.sensitivity, p.keep_colors,
                p.retouch, p._png, p.angle)

    def get_state(self):
        return dict(placed=[self._pl_tuple(p) for p in self.placed], src=self.view_src.get_nrect(),
                    dst=self.view_dst.get_nrect(), angle=self.view_dst.get_angle(),
                    mode=self.cb_mode.currentData(), sens=self.sl_sens.value(),
                    keep=self.chk_keep.isChecked(), retouch=self.cur_retouch, retouch_page=self._retouch_page,
                    target=(self.sp_dst.value(), self.r_all.isChecked(), self.r_sel.isChecked(), self.ed_pages.text()),
                    selection_source=(self._source_generation, self.sp_src.value()))

    def set_state(self, st):
        self._loading = True
        self.placed = [fr.Placement(*t[:8], retouch=t[8] if len(t) > 8 else (), _png=t[9] if len(t) > 9 else None,
                                    angle=t[10] if len(t) > 10 else 0)
                       for t in st["placed"]]
        # Закреплённые фрагменты помнят свои файлы. У активной рамки и мазков свой лист-источник.
        source = (self._source_generation, self.sp_src.value())
        same_source = st.get("selection_source", source) == source
        self.cur_retouch = st.get("retouch", ()) if same_source else ()
        self._retouch_page = st.get("retouch_page") if same_source else None
        self.cb_mode.setCurrentIndex(max(0, self.cb_mode.findData(st["mode"])))
        self.sl_sens.setValue(st["sens"])
        self.chk_keep.setChecked(st["keep"])
        if same_source and st["dst"] is not None and "target" in st:
            page, all_pages, selected, ranges = st["target"]
            with QSignalBlocker(self.sp_dst):
                self.sp_dst.setValue(page)
            self.ed_pages.setText(ranges)
            (self.r_all if all_pages else self.r_sel if selected else self.r_cur).setChecked(True)
        self._loading = False
        self.refresh_list()
        self.show_dst()
        if same_source and st["src"] is not None and self.src is not None:
            self.view_src.set_nrect(st["src"], emit=False)
            self.recut(keep_dst=st["dst"])
            self.view_dst.set_angle(st.get("angle", 0), emit=False)
        else:
            self.view_src.remove_box("main")
            self.view_dst.remove_box("main")
            self.cur_rgba = None
            self._ink = None
            self.lbl_prev.clear()
        self._retouch_ui()

    def step_index(self) -> int:
        if not (self.src and self.dst):
            return 0
        if self._saved and self.undo_stack.isClean():
            return 3
        return 2 if (self.placed or self.cur_rgba is not None) else 1

    def accept_files(self, paths):
        if self.fixed_document:
            if len(paths) == 1:
                self.open_src(paths[0])
            elif paths:
                error(self, "Выберите один файл-источник. Фрагмент будет добавлен в открытый черновик.")
        elif len(paths) >= 2:
            if self.open_src(paths[0]):
                self.open_dst(paths[1])
                self.page_tabs.setCurrentIndex(0)
        elif paths:
            if self.src is None:
                self.open_src(paths[0])
            else:
                self.open_dst(paths[0])

    # ---------- направление переноса ----------
    def other_sources(self):
        if self._other is None:
            return ()
        return tuple(p[0] for p in self._other.state["placed"])

    def _other_dirty(self):
        return self._other is not None and not self.undo_stack.other.isClean()

    def is_dirty(self):
        return not self.undo_stack.isClean() or self._other_dirty()

    def _forget_other(self):
        if self._other is not None:
            self.undo_stack.other.clear()
            self._other = None

    def _file_titles(self):
        # В узком окне оставляем место имени файла. Полное имя и путь доступны при наведении.
        for zone, path, title in ((self.dz_src, self.src_path, "Откуда"), (self.dz_dst, self.dst_path, "Куда")):
            if path:
                zone.ico.setVisible(not self._tools_tab)
                short = os.path.splitext(file_label(path))[0]
                zone.t.setText(f"{title}: {short}" if self._tools_tab else zone.accessibleName())
                zone.setToolTip(f"{title} — {os.path.abspath(opened_from(path))}\n{zone.s.text()}")

    def _show_files(self, src_page=None, dst_page=None):
        for zone, path, doc, spin, page in (
                (self.dz_src, self.src_path, self.src, self.sp_src, src_page),
                (self.dz_dst, self.dst_path, self.dst, self.sp_dst, dst_page)):
            if doc is None:
                continue
            zone.set_loaded(f"{file_label(path)} · {len(doc)} стр.")
            if zone is self.dz_src and self._other_dirty():
                zone.s.setText("В обратном направлении есть несохранённые правки")
                zone.setAccessibleDescription(zone.s.text())
            if page is not None:
                with QSignalBlocker(spin):
                    spin.setRange(1, len(doc))
                    spin.setValue(page)
            strip = self.strip_src if zone is self.dz_src else self.strip_dst
            strip.set_document(path, len(doc), (page or spin.value()) - 1)
        self._file_titles()
        self.btn_swap.setEnabled(not self.fixed_document and self.src is not None and self.dst is not None)

    def swap_documents(self):
        if self.fixed_document or self.src is None or self.dst is None:
            return
        if self._timer.isActive():
            self.recut()
        previous = _Direction(
            self.get_state(), self.sp_src.value(), self.sp_dst.value(),
            self.view_src.view_position(), self.view_dst.view_position(),
            self.r_all.isChecked(), self.r_sel.isChecked(), self.ed_pages.text(), self.lst.currentRow(),
            getattr(self, "_stamp_layers", {}), getattr(self, "_saved_stamp_layers", {}),
            self._saved, self._last_export)
        current, self._other = self._other, previous
        self._hide_before()
        self.src, self.dst = self.dst, self.src
        self.src_path, self.dst_path = self.dst_path, self.src_path
        self.undo_stack.swap()
        self._stamp_layers = current.stamps if current else {}
        self._saved_stamp_layers = current.saved_stamps if current else {}
        self._saved = current.saved if current else False
        self._last_export = current.last_export if current else None
        self.btn_review.setEnabled(self._last_export is not None)
        self.btn_review.setToolTip(f"Открыть сохранённый файл {os.path.basename(self._last_export[0])}"
                                   if self._last_export else "Проверить последний сохранённый PDF")
        self.view_src.clear_boxes()
        self.view_dst.clear_boxes()
        self._active_png = self._ink = self._retouch_page = None
        self._show_files(current.src_page if current else previous.dst_page,
                         current.dst_page if current else previous.src_page)
        self.show_src()
        self.ed_pages.setText(current.ranges if current else "")
        (self.r_all if current and current.all_pages else
         self.r_sel if current and current.selected_pages else self.r_cur).setChecked(True)
        # При первой смене начинаем с тех же страниц, но без вставок в другой документ.
        state = current.state if current else dict(previous.state, placed=[], src=None, dst=None,
                                                   retouch=(), retouch_page=None,
                                                   selection_source=(self._source_generation, self.sp_src.value()))
        self.apply_state(state)
        if current:
            self.lst.setCurrentRow(current.row)
        self.page_tabs.setCurrentIndex(0)
        self.view_src.restore_position(current.src_view if current else previous.dst_view)
        self.view_dst.restore_position(current.dst_view if current else previous.src_view)
        self.header.state_changed.emit()

    # ---------- файлы ----------
    def open_src(self, path: str = "") -> bool:
        path = path or ask_open_pdf(self, "Файл, из которого вырезать")
        if not path:
            return False
        path, doc = open_document(self, path)
        if doc is None:
            return False
        if self.view_src.get_nrect() is not None and (
                self.fixed_document or not self._saved or not self.undo_stack.isClean() or self._timer.isActive()):
            lost = "текущее выделение и правки в обратном направлении" if self._other_dirty() else "текущее выделение"
            discard = QMessageBox.question(self, "Заменить источник?",
                                           f"Сбросить {lost} и открыть другой источник?",
                                           QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
        else:
            discard = not self._other_dirty() or confirm_discard(self, "правки в обратном направлении")
        if not discard:
            doc.close()
            return False
        self._forget_other()
        if self.src is not None:
            self.src.close()
        self.src_path, self.src = path, doc
        self._active_png = None
        self._source_generation += 1
        self._timer.stop()
        self.view_src.clear_boxes()
        self.view_dst.remove_box("main")
        self._show_files(src_page=1)
        self.cur_rgba = None
        self._ink = None
        self.lbl_prev.clear()
        self._drop_retouch("открыт другой файл")
        self._retouch_ui()
        self.page_tabs.setCurrentIndex(0)
        self.show_src()
        self.view_src.fit()
        return True

    def open_dst(self, path: str = ""):
        if self.fixed_document and self.dst is not None:
            return
        path = path or ask_open_pdf(self, "Файл, в который вставить")
        if not path:
            return
        path, doc = open_document(self, path)
        if doc is None:
            return
        if self._other_dirty():
            discard = confirm_discard(self, "правки обоих направлений переноса")
        elif self.placed or stamp_output.has_stamp_output(self) or self.view_dst.get_nrect() is not None:
            discard = confirm_discard(self, "размещение фрагментов и штампов")
        else:
            discard = True
        if not discard:
            doc.close()
            return
        self._forget_other()
        if self.dst is not None:
            self.dst.close()
        stamp_output.reset(self)
        self.dst_path, self.dst = path, doc
        self._show_files(dst_page=1)
        self.placed = []
        self.refresh_list()
        self._last_export = None
        self.btn_review.setEnabled(False)
        self.view_dst.clear_boxes()
        self._saved = False
        self.page_tabs.setCurrentIndex(1)
        self.show_dst()
        self.view_dst.fit()
        self.reset_undo()
        if self.view_src.get_nrect() is not None:
            # Выделение могло появиться до открытия получателя. В новой истории
            # первой отменой снимаем вставку, повтор возвращает её вместе с мазками.
            self._last_state.update(src=None, retouch=(), retouch_page=None)
            self.recut()

    def show_src(self, *_):
        if self.src is not None:
            if self._retouch_page is not None and self._retouch_page != self.sp_src.value() - 1:
                self._drop_retouch("другая страница")
            self.view_src.set_page(fragment_page_pixmap(self.src, self.sp_src.value() - 1, VIEW_DPI))
            self.strip_src.select_page(self.sp_src.value() - 1)
            if self.view_src.get_nrect() is not None:
                self._timer.start()

    def show_dst(self, *_):
        if self.dst is None:
            return
        self._hide_before()
        self.btn_before.setEnabled(True)
        page = self.sp_dst.value() - 1
        visible = [pl for pl in self.placed if pl.dst_page == page]
        if visible:
            with fr.apply(self.dst_path, visible) as doc:
                pixmap = fragment_page_pixmap(doc, page, VIEW_DPI)
        else:
            pixmap = fragment_page_pixmap(self.dst, page, VIEW_DPI)
        self.view_dst.set_page(pixmap, page_number=page)
        self.strip_dst.select_page(page)

    # ---------- вырезание ----------
    def src_rect_changed(self, key="main"):
        if not self._loading:
            self._timer.start()
            self.btn_stamp.setEnabled(self.view_src.get_nrect() is not None)
            self.btn_fragment.setEnabled(self.btn_stamp.isEnabled())

    def settings_changed(self, *_):
        if self._loading:
            return
        s = settings()
        s.setValue("frag/mode", self.cb_mode.currentData())
        s.setValue("frag/sens", self.sl_sens.value())
        s.setValue("frag/keep", "true" if self.chk_keep.isChecked() else "false")
        self._timer.start()

    def _params(self):
        return self.cb_mode.currentData(), self.sl_sens.value() / 100, self.chk_keep.isChecked()

    def recut(self, keep_dst: NRect | None = None):
        self._timer.stop()
        nr = self.view_src.get_nrect()
        if self.src is None or nr is None:
            return
        mode, sens, keep = self._params()
        # Рисунок в один пиксель или тонкая граница должны совпадать с итоговым PNG.
        dpi = fr.CUT_DPI if fr.has_paint(self.cur_retouch) else PREVIEW_DPI
        rgba = fr.cut(self.src, self.sp_src.value() - 1, nr, mode, sens, keep, dpi=dpi,
                      retouch=self.cur_retouch)
        # На экране и в PNG поля должны быть одинакового физического размера.
        pad = round(fr.TRIM_PAD * dpi / fr.CUT_DPI)
        self.cur_rgba, self.cur_frac = fr.trim(rgba, pad=pad, retouch=self.cur_retouch)
        self.header.state_changed.emit()
        self._show_preview()
        self._retouch_ui()
        if self.dst is None:
            return
        old = keep_dst or self.view_dst.get_nrect()
        pm = np_to_pixmap(self.cur_rgba)
        page_rect = self.dst[self.sp_dst.value() - 1].rect
        nat = fr.natural_rect(self.src, self.sp_src.value() - 1, nr, self.cur_frac, page_rect)
        new_ink = (self.src_path, self.sp_src.value() - 1, fr.ink_rect(nr, self.cur_frac))
        prev_ink, self._ink = self._ink, new_ink
        if old is None:
            target = nat
        elif keep_dst is not None:
            target = keep_dst
        elif prev_ink is not None:
            # тот же масштаб: стёрли край ластиком / сменили чувствительность — оставшиеся чернила не
            # растягиваются и не сдвигаются (раньше держалась ширина рамки, и фрагмент «вырастал»)
            target = fr.follow_rect(old, prev_ink[2], new_ink[2], same_source=prev_ink[:2] == new_ink[:2],
                                    aspect=fr.page_aspect(self.src[self.sp_src.value() - 1].rect, page_rect))
        else:   # рамка «Куда» без известного масштаба: место и ширина, высота — по пропорциям фрагмента
            w = old.x1 - old.x0
            asp = (nat.y1 - nat.y0) / max(nat.x1 - nat.x0, 1e-6)
            target = NRect(old.x0, old.y0, old.x0 + w, old.y0 + w * asp)
        self.view_dst.set_nrect(target, pm, emit=False)
        if not self._restoring and keep_dst is None:
            self.commit("фрагмент")

    def _show_preview(self):
        a = self.cur_rgba
        h, w = a.shape[:2]
        yy, xx = np.ogrid[:h, :w]
        bg = np.where(((yy // 8 + xx // 8) % 2)[..., None] == 0, 240, 210).astype(np.float32)
        al = a[..., 3:4].astype(np.float32) / 255.0
        img = (bg * (1 - al) + a[..., :3] * al).astype(np.uint8)
        pm = np_to_pixmap(img)
        self.lbl_prev.setPixmap(pm.scaled(self.lbl_prev.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    # ---------- ручная доработка ----------
    def _retouch_ui(self):
        self.btn_retouch.setEnabled(self.cur_rgba is not None)
        self.btn_stamp.setEnabled(self.view_src.get_nrect() is not None)
        self.btn_fragment.setEnabled(self.btn_stamp.isEnabled())
        n = len(self.cur_retouch)
        self.lbl_retouch.setText(f"Ручных правок: {n}" if n else "")
        self.lbl_retouch.setToolTip("Правки сохраняются при смене чувствительности, режима и рамки; "
                                    "сбрасываются при смене страницы или файла «Откуда»")
        self.lbl_retouch.setVisible(bool(n))

    def _drop_retouch(self, why: str):
        if self.cur_retouch:
            self.cur_retouch, self._retouch_page = (), None
            self._retouch_ui()
            info(self, f"Ручные правки фрагмента сброшены: {why}.")
        self._retouch_page = None

    def open_retouch(self):
        nr = self.view_src.get_nrect()
        if self.src is None or nr is None or self.cur_rgba is None:
            return error(self, "Сначала обведите фрагмент на странице «Откуда».")
        from .retouch_dialog import RetouchDialog
        mode, sens, keep = self._params()
        dlg = RetouchDialog(self, self.src, self.sp_src.value() - 1, nr, mode, sens, keep, self.cur_retouch)
        self._retouch_dlg = dlg           # для проверок и снимков экрана
        try:
            if dlg.exec() != RetouchDialog.Accepted:
                return
            new = dlg.strokes()
        finally:
            self._retouch_dlg = None
            dlg.deleteLater()
        if new == self.cur_retouch:
            return
        if self.dst is None:
            self._last_state = self.get_state()
        self.cur_retouch = new
        self._retouch_page = self.sp_src.value() - 1 if new else None
        self.recut()       # пересчёт предпросмотра и фрагмента на странице «Куда» + шаг отмены
        if self.dst is None:
            self.commit("доработка штампа")

    def natural_size(self):
        nr = self.view_src.get_nrect()
        cur = self.view_dst.get_nrect()
        if self.cur_rgba is None or nr is None or cur is None:
            return
        nat = fr.natural_rect(self.src, self.sp_src.value() - 1, nr, self.cur_frac,
                              self.dst[self.sp_dst.value() - 1].rect, at=(cur.x0, cur.y0))
        self.view_dst.set_nrect(nat, np_to_pixmap(self.cur_rgba), emit=False)
        self.commit("натуральный размер")

    def dst_rect_changed(self, key="main"):
        if not self._loading:
            self.commit("место фрагмента")

    def _target_changed(self, active):
        # Пока рамка не закреплена, выбор страниц меняет сам результат экспорта.
        if active and not self._loading and self.view_dst.get_nrect() is not None:
            self.commit("страницы для фрагмента")

    # ---------- список ----------
    def target_pages(self) -> list[int]:
        """Куда ставить текущий фрагмент: эта страница, все или список «1-3, 5»."""
        if self.dst is None:
            return []
        n = len(self.dst)
        if self.r_all.isChecked():
            return list(range(n))
        if self.r_sel.isChecked():
            # «1-3, 2» — вторая страница один раз
            return sorted({i for g in pages.parse_ranges(self.ed_pages.text(), n) for i in g})
        return [self.sp_dst.value() - 1]

    def _copies(self, pl: fr.Placement) -> list[fr.Placement]:
        return [replace(pl, dst_page=i) for i in self.target_pages()]

    def _current_png(self):
        area = self.view_src.get_nrect()
        if self.src is None or area is None:
            raise PdfError("Обведите фрагмент на странице источника.")
        params = self._params()
        key = (self._source_generation, self.sp_src.value(), area, params, self.cur_retouch)
        if self._active_png is not None and self._active_png[0] == key:
            return self._active_png[1]
        rgba = fr.cut(self.src, self.sp_src.value() - 1, area, *params, retouch=self.cur_retouch)
        if fr.empty_cut(rgba, self.cur_retouch):
            raise PdfError("В рамке ничего не найдено. Измените выделение или режим вырезания.")
        png = fr.to_png_bytes(fr.trim(rgba, retouch=self.cur_retouch)[0])
        self._active_png = (key, png)
        return png

    def save_stamp(self, *, placed=False):
        from ..core.stamps import save_stamp

        try:
            if placed:
                row = self.lst.currentRow()
                if not 0 <= row < len(self.placed):
                    raise PdfError("Выберите закреплённый фрагмент в списке.")
                pl = self.placed[row]
                png, path, page = pl.png(), pl.src_path, pl.src_page + 1
            else:
                png, path, page = self._current_png(), self.src_path, self.sp_src.value()
            title = os.path.splitext(os.path.basename(opened_from(path)))[0]
            name, ok = QInputDialog.getText(self, "Сохранить как штамп", "Название штампа",
                                            text=f"{title} — стр. {page}")
            if ok:
                stamp = save_stamp(name, png)
                info(self, f"Штамп «{stamp.name}» сохранён в библиотеке.")
        except Exception as exc:
            error(self, str(exc))

    def current_placement(self) -> fr.Placement | None:
        if self._timer.isActive():
            # При быстром сохранении сразу после выделения не брать прошлый предпросмотр.
            self.recut()
        s, d = self.view_src.get_nrect(), self.view_dst.get_nrect()
        if self.src is None or self.dst is None or s is None or d is None or self.cur_rgba is None:
            return None
        mode, sens, keep = self._params()
        return fr.Placement(self.src_path, self.sp_src.value() - 1, s, self.sp_dst.value() - 1, d, mode, sens, keep,
                            retouch=self.cur_retouch, angle=self.view_dst.get_angle())

    def place_current(self):
        pl = self.current_placement()
        if pl is None:
            return error(self, "Сначала обведите фрагмент на странице «Откуда» и откройте PDF «Куда».")
        if self._cur_empty():
            # рамка пустая, нулевая или за краем страницы — ставить нечего, а не «закреплено»
            return error(self, "В рамке ничего не найдено. Обведите фрагмент на странице «Откуда» "
                               "или выберите другой цвет в «Что вырезать».")
        try:
            pl.check_on_page()
            copies = self._copies(pl)
            # Все страницы и история отмены используют один снимок открытого донора.
            png = self._current_png()
            for copy in copies:
                copy._png = png
        except Exception as e:
            return error(self, str(e))
        self.placed.extend(copies)
        self.view_src.remove_box("main")
        self.view_dst.remove_box("main")
        self.cur_rgba = None
        self._ink = None
        self.cur_retouch, self._retouch_page = (), None
        self.lbl_prev.clear()
        self._retouch_ui()
        self.refresh_list()
        self.show_dst()
        self.commit("фрагмент поставлен")
        self.page_tabs.setCurrentIndex(0)
        self.view_src.setFocus()
        if len(copies) == 1:
            info(self, "Фрагмент закреплён. Обведите следующий или сохраните результат.")
        else:
            info(self, f"Фрагмент закреплён на {len(copies)} стр. Обведите следующий или сохраните результат.")

    def remove_placed(self):
        r = self.lst.currentRow()
        if 0 <= r < len(self.placed):
            del self.placed[r]
            self.refresh_list()
            self.show_dst()
            self.commit("фрагмент убран")

    def refresh_list(self):
        self.lst.clear()
        for p in self.placed:
            self.lst.addItem(f"{os.path.basename(p.src_path)} стр.{p.src_page + 1} → стр.{p.dst_page + 1} "
                             f"({FRAGMENT_MODES.get(p.mode, p.mode)})" + (" · вручную" if p.retouch else ""))

    # ---------- сохранение ----------
    def _cur_empty(self) -> bool:
        """В рамке «Откуда» ничего не вырезалось (тот же порог, что у «Поставить и взять ещё»)."""
        return self.cur_rgba is not None and fr.empty_cut(self.cur_rgba, self.cur_retouch)

    def all_placements(self) -> list[fr.Placement]:
        cur = self.current_placement()
        if cur is None or self._cur_empty():
            return list(self.placed)
        cur._png = self._current_png()
        return self.placed + self._copies(cur)

    def export_inputs(self):
        return image_export.protected_inputs((self.src_path, self.dst_path, *(p.src_path for p in self.placed),
                                              *self.other_sources()))

    def export_fragment(self, out: str = ""):
        try:
            png = self._current_png()
            out = out or ask_save(self, safe_output_path(self.src_path, "фрагмент", ".png"), FRAGMENT_FILTER)
            if not out:
                return
            if self.check_fragment_export:
                self.check_fragment_export(out)
            dpi = image_export.render_dpi(self.src[self.sp_src.value() - 1], fr.CUT_DPI)
            image_export.save_fragment(png, out, dpi=dpi, inputs=self.export_inputs())
        except Exception as exc:
            return error(self, str(exc))
        info(self, f"Фрагмент сохранён в {os.path.basename(out)}.",
             action=("Открыть папку", lambda: open_folder(out)))

    def save(self, out: str = ""):
        try:
            pls = self.all_placements()
        except Exception as e:
            return error(self, str(e))
        if self.dst is not None and not pls and self._cur_empty():
            # иначе сохранялся файл без видимой вставки, а сообщение говорило «Поставлено фрагментов: 1»
            return error(self, "В рамке ничего не найдено. Обведите фрагмент на странице «Откуда» "
                               "или выберите другой цвет в «Что вырезать».")
        if self.dst is None or not (pls or stamp_output.has_stamp_output(self)):
            return error(self, "Нечего сохранять: откройте оба PDF и обведите фрагмент.")
        suffix = "с_фрагментами" if pls else stamp_output.stamp_suffix(self)
        out = out or ask_save(self, safe_output_path(self.dst_path, suffix), RESULT_FILTER)
        if not out:
            return
        original_stamp = review_stamp(self.dst_path)
        page = self.sp_dst.value() - 1
        inputs = self.export_inputs()
        try:
            writer = (lambda path: fr.apply(self.dst_path, pls, path).close()) if pls else None
            with result_pdf(self, out, page, inputs) as path:
                stamp_output.write(self, path, writer, source=self.dst_path, inputs=inputs)
        except Cancelled:
            return
        except Exception as e:  # noqa: BLE001
            log.exception("Вырезать и перенести")
            return error(self, str(e))
        fmt = image_export.output_format(out)
        if fmt in ("PDF", "TIFF") or len(self.dst) == 1:
            stamp_output.mark_saved(self)
            self.mark_saved()
            self._saved = True
        if fmt != "PDF":
            self._last_export = None
            self.btn_review.setEnabled(False)
            scope = f"Все страницы ({len(self.dst)})" if fmt == "TIFF" else f"Страница {page + 1}"
            return info(self, f"{scope} · {os.path.basename(out)}", action=("Открыть папку", lambda: open_folder(out)))
        changes = {}
        for placement in pls:
            changes.setdefault(placement.dst_page, []).append(placement.dst_rect)
        for item in stamp_output.placements_for_screen(self):
            changes.setdefault(item.page, []).append(item.rect)
        if not changes:
            self._last_export = None
            self.btn_review.setEnabled(False)
            return info(self, f"Сохранён файл {os.path.basename(out)} без штампов.")
        self._last_export = (out, self.dst_path, changes, min(changes), (review_stamp(out), original_stamp))
        self.btn_review.setEnabled(True)
        self.btn_review.setToolTip(f"Открыть сохранённый файл {os.path.basename(out)}")
        info(self, f"Сохранён {os.path.basename(out)}. Страниц с изменениями: {len(changes)}. "
             f"Поставлено фрагментов: {len(pls)}, штампов: {stamp_output.count_for_screen(self)}.",
             action=("Открыть результат", lambda export=self._last_export: open_fragment_review(self, *export)))

    def review_last_export(self):
        if self._last_export is not None:
            open_fragment_review(self, *self._last_export)

    # ---------- подсказка ----------
    def tour_steps(self):
        from .tour import Step

        def pane_step(pane, target, title, text):
            def reveal():
                if self._compact and self.page_tabs.isTabVisible(pane):
                    self.page_tabs.setCurrentIndex(pane)
            return Step(target, title, text, prepare=reveal, reveal_from=self.split)

        return [
            Step(None, "Вырезать и перенести", "Выделите участок страницы и поставьте его в другой PDF — целиком "
                 "или без белого фона."),
            Step(self.dz_src, "1. Откуда", "Откройте PDF, в котором есть нужный участок."),
            Step(self.dz_dst, "…и куда", "Откройте PDF для вставки. Можно тот же самый файл. "
                 "Кнопка «Поменять местами» меняет направление переноса. Правки каждого направления "
                 "останутся в окне. Сохраните каждый результат отдельно."),
            pane_step(0, self.card_src, "2. Выделите участок", "Обведите участок мышью или перейдите к странице "
                      "клавишей Tab и нажмите Enter. Стрелки двигают рамку, Shift со стрелками меняет размер."),
            pane_step(2, self.cb_mode, "Что оставить", "Выберите, что вырезать: чернила определённого цвета, "
                      "цветной штамп, всё кроме белого или участок как есть, вместе с бумагой."),
            pane_step(2, self.lbl_prev, "Проверьте", "Клетки показывают прозрачный фон. В окне «Доработать вручную» "
                      "можно стереть лишнее, вернуть чернила и убрать жёлтые пятна. "
                      "Для тонких линий выберите кисть от 1 пикселя. Пипетка берёт цвет щелчком по штриху."),
            pane_step(2, self.btn_stamp, "Сохраните штамп", "Сохраните выделенный фрагмент для других документов. "
                      "Для закреплённого фрагмента выберите его в списке и нажмите рядом значок сохранения."),
            pane_step(1, self.card_dst, "Поставьте на место", "Перетащите вставку мышью или подвиньте стрелками. "
                      "Потяните за синий уголок или нажмите Shift со стрелкой, чтобы изменить размер. "
                      "Кнопка «1:1» вернёт исходный размер."),
            Step(self.r_cur, "На несколько страниц", "Тот же фрагмент можно поставить на эту страницу, на все "
                 "или на список, например «1-3, 5» — как на экране «Картинка»."),
            Step(self.btn_save, "3. Сохраните", RESULT_HINT + " Для отдельной вырезки нажмите «Фрагмент в файл…»."),
        ]
