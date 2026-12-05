"""Расстановка на результате текущего экрана без изменения исходного PDF."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QMessageBox, QVBoxLayout

from ..core import stamps
from ..core.intake import file_label
from ..core.pdfutil import Cancelled, PdfError, human_error, safe_output_path
from . import stamp_output
from .stamp_sets_dialog import StampSetsDialog
from .tab_stamps import StampsTab
from .widgets import ask_save, big_button, progress_window


class StampPlacementDialog(QDialog):
    def __init__(self, parent, target, owner=None, *, protected_inputs=()):
        super().__init__(parent)
        self.owner = owner
        self.target = target
        self.protected_inputs = tuple(protected_inputs) + (target.inputs if target else ())
        self.staging = None
        self._display_path = ""
        self.setWindowTitle("Расстановка штампов")
        outer = QVBoxLayout(self)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        self.tab = StampsTab(draft_mode=target is not None)
        self.tab.btn_save.hide()
        self.tab.header.hide()
        outer.addWidget(self.tab, 1)
        QShortcut(QKeySequence.Undo, self, activated=self.tab.undo_stack.undo)
        QShortcut(QKeySequence.Redo, self, activated=self.tab.undo_stack.redo)

        footer = QHBoxLayout()
        self.btn_cancel = big_button("Закрыть" if owner is None else "Отмена", self.reject)
        footer.addWidget(self.btn_cancel)
        footer.addStretch()
        self.btn_export = big_button("Сохранить копию…", self.export_copy, primary=owner is None)
        footer.addWidget(self.btn_export)
        self.btn_apply = big_button("Применить", self.apply, primary=True,
                                    tip="Включить расстановку в обычное сохранение PDF этого инструмента")
        self.btn_apply.setVisible(owner is not None)
        footer.addWidget(self.btn_apply)
        for button in (self.btn_apply, self.btn_cancel, self.btn_export):
            button.setAutoDefault(False)
        outer.addLayout(footer)
        self.tab.placementChanged.connect(self._sync)
        self.resize(QSize(840, 690).boundedTo(parent.size()).boundedTo(self.screen().availableSize() - QSize(20, 54)))

    def prepare(self):
        if self.target is None:
            self.status.setText("Откройте документ, в который хотите поставить штампы.")
        else:
            path = self.target.direct_path
            if not path:
                self.staging = TemporaryDirectory(prefix="pdftool-stamps-")
                path = str(Path(self.staging.name) / "document.pdf")
                with progress_window(self.parentWidget(), "Готовим страницы для штампов…") as job:
                    job.run(self.target.write, path)
            if not self.tab.open(path, self.target.page):
                raise PdfError("Не удалось открыть документ для расстановки штампов.")
            label = file_label(self.target.source)
            self.setWindowTitle(f"Расстановка штампов — {label}")
            self.status.setText(f"Штампы будут сохранены в отдельной копии «{label}».")
            if self.owner is not None:
                self.tab.set_state(stamp_output.current(self.owner, self.target))
                self.tab.reset_undo()
                if stamp_output.changed_target(self.owner, self.target):
                    self.status.setText("Страницы документа изменились. Расставьте штампы заново или нажмите "
                                        "«Применить», чтобы убрать прежнюю расстановку.")
                else:
                    self.status.setText(f"«{label}» · Нажмите «Поставить» в каждом нужном месте. "
                                        "Затем примените расстановку к документу.")
        self._sync()

    def _sync(self):
        if self.target is None and self.tab.path and self.tab.path != self._display_path:
            self._display_path = self.tab.path
            self.setWindowTitle(f"Расстановка штампов — {file_label(self.tab.path)}")
            self.status.setText("Расставьте штампы и сохраните PDF в отдельный файл.")
        ready = self.tab.doc is not None and not self.tab.has_pending
        self.btn_export.setEnabled(self.tab.can_export)
        existing = self.owner is not None and stamp_output.count_for_screen(self.owner)
        self.btn_apply.setEnabled(ready and bool(existing or self.tab.placements))

    def open_sets(self):
        if self.tab.sets_dialog is None:
            self.tab.sets_dialog = StampSetsDialog(self.tab, start_page=self.tab.number + 1)
        self.tab.open_sets()

    def apply(self):
        if self.owner is None or not self.btn_apply.isEnabled():
            return
        try:
            stamp_output.accept(self.owner, self.target, *self.tab.get_state())
        except (PdfError, OSError) as exc:
            self.status.setText(human_error(exc))
            return
        self.accept()

    def export_copy(self, out=""):
        if not self.btn_export.isEnabled():
            return False
        source = self.target.source if self.target else self.tab.path
        suffix = "со_штампами" if self.tab.placements else "без_штампов"
        out = out or ask_save(self, safe_output_path(source, suffix))
        if not out:
            return False
        try:
            if self.target:
                self.target.check_files()
            with progress_window(self, "Сохраняем PDF со штампами…") as job:
                job.run(stamps.apply_stamps, self.tab.path, out, tuple(self.tab.placements),
                        expected_stamp=self.tab.stamp, protected_inputs=self.protected_inputs,
                        before_publish=self.target.check_files if self.target else None)
        except Cancelled:
            return False
        except (OSError, PdfError) as exc:
            self.status.setText(human_error(exc))
            return False
        self.status.setText(f"Копия сохранена · {os.path.basename(out)}")
        self.tab.record_export(mark_clean=self.owner is None)
        return True

    def reject(self):
        if self.owner is None and (self.tab.placements or self.tab.last_export_count) and self.tab.is_dirty():
            answer = QMessageBox.question(self, "Закрыть без сохранения?",
                                          "Есть несохранённые штампы. Закрыть расстановку?",
                                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        super().reject()

    def release_document(self):
        self.tab.close_document()
        if self.staging is not None:
            self.staging.cleanup()
            self.staging = None
