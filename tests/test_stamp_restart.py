"""Два запуска главного окна. Во втором доступны только библиотека и новый PDF."""
import io
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pymupdf
from PIL import Image
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QInputDialog

from app.core.pdfutil import NRect
from app.main import MainWindow, setup_app
from e2e_lib import app, shot, wait_until


def _save_cutout(window, path):
    window.open_task("fragment")
    tab = window.fragment
    assert tab.open_src(str(path))
    tab.cb_mode.setCurrentIndex(tab.cb_mode.findData("blue"))
    tab.view_src.set_nrect(NRect(.15, .15, .85, .85))
    assert wait_until(app, tab.btn_retouch.isEnabled, timeout=3)

    def retouch_center():
        dialog = app.activeModalWidget()
        view = dialog.view
        try:
            dialog.btn_erase.click()
            dialog.sp_size.setValue(110)
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.mapFromScene(view.sceneRect().center()))
            dialog.btn_paint.click()
            dialog.swatches["#2e9e44"].click()
            dialog.sp_opacity.setValue(50)
            dialog.sp_size.setValue(24)
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.mapFromScene(view.sceneRect().center()))
        finally:
            dialog.btn_ok.click()

    QTimer.singleShot(0, retouch_center)
    tab.btn_retouch.click()
    assert len(tab.cur_retouch) == 2
    with patch.object(QInputDialog, "getText", return_value=("Синий штамп", True)):
        tab.btn_stamp.click()


def _run_window(folder, create):
    setup_app(app)
    window = MainWindow()
    window.resize(1400, 900)
    window.show()
    if create:
        _save_cutout(window, folder / "Источник.pdf")

    window.open_task("stamps")
    tab = window.stamps
    assert tab.open(str(folder / ("Бланк.pdf" if create else "Получатель.pdf")))
    window.btn_stamps.click()
    picker = window.stamp_picker
    assert picker.library.current_stamp().name == "Синий штамп"
    picker.choose_button.click()
    for page, start in ([(1, .1), (3, .5)] if create else [(1, .3)]):
        tab.spin.setValue(page)
        tab.view.set_nrect(NRect(start, start, start + .4, start + .4), tab.view.box.pixmap)
        tab.btn_place.click()
    tab.btn_sets.click()
    sets = tab.sets_dialog
    if create:
        with patch.object(QInputDialog, "getText", return_value=("Два оттиска", True)):
            sets.btn_save.click()
        assert sets.current_set().name == "Два оттиска", sets.message.text()
        sets.btn_close.click()
    else:
        assert sets.current_set().name == "Два оттиска"
        sets.start_page.setValue(2)
        sets.btn_apply.click()
        placements, names = tab.get_state()
        assert names == ("Синий штамп",) * 3 and [p.page for p in placements] == [0, 1, 3]
        assert placements[0].png == placements[1].png == placements[2].png
        with Image.open(io.BytesIO(placements[0].png)) as image:
            assert image.getpixel((image.width // 2, image.height // 2)) == (46, 158, 68, 128)
        shot(window, "stamp-set-after-restart")
        with patch("app.ui.tab_stamps.ask_save", return_value=str(folder / "Готово.pdf")):
            tab.btn_save.click()
    assert window.close()
    app.processEvents()


def test_retouch_and_stamp_set_survive_restart(tmp_path):
    donor = tmp_path / "Источник.pdf"
    form = tmp_path / "Бланк.pdf"
    target = tmp_path / "Получатель.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=144, height=144)
        page.draw_circle((72, 72), 36, fill=(0, 0, 1), color=None)
        pdf.save(donor)
    with pymupdf.open() as pdf:
        for index in range(4):
            page = pdf.new_page(width=200, height=200)
            page.draw_rect(page.rect, fill=(1, .75, .75), color=None)
            page.insert_text((10, 14), f"Form {index + 1}")
            if index == 2:
                pdf.save(form)
        pdf.save(target)

    originals = {path: path.read_bytes() for path in (donor, form, target)}
    repo = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(repo), str(repo / "qa"))),
               PDFTOOL_SETTINGS="PdfToolTestStampRestart", PDFTOOL_STAMPS=str(tmp_path / "Штампы"),
               PDFTOOL_TEMPLATES=str(tmp_path / "Шаблоны"), XDG_CONFIG_HOME=str(tmp_path))
    for phase in ("save", "reuse"):
        subprocess.run([sys.executable, __file__, str(tmp_path), phase], cwd=repo, env=env, check=True, timeout=60)
        if phase == "save":
            assert donor.read_bytes() == originals[donor] and form.read_bytes() == originals[form]
            donor.unlink()
            form.unlink()

    assert target.read_bytes() == originals[target]
    with pymupdf.open(target) as source, pymupdf.open(tmp_path / "Готово.pdf") as exported:
        assert [p.get_text().strip() for p in exported] == [f"Form {i}" for i in range(1, 5)]
        for index, center in enumerate((100, 60, None, 140)):
            before = source[index].get_pixmap()
            after = exported[index].get_pixmap()
            if center is None:
                assert after.samples == before.samples
                continue
            assert after.pixel(center + 9, center) == before.pixel(center + 9, center)
            # Зелёная точка с непрозрачностью 50 % на розовом листе.
            red, green, blue = after.pixel(center, center)
            assert 147 <= red <= 153 and 171 <= green <= 177 and 126 <= blue <= 132
            red, green, blue = after.pixel(center + 30, center)
            assert blue > 230 and max(red, green) < 30


if __name__ == "__main__":
    _run_window(Path(sys.argv[1]), sys.argv[2] == "save")
