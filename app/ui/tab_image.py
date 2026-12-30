"""Вкладка «Вставка картинки»."""
from __future__ import annotations

import os
from functools import partial

import numpy as np
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QRadioButton, QSpinBox,
                               QVBoxLayout, QWidget)

from ..core import imageinsert, pages
from ..core.logsetup import log
from ..core.intake import IMAGE_FILTER, IMAGES, file_label, is_image
from ..core.pdfutil import Cancelled, NRect, PdfError, safe_output_path
from . import stamp_output
from .stamp_overlay import StampOverlay
from .infra import UndoMixin, confirm_discard, last_dir, remember_dir
from .thumbs import page_pixmap
from .chrome import DropZone, ScreenHeader
from .widgets import open_document, open_folder, PageView, angle_bar, ask_open_pdf, ask_save, big_button, error, info, np_to_pixmap, zoom_bar, progress_window

HELP = ("Откройте документ и картинку. Перетащите картинку мышью, размер — синим квадратиком в углу. "
        "Масштаб — Ctrl+колесо. Выберите страницы и нажмите «Сохранить». Ctrl+Z — отменить.")


class ImageTab(QWidget, UndoMixin):
    def __init__(self):
        super().__init__()
        self.init_undo()
        self.doc = None
        self.path = ""
        self.img_path = ""
        self.img = None
        self._saved = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 16)
        lay.setSpacing(12)
        self.header = ScreenHeader("Вставка картинки",
                                   "Добавьте фотографию, рисунок или логотип на выбранные страницы PDF.",
                                   ["Откройте файл и картинку", "Поставьте картинку на место", "Сохраните новый PDF"])
        lay.addWidget(self.header)
        top = QHBoxLayout()
        top.setSpacing(12)
        self.dz_pdf = DropZone("Документ", "Перетащите сюда документ или нажмите")
        self.dz_pdf.clicked.connect(self.open_pdf)
        self.dz_pdf.files.connect(lambda ps: self.open_pdf(ps[0]))
        self.dz_img = DropZone("Картинка", "Перетащите PNG, JPEG, TIFF или другую картинку",
                               exts=IMAGES, icon_name="image")
        self.dz_img.clicked.connect(self.open_image)
        self.dz_img.files.connect(lambda ps: self.open_image(ps[0]))
        top.addWidget(self.dz_pdf, 1)
        top.addWidget(self.dz_img, 1)
        lay.addLayout(top)
        opts = QHBoxLayout()
        self.chk_white = QCheckBox("Убрать белый фон")
        self.chk_white.setToolTip("Сделать белые участки изображения прозрачными")
        self.chk_white.toggled.connect(self.white_toggled)
        opts.addWidget(self.chk_white)
        opts.addSpacing(20)
        opts.addWidget(QLabel("Страница:"))
        self.spin = QSpinBox()
        self.spin.setMinimum(1)
        self.spin.setToolTip("Какую страницу показать")
        self.spin.valueChanged.connect(self.show_page)
        opts.addWidget(self.spin)
        self.lbl = QLabel("")
        self.lbl.setObjectName("Muted")
        opts.addWidget(self.lbl)
        opts.addStretch()
        lay.addLayout(opts)

        self.view = PageView(color="#1565c0")
        self.stamp_overlay = StampOverlay(self, self.view, over_box_images=True)
        self.view.rectChanged.connect(lambda *_: self.commit("положение картинки"))
        lay.addWidget(self.view, 1)
        lay.addLayout(zoom_bar(self.view))
        lay.addLayout(angle_bar(self.view, lambda: self.commit("поворот картинки")))

        bottom = QHBoxLayout()
        bottom.addWidget(QLabel("Куда:"))
        self.r_cur = QRadioButton("только эта страница")
        self.r_cur.setChecked(True)
        self.r_all = QRadioButton("все страницы")
        self.r_sel = QRadioButton("страницы:")
        self.ed_pages = QLineEdit()
        self.ed_pages.setPlaceholderText("например 1-3, 5")
        for w in (self.r_cur, self.r_all, self.r_sel, self.ed_pages):
            bottom.addWidget(w)
        bottom.addStretch()
        self.r_cur.setToolTip("Картинка встанет только на показанную страницу")
        self.r_all.setToolTip("Картинка встанет на каждую страницу файла")
        self.r_sel.setToolTip("Картинка встанет на перечисленные страницы")
        self.where = bottom
        self.btn_save = big_button("💾 Сохранить новый PDF…", self.save, primary=True)
        bottom.addWidget(self.btn_save)
        lay.addLayout(bottom)
        self.reset_undo()

    # ---------- шаги, подсказка, перетаскивание ----------
    def step_index(self) -> int:
        if not (self.doc and self.img_path):
            return 0
        if not self.undo_stack.count() and not self._saved:
            return 1
        return 3 if self._saved and not self.is_dirty() else 2

    def accept_files(self, paths: list[str]):
        for p in paths:
            if is_image(p):
                self.open_image(p)
            else:
                self.open_pdf(p)

    def tour_steps(self):
        from .tour import Step
        return [
            Step(None, "Вставка картинки", "Добавьте изображение на одну или несколько страниц PDF. "
                 "Нажимайте «Далее»."),
            Step(self.dz_pdf, "1. Откройте PDF", "Нажмите или перетащите сюда документ."),
            Step(self.dz_img, "…и картинку", "Выберите фотографию или рисунок: PNG, JPEG, TIFF и другие."),
            Step(self.chk_white, "Убрать белый фон", "Отметьте, чтобы белый фон картинки стал прозрачным и не "
                 "закрывал текст документа."),
            Step(self.view, "2. Поставьте на место", "Перетащите картинку мышью. Размер — за синий квадратик "
                 "в углу. Ctrl + колесо мыши — масштаб страницы."),
            Step(self.spin, "Другая страница", "Выберите, какую страницу показать."),
            Step(self.r_cur, "Куда ставить", "Только на эту страницу, на все страницы или на перечисленные "
                 "(например «1-3, 5»)."),
            Step(self.btn_save, "3. Сохраните", "Создаётся новый PDF, исходный не меняется. "
                 "Ctrl + Z отменяет последнее действие."),
        ]

    # ---------- Ctrl+Z ----------
    def get_state(self):
        return dict(rect=self.view.get_nrect(), img=self.img_path, white=self.chk_white.isChecked(),
                    angle=self.view.get_angle())

    def set_state(self, st):
        self.chk_white.blockSignals(True)
        self.chk_white.setChecked(st["white"])
        self.chk_white.blockSignals(False)
        self.img_path = st["img"]
        self.dz_img.set_loaded(os.path.basename(self.img_path))
        if self.img_path:
            try:
                self.img = imageinsert.load_image(self.img_path, st["white"])
            except PdfError as e:
                return error(self, str(e))
            if st["rect"] is not None and self.doc:
                self.view.set_nrect(st["rect"], np_to_pixmap(np.array(self.img)), emit=False)
                self.view.set_angle(st.get("angle", 0), emit=False)
        else:
            self.img = None
            self.view.remove_box("main")

    def open_pdf(self, path: str = ""):
        path = path or ask_open_pdf(self)
        if path:
            path, doc = open_document(self, path)
            if doc is None:
                return
            if self.doc is not None and not confirm_discard(self, "положение картинки"):
                doc.close()
                return
            if self.doc is not None:
                self.doc.close()
            stamp_output.reset(self)
            self.path, self.doc = path, doc
            self._saved = False
            self.spin.setMaximum(len(self.doc))
            self.lbl.setText(f"из {len(self.doc)}")
            self.dz_pdf.set_loaded(f"{file_label(path)} · {len(self.doc)} стр.")
            self.show_page()
            if self.img_path:
                self.reload_image(initial=self.view.get_nrect() is None)
            self.reset_undo()

    def open_image(self, path: str = ""):
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Картинка", last_dir(), IMAGE_FILTER)
            remember_dir(path)
        if path:
            try:
                imageinsert.load_image(path, False)   # проверка до того, как менять экран
            except PdfError as e:
                log.warning("Картинка %s: %s", path, e)
                return error(self, str(e))
            self.img_path = path
            self.dz_img.set_loaded(os.path.basename(path))
            self.reload_image(initial=True)
            self.commit("картинка")

    def white_toggled(self, *_):
        self.reload_image()
        self.commit("белый фон")

    def reload_image(self, initial=False):
        if not self.img_path:
            return
        try:
            self.img = imageinsert.load_image(self.img_path, self.chk_white.isChecked())
        except PdfError as e:   # картинку удалили/переместили, пока программа открыта
            return error(self, str(e))
        if not self.doc:
            return
        pm = np_to_pixmap(np.array(self.img))
        nr = None if initial else self.view.get_nrect()
        if nr is None:
            pr = self.doc[self.spin.value() - 1].rect
            aspect = pr.width / pr.height * self.img.height / self.img.width
            w = min(0.3, 0.6 / aspect)
            h = w * aspect
            x = (1 - w) / 2
            y = min(0.4, (1 - h) / 2)
            nr = NRect(x, y, x + w, y + h)
        self.view.set_nrect(nr, pm, emit=False)

    def show_page(self, *_):
        if self.doc:
            page = self.spin.value() - 1
            self.view.set_page(page_pixmap(self.doc, page, 90), page_number=page)

    def target_pages(self) -> list[int]:
        n = len(self.doc)
        if self.r_all.isChecked():
            return list(range(n))
        if self.r_sel.isChecked():
            # «1-3, 2» — вторая страница один раз (иначе картинка легла бы на неё дважды)
            return sorted({i for g in pages.parse_ranges(self.ed_pages.text(), n) for i in g})
        return [self.spin.value() - 1]

    def save(self, out: str = ""):
        rect = self.view.get_nrect()
        has_image = self.img is not None and rect is not None
        if self.doc is None or not (has_image or stamp_output.has_stamp_output(self)):
            return error(self, "Откройте документ и выберите картинку.")
        try:
            tp = self.target_pages() if has_image else []
            suffix = "с_картинкой" if has_image else stamp_output.stamp_suffix(self)
            out = out or ask_save(self, safe_output_path(self.path, suffix))
            if out:
                with progress_window(self, "Сохраняю PDF…") as prog:
                    writer = None
                    if has_image:
                        writer = partial(prog.run, imageinsert.insert_image, self.path, self.img, rect, tp,
                                         angle=self.view.get_angle())
                    stamp_output.write(self, out, writer, source=self.path, inputs=(self.img_path,), run=prog.run)
                stamp_output.mark_saved(self)
                self.mark_saved()
                self._saved = True
                msg = f"Картинка поставлена на {len(tp)} стр." if has_image else "Документ сохранён."
                info(self, f"{msg} Файл: {os.path.basename(out)}",
                     action=("Открыть папку", lambda: open_folder(out)))
        except Cancelled:
            info(self, "Отменено — новый файл не создан.")
        except Exception as e:  # noqa: BLE001
            log.exception("Вставка картинки")
            error(self, str(e))
