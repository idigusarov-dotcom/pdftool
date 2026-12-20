"""Самопроверка собранной программы: `PdfTool.exe --self-test <папка>`.

Нужна для CI (проверить, что в exe попали шрифты, иконки, модель цифр, что работают PyMuPDF и Qt,
пути с кириллицей и пробелами) и для поддержки: на любом ПК можно запустить и прислать selftest.json.
Использует отдельные настройки, папку шаблонов и временную библиотеку штампов.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import traceback


def _make_pdf(path: str, n: int, font: str, text: str) -> None:
    import pymupdf
    d = pymupdf.open()
    for i in range(n):
        p = d.new_page()
        p.insert_text((72, 100), text.format(i=i + 1), fontname="inter", fontfile=font, fontsize=14)
        p.draw_bezier((120, 640), (160, 600), (200, 680), (260, 630), color=(0.1, 0.2, 0.7), width=2)
    d.save(path)
    d.close()


def run(out_dir: str) -> int:
    out_dir = os.path.abspath(out_dir)
    work = os.path.join(out_dir, "Проверка путей с пробелами")
    os.makedirs(work, exist_ok=True)
    os.environ["PDFTOOL_SETTINGS"] = "PdfToolSelfTest"
    os.environ["PDFTOOL_TEMPLATES"] = os.path.join(work, "шаблоны")
    report: dict = {"frozen": bool(getattr(sys, "frozen", False)), "platform": sys.platform, "checks": {}}

    def check(name, fn):
        t0 = time.perf_counter()
        try:
            res = fn()
            report["checks"][name] = {"ok": True, "result": res, "sec": round(time.perf_counter() - t0, 2)}
        except Exception:  # noqa: BLE001
            report["checks"][name] = {"ok": False, "error": traceback.format_exc()}

    from PySide6.QtWidgets import QApplication, QLabel
    from . import APP_NAME, __version__
    report["version"] = __version__
    import platform
    report["machine"] = platform.machine()
    report["os"] = platform.mac_ver()[0] and f"macOS {platform.mac_ver()[0]}" or platform.platform()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("AkvaTehStroy")

    from .main import MainWindow, setup_app
    from .ui import style

    def build_and_tls():
        from PySide6.QtNetwork import QSslSocket
        from .build_info import installed_info
        build = installed_info()
        assert build.get("id") and build.get("date"), "не найдена информация о сборке"
        if report["frozen"] and sys.platform == "darwin":
            import plistlib
            from pathlib import Path
            with (Path(sys.executable).parent.parent / "Info.plist").open("rb") as f:
                plist = plistlib.load(f)
            assert plist["PdfToolBuildId"] == build["id"] and plist["PdfToolFullVersion"] == __version__, build
        assert QSslSocket.supportsSsl(), "не загрузился модуль HTTPS для проверки обновлений"
        return build
    check("номер сборки и поддержка HTTPS", build_and_tls)

    def assets():
        fonts = [style.asset("fonts", f) for f in ("Inter-Regular.ttf", "Inter-Medium.ttf", "Inter-SemiBold.ttf")]
        missing = [f for f in fonts if not os.path.isfile(f)]
        assert not missing, f"нет шрифтов: {missing}"
        setup_app(app)
        from PySide6.QtGui import QFontDatabase
        assert "Inter" in QFontDatabase.families(), "запасной шрифт Inter не загрузился"
        fam = app.font().family()
        if sys.platform == "darwin":       # системный шрифт macOS (SF Pro)
            assert fam == QFontDatabase.systemFont(QFontDatabase.GeneralFont).family(), fam
        elif sys.platform.startswith("win"):
            assert fam.startswith("Segoe UI") or fam == "Inter", fam
        icons = [n for n in ("pen-tool", "eraser", "brush", "layers", "scissors", "image", "files", "save", "circle-help",
                             "chevron-up", "chevron-down", "stamp", "pipette", "arrow-left-right")
                 if style.icon(n).isNull()]
        assert not icons, f"не загрузились иконки: {icons}"
        assert os.path.isfile(style.asset("icons", "app-logo.png")), "нет логотипа"
        from PySide6 import __version__ as qt
        import pymupdf
        return {"font": fam, "qt": qt, "pymupdf": pymupdf.VersionBind,
                "data_dir": __import__("app.core.logsetup", fromlist=["log_dir"]).log_dir()}
    check("шрифты и иконки", assets)

    def digits():
        import numpy as np
        from .core import digits as dg
        p = dg.classify(np.zeros((2, 28, 28), np.float32))
        assert p.shape == (2, 10)
        return os.path.basename(dg._model_path())
    check("модель цифр", digits)

    font = style.asset("fonts", "Inter-Regular.ttf")
    acts = os.path.join(work, "Источник 1-3.pdf")
    rec = os.path.join(work, "Назначение 1-3.pdf")

    def core():
        import pymupdf
        from PIL import Image
        from .core import fragment, imageinsert, pages, signatures, sorting, templates
        from .core.pdfutil import NRect
        _make_pdf(acts, 3, font, "Документ № {i}")
        _make_pdf(rec, 3, font, "Форма № {i}")
        job = signatures.TransferJob(acts, rec, [0, None, 2], src_rect=NRect(0.15, 0.70, 0.50, 0.82),
                                     dst_rect=NRect(0.5, 0.85, 0.9, 0.95))
        rep = signatures.apply_transfer(job, os.path.join(work, "с переносом.pdf"))
        assert len(rep["placed"]) == 2 and rep["blank"] == [1], rep
        assert pages.merge([acts, rec], os.path.join(work, "объединённый.pdf")) == 6
        assert len(pages.split_every_page(acts, work)) == 3
        with pymupdf.open(acts) as d:
            assert sorting.guess_all(d) == ["1", "2", "3"]
        png = os.path.join(work, "штамп.png")
        Image.new("RGB", (200, 200), (30, 60, 200)).save(png)
        img = imageinsert.load_image(png, True)
        imageinsert.insert_image(acts, img, NRect(.3, .3, .5, .5), [0, 2], os.path.join(work, "с картинкой.pdf"))
        pl = fragment.Placement(acts, 0, NRect(0.15, 0.70, 0.50, 0.82), 1, NRect(0.5, 0.1, 0.85, 0.2))
        fragment.apply(rec, [pl], os.path.join(work, "с фрагментом.pdf")).close()
        from .core import retouch
        er = retouch.Stroke(retouch.ERASE, 0.5, ((0.3, 0.76),))          # стереть весь фрагмент
        with pymupdf.open(acts) as d:
            rgba = fragment.cut(d, 0, NRect(0.15, 0.70, 0.50, 0.82), "blue", 0.5, True, dpi=100, retouch=(er,))
        assert int(rgba[..., 3].max()) == 0, "ластик не сделал фрагмент прозрачным"
        t = templates.Template("Форма А «тест»", src_rect=NRect(0.1, 0.1, 0.5, 0.2))
        templates.save(t)
        assert templates.get(t.name) is not None
        return "ok"
    check("операции с PDF", core)

    def image_formats():
        import pymupdf
        from PIL import Image
        from .core import fragment, image_export, retouch
        from .core.pdfutil import NRect
        ink = (22, 52, 189, 128)
        stroke = retouch.Stroke(retouch.PAINT, .01, ((.50, .50),), ink)
        area = NRect(.4, .45, .6, .55)
        placement = fragment.Placement(acts, 0, area, 1, area, retouch=(stroke,))
        for ext in ("png", "tif", "jpg"):
            path = os.path.join(work, "Фрагмент." + ext)
            image_export.save_fragment(placement.png(), path)
            with Image.open(path) as image:
                mid = image.getpixel((image.width // 2, image.height // 2))
                if ext == "jpg":
                    assert image.mode == "RGB" and mid[2] > mid[0], mid
                else:
                    assert mid == ink and image.getpixel((0, 0))[3] == 0, mid
        result = os.path.join(work, "Все страницы.tif")
        image_export.save_pages(acts, result, 0)
        with Image.open(result) as image, pymupdf.open(acts) as doc:
            assert image.n_frames == len(doc)
            image.seek(2)
            image.load()
        return "PNG, TIFF, JPEG"
    check("кисть, прозрачность и экспорт изображений", image_formats)

    def text_editor():
        import pymupdf
        from .core import textedit
        source = os.path.join(work, "Заметки.pdf")
        result = os.path.join(work, "Заметки с правкой.pdf")
        _make_pdf(source, 2, font, "Старый текст")
        with pymupdf.open(source) as doc:
            target = textedit.spans(doc[0])[0]
        edit = textedit.Edit(0, "line", target, "Проверка текста", size=14)
        textedit.save(source, result, [edit], textedit.file_stamp(source))
        with pymupdf.open(result) as doc:
            page = doc[0]
            assert page.get_text().strip() == "Проверка текста"
            assert doc[1].get_text().strip() == "Старый текст"
            assert textedit.recognize(page, (55, 72, 310, 120)).strip() == "Проверка текста"
        return os.path.basename(result)
    check("редактор текста и автономное распознавание", text_editor)

    def import_csv():
        from .ui.widgets import prepare_document
        import pymupdf
        path = os.path.join(work, "Таблица с пробелами.csv")
        with open(path, "w", encoding="utf-8") as file:
            file.write("Номер,Площадь\n15,30\n")
        with pymupdf.open(prepare_document(None, path)) as converted:
            assert "15" in converted[0].get_text(), "преобразованный PDF не содержит ячейку"
            return converted.page_count
    check("импорт CSV отдельным процессом", import_csv)

    def stamp_workflow(w):
        import io

        import pymupdf
        from PIL import Image
        from .core import stamp_sets, stamps
        from .core.pdfutil import NRect

        ink = (197, 39, 73)
        image = Image.new("RGBA", (32, 32))
        image.paste(ink + (255,), (8, 8, 24, 24))
        with io.BytesIO() as data:
            image.save(data, "PNG")
            template = stamps.save_stamp("Тестовый штамп", data.getvalue())
        source = os.path.join(work, "Лист для штампа.pdf")
        result = os.path.join(work, "Лист со штампом.pdf")
        with pymupdf.open() as doc:
            doc.new_page(width=200, height=200)
            doc.save(source)
        if not w.more_tools.isChecked():
            w.more_tools.click()
        w.nav["stamps"].click()
        tab = w.stamps
        assert w.current() is tab and tab.open(source), "не открылся экран штампов с PDF"
        tab.btn_library.click()
        assert tab.library.current_stamp().id == template.id, "шаблон не появился в библиотеке"
        tab.choose_button.click()
        tab.view.set_nrect(NRect(.25, .25, .75, .75), tab.view.box.pixmap)
        tab.btn_place.click()
        assert tab.save(result), "не удалось сохранить поставленный штамп"
        with pymupdf.open(result) as doc:
            pix = doc[0].get_pixmap()
            assert pix.pixel(100, 100) == ink and pix.pixel(57, 57) == (255, 255, 255)
        tab.choose_stamp(template.path.read_bytes(), template.name)
        tab.view.set_nrect(NRect(.05, .05, .25, .25), tab.view.box.pixmap)
        tab.btn_place.click()
        stamp_sets.save_set("Две отметки", *tab.get_state(), {0: (200, 200)})
        tab.close_document()
        target = os.path.join(work, "Две страницы.pdf")
        with pymupdf.open() as doc:
            for _ in range(2):
                doc.new_page(width=200, height=200)
            doc.save(target)
        assert tab.open(target)
        tab.btn_sets.click()
        dialog = tab.sets_dialog
        dialog.btn_edit.click()
        editor = dialog.editor
        editor.list.setCurrentRow(1)
        editor.left.setValue(15)
        editor.name.setText("Две отметки для проверки")
        editor.btn_save.click()
        assert dialog.current_set().name == "Две отметки для проверки"
        dialog.start_page.setValue(2)
        dialog.btn_apply.click()
        assert [p.page for p in tab.placements] == [1, 1]
        set_result = os.path.join(work, "Документ с набором.pdf")
        assert tab.save(set_result)
        with pymupdf.open(set_result) as doc:
            assert doc[0].get_pixmap().pixel(100, 100) == (255, 255, 255)
            pix = doc[1].get_pixmap()
            assert pix.pixel(100, 100) == ink and pix.pixel(50, 30) == ink
            assert pix.pixel(30, 30) == (255, 255, 255)
        tab.close_document()
        w.show_screen(w.pages)
        w.pages.open(target)
        w.btn_stamps.click()
        picker = w.stamp_picker
        picker.sources.setCurrentWidget(picker.set_items)
        picker.set_items.list.setCurrentRow(0)
        picker.choose_button.click()
        placement = w.stamp_placement
        assert placement is not None and placement.tab.repeat.isChecked()
        for page_number in (1, 2):
            placement.tab.spin.setValue(page_number)
            placement.tab.view.set_nrect(NRect(.25, .25, .75, .75), placement.tab.view.box.pixmap)
            placement.tab.btn_place.click()
        placement.btn_apply.click()
        assert w.current() is w.pages and w.stamp_placement is None
        combined = os.path.join(work, "Страницы с повторной вставкой.pdf")
        w.pages.save(combined)
        with pymupdf.open(combined) as doc:
            assert [page.get_pixmap().pixel(100, 100) for page in doc] == [ink, ink]
        return os.path.basename(combined)

    def window():
        from .ui.infra import settings
        for k in ("sign", "batch", "fragment", "sort", "image", "pages", "text", "compress", "stamps"):
            settings().setValue(f"tour/{k}", True)
        w = MainWindow()
        w.show()
        app.processEvents()
        check("библиотека штампов и экспорт PDF", lambda: stamp_workflow(w))
        w.about()
        about = w._about_dialog
        assert about.isVisible() and about.network is None, "не удалось открыть сведения о программе без запроса в сеть"
        visible_labels = [label.text() for label in about.findChildren(QLabel) if label.isVisible()]
        assert any(about.build["id"] in text for text in visible_labels), "в окне не виден номер сборки"
        assert app.applicationVersion() == report["version"]
        about.reject()
        app.processEvents()
        for i in range(w.tabs.count()):
            w.tabs.setCurrentIndex(i)
            app.processEvents()
        w.show_screen(w.sign)
        if os.path.exists(acts) and os.path.exists(rec):
            w.sign.open_acts(acts)
            w.sign.open_receipts(rec)
        def pump(sec):
            t0 = time.perf_counter()
            while time.perf_counter() - t0 < sec:
                app.processEvents()
                time.sleep(0.02)
        pump(1.5)
        shot = os.path.join(out_dir, "selftest_window.png")
        assert w.grab().save(shot), "не удалось сохранить снимок окна"
        shots = [os.path.basename(shot)]
        size = w.screen().availableGeometry().size() if w.screen() else None
        w.resize(min(1280, size.width() if size else 1280), min(800, size.height() if size else 800))
        no_hscroll = {}
        for mode in ("light", "dark"):
            w.set_theme_mode(mode)
            pump(0.8)
            p = os.path.join(out_dir, f"selftest_window_{mode}.png")
            assert w.grab().save(p), "не удалось сохранить снимок окна"
            shots.append(os.path.basename(p))
        w.show_screen(w.fragment)
        pump(0.5)
        w.grab().save(os.path.join(out_dir, "selftest_fragment_dark.png"))
        w.set_theme_mode("light")
        w.resize(1024, 700)
        for i in range(w.tabs.count()):
            w.tabs.setCurrentIndex(i)
            pump(0.2)
            no_hscroll[type(w.tabs.currentWidget()).__name__] = w.tabs.widget(i).horizontalScrollBar().maximum() == 0
        w.show_screen(w.pages)
        pump(0.3)
        w.grab().save(os.path.join(out_dir, "selftest_narrow_1024.png"))
        bad = [k for k, ok in no_hscroll.items() if not ok]
        assert not bad, f"прокрутка вбок при ширине окна 1024: {bad}"
        w.set_theme_mode("system")
        for t in w.all_tabs():
            t.undo_stack.setClean()
        w.close()
        return {"shots": shots, "compact_at_1024": bool(w._compact)}
    previous_stamps = os.environ.get("PDFTOOL_STAMPS")
    with tempfile.TemporaryDirectory(prefix="штампы-", dir=work) as folder:
        os.environ["PDFTOOL_STAMPS"] = folder
        try:
            check("окно программы", window)
        finally:
            if previous_stamps is None:
                del os.environ["PDFTOOL_STAMPS"]
            else:
                os.environ["PDFTOOL_STAMPS"] = previous_stamps

    report["ok"] = all(c["ok"] for c in report["checks"].values())
    with open(os.path.join(out_dir, "selftest.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    return 0 if report["ok"] else 1
