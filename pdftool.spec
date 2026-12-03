# -*- mode: python ; coding: utf-8 -*-
# Сборка: pyinstaller pdftool.spec
#   Windows -> dist/PdfTool.exe (один файл)
#   macOS   -> dist/PdfTool.app (папка-приложение; в .dmg её упаковывает tools/make_dmg.sh)
import json
import os
import re
import sys

from pathlib import Path

root = Path(SPECPATH)
sys.path.insert(0, str(root))
from app import __version__ as VERSION
from app.build_info import ci_build_number, package_info

build_file = Path(workpath) / "build.json"
build_file.parent.mkdir(parents=True, exist_ok=True)
build_info = package_info(root)
build_file.write_text(json.dumps(build_info, ensure_ascii=False), encoding="utf-8")
IS_MAC = sys.platform == "darwin"
SHORT_VERSION = re.match(r"\d+(\.\d+)*", VERSION).group(0)      # 1.4.0-beta1 -> 1.4.0 (так требует macOS)
ci_number = ci_build_number()
# Apple допускает до четырёх цифр в первом компоненте и до двух в последующих.
bundle_version = ci_number if re.fullmatch(r"[1-9][0-9]{0,3}\.[1-9][0-9]?", ci_number) else SHORT_VERSION

a = Analysis(
    ["run.py"],
    pathex=["."],
    hiddenimports=["pymupdf", "PySide6.QtSvg"],
    datas=[(str(build_file), "app"),
           ("app/core/models/digits_cnn.npz", "app/core/models"),
           ("app/core/models/tessdata", "app/core/models/tessdata"),
           ("app/ui/assets/fonts", "app/ui/assets/fonts"),
           ("app/ui/assets/icons", "app/ui/assets/icons")],
    excludes=["tkinter", "matplotlib", "scipy", "pandas", "PySide6.QtQml",
              "PySide6.QtQuick", "PySide6.QtWebEngineCore", "PySide6.QtMultimedia", "PySide6.Qt3DCore", "pytest",
              "pymupdf.layout", "pymupdf4llm", "onnxruntime", "cv2"],
    noarchive=False,
)
pyz = PYZ(a.pure)

if not IS_MAC:
    exe = EXE(
        pyz, a.scripts, a.binaries, a.datas, [],
        name="PdfTool",
        icon="app/ui/assets/PdfTool.ico",
        console=False,
        upx=False,
    )
else:
    exe = EXE(
        pyz, a.scripts, [],
        exclude_binaries=True,
        name="PdfTool",
        console=False,
        upx=False,
        argv_emulation=False,          # файлы из Finder/Dock приходят событием FileOpen (см. app/main.py)
        target_arch=os.environ.get("PDFTOOL_ARCH") or None,
        codesign_identity=None,
    )
    coll = COLLECT(exe, a.binaries, a.datas, name="PdfTool", upx=False)
    app = BUNDLE(
        coll,
        name="PdfTool.app",
        icon="app/ui/assets/PdfTool.icns",
        bundle_identifier="ru.akvatehstroy.pdftool",
        version=SHORT_VERSION,
        info_plist={
            "CFBundleName": "PDF-помощник",
            "CFBundleDisplayName": "PDF-помощник",
            "CFBundleExecutable": "PdfTool",
            "CFBundleShortVersionString": SHORT_VERSION,
            "CFBundleVersion": bundle_version,
            "CFBundleDevelopmentRegion": "ru",
            "CFBundleLocalizations": ["ru"],
            "LSMinimumSystemVersion": "12.0",
            "LSApplicationCategoryType": "public.app-category.productivity",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,       # тёмная тема macOS
            "NSSupportsAutomaticGraphicsSwitching": True,
            "NSHumanReadableCopyright": "PDF-помощник. Шрифт Inter (SIL OFL 1.1), иконки Lucide (ISC).",
            "PdfToolFullVersion": VERSION,
            "PdfToolBuildId": build_info["id"],
            "CFBundleDocumentTypes": [
                {"CFBundleTypeName": "PDF-документ", "CFBundleTypeRole": "Editor", "LSHandlerRank": "Alternate",
                 "LSItemContentTypes": ["com.adobe.pdf"]},
                {"CFBundleTypeName": "Документ Word", "CFBundleTypeRole": "Editor", "LSHandlerRank": "Alternate",
                 "LSItemContentTypes": ["org.openxmlformats.wordprocessingml.document"]},
                {"CFBundleTypeName": "Таблица Excel", "CFBundleTypeRole": "Editor", "LSHandlerRank": "Alternate",
                 "LSItemContentTypes": ["org.openxmlformats.spreadsheetml.sheet"]},
                {"CFBundleTypeName": "Презентация PowerPoint", "CFBundleTypeRole": "Editor", "LSHandlerRank": "Alternate",
                 "LSItemContentTypes": ["org.openxmlformats.presentationml.presentation"]},
                {"CFBundleTypeName": "Изображение", "CFBundleTypeRole": "Viewer", "LSHandlerRank": "Alternate",
                 "LSItemContentTypes": ["public.png", "public.jpeg", "public.tiff", "com.compuserve.gif",
                                        "com.microsoft.bmp"]},
                {"CFBundleTypeName": "Текст", "CFBundleTypeRole": "Editor", "LSHandlerRank": "Alternate",
                 "LSItemContentTypes": ["public.plain-text", "public.html"]},
            ],
        },
    )
