"""Сортировка страниц PDF по номерам и текстовым меткам."""
from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap, QTransform
from PySide6.QtWidgets import (QAbstractItemView, QBoxLayout, QButtonGroup, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressDialog,
                               QRadioButton, QScrollArea, QSplitter, QStackedWidget, QStyledItemDelegate, QTabBar, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ..core import numbers, sorting
from ..core.logsetup import log
from ..core.pdfutil import Cancelled, NRect, PdfError, file_stamp, human_error, safe_output_path
from . import stamp_output, style
from .stamp_overlay import StampOverlay
from .infra import UndoMixin, load_rect, run_task, save_rect, settings
from .chrome import Collapsible, DropZone, ScreenHeader
from .templbar import TemplateBar
from .thumbs import ThumbLoader, page_pixmap, placeholder_icon, visible_rows
from ..core.intake import file_label, is_pdf
from .widgets import open_document, open_folder, PageView, ask_open_pdf, ask_save, big_button, error, info, zoom_bar

HELP = ("Откройте PDF. Номер страницы впишите в таблицу (двойной щелчок) или нажмите «Распознать номера» — "
        "перед этим нарисуйте на странице справа зелёную зону, где написан номер (для страниц другого вида — зону 2). "
        "Повторы — красные, неуверенно распознанные — оранжевые (проверьте!). Ctrl+Z — отменить.")

FILTERS = (("all", "Все страницы"), ("missing", "Пропуски"), ("duplicate", "Повторы"), ("unsure", "Неуверенные"))

DEFAULT_ZONE = NRect(0.345, 0.218, 0.455, 0.256)


class _SortScroll(QScrollArea):
    def sizeHint(self):
        size = super().sizeHint()
        # Внешний QScrollArea учитывает предпочитаемую высоту даже у растяжимого виджета.
        # На низком экране сначала прокручиваем инструменты, оставляя экспорт на месте.
        size.setHeight(self.minimumSizeHint().height())
        return size


class LabelDelegate(QStyledItemDelegate):
    """Tab продолжает ввод в следующем видимом поле «Номер / метка» после пересортировки."""

    def eventFilter(self, editor, event):
        if event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            # Пересортировка заменяет ячейки. До следующего клика записываем метку
            # и закрываем её редактор, пока отложенный сигнал Qt ещё не поставлен в очередь.
            self.commitData.emit(editor)
            self.closeEditor.emit(editor, QStyledItemDelegate.NoHint)
            return True
        if event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            tab = self.parent()
            step = -1 if event.key() == Qt.Key_Backtab or event.modifiers() & Qt.ShiftModifier else 1
            following = tab.following_pages(step)
            self.commitData.emit(editor)
            self.closeEditor.emit(editor, QStyledItemDelegate.NoHint)
            rows = {tab.table.item(r, 0).data(Qt.UserRole): r for r in range(tab.table.rowCount())
                    if not tab.table.isRowHidden(r)}
            next_row = next((rows[p] for p in following if p in rows), None)
            if next_row is not None:
                tab.table.setCurrentCell(next_row, 1)
                tab.table.editItem(tab.table.currentItem())
            return True
        return super().eventFilter(editor, event)


class SortTab(QWidget, UndoMixin):
    def __init__(self):
        super().__init__()
        self.init_undo()
        self.doc = None
        self.path = ""
        self.loader: ThumbLoader | None = None
        self.unsure: set[int] = set()   # страницы с неуверенным распознаванием
        self._icons: dict[int, QIcon] = {}
        self.tpl_names: dict[int, str] = {}
        self.issue_pages = set()
        self._reading = None
        self._saved = False
        self.rotations: dict[int, int] = {}
        self._base_rot: dict[int, int] = {}
        self._raw_thumbs: dict[int, object] = {}
        self.zones = {"zone": load_rect("sort/zone1", DEFAULT_ZONE), "zone2": load_rect("sort/zone2", None)}
        self._compact = self._short = self._narrow_table = None
        self._split_sizes = [450, 550]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 16)
        lay.setSpacing(12)
        self.header = ScreenHeader("Сортировка страниц",
                                   "Задайте страницам номера или текстовые метки и сохраните PDF по порядку. Номера можно взять из текста или распознать на скане.",
                                   ["Откройте файл", "Проверьте метки", "Сохраните по порядку"])
        lay.addWidget(self.header)
        top = self.file_controls = QHBoxLayout()
        top.setSpacing(10)
        self.dz = DropZone("Файл для сортировки", "Перетащите сюда документ или нажмите, чтобы выбрать")
        self.dz.clicked.connect(self.open)
        self.dz.files.connect(lambda ps: self.open(ps[0]))
        top.addWidget(self.dz, 1)
        self.btn_recognize = big_button("🔢 Распознать номера", self.recognize)
        self.btn_guess = big_button("🔎 Из текста PDF", self.guess, ghost=True)
        self.btn_order = big_button("Упорядочить", self.sort_table, icon_name="arrow-up-down",
                                    tip="Показать страницы в порядке сохранения")
        reading = QHBoxLayout()
        reading.addWidget(self.btn_recognize)
        reading.addWidget(self.btn_guess)
        top.addLayout(reading)
        lay.addLayout(top)
        self.work_scroll = _SortScroll()
        self.work_scroll.setFrameShape(QFrame.NoFrame)
        self.work_scroll.setWidgetResizable(True)
        body = QWidget()
        work = QVBoxLayout(body)
        work.setContentsMargins(0, 0, 0, 0)
        self.work_scroll.setWidget(body)
        lay.addWidget(self.work_scroll, 1)
        self.tools_layout = QHBoxLayout()
        controls = self.order_controls = QHBoxLayout()
        controls.setSpacing(4)
        self.tools_layout.addLayout(controls)
        work.addLayout(self.tools_layout)
        self.direction = QComboBox()
        self.direction.addItems(["По возрастанию", "По убыванию"])
        self.direction.setAccessibleName("Порядок сортировки PDF и CSV")
        self.direction.setToolTip("Одинаковые номера сохраняют исходный порядок. Пустые остаются в конце.")
        self.direction.currentIndexChanged.connect(self.sort_table)
        order = self.order_fields = QHBoxLayout()
        order.setSpacing(4)
        order.addWidget(self.direction)
        order.addWidget(self.btn_order)
        controls.addLayout(order)
        # Без подписи: на узком окне macOS строка с «Следующая для проверки» уже упирается в край.
        self.btn_left = big_button("", lambda: self.rotate_current(-90), icon_name="rotate-ccw",
                                   tip="Повернуть показанную страницу против часовой стрелки")
        self.btn_left.setAccessibleName("Влево")
        self.btn_rot = big_button("", lambda: self.rotate_current(90), icon_name="rotate-cw",
                                  tip="Повернуть показанную страницу по часовой стрелке")
        self.btn_rot.setAccessibleName("Вправо")
        turns = QHBoxLayout()
        turns.setSpacing(4)
        turns.addWidget(self.btn_left)
        turns.addWidget(self.btn_rot)
        turns.addStretch()
        controls.addLayout(turns)
        self.btn_next = big_button("Следующая для проверки", self._review_next, icon_name="scan-search",
                                   tip="Перейти к пропущенному, повторному или неуверенно распознанному номеру")
        self.btn_confirm = big_button("Номер верен", self.confirm_number, icon_name="check",
                                      tip="Подтвердить неуверенно распознанный номер выбранной страницы")
        check = QHBoxLayout()
        check.setSpacing(4)
        check.addWidget(self.btn_next)
        check.addWidget(self.btn_confirm)
        self.tools_layout.addLayout(check)
        self.tbar = TemplateBar(self.capture_template)
        self.tbar.applied.connect(self.apply_template)
        self.tbar.cb.setAccessibleName("Шаблон страниц")
        self.tbar.chk_auto.setAccessibleName(self.tbar.chk_auto.text())
        self.template_controls = self.tbar.layout().itemAt(0).layout()
        self._template_label = self.template_controls.itemAt(0).widget()
        template_buttons = QHBoxLayout()
        template_buttons.setSpacing(1)
        for button in self.tbar.buttons.values():
            self.template_controls.removeWidget(button)
            template_buttons.addWidget(button)
        self.template_controls.insertLayout(2, template_buttons)

        self.panel_tabs = QTabBar()
        self.panel_tabs.setAccessibleName("Режим просмотра сортировки")
        self.panel_tabs.setFocusPolicy(Qt.StrongFocus)
        self.panel_tabs.addTab("Список страниц")
        self.panel_tabs.addTab("Просмотр PDF")
        self.panel_tabs.setExpanding(False)
        work.addWidget(self.panel_tabs)
        split = self.split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.table = QTableWidget(0, 3)
        self.table.setItemDelegateForColumn(1, LabelDelegate(self))
        self.table.setHorizontalHeaderLabels(["Страница", "Номер / метка", "Примечание"])
        self.table.setIconSize(QSize(60, 84))
        self.table.verticalHeader().setDefaultSectionSize(90)
        self.table.setColumnWidth(2, 88)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setStyleSheet("QTableWidget { font-size: 16px; }")
        self.table.itemChanged.connect(self.item_edited)
        self.table.currentCellChanged.connect(lambda r, *_: self.show_page(r))
        self.table.currentCellChanged.connect(lambda *_: self.sync_actions())
        self.table.verticalScrollBar().valueChanged.connect(self.request_thumbs)
        list_panel = self.list_panel = QWidget()
        list_panel.setMinimumWidth(330)
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(0, 0, 0, 0)
        self.issue_filter = QComboBox()
        self.issue_filter.setAccessibleName("Фильтр страниц для проверки")
        self.issue_filter.setToolTip("Выбирает страницы для проверки. При сохранении в PDF и CSV войдут все страницы.")
        for key, title in FILTERS:
            self.issue_filter.addItem(f"{title} (0)", key)
        self.filtered_pages = {}
        self.issue_filter.currentIndexChanged.connect(self.apply_filter)
        list_layout.addWidget(self.issue_filter)
        list_layout.addWidget(self.table, 1)
        split.addWidget(list_panel)
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        self.view = PageView()
        self._stamp_layout = None
        self.stamp_overlay = StampOverlay(self, self.view, layout=self.export_layout, output_page=self.output_page)
        self.empty_hint = QLabel("Нет страниц для проверки по этому фильтру.")
        self.empty_hint.setAlignment(Qt.AlignCenter)
        self.empty_hint.setWordWrap(True)
        self.preview_stack = QStackedWidget()
        self.preview_stack.addWidget(self.view)
        self.preview_stack.addWidget(self.empty_hint)
        self.view.active = "zone"
        self.view.rectChanged.connect(self.zone_changed)
        rv.addWidget(self.preview_stack, 1)
        self.preview_controls = QHBoxLayout()
        self.preview_controls.addLayout(zoom_bar(self.view))
        zones = QHBoxLayout()
        zones.setSpacing(4)
        self.r_z1 = QRadioButton("Зона номера")
        self.r_z2 = QRadioButton("Зона 2")
        self.r_z2.setToolTip("Расположение номера на страницах другого вида")
        self.r_z1.setChecked(True)
        g = QButtonGroup(self)
        for b in (self.r_z1, self.r_z2):
            g.addButton(b)
            zones.addWidget(b)
        self.r_z1.toggled.connect(lambda on: setattr(self.view, "active", "zone" if on else "zone2"))
        zones.addWidget(big_button("", self.clear_zone2, icon_name="x", tip="Убрать зону 2"))
        self.preview_controls.addLayout(zones)
        rv.addLayout(self.preview_controls)
        split.addWidget(right)
        split.setSizes(self._split_sizes)
        work.addWidget(split, 1)

        self.advanced = Collapsible("Дополнительно: шаблоны страниц")
        self.advanced.add(self.tbar)
        work.addWidget(self.advanced)
        self.zone_bar = right
        bottom = self.export_controls = QHBoxLayout()
        self.stat = QLabel("")
        self.stat.setObjectName("Muted")
        self.stat.setWordWrap(True)
        bottom.addWidget(self.stat, 1)
        self.btn_csv = big_button("📋 Сохранить список (CSV)…", self.save_csv)
        self.btn_save = big_button("💾 Сохранить отсортированный PDF…", self.save, primary=True)
        exports = QHBoxLayout()
        exports.addWidget(self.btn_csv)
        exports.addWidget(self.btn_save)
        bottom.addLayout(exports)
        lay.addLayout(bottom)
        self.panel_tabs.currentChanged.connect(self._show_panel)
        split.splitterMoved.connect(self._remember_sizes)
        self._size_buttons = (
            (self.btn_recognize, "Распознать номера", "Распознать"),
            (self.btn_guess, "Из текста PDF", "Из текста"),
            (self.btn_next, "Следующая для проверки", "Проверить ещё"),
            (self.btn_confirm, "Номер верен", "Верно"),
            (self.btn_csv, "Сохранить список (CSV)…", "Список CSV…"),
            (self.btn_save, "Сохранить отсортированный PDF…", "Сохранить PDF…"),
        )
        self.sync_actions()

    def showEvent(self, event):
        super().showEvent(event)
        viewport = self.parentWidget()
        if viewport is not None:
            viewport.installEventFilter(self)
            self._fit_workspace(viewport.size())

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Resize and watched is self.parentWidget():
            self._fit_workspace(event.size())
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.parentWidget() is None:
            self._fit_workspace(event.size())

    def _fit_workspace(self, size):
        compact, short = size.width() < 990, size.height() < 670
        narrow_table = size.width() < 560
        if compact != self._compact or short != self._short:
            compact_list = compact and short
            self.header.set_compact_offer(compact_list)
            # На низком экране вначале показываем сам документ. Кнопки проверки и
            # шаблоны доступны ниже, а экспорт закреплён вне прокручиваемой области.
            work = self.work_scroll.widget().layout()
            work.removeItem(self.tools_layout)
            work.insertLayout(2 if compact_list else 0, self.tools_layout)
            self.table.setMinimumHeight(146 if compact_list else 0)
            self.table.setIconSize(QSize(34, 44) if compact_list else QSize(60, 84))
            self.table.verticalHeader().setDefaultSectionSize(48 if compact_list else 90)
        self.order_fields.setDirection(QBoxLayout.TopToBottom if size.width() < 400 else QBoxLayout.LeftToRight)
        if narrow_table != self._narrow_table or short != self._short:
            side = 6 if narrow_table else (12 if short else 24)
            self.layout().setContentsMargins(side, 8 if short else 18, side, 8 if short else 16)
        if narrow_table != self._narrow_table:
            self._narrow_table = narrow_table
            self.list_panel.setMinimumWidth(310 if narrow_table else 330)
            self.table.setColumnWidth(0, 96 if narrow_table else 126)
            self.table.setColumnWidth(1, 130 if narrow_table else 164)
            self.table.setColumnWidth(2, self.table.horizontalHeader().minimumSectionSize() if narrow_table else 88)
            # На Cocoa системные кнопки, фокусная рамка и полоса прокрутки
            # шире. Переносим группы, чтобы у каждой оставалось место.
            direction = QBoxLayout.TopToBottom if narrow_table else QBoxLayout.LeftToRight
            for controls in (self.file_controls, self.order_controls, self.preview_controls,
                             self.template_controls, self.export_controls):
                controls.setDirection(direction)
            self.tbar.chk_auto.setText("Автовыбор шаблона" if narrow_table else "Определять шаблон каждой страницы")
        self.tools_layout.setDirection(QBoxLayout.TopToBottom if size.width() < 760 else QBoxLayout.LeftToRight)
        self._template_label.setVisible(size.width() >= 640)
        self.tbar.cb.setMinimumWidth(90 if size.width() < 640 else (130 if compact else 200))
        if compact != self._compact:
            self._compact = compact
            self.panel_tabs.setVisible(compact)
            self._show_panel(self.panel_tabs.currentIndex())
            for button, full, brief in self._size_buttons:
                button.setText(brief if compact else full)
                button.setAccessibleName(full)
            for key, name in (("save", "Сохранить"), ("export", "Экспорт"), ("import", "Импорт")):
                button = self.tbar.buttons[key]
                button.setAccessibleName(button.toolTip())
                button.setText("" if compact else name)
        if short != self._short:
            self._short = short
            self.layout().setSpacing(6 if short else 12)
            self.header.sub.setVisible(not short)
            self.header.steps.setVisible(not short)
            self.dz.s.setVisible(not short)
            self.dz.layout().setContentsMargins(14, 3 if short else 10, 14, 3 if short else 10)

    def _show_panel(self, index):
        self.list_panel.setVisible(not self._compact or index == 0)
        self.zone_bar.setVisible(not self._compact or index == 1)
        if not self._compact:
            self.split.setSizes(self._split_sizes)

    def _remember_sizes(self):
        if not self._compact:
            self._split_sizes = self.split.sizes()

    def _review_next(self):
        if self._compact:
            self.panel_tabs.setCurrentIndex(0)
        self.next_issue()

    # ---------- Ctrl+Z ----------
    def get_state(self):
        if not self.doc:
            return None
        order = [self.table.item(r, 0).data(Qt.UserRole) for r in range(self.table.rowCount())]
        return dict(order=order, values=self.values_by_page(), unsure=set(self.unsure), direction=self.direction.currentIndex(),
                    templates=dict(self.tpl_names), rotations=dict(self.rotations))

    def set_state(self, st):
        if not st:
            return
        changed = {p for p, (now, before) in enumerate(zip(self.values_by_page(), st["values"])) if now != before}
        changed.update(self.unsure.symmetric_difference(st["unsure"]))
        self.unsure = set(st["unsure"])
        self.tpl_names = dict(st.get("templates", {}))
        old_rotations = self.rotations
        self.rotations = {int(k): int(v) % 360 for k, v in st.get("rotations", {}).items() if int(v) % 360}
        turned = {p for p in old_rotations.keys() | self.rotations.keys() if old_rotations.get(p) != self.rotations.get(p)}
        changed.update(turned)
        self._apply_rotations(turned)
        with QSignalBlocker(self.direction):
            self.direction.setCurrentIndex(st.get("direction", 0))
        self._fill(st["order"], st["values"], selected=next(iter(changed)) if len(changed) == 1 else None)
        for page in turned:
            self._paint_thumb(page)

    # ---------- загрузка ----------
    def open(self, path: str = ""):
        path = path or ask_open_pdf(self)
        if not path:
            return
        try:
            initial_stamp = file_stamp(path) if is_pdf(path) else None
        except OSError:
            initial_stamp = None
        path, doc = open_document(self, path)
        if doc is None:
            return
        try:
            stamp = file_stamp(path)
            sorting.check_source(path, initial_stamp)
        except (PdfError, OSError) as exc:
            doc.close()
            return error(self, human_error(exc))
        if self.is_dirty():
            box = QMessageBox(QMessageBox.Question, "Открыть другой документ?",
                              f"Сохранить текущий порядок страниц в «{file_label(self.path)}»?",
                              QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, self)
            box.button(QMessageBox.Save).setText("Сохранить PDF…")
            box.button(QMessageBox.Discard).setText("Пропустить")
            box.button(QMessageBox.Cancel).setText("Отмена")
            box.setDefaultButton(QMessageBox.Save)
            answer = box.exec()
            if answer == QMessageBox.Save:
                self.save()
            if answer != QMessageBox.Discard and (answer != QMessageBox.Save or self.is_dirty()):
                doc.close()
                return
        if self._reading is not None:
            self._reading.cancelled = True
            self._reading = None
        if self.doc is not None:
            self.doc.close()
        stamp_output.reset(self)
        self.path, self.doc, self.stamp = path, doc, stamp
        self._displayed_page = None
        self.dz.set_loaded(f"{file_label(path)} · {len(self.doc)} стр.")
        self.unsure = set()
        self._saved = False
        self.tpl_names = {}
        self._icons = {}
        self._raw_thumbs = {}
        self.rotations = {}
        self._base_rot = {}
        if self.loader:
            self.loader.stop()
        self.loader = ThumbLoader(path, 30)
        self.loader.ready.connect(self.thumb_ready)
        with QSignalBlocker(self.direction):
            self.direction.setCurrentIndex(0)
        with QSignalBlocker(self.issue_filter):
            self.issue_filter.setCurrentIndex(0)
        self._fill(list(range(len(self.doc))), sorting.guess_all(self.doc), preserve=False)
        self.reset_undo()

    def following_pages(self, step):
        """Порядок обхода видимых страниц до изменения метки и перестановки строк."""
        count = self.table.rowCount()
        current = self.table.currentRow()
        rows = ((current + step * offset) % count for offset in range(1, count))
        return [self.table.item(row, 0).data(Qt.UserRole) for row in rows if not self.table.isRowHidden(row)]

    def _fill(self, order, values, preserve=True, selected=None):
        self._stamp_layout = None
        current = self.table.item(self.table.currentRow(), 0)
        if selected is None:
            selected = current.data(Qt.UserRole) if preserve and current is not None else order[0]
        following = self.following_pages(1) if preserve and self.issue_filter.currentData() != "all" else ()
        self.table.blockSignals(True)
        self.table.setRowCount(len(order))
        ph = placeholder_icon()
        for r, p in enumerate(order):
            it = QTableWidgetItem(self._icons.get(p, ph), f"стр. {p + 1}")
            it.setData(Qt.UserRole, p)
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(r, 0, it)
            self.table.setItem(r, 1, QTableWidgetItem(values[p] or ""))
            n = QTableWidgetItem("")
            n.setFlags(n.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(r, 2, n)
        row = order.index(selected) if selected in order else 0
        self.table.setCurrentCell(row, 1)
        self.table.blockSignals(False)
        self.refresh_marks(following=following)
        QTimer.singleShot(0, self, self.request_thumbs)

    def request_thumbs(self, *_):
        if self.loader:
            rows = visible_rows(self.table)
            self.loader.request([self.table.item(r, 0).data(Qt.UserRole) for r in rows
                                 if not self.table.isRowHidden(r) and self.table.item(r, 0)])

    def thumb_ready(self, path, p, img):
        if self.sender() is not self.loader or path != self.path:
            return
        self._raw_thumbs[p] = img
        self._paint_thumb(p)

    def _paint_thumb(self, p):
        img = self._raw_thumbs.get(p)
        if img is None:
            return
        pm = QPixmap.fromImage(img)
        rot = self.rotations.get(p, 0) % 360
        if rot:
            pm = pm.transformed(QTransform().rotate(rot))
        self._icons[p] = QIcon(pm)
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it and it.data(Qt.UserRole) == p:
                it.setIcon(self._icons[p])
                break

    def _apply_rotations(self, pages):
        self._stamp_layout = None
        for i in pages:
            page = self.doc[i]
            if i not in self._base_rot:
                self._base_rot[i] = page.rotation
            page.set_rotation((self._base_rot[i] + self.rotations.get(i, 0)) % 360)

    def rotate_current(self, deg):
        if not self.doc:
            return
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        if item is None:
            return
        page = int(item.data(Qt.UserRole))
        turns = dict(self.rotations)
        turns[page] = (turns.get(page, 0) + deg) % 360
        if turns[page] % 360 == 0:
            turns.pop(page, None)
        self.rotations = turns
        self._apply_rotations([page])
        self._paint_thumb(page)
        self.show_page(row)
        self.commit("поворот")

    def values_by_page(self) -> list:
        vals = [None] * (len(self.doc) if self.doc else 0)
        for r in range(self.table.rowCount()):
            p = self.table.item(r, 0).data(Qt.UserRole)
            vals[p] = (self.table.item(r, 1).text().strip() or None)
        return vals

    def values_for_export(self):
        labels = self.values_by_page()
        if self.table.state() == QAbstractItemView.EditingState:
            editor = self.table.focusWidget()
            item = self.table.item(self.table.currentRow(), 0)
            if isinstance(editor, QLineEdit) and item is not None:
                labels[item.data(Qt.UserRole)] = editor.text().strip() or None
        return labels

    def export_layout(self):
        editing = self.table.state() == QAbstractItemView.EditingState
        if self._stamp_layout is not None and not editing:
            return self._stamp_layout
        order = sorting.sorted_order(self.values_for_export(), bool(self.direction.currentIndex()))
        layout = tuple((page, self.rotations.get(page, 0)) for page in order)
        if not editing:
            self._stamp_layout = layout
        return layout

    def output_page(self, source_page, layout):
        return layout.index((source_page, self.rotations.get(source_page, 0)))

    def _show_sorted(self, vals=None):
        """Строки в том порядке, в каком их запишет «Сохранить отсортированный PDF»."""
        if vals is None:
            vals = self.values_by_page()
        self._fill(sorting.sorted_order(vals, bool(self.direction.currentIndex())), vals)

    def set_values(self, vals):
        self._show_sorted(vals)
        self.commit("номера")

    def item_edited(self, item):
        if item.column() != 1:
            return
        self.unsure.discard(self.table.item(item.row(), 0).data(Qt.UserRole))
        self._show_sorted()
        self.commit("метка страницы")

    def guess(self, silent=False):
        if not self.doc:
            return
        found = sorting.guess_all(self.doc)
        cur = self.values_by_page()
        self.set_values([c or f for c, f in zip(cur, found)])
        n = sum(1 for f in found if f)
        if not silent:
            info(self, f"Номер найден в тексте на {n} из {len(found)} страниц."
                       + ("\nЭто сканы без текста — используйте «Распознать номера» или впишите вручную." if n == 0 else ""))

    # ---------- распознавание ----------
    def zone_changed(self, key):
        nr = self.view.get_nrect(key)
        if nr is not None and key in self.zones:
            self.zones[key] = nr
            save_rect("sort/zone1" if key == "zone" else "sort/zone2", nr)

    # ---------- шаги, подсказка, перетаскивание ----------
    def step_index(self) -> int:
        if not self.doc:
            return 0
        if self._saved and not self.is_dirty():
            return 3
        return 1 if self.issue_pages else 2

    def accept_files(self, paths: list[str]):
        self.open(paths[0])

    def tour_steps(self):
        from .tour import Step
        adv = lambda: self.advanced.set_expanded(True)   # noqa: E731
        return [
            Step(None, "Сортировка страниц", "Каждой странице задаётся номер или метка, затем сохраняется новый PDF "
                 "по порядку. Страницы без метки идут последними."),
            Step(self.dz, "1. Откройте PDF", "Нажмите или перетащите сюда файл."),
            Step(self.table.horizontalHeader(), "Таблица страниц", "Дважды щёлкните ячейку под «Номер / метка» "
                 "и введите номер или текст.",
                 prepare=lambda: self.panel_tabs.setCurrentIndex(0), reveal_from=self.split),
            Step(self.r_z1, "Зона номера", "Выберите «Зона номера» и обведите номер на листе мышью. "
                 "Появится зелёная рамка. Если номер на других страницах расположен иначе, используйте «Зона 2».",
                 prepare=lambda: self.panel_tabs.setCurrentIndex(1), reveal_from=self.split),
            Step(self.btn_rot, "Повернуть лист", "Если страница лежит боком, поверните её здесь — не уходя "
                 "на экран «Страницы». Зону номера потом обводите уже по повёрнутому листу."),
            Step(self.btn_recognize, "Распознать номера", "Заполните пустые метки по выделенной зоне. "
                 "Для текстового PDF есть «Из текста PDF»."),
            Step(self.btn_next, "Что проверить", "Перейдите к пропущенной или спорной метке. Красным отмечены "
                 "повторы, оранжевым — неуверенно распознанные номера."),
            Step(self.tbar.cb, "Шаблоны страниц", "Выберите шаблон из списка, чтобы применить сохранённые зоны.",
                 prepare=adv, reveal_from=self.advanced),
            Step(self.btn_save, "2. Сохраните", "Новый PDF со страницами по порядку. «Сохранить список» — таблица "
                 "для Excel. Ctrl + Z отменяет последнее действие."),
        ]

    # ---------- шаблоны ----------
    def capture_template(self, name: str):
        from ..core import templates as tp
        zs = [z for z in (self.zones["zone"], self.zones["zone2"]) if z is not None]
        old = tp.get(name)   # рамки подписи из шаблона вкладки «Подписи» сохраняем
        t = tp.Template(name, zones_rec=zs, src_rect=old.src_rect if old else None,
                        dst_rect=old.dst_rect if old else None, zones_act=old.zones_act if old else [],
                        fp_act=old.fp_act if old else None,
                        ink_mode=old.ink_mode if old else "blue", sensitivity=old.sensitivity if old else 0.5,
                        keep_colors=old.keep_colors if old else True)
        if self.doc is not None:
            r = self.table.currentRow()
            p = self.table.item(r, 0).data(Qt.UserRole) if r >= 0 else 0
            t.fp_rec = tp.fingerprint(self.doc, p)
        return t

    def _ink_mode(self) -> str:
        """Цвет чернил выбранного шаблона. Без шаблона остаются синие — как раньше."""
        from ..core import templates as tp
        from ..core.numbers import ocr_ink_mode
        name = self.tbar.current_name()
        chosen = tp.get(name) if name else None
        return ocr_ink_mode(chosen.ink_mode if chosen is not None else "blue")

    def apply_template(self, t):
        if not t.zones_rec:
            return
        self.zones["zone"] = t.zones_rec[0]
        self.zones["zone2"] = t.zones_rec[1] if len(t.zones_rec) > 1 else None
        save_rect("sort/zone1", self.zones["zone"])
        if self.zones["zone2"]:
            save_rect("sort/zone2", self.zones["zone2"])
        else:
            settings().remove("sort/zone2")
        self.view.remove_box("zone")
        self.view.remove_box("zone2")
        self.show_page(self.table.currentRow())

    def clear_zone2(self):
        self.zones["zone2"] = None
        self.view.remove_box("zone2")
        from .infra import settings
        settings().remove("sort/zone2")

    def sync_actions(self):
        for control in (self.btn_recognize, self.btn_guess, self.direction, self.btn_order, self.btn_left,
                        self.btn_rot, self.btn_save, self.btn_csv):
            control.setEnabled(self.doc is not None)
        self.btn_recognize.setEnabled(self.doc is not None and self._reading is None)
        filter_key = self.issue_filter.currentData()
        self.issue_filter.setEnabled(self.doc is not None)
        self.btn_next.setEnabled(bool(self.issue_pages if filter_key == "all" else self.filtered_pages.get(filter_key)))
        item = self.table.item(self.table.currentRow(), 0)
        self.btn_left.setEnabled(item is not None)
        self.btn_rot.setEnabled(item is not None)
        self.btn_confirm.setEnabled(item is not None and item.data(Qt.UserRole) in self.unsure)

    def confirm_number(self):
        item = self.table.item(self.table.currentRow(), 0)
        if item is not None:
            self.unsure.discard(item.data(Qt.UserRole))
            self.refresh_marks()
            self.commit("подтвердить номер")

    def next_issue(self):
        count = self.table.rowCount()
        for offset in range(1, count + 1):
            row = (self.table.currentRow() + offset) % count
            if not self.table.isRowHidden(row) and self.table.item(row, 0).data(Qt.UserRole) in self.issue_pages:
                self.table.setCurrentCell(row, 1)
                self.table.scrollToItem(self.table.currentItem())
                self.table.setFocus()
                return

    def recognize(self):
        if self._reading is not None:
            return
        if not self.doc:
            return error(self, "Сначала откройте PDF.")
        try:
            sorting.check_source(self.path, self.stamp)
        except PdfError as exc:
            return error(self, str(exc))
        zones = [z for z in (self.zones["zone"], self.zones["zone2"]) if z is not None]
        cur = self.values_by_page()
        todo = [p for p, v in enumerate(cur) if not v]
        if not todo:
            return info(self, "Все номера уже заполнены. Очистите ячейки, которые нужно распознать заново.")
        dlg = QProgressDialog("Распознаю номера…", "Отмена", 0, 100, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        path = self.path
        temps = self.tbar.auto_templates()
        mode = self._ink_mode()
        det: list = []

        def done(res):
            if self._reading is not t:
                dlg.close()
                return
            cancelled = t.cancelled
            self._reading = None
            dlg.close()
            self.sync_actions()
            try:
                sorting.check_source(self.path, self.stamp)
            except PdfError as exc:
                return error(self, str(exc))
            vals = self.values_by_page()
            got = 0
            for p, r in zip(todo, res):
                if r.text and not vals[p]:
                    vals[p] = r.text
                    got += 1
                    if not r.ok:
                        self.unsure.add(p)
            for p, d in zip(todo, det):
                self.tpl_names[p] = d.template.name if d.template else ""
            self.set_values(vals)
            prefix = "Распознавание остановлено. " if cancelled else ""
            hint = ""
            if got == 0 and mode == "blue":
                hint = ("\nИскались только синие чернила. Для чёрной ручки выберите шаблон, "
                        "в котором цвет чернил — чёрные, и распознайте снова.")
            info(self, prefix + f"Распознано: {got} из {len(todo)} пустых.\nНеуверенных (оранжевые): "
                       f"{len([p for p in todo if p in self.unsure])}.\nРукописные цифры распознаются неточно — "
                       f"проверьте все номера по картинке справа." + hint)

        def fail(msg):
            dlg.close()
            if self._reading is not t:
                return
            self._reading = None
            self.sync_actions()
            error(self, "Не удалось распознать: " + msg)

        turns = dict(self.rotations)
        t = run_task(lambda prog: numbers.read_document(path, zones, mode, progress=prog, pages=todo,
                                                           temps=temps, role="rec", detected=det,
                                                           template_ink=True, rotations=turns), done, fail,
                     lambda i, n: dlg.setValue(int(100 * i / max(n, 1))))
        self._reading = t
        self.sync_actions()
        dlg.canceled.connect(lambda: setattr(t, "cancelled", True))

    def refresh_marks(self, *_, following=()):
        if not self.doc:
            return
        vals = self.values_by_page()
        self.filtered_pages = sorting.page_issues(vals, self.unsure)
        dup = {vals[page] for page in self.filtered_pages["duplicate"]}
        self.issue_pages = set().union(*self.filtered_pages.values())
        with QSignalBlocker(self.issue_filter):
            for index, (key, title) in enumerate(FILTERS):
                count = len(vals) if key == "all" else len(self.filtered_pages[key])
                self.issue_filter.setItemText(index, f"{title} ({count})")
        self.table.blockSignals(True)
        for r in range(self.table.rowCount()):
            p = self.table.item(r, 0).data(Qt.UserRole)
            v = self.table.item(r, 1).text().strip()
            note, color = "", style.mark("white")
            if not v:
                note, color = "нет номера", style.mark("#fff8e1")
            elif v in dup:
                note, color = "ПОВТОР", style.mark("#ffcdd2")
            if p in self.unsure:
                note = (note + " · " if note else "") + "проверьте (распознано неуверенно)"
                if v not in dup:
                    color = style.mark("#ffcc80")
            for c in (1, 2):
                self.table.item(r, c).setBackground(color)
            if self.tpl_names.get(p):
                note = (note + "  " if note else "") + f"[шаблон: {self.tpl_names[p]}]"
            self.table.item(r, 2).setText(note)
            self.table.item(r, 1).setToolTip(v)
            self.table.item(r, 2).setToolTip(note)
        self.table.blockSignals(False)
        empty = len(self.filtered_pages["missing"])
        labels = sorted(dup, key=sorting.apt_key)
        self.stat.setToolTip(", ".join(labels))
        shown = [v if len(v) <= 16 else v[:15] + "…" for v in labels[:4]]
        extra = f" и ещё {len(dup) - len(shown)}" if len(dup) > len(shown) else ""
        self.summary = f"Страниц: {len(vals)}   без номера: {empty}   повторы: {', '.join(shown) or 'нет'}{extra}"
        self.apply_filter(following=following)

    def apply_filter(self, *_, following=()):
        if not self.doc:
            return
        selected = self.table.currentRow()
        allowed = self.filtered_pages.get(self.issue_filter.currentData())
        visible = {}
        with QSignalBlocker(self.table):
            for row in range(self.table.rowCount()):
                page = self.table.item(row, 0).data(Qt.UserRole)
                show = allowed is None or page in allowed
                self.table.setRowHidden(row, not show)
                if show:
                    visible[page] = row
            row = selected
            if selected not in visible.values():
                row = next((visible[p] for p in following if p in visible), None)
                if row is None:
                    row = next((r for r in visible.values() if r >= selected), next(iter(visible.values()), -1))
                self.table.setCurrentCell(row, 1 if row >= 0 else -1)
        self.preview_stack.setCurrentWidget(self.view if visible else self.empty_hint)
        if visible:
            self.show_page(row)
            if row != selected:
                self.table.scrollToItem(self.table.currentItem())
        else:
            if self._displayed_page is not None:
                self.view.show_message("")
            self._displayed_page = None
        if allowed is None:
            self.stat.setText(self.summary)
        else:
            self.stat.setText(f"По фильтру: {len(visible)}. В PDF и CSV войдут все страницы ({self.table.rowCount()}).")
        self.sync_actions()
        self.request_thumbs()

    def sort_table(self):
        if not self.doc:
            return
        self._show_sorted()
        self.commit("сортировка")

    def show_page(self, r):
        if self.doc and r is not None and r >= 0 and self.table.item(r, 0):
            page = self.table.item(r, 0).data(Qt.UserRole)
            key = page, self.rotations.get(page, 0)
            if key != self._displayed_page:
                self.view.set_page(page_pixmap(self.doc, page, 80), page_number=page)
                self._displayed_page = key
            else:
                # Метка или направление могли изменить порядок экспорта при том же листе на экране.
                self.stamp_overlay.timer.start()
            for k, z in self.zones.items():
                if z is not None and k not in self.view.boxes:
                    self.view.set_nrect(z, key=k, emit=False)

    def save(self, out: str = ""):
        if not self.doc:
            return error(self, "Сначала откройте PDF.")
        out = out or ask_save(self, safe_output_path(self.path, "отсортирован"))
        if out:
            try:
                stamp_output.write(self, out, lambda path: sorting.export_sorted(
                    self.path, self.values_for_export(), path, bool(self.direction.currentIndex()),
                    self.rotations, expected_stamp=self.stamp), inputs=(self.path,))
                self._saved = True
                stamp_output.mark_saved(self)
                self.mark_saved()
                info(self, f"Готово! Страницы сохранены в выбранном порядке: {os.path.basename(out)}",
                     action=("Открыть папку", lambda: open_folder(out)))
            except Cancelled:
                return
            except Exception as e:  # noqa: BLE001
                log.exception("Сортировка")
                error(self, str(e))

    def save_csv(self, out: str = ""):
        if not self.doc:
            return error(self, "Сначала откройте PDF.")
        out = out or ask_save(self, safe_output_path(self.path, "порядок_страниц", ".csv"), "CSV (*.csv)")
        if out:
            try:
                sorting.export_csv(self.values_for_export(), out, bool(self.direction.currentIndex()), unsure=self.unsure,
                                   source_path=self.path, expected_stamp=self.stamp)
            except PdfError as e:
                return error(self, str(e))
            except PermissionError:
                return error(self, f"Не удалось записать «{os.path.basename(out)}»: файл открыт в Excel или другой "
                                   "программе (закройте его) или нет прав на запись в эту папку.")
            except OSError as e:
                log.exception("CSV")
                return error(self, f"Не удалось записать «{os.path.basename(out)}»: {e.strerror or e}")
            info(self, f"Список сохранён: {out}\n(открывается в Excel)")
