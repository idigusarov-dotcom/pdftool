"""Изолированный импорт. MuPDF не блокирует цикл Qt даже внутри convert_to_pdf."""
import os
import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, QProcess, Qt
from PySide6.QtWidgets import QProgressDialog

from ..core.pdfutil import Cancelled, PdfError


def convert_in_background(parent, source: str, destination: str):
    dialog = QProgressDialog(f"Открываю «{os.path.basename(source)}»…", "Отмена", 0, 0, parent)
    dialog.setWindowTitle("Подготовка PDF")
    dialog.setWindowModality(Qt.ApplicationModal)
    dialog.setMinimumDuration(0)
    process = QProcess(dialog)
    args = ["--convert-document", source, destination]
    if not getattr(sys, "frozen", False):
        args.insert(0, str(Path(__file__).resolve().parents[2] / "run.py"))
    loop = QEventLoop()
    process.finished.connect(loop.quit)
    process.errorOccurred.connect(lambda error: loop.quit() if error == QProcess.FailedToStart else None)
    dialog.canceled.connect(process.kill)
    process.setStandardOutputFile(QProcess.nullDevice())
    process.setStandardErrorFile(QProcess.nullDevice())
    try:
        dialog.show()
        process.start(sys.executable, args)
        if process.state() != QProcess.NotRunning:
            loop.exec()
        if dialog.wasCanceled() or process.state() != QProcess.NotRunning:
            raise Cancelled()
        if process.error() == QProcess.FailedToStart:
            raise PdfError("Не удалось запустить преобразование документа.")
        if process.exitStatus() != QProcess.NormalExit or process.exitCode():
            error_file = Path(destination + ".error")
            message = error_file.read_text(encoding="utf-8") if error_file.is_file() else ""
            raise PdfError(message or "Преобразование документа прервано. Откройте его снова.")
    finally:
        if process.state() != QProcess.NotRunning:  # выход приложения прервал вложенный цикл
            process.kill()
            process.waitForFinished()
        dialog.close()
        dialog.deleteLater()
