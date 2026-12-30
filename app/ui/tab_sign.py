"""Экран «Перенос областей»: область со страниц PDF-источника ставится на страницы PDF назначения."""
from __future__ import annotations

import os

import pymupdf
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QHBoxLayout,
                               QLabel, QProgressDialog, QRadioButton, QSlider, QSplitter, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ..core import numbers
from ..core import templates as tp
from ..core import signatures as sig
from ..core.ink import INK_MODES
from ..core.logsetup import log
from ..core.intake import file_label
from ..core.pdfutil import Cancelled, NRect, safe_output_path
from . import stamp_output, style
from .stamp_overlay import StampOverlay
from .infra import UndoMixin, confirm_discard, load_rect, run_task, save_rect, settings
from .chrome import Collapsible, DropZone, ScreenHeader
from .preview import open_preview
from .templbar import NONE, TemplateBar
from .thumbs import PageStrip, ThumbLoader, page_pixmap, placeholder_icon, visible_rows
from .widgets import (open_document, open_folder, PageView, angle_bar, ask_open_pdf, ask_save, big_button, error, info, np_to_pixmap, zoom_bar, card, progress_window)

HELP = ("1) Откройте PDF-источник и PDF назначения.  2) Сопоставьте страницы: вручную в таблице или кнопкой "
        "«Распознать номера» (сначала задайте зелёную «зону номера» на обоих файлах).  3) Красная рамка — откуда "
        "берётся область, синяя — куда она ставится. 4) «Предпросмотр» → «Сохранить».  Ctrl+Z — отменить.")

C_REC, C_RNUM, C_ACT, C_ANUM, C_CONF = range(5)
DEFAULT_ZONE_ACT = NRect(0.20, 0.33, 0.40, 0.37)
DEFAULT_ZONE_REC = NRect(0.33, 0.21, 0.47, 0.26)


class SignTab(QWidget, UndoMixin):
    def __init__(self):
        super().__init__()
        self.init_undo()
        self.acts: pymupdf.Document | None = None
        self.rec: pymupdf.Document | None = None
        self.acts_path = self.rec_path = ""
        self.job: sig.TransferJob | None = None
        self.nums_rec: list = []
        self.nums_act: list = []
        self.conf: list = []
        self._loading = False
        self._recog = None          # текущее распознавание номеров (Task) — чтобы не применить устаревший результат
        self.loader: ThumbLoader | None = None
        s = settings()
        self.zone_act = load_rect("sign/zone_act", DEFAULT_ZONE_ACT)
        self.zone_rec = load_rect("sign/zone_rec", DEFAULT_ZONE_REC)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 16)
        lay.setSpacing(12)
        self.header = ScreenHeader("Перенос областей",
                                   "Одна и та же область переносится со страниц одного PDF на соответствующие "
                                   "страницы другого. Исходные файлы не меняются.",
                                   ["Откройте оба файла", "Проверьте пары и рамки", "Сохраните новый PDF"])
        lay.addWidget(self.header)
        top = QHBoxLayout()
        top.setSpacing(12)
        self.dz_acts = DropZone("Источник", "Файл, из которого берётся область. Перетащите сюда или нажмите")
        self.dz_acts.clicked.connect(self.open_acts)
        self.dz_acts.files.connect(lambda ps: self.open_acts(ps[0]))
        self.dz_rec = DropZone("Назначение", "Файл, на страницы которого ставится область. Перетащите сюда или нажмите")
        self.dz_rec.clicked.connect(self.open_receipts)
        self.dz_rec.files.connect(lambda ps: self.open_receipts(ps[0]))
        top.addWidget(self.dz_acts, 1)
        top.addWidget(self.dz_rec, 1)
        self.btn_recognize = big_button("🔢 Распознать номера и сопоставить", self.recognize)
        top.addWidget(self.btn_recognize)
        lay.addLayout(top)
        self.tbar = TemplateBar(self.capture_template)
        self.tbar.applied.connect(self.apply_template)
        self.page_tpl: dict = {"act": {}, "rec": {}}
        self._reviewed = False
        self._saved = False

        split = QSplitter(Qt.Horizontal)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Назначение", "№", "Область из источника", "№ в источнике", "Увер."])
        self.table.setIconSize(QSize(48, 64))
        self.table.verticalHeader().setDefaultSectionSize(70)
        for c, w in ((C_REC, 110), (C_RNUM, 55), (C_ACT, 190), (C_ANUM, 70), (C_CONF, 55)):
            self.table.setColumnWidth(c, w)
        self.table.currentCellChanged.connect(lambda r, *_: self.show_row(r))
        self.table.verticalScrollBar().valueChanged.connect(self.request_thumbs)
        split.addWidget(self.table)

        g1, v1 = card("Источник", "Откуда взять область — красная рамка")
        self.view_act = PageView(color="#e53935")
        self.view_act.rectChanged.connect(self.act_rect_changed)
        self.view_act.colors["main2"] = "#c62828"
        v1.addWidget(self.view_act, 1)
        v1.addLayout(zoom_bar(self.view_act))
        self.strip_act = PageStrip()
        self.strip_act.pageSelected.connect(self._pick_src_page)
        v1.addWidget(self.strip_act)
        self.chk_src_own = QCheckBox("Рамка только для этой страницы источника")
        v1.addWidget(self.chk_src_own)
        self.chk_src_own.setToolTip("Отметьте, если на этой странице источника нужная область в другом месте: рамка изменится только здесь")
        self.chk_src_own.toggled.connect(self.src_own_toggled)
        self.card_act = g1
        split.addWidget(g1)

        g2, v2 = card("Назначение", "Куда поставить область — синяя рамка")
        self.view_rec = PageView(color="#1565c0")
        self.stamp_overlay = StampOverlay(self, self.view_rec)
        self.view_rec.rectChanged.connect(self.rec_rect_changed)
        self.view_rec.colors["main2"] = "#0d47a1"
        v2.addWidget(self.view_rec, 1)
        v2.addLayout(zoom_bar(self.view_rec))
        v2.addLayout(angle_bar(self.view_rec, self._angle_changed))
        self.strip_rec = PageStrip()
        self.strip_rec.pageSelected.connect(self._pick_dst_page)
        v2.addWidget(self.strip_rec)
        self.chk_dst_own = QCheckBox("Рамка только для этой страницы назначения")
        v2.addWidget(self.chk_dst_own)
        self.chk_dst_own.setToolTip("Отметьте, чтобы рамка изменилась только для этой страницы назначения")
        self.chk_dst_own.toggled.connect(self.dst_own_toggled)
        self.chk_second = QCheckBox("Перенести вторую область")
        self.chk_second.setToolTip("За один проход поставить две области, например оттиск и дату")
        self.chk_second.toggled.connect(self.second_toggled)
        v2.addWidget(self.chk_second)
        self.card_rec = g2
        split.addWidget(g2)
        self.split = split
        split.setSizes([520, 380, 380])
        lay.addWidget(split, 1)

        # ---- Дополнительно: шаблоны, режим рисования, чернила ----
        self.advanced = Collapsible("Дополнительно: шаблоны страниц, зоны номера, цвет чернил")
        self.advanced.add(self.tbar)
        draw = QHBoxLayout()
        draw.addWidget(QLabel("Рисовать мышью:"))
        self.r_sig = QRadioButton("рамку области")
        self.r_sig.setToolTip("Мышью на странице рисуется красная или синяя рамка области")
        self.r_sig2 = QRadioButton("вторую рамку")
        self.r_sig2.setToolTip("Мышью рисуется вторая область, если включён перенос двух областей")
        self.r_zone = QRadioButton("зелёную зону номера")
        self.r_zone.setToolTip("Мышью рисуется зелёная зона, где на странице стоит номер (для распознавания)")
        self.r_sig.setChecked(True)
        grp = QButtonGroup(self)
        for b_ in (self.r_sig, self.r_sig2, self.r_zone):
            grp.addButton(b_)
            draw.addWidget(b_)
        self.r_sig.toggled.connect(self.draw_mode_changed)
        draw.addStretch()
        self.advanced.add(draw)
        draw = QHBoxLayout()
        draw.addWidget(QLabel("Цвет чернил:"))
        self.cb_mode = QComboBox()
        self.cb_mode.setToolTip("Синяя — синие, голубые, фиолетовые и гелевые чернила.\n"
                                "Чёрная — чёрные чернила и карандаш; линии и печатный текст страницы убираются.\n"
                                "Любая — все цвета, включая красный и зелёный (линии страницы тоже убираются).")
        for k, v in INK_MODES.items():
            self.cb_mode.addItem(v, k)
        self.cb_mode.setCurrentIndex(max(0, self.cb_mode.findData(s.value("sign/ink_mode", "blue"))))
        self.cb_mode.currentIndexChanged.connect(self.ink_changed)
        draw.addWidget(self.cb_mode)
        draw.addWidget(QLabel("Чувствительность:"))
        self.sl_sens = QSlider(Qt.Horizontal)
        self.sl_sens.setRange(0, 100)
        self.sl_sens.setValue(int(float(s.value("sign/sens", 50))))
        self.sl_sens.setFixedWidth(150)
        self.sl_sens.setToolTip("Больше — захватывает бледные штрихи, меньше — меньше лишних точек")
        self.sl_sens.valueChanged.connect(self.ink_changed)
        draw.addWidget(self.sl_sens)
        draw.addStretch()
        self.btn_reset = big_button("↺ Рамки по умолчанию", self.reset_rects)
        draw.addWidget(self.btn_reset)
        self.advanced.add(draw)
        # отдельной строкой: иначе на узком окне Windows появляется горизонтальная прокрутка (3 px)
        keep = QHBoxLayout()
        self.chk_keep = QCheckBox("Сохранить настоящий цвет")
        self.chk_keep.setChecked(str(s.value("sign/keep", "true")) == "true")
        self.chk_keep.setToolTip("Оставить цвет ручки, каким он был на скане.\n"
                                 "Если снять галочку, все штрихи станут одним цветом (синим или чёрным).")
        self.chk_keep.toggled.connect(self.ink_changed)
        keep.addWidget(self.chk_keep)
        keep.addStretch()
        self.advanced.add(keep)
        lay.addWidget(self.advanced)

        bottom = QHBoxLayout()
        bottom.addWidget(QLabel("Так будет выглядеть область:"))
        self.lbl_ink = QLabel()
        self.lbl_ink.setObjectName("InkPreview")
        self.lbl_ink.setMinimumSize(160, 56)
        self.lbl_ink.setMaximumSize(300, 56)
        self.lbl_ink.setAlignment(Qt.AlignCenter)
        self.lbl_ink.setToolTip("Область, вырезанная из выбранной страницы источника, — проверьте, что она целая и без лишнего")
        bottom.addWidget(self.lbl_ink, 1)
        bottom.addStretch()
        self.btn_preview = big_button("👁 Предпросмотр", self.preview)
        bottom.addWidget(self.btn_preview)
        self.btn_save = big_button("💾 Сохранить новый PDF…", self.save, primary=True)
        bottom.addWidget(self.btn_save)
        lay.addLayout(bottom)
        self._ink_timer = QTimer(self, singleShot=True, interval=250, timeout=self.update_ink_preview)

    # ---------- состояние для Ctrl+Z ----------
    def get_state(self):
        j = self.job
        if not j:
            return None
        return dict(mapping=list(j.mapping), src=j.src_rect, dst=j.dst_rect, so=dict(j.src_overrides),
                    do=dict(j.dst_overrides), mode=j.ink_mode, sens=j.sensitivity,
                    keep=not j.uniform_color, src2=j.src_rect2, dst2=j.dst_rect2,
                    so2=dict(j.src_overrides2), do2=dict(j.dst_overrides2),
                    angle=j.angle, angle2=j.angle2)

    def set_state(self, st):
        if not st or not self.job:
            return
        j = self.job
        j.mapping, j.src_rect, j.dst_rect = list(st["mapping"]), st["src"], st["dst"]
        j.src_overrides, j.dst_overrides = dict(st["so"]), dict(st["do"])
        j.ink_mode, j.sensitivity = st["mode"], st["sens"]
        j.uniform_color = not st.get("keep", True)
        j.src_rect2, j.dst_rect2 = st.get("src2"), st.get("dst2")
        j.src_overrides2, j.dst_overrides2 = dict(st.get("so2") or {}), dict(st.get("do2") or {})
        j.angle, j.angle2 = st.get("angle", 0) or 0, st.get("angle2", 0) or 0
        self.chk_second.blockSignals(True)
        self.chk_second.setChecked(j.src_rect2 is not None and j.dst_rect2 is not None)
        self.chk_second.blockSignals(False)
        self._loading = True
        for r, m in enumerate(j.mapping):
            self.table.cellWidget(r, C_ACT).setCurrentIndex(0 if m is None else m + 1)
        self.cb_mode.setCurrentIndex(max(0, self.cb_mode.findData(j.ink_mode)))
        self.sl_sens.setValue(int(j.sensitivity * 100))
        self.chk_keep.setChecked(not j.uniform_color)
        self._loading = False
        self.refresh_marks()
        self.show_row(self.table.currentRow())

    # ---------- загрузка ----------
    def open_acts(self, path: str = "") -> bool:
        path = path or ask_open_pdf(self, "Файл-источник")
        if path:
            path, doc = open_document(self, path)
            if doc is None:
                return False
            if self.job and not confirm_discard(self, "пары страниц и рамки"):
                doc.close()
                return False
            self._cancel_recognize()
            old, self.acts_path, self.acts = self.acts, path, doc
            self._close_doc(old)
            self.dz_acts.set_loaded(f"{file_label(path)} · {len(self.acts)} стр.")
            self.nums_act = []
            self.page_tpl = {"act": {}, "rec": {}}
            self.rebuild()
            return True
        return False

    def open_receipts(self, path: str = "") -> bool:
        path = path or ask_open_pdf(self, "Файл назначения")
        if path:
            path, doc = open_document(self, path)
            if doc is None:
                return False
            if (self.job or stamp_output.has_stamp_output(self)) and not confirm_discard(self, "пары страниц, рамки и штампы"):
                doc.close()
                return False
            self._cancel_recognize()
            stamp_output.reset(self)
            old, self.rec_path, self.rec = self.rec, path, doc
            self._close_doc(old)
            self.dz_rec.set_loaded(f"{file_label(path)} · {len(self.rec)} стр.")
            self.nums_rec = []
            self.page_tpl = {"act": {}, "rec": {}}
            self.rebuild()
            if self.acts is None:
                self.reset_undo()
            return True
        return False

    def _cancel_recognize(self):
        if self._recog is not None:
            self._recog.cancelled = True
            self._recog = None

    def _close_doc(self, doc):
        """Старый PDF закрываем, чтобы Windows не держала файл занятым (миниатюры читают его сами)."""
        if doc is not None and doc is not self.acts and doc is not self.rec:
            try:
                doc.close()
            except Exception:  # noqa: BLE001
                log.warning("Не удалось закрыть прежний PDF", exc_info=True)

    def rebuild(self):
        if not (self.acts and self.rec):
            return
        from ..core.pdfutil import same_file
        if same_file(self.acts_path, self.rec_path):
            error(self, "Источник и назначение — один и тот же файл. Проверьте, что открыли нужные файлы.")
        self._reviewed = self._saved = False
        self._loading = True
        s = settings()
        self.chk_second.blockSignals(True)
        self.chk_second.setChecked(False)
        self.chk_second.blockSignals(False)
        self.job = sig.TransferJob(self.acts_path, self.rec_path, sig.guess_mapping(len(self.rec), len(self.acts)),
                                   src_rect=load_rect("sign/src", sig.DEFAULT_SRC_RECT),
                                   dst_rect=load_rect("sign/dst", sig.DEFAULT_DST_RECT),
                                   ink_mode=str(s.value("sign/ink_mode", "blue")),
                                   sensitivity=float(s.value("sign/sens", 50)) / 100,
                                   uniform_color=str(s.value("sign/keep", "true")) != "true")
        self.conf = [None] * len(self.rec)
        self.table.setRowCount(len(self.rec))
        ph = placeholder_icon()
        for i in range(len(self.rec)):
            it = QTableWidgetItem(ph, f"стр. {i + 1}")
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(i, C_REC, it)
            for c in (C_RNUM, C_ANUM, C_CONF):
                x = QTableWidgetItem("")
                x.setFlags(x.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(i, c, x)
            cb = QComboBox()
            cb.addItem("— не переносить —", None)
            for a in range(len(self.acts)):
                cb.addItem(f"Источник, стр. {a + 1}", a)
            m = self.job.mapping[i]
            cb.setCurrentIndex(0 if m is None else m + 1)
            cb.currentIndexChanged.connect(lambda _=0, row=i, c=cb: self.map_changed(row, c))
            self.table.setCellWidget(i, C_ACT, cb)
        self._loading = False
        if self.loader:
            self.loader.stop()
        self.loader = ThumbLoader(self.rec_path, 25)
        self.loader.ready.connect(self.thumb_ready)
        self.refresh_marks()
        self.table.setCurrentCell(0, C_ACT)
        self.strip_act.set_document(self.acts_path, len(self.acts), 0)
        self.strip_rec.set_document(self.rec_path, len(self.rec), 0)
        self.show_row(0)
        QTimer.singleShot(0, self.request_thumbs)
        self.reset_undo()
        stamp_output.restore_undo(self)

    def request_thumbs(self, *_):
        if self.loader:
            self.loader.request(visible_rows(self.table))

    def thumb_ready(self, path, i, img):
        if path == self.rec_path and i < self.table.rowCount():
            self.table.item(i, C_REC).setIcon(QIcon(QPixmap.fromImage(img)))

    def set_mapping(self, mapping):
        """Для тестов/скриптов: задать соответствие (0-based, None — пусто)."""
        for i, m in enumerate(mapping):
            self.table.cellWidget(i, C_ACT).setCurrentIndex(0 if m is None else m + 1)

    def map_changed(self, row, cb):
        if self._loading:
            return
        self.job.mapping[row] = cb.currentData()
        self.conf[row] = None
        self.refresh_marks()
        if row == self.table.currentRow():
            self.show_row(row)
        self.commit("соответствие")

    def refresh_marks(self):
        if not self.job:
            return
        for r in range(self.table.rowCount()):
            m = self.job.mapping[r]
            rn = self.nums_rec[r].text if r < len(self.nums_rec) else ""
            an = self.nums_act[m].text if (m is not None and m < len(self.nums_act)) else ""
            self.table.item(r, C_RNUM).setText(rn)
            self.table.item(r, C_ANUM).setText(an)
            ta = self.page_tpl["act"].get(m) if m is not None else None
            tr = self.page_tpl["rec"].get(r)
            self.table.item(r, C_ANUM).setToolTip(f"Шаблон источника: {ta or 'не узнан'}")
            self.table.item(r, C_RNUM).setToolTip(f"Шаблон назначения: {tr or 'не узнан'}")
            c = self.conf[r]
            self.table.item(r, C_CONF).setText("" if c is None else f"{int(round(c * 100))}%")
            color = style.mark("white")
            if c is not None and (c < 0.5 or (rn and an and rn != an)):
                color = style.mark("#ffe082")   # проверить
            if m is None:
                color = style.mark("#eeeeee")
            for col in (C_RNUM, C_ANUM, C_CONF):
                self.table.item(r, col).setBackground(color)

    # ---------- распознавание ----------
    def recognize(self):
        if not self.job:
            return error(self, "Сначала откройте оба PDF: источник и назначение.")
        mode = "blue" if self.job.ink_mode == "blue" else "any"
        za, zr = [self.zone_act], [self.zone_rec]
        ap, rp = self.acts_path, self.rec_path
        temps = self.tbar.auto_templates()
        dlg = QProgressDialog("Распознаю номера…", "Отмена", 0, 100, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        n_a, n_r = len(self.acts), len(self.rec)

        def work(progress):
            dr, da = [], []
            ra = numbers.read_document(rp, zr, mode, progress=lambda i, n: progress(i, n_a + n_r),
                                       temps=temps, role="rec", detected=dr)
            aa = numbers.read_document(ap, za, mode, progress=lambda i, n: progress(n_r + i, n_a + n_r),
                                       temps=temps, role="act", detected=da)
            names = {"rec": {i: d.template.name for i, d in enumerate(dr) if d.template},
                     "act": {i: d.template.name for i, d in enumerate(da) if d.template}}
            return ra, aa, names

        def stale() -> bool:
            # нажали «Отмена» или успели открыть другой файл — результат уже не про эти страницы
            return box["t"].cancelled or self._recog is not box["t"] or (ap, rp) != (self.acts_path, self.rec_path) \
                or not self.job or len(self.job.mapping) != n_r or len(self.acts) != n_a

        def done(res):
            old = stale()           # до dlg.close(): закрытие окна прогресса само шлёт canceled
            dlg.close()
            if old:
                if self._recog is box["t"]:
                    self._recog = None
                return
            self._recog = None
            self.nums_rec, self.nums_act, self.page_tpl = res
            mapping, conf = numbers.auto_match(self.nums_rec, self.nums_act)
            self._loading = True
            for r, m in enumerate(mapping):
                self.job.mapping[r] = m
                self.table.cellWidget(r, C_ACT).setCurrentIndex(0 if m is None else m + 1)
            self._loading = False
            self.conf = [c if m is not None else 0.0 for m, c in zip(mapping, conf)]
            dups = numbers.duplicate_numbers(self.nums_act)
            dup_acts = {a: t for t, idx in dups.items() for a in idx}
            for r, m in enumerate(mapping):
                if m in dup_acts:                    # таких актов несколько — пара под вопросом
                    self.conf[r] = min(self.conf[r], 0.3)
            if temps:   # рамки подписи — из шаблона, узнанного на каждой странице
                tp.apply_detected_frames(self.job, temps)
            self.refresh_marks()
            self.show_row(self.table.currentRow())
            self.commit("автосопоставление")
            low = sum(1 for m, c in zip(mapping, self.conf) if m is not None and c < 0.5)
            none = sum(1 for m in mapping if m is None)
            msg = f"Готово. Сопоставлено: {sum(m is not None for m in mapping)} из {len(mapping)}.\n" \
                  f"Строк для проверки (жёлтые): {low}."
            if none:
                msg += f"\nБез пары (серые): {none} — страница источника не найдена, выберите вручную или оставьте «не переносить»."
            if not any(m is not None for m in mapping) and mode == "blue":
                msg += "\nЕсли номера написаны не синими чернилами — в «Дополнительно» выберите " \
                       "«Цвет чернил: Любая» и распознайте снова."
            if dups:
                msg += "\nВ источнике повторяются номера: " + "; ".join(
                    f"{t} (стр. {', '.join(str(i + 1) for i in idx)})" for t, idx in dups.items()) + \
                    " — проверьте, какая страница нужна."
            info(self, msg + "\nРаспознавание рукописных цифр неточное — проверьте каждую строку по миниатюрам.")

        def fail(msg):
            old = stale()
            dlg.close()
            if old:
                return
            self._recog = None
            error(self, "Не удалось распознать: " + msg)

        self._cancel_recognize()
        box = {}
        t = box["t"] = self._recog = run_task(work, done, fail, lambda i, n: dlg.setValue(int(100 * i / max(n, 1))))
        dlg.canceled.connect(lambda: setattr(t, "cancelled", True))

    # ---------- шаги, подсказка, перетаскивание ----------
    def step_index(self) -> int:
        if not self.job:
            return 0
        if self._saved and not self.is_dirty():
            return 3
        return 2 if (self._reviewed or self.undo_stack.count()) else 1

    def accept_files(self, paths: list[str]):
        """Файлы, брошенные на экран: первый — источник (если ещё нет), затем назначение."""
        for p in paths[:2]:
            if self.acts is None or (len(paths) == 2 and p == paths[0]):
                self.open_acts(p)
            else:
                self.open_receipts(p)

    def tour_steps(self):
        from .tour import Step
        adv = lambda: self.advanced.set_expanded(True)   # noqa: E731
        return [
            Step(None, "Перенос областей",
                 "Программа берёт одну и ту же область со страниц одного PDF (<b>источник</b>) и ставит её на "
                 "соответствующие страницы другого (<b>назначение</b>). Исходные файлы не меняются."),
            Step(self.dz_acts, "1. Источник", "Откройте PDF, из которого берётся область. Файл можно просто "
                 "перетащить сюда мышью."),
            Step(self.dz_rec, "…и назначение", "Откройте PDF, на страницы которого нужно поставить область."),
            Step(self.table, "2. Пары страниц", "Каждая строка — страница назначения. В столбце «Область из "
                 "источника» выберите страницу источника или «не переносить». Щёлкните строку — справа "
                 "появятся обе страницы."),
            Step(self.btn_recognize, "Подобрать пары автоматически", "Программа прочитает номера в зелёных зонах "
                 "и подберёт пары сама. <b>Жёлтые строки</b> проверьте обязательно."),
            Step(self.card_act, "Красная рамка — откуда", "Перетащите рамку мышью, размер меняется за квадратик в "
                 "углу. Внизу экрана видно, что вырезалось: если обрезано — увеличьте рамку."),
            Step(self.card_rec, "Синяя рамка — куда", "Место на странице назначения. Двигается так же. "
                 "Масштаб — кнопками под страницей или Ctrl + колесо мыши."),
            Step(self.advanced, "Дополнительно", "Шаблоны страниц (запомнить рамки), зоны номера и цвет чернил. "
                 "Нужны не всегда.", adv),
            Step(self.btn_save, "3. Сохраните", "Создаётся новый PDF. «Предпросмотр» рядом покажет результат без "
                 "сохранения. Ctrl + Z отменяет последнее действие."),
        ]

    # ---------- шаблоны ----------
    def capture_template(self, name: str) -> tp.Template:
        j = self.job
        t = tp.Template(name, src_rect=j.src_rect if j else load_rect("sign/src", sig.DEFAULT_SRC_RECT),
                        dst_rect=j.dst_rect if j else load_rect("sign/dst", sig.DEFAULT_DST_RECT),
                        src_rect2=j.src_rect2 if j else None, dst_rect2=j.dst_rect2 if j else None,
                        zones_act=[self.zone_act], zones_rec=[self.zone_rec],
                        ink_mode=self.cb_mode.currentData(), sensitivity=self.sl_sens.value() / 100,
                        keep_colors=self.chk_keep.isChecked())
        r, a = self.current()
        if self.acts is not None:
            t.fp_act = tp.fingerprint(self.acts, a if a is not None else 0)
        if self.rec is not None:
            t.fp_rec = tp.fingerprint(self.rec, r if r is not None and r >= 0 else 0)
        return t

    def apply_template(self, t: tp.Template):
        if t.zones_act:
            self.zone_act = t.zones_act[0]
            save_rect("sign/zone_act", self.zone_act)
        if t.zones_rec:
            self.zone_rec = t.zones_rec[0]
            save_rect("sign/zone_rec", self.zone_rec)
        save_rect("sign/src", t.src_rect)
        save_rect("sign/dst", t.dst_rect)
        self._loading = True
        self.cb_mode.setCurrentIndex(max(0, self.cb_mode.findData(t.ink_mode)))
        self.sl_sens.setValue(int(round(t.sensitivity * 100)))
        self.chk_keep.setChecked(getattr(t, "keep_colors", True))
        self._loading = False
        if self.job:
            self.job.src_rect = t.src_rect or self.job.src_rect
            self.job.dst_rect = t.dst_rect or self.job.dst_rect
            self.job.src_rect2, self.job.dst_rect2 = t.src_rect2, t.dst_rect2
            self.chk_second.blockSignals(True)
            self.chk_second.setChecked(t.src_rect2 is not None and t.dst_rect2 is not None)
            self.chk_second.blockSignals(False)
            self.job.ink_mode, self.job.sensitivity = t.ink_mode, t.sensitivity
            self.job.uniform_color = not getattr(t, "keep_colors", True)
            self.show_row(self.table.currentRow())
            self.commit("шаблон «%s»" % t.name)

    # ---------- для пакетного режима ----------
    def load_pair(self, acts: str, receipts: str, template: str | None = None, mapping=None,
                  src_overrides=None, dst_overrides=None, reviewed_settings=None):
        # Оба файла открываем до смены экрана. Иначе при сбое второго остаётся чужая пара
        # (новый источник и старое назначение), а Ctrl+Z уже нечего возвращать.
        acts, acts_doc = open_document(self, acts)
        if acts_doc is None:
            return False
        receipts, rec_doc = open_document(self, receipts)
        if rec_doc is None:
            acts_doc.close()
            return False
        if (self.job or stamp_output.has_stamp_output(self)) and not confirm_discard(self, "пары страниц, рамки и штампы"):
            acts_doc.close()
            rec_doc.close()
            return False
        self._cancel_recognize()
        stamp_output.reset(self)
        old_acts, self.acts_path, self.acts = self.acts, acts, acts_doc
        old_rec, self.rec_path, self.rec = self.rec, receipts, rec_doc
        self._close_doc(old_acts)
        self._close_doc(old_rec)
        self.dz_acts.set_loaded(f"{file_label(acts)} · {len(self.acts)} стр.")
        self.dz_rec.set_loaded(f"{file_label(receipts)} · {len(self.rec)} стр.")
        self.nums_act = []
        self.nums_rec = []
        self.page_tpl = {"act": {}, "rec": {}}
        self.rebuild()
        self.tbar.reload(template or NONE)
        if template:
            t = tp.get(template)
            if t:
                self.apply_template(t)
        if self.job and mapping is not None:
            self.set_mapping(list(mapping))
            self.job.src_overrides = dict(src_overrides or {})
            self.job.dst_overrides = dict(dst_overrides or {})
            if reviewed_settings is not None:
                reviewed_settings.apply(self.job)
                self.set_state(self.get_state())
            else:
                self.show_row(self.table.currentRow())
        self.reset_undo()
        return True

    def export_pair(self) -> dict | None:
        if not self.job:
            return None
        from ..core.batch import ReviewedSettings
        return dict(acts=self.acts_path, receipts=self.rec_path, mapping=list(self.job.mapping),
                    reviewed_settings=ReviewedSettings.from_job(self.job),
                    src_overrides=dict(self.job.src_overrides), dst_overrides=dict(self.job.dst_overrides),
                    src_overrides2=dict(self.job.src_overrides2), dst_overrides2=dict(self.job.dst_overrides2),
                    template=self.tbar.current_name())

    # ---------- рамки ----------
    def _pick_src_page(self, index):
        if not self.job or self._loading:
            return
        row = self.table.currentRow()
        if row < 0:
            return
        cb = self.table.cellWidget(row, C_ACT)
        if cb is not None:
            cb.setCurrentIndex(index + 1)

    def _pick_dst_page(self, index):
        if 0 <= index < self.table.rowCount():
            self.table.setCurrentCell(index, C_ACT)

    def second_toggled(self, checked):
        if self._loading or not self.job:
            return
        if checked:
            self.job.src_rect2 = self.job.src_rect2 or sig.DEFAULT_SRC_RECT2
            self.job.dst_rect2 = self.job.dst_rect2 or sig.DEFAULT_DST_RECT2
        else:
            self.job.src_rect2 = self.job.dst_rect2 = None
            self.job.src_overrides2.clear()
            self.job.dst_overrides2.clear()
            self.r_sig.setChecked(True)
        self.show_row(self.table.currentRow())
        self.commit("вторая область")

    def _angle_changed(self):
        if self._loading or not self.job:
            return
        self.job.angle = self.view_rec.get_angle()
        self.job.angle2 = self.view_rec.get_angle("main2")
        self.commit("поворот области")

    def current(self):
        r = self.table.currentRow()
        if not self.job or r < 0:
            return None, None
        return r, self.job.mapping[r]

    def draw_mode_changed(self, *_):
        key = "zone" if self.r_zone.isChecked() else "main2" if self.r_sig2.isChecked() else "main"
        self.view_act.active = self.view_rec.active = key

    def show_row(self, r):
        if not self.job or r is None or r < 0:
            return
        self._loading = True
        a = self.job.mapping[r]
        self.view_rec.clear_boxes()
        self.view_rec.set_page(page_pixmap(self.rec, r, 90), page_number=r)
        self.chk_dst_own.setChecked(r in self.job.dst_overrides)
        self.view_rec.set_nrect(self.job.dst_overrides.get(r, self.job.dst_rect))
        self.view_rec.set_angle(self.job.angle, emit=False)
        if self.job.dst_rect2 is not None:
            self.view_rec.set_nrect(self.job.dst_overrides2.get(r, self.job.dst_rect2), key="main2")
            self.view_rec.set_angle(self.job.angle2, key="main2", emit=False)
        self.view_rec.set_nrect(self.zone_rec, key="zone")
        self.strip_rec.select_page(r)
        self.view_act.clear_boxes()
        if a is None:
            self.view_act.show_message("Область не переносится")
        else:
            self.view_act.set_page(page_pixmap(self.acts, a, 90))
            self.strip_act.select_page(a)
            self.chk_src_own.setChecked(a in self.job.src_overrides)
            self.view_act.set_nrect(self.job.src_overrides.get(a, self.job.src_rect))
            if self.job.src_rect2 is not None:
                self.view_act.set_nrect(self.job.src_overrides2.get(a, self.job.src_rect2), key="main2")
            self.view_act.set_nrect(self.zone_act, key="zone")
        self._loading = False
        self._ink_timer.start()

    def act_rect_changed(self, key="main"):
        r, a = self.current()
        nr = self.view_act.get_nrect(key)
        if self._loading or a is None or nr is None:
            return
        if key == "zone":
            self.zone_act = nr
            save_rect("sign/zone_act", nr)
            return
        if key == "main2":
            if self.chk_src_own.isChecked():
                self.job.src_overrides2[a] = nr
            else:
                self.job.src_rect2 = nr
            self._ink_timer.start()
            self.commit("вторая рамка в источнике")
            return
        if self.chk_src_own.isChecked():
            self.job.src_overrides[a] = nr
        else:
            self.job.src_rect = nr
            save_rect("sign/src", nr)
        self._ink_timer.start()
        self.commit("рамка в источнике")

    def rec_rect_changed(self, key="main"):
        r, _ = self.current()
        nr = self.view_rec.get_nrect(key)
        if self._loading or r is None or nr is None:
            return
        if key == "zone":
            self.zone_rec = nr
            save_rect("sign/zone_rec", nr)
            return
        if key == "main2":
            if self.chk_dst_own.isChecked():
                self.job.dst_overrides2[r] = nr
            else:
                self.job.dst_rect2 = nr
            self.commit("вторая рамка в назначении")
            return
        if self.chk_dst_own.isChecked():
            self.job.dst_overrides[r] = nr
        else:
            self.job.dst_rect = nr
            save_rect("sign/dst", nr)
        self.commit("рамка в назначении")

    def src_own_toggled(self, checked):
        self._own_toggled(checked, src=True)

    def dst_own_toggled(self, checked):
        self._own_toggled(checked, src=False)

    def _own_toggled(self, checked, src: bool):
        """Галочка «только эта страница» сразу закрепляет место и так же сразу его отпускает."""
        if self._loading or not self.job:
            return
        row, act = self.current()
        if src:
            page, box, view, shared = act, self.chk_src_own, self.view_act, self.job.src_rect
            overrides = self.job.src_overrides
        else:
            page, box, view, shared = row, self.chk_dst_own, self.view_rec, self.job.dst_rect
            overrides = self.job.dst_overrides
        if page is None:
            self._loading = True
            box.setChecked(False)
            self._loading = False
            return
        if checked:
            nr = view.get_nrect()
            if nr is None:
                return
            overrides[page] = nr
        else:
            overrides.pop(page, None)
            self._loading = True
            view.set_nrect(shared, emit=False)
            self._loading = False
        if src:
            self._ink_timer.start()
        self.commit("рамка только для этой страницы" if checked else "общая рамка")

    def ink_changed(self, *_):
        if self._loading or not self.job:
            return
        self.job.ink_mode = self.cb_mode.currentData()
        self.job.sensitivity = self.sl_sens.value() / 100
        self.job.uniform_color = not self.chk_keep.isChecked()
        settings().setValue("sign/ink_mode", self.job.ink_mode)
        settings().setValue("sign/sens", self.sl_sens.value())
        settings().setValue("sign/keep", "true" if self.chk_keep.isChecked() else "false")
        self._ink_timer.start()
        self.commit("чернила")

    def update_ink_preview(self):
        r, a = self.current()
        if a is None or not self.job:
            self.lbl_ink.clear()
            return
        src = self.job.src_overrides.get(a, self.job.src_rect)
        rgba = sig.preview_cut(self.job, self.acts, a, src, 110)
        if rgba.size == 0:
            return
        # показываем на белом фоне
        import numpy as np
        al = rgba[..., 3:4].astype(np.float32) / 255
        rgb = (255 * (1 - al) + rgba[..., :3] * al).astype(np.uint8)
        pm = np_to_pixmap(rgb)
        self.lbl_ink.setPixmap(pm.scaled(self.lbl_ink.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def reset_rects(self):
        if self.job:
            self.job.src_rect, self.job.dst_rect = sig.DEFAULT_SRC_RECT, sig.DEFAULT_DST_RECT
            self.job.src_overrides.clear()
            self.job.dst_overrides.clear()
            if self.job.src_rect2 is not None:
                self.job.src_rect2, self.job.dst_rect2 = sig.DEFAULT_SRC_RECT2, sig.DEFAULT_DST_RECT2
                self.job.src_overrides2.clear()
                self.job.dst_overrides2.clear()
            self.job.angle = self.job.angle2 = 0
            self.show_row(self.table.currentRow())
            self.commit("рамки по умолчанию")

    # ---------- результат ----------
    def preview(self):
        job = self.job
        if not job and not (self.rec is not None and stamp_output.has_stamp_output(self)):
            return error(self, "Сначала откройте оба PDF: источник и назначение.")
        def render(index):
            if job is None:
                return page_pixmap(self.rec, index, 110), "Документ назначения со штампами"
            pixmap = np_to_pixmap(sig.preview_page(job, index, dpi=110))
            act = job.mapping[index]
            if job is self.job:
                self._reviewed = True
                self.header.state_changed.emit()
            return pixmap, "Без переноса" if act is None else f"Область из источника, стр. {act + 1}"

        open_preview(self, "Предпросмотр результата", "ReceiptPreview", "Страница", len(self.rec), render,
                     stamp_page_offset=0)

    def save(self, out: str = ""):
        if not self.job and not stamp_output.has_stamp_output(self):
            return error(self, "Сначала откройте оба PDF: источник и назначение.")
        base = self.rec_path
        suffix = "с_переносом" if self.job else stamp_output.stamp_suffix(self)
        out = out or ask_save(self, safe_output_path(base, suffix))
        if not out:
            return
        try:
            with progress_window(self, "Переношу области…") as prog:
                writer = (lambda path: prog.run(sig.apply_transfer, self.job, path)) if self.job else None
                rep = stamp_output.write(self, out, writer, source=base, inputs=(self.acts_path,), run=prog.run)
        except Cancelled:
            return info(self, "Отменено — новый файл не создан.")
        except Exception as e:  # noqa: BLE001
            log.exception("Сохранение переноса областей")
            return error(self, str(e))
        self.mark_saved()
        stamp_output.mark_saved(self)
        self._saved = True
        if rep is None:
            return info(self, f"Сохранён файл {os.path.basename(out)}.",
                        action=("Открыть папку", lambda: open_folder(out)))
        msg = (f"Готово! Сохранён файл {os.path.basename(out)}.\nОбластей перенесено: {len(rep['placed'])}, "
               f"страниц без переноса: {len(rep['blank'])}.")
        if rep["empty_ink"]:
            msg += "\nВнимание: в красной рамке ничего не нашлось для страниц: " + \
                   ", ".join(str(i + 1) for i in rep["empty_ink"]) + ". Проверьте красную рамку."
        info(self, msg, action=("Открыть папку", lambda: open_folder(out)))
