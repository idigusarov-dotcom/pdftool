"""Идентификатор сборки в исходниках и в установленном приложении."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .core.resources import resource


def _source_date(root: Path) -> str:
    date = ""
    try:
        # У архива нет истории сборок. Дата последнего изменения модулей доступна без чтения их содержимого.
        modules = (root / "app").rglob("*.py")
        latest = max((path.stat().st_mtime for path in modules), default=None)
        if latest is not None:
            date = datetime.fromtimestamp(latest, timezone.utc).isoformat()
    except (OSError, ValueError, OverflowError):
        pass
    return date


def _checkout_info(root: Path) -> tuple[dict[str, str], str] | None:
    """Сведения для интерфейса и полный SHA, только если файлы совпадают с коммитом."""
    if not (root / ".git").exists():
        return None

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "--no-optional-locks", *args], cwd=root, capture_output=True, encoding="utf-8", timeout=2, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout

    try:
        # Используем только тег этой версии на самом HEAD, независимо от настроек log.decorate.
        tag = f"v{__version__}"
        output = git("show", "-s", "--no-notes", "--no-show-signature", "--no-color", "--decorate=short",
                     f"--decorate-refs=refs/tags/{tag}", "--format=%H%n%cI%n%D", "HEAD").splitlines()
        sha, stamp = output[:2]
        changed = git("status", "--porcelain", "--untracked-files=normal", "--", "app", "run.py",
                      "pdftool.spec", "requirements*.txt", "constraints*.txt")
        if changed:
            return {"id": f"{sha[:12]} · изменены исходники", "date": _source_date(root), "tag": ""}, ""
        tags = output[2].split(", ") if len(output) > 2 else ()
        return {"id": sha[:12], "date": stamp, "tag": tag if f"tag: {tag}" in tags else ""}, sha
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def source_info(root: Path) -> dict[str, str]:
    checkout = _checkout_info(root)
    return checkout[0] if checkout else {"id": "исходники без Git", "date": _source_date(root), "tag": ""}


def ci_build_number() -> str:
    run = os.environ.get("GITHUB_RUN_NUMBER", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    if all(re.fullmatch(r"[1-9][0-9]*", part) for part in (run, attempt)):
        return f"{run}.{attempt}"
    return ""


def package_info(root: Path) -> dict[str, str]:
    checkout, clean_commit = _checkout_info(root) or (None, "")
    info = checkout or {"id": "исходники без Git", "tag": ""}
    info["date"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    number = ci_build_number()
    if number:
        tag = f"v{__version__}"
        if os.environ.get("GITHUB_REF_TYPE") != "tag" or os.environ.get("GITHUB_REF_NAME") != tag:
            tag = ""
        sha = os.environ.get("GITHUB_SHA", "")
        if re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha):
            if checkout is None:
                info["id"] = sha[:12]
            elif sha != clean_commit:
                tag = ""  # Проверен другой коммит или локально изменённый код.
        elif checkout is not None and tag != checkout["tag"]:
            tag = ""
        info["id"] = f"{number} · {info['id']}"
        info["tag"] = tag
    return info


def installed_info() -> dict[str, str]:
    if not getattr(sys, "frozen", False):
        return source_info(Path(__file__).resolve().parents[1])
    info = {"id": "неизвестна", "date": "", "tag": ""}
    try:
        with Path(resource("build.json")).open("rb") as file:
            payload = file.read(8193)
        if len(payload) > 8192:
            return info
        data = json.loads(payload)
        if isinstance(data, dict):
            identifier = data.get("id")
            if type(identifier) is int or (isinstance(identifier, str) and identifier.strip()):
                info["id"] = str(identifier).strip()
            if data.get("tag") == f"v{__version__}":
                info["tag"] = data["tag"]
            date = data.get("date")
            if isinstance(date, str):
                datetime.fromisoformat(date).astimezone()
                info["date"] = date
    except (OSError, ValueError, OverflowError, RecursionError):
        pass
    return info
