"""Контрольные суммы сборок в Actions и проверка комплекта перед выпуском."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

from app import __version__


def checksum(path: Path) -> str:
    if not path.is_file() or path.is_symlink() or not path.stat().st_size:
        raise ValueError(f"Отсутствует или пуст файл {path}")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return f"{digest}  {path.name}\n"


def write_checksum(path: Path) -> None:
    data = checksum(path)
    path.with_name(path.name + ".sha256").write_text(data, encoding="utf-8", newline="\n")


def verify_release(folder: Path, tag: str) -> None:
    """Сверить скачанные файлы с суммами, записанными на машинах сборки."""
    if tag != f"v{__version__}":
        raise ValueError(f"Тег {tag} не соответствует версии {__version__}")
    installers = [f"PdfTool-{__version__}-mac-{cpu}.dmg" for cpu in ("AppleSilicon", "Intel")]
    installers.append("PdfTool.exe")
    expected = set(installers) | {name + ".sha256" for name in installers}
    difference = {item.name for item in folder.iterdir()} ^ expected
    if difference:
        raise ValueError(f"Неправильный состав выпуска: {sorted(difference)}")
    lines = []
    for name in installers:
        line = checksum(folder / name)
        if (folder / (name + ".sha256")).read_text(encoding="utf-8") != line:
            raise ValueError(f"Не совпадает SHA-256 для {name}")
        lines.append(line)
    (folder / "SHA256SUMS").write_text("".join(lines), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="Собранный файл или папка выпуска при --tag")
    parser.add_argument("--tag", help="Сверить комплект для указанного тега и создать SHA256SUMS")
    args = parser.parse_args()
    if args.tag is None:
        write_checksum(args.path)
    else:
        verify_release(args.path, args.tag)
