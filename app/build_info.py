"""Идентификатор сборки в исходниках и в установленном приложении."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .core.resources import resource


def source_info(root: Path) -> dict[str, str]:
    try:
        # git нужен только при работе из клона или во время сборки.
        if not (root / ".git").exists():
            raise OSError("no git checkout")
        output = subprocess.run(
            ["git", "show", "-s", "--format=%h%n%cI%n%D", "HEAD"], cwd=root,
            capture_output=True, text=True, timeout=2, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.splitlines()
        sha, stamp = output[:2]
        tags = [ref[5:] for ref in (output[2] if len(output) > 2 else "").split(", ") if ref.startswith("tag: ")]
        return {"id": sha, "date": stamp, "tag": next((t for t in tags if t.startswith("v")), "")}
    except (OSError, subprocess.SubprocessError, ValueError):
        # Распакованные исходники без .git.
        source = root / "app" / "__init__.py"
        stamp = datetime.fromtimestamp(source.stat().st_mtime, timezone.utc).isoformat()
        return {"id": f"исходники {hashlib.sha256(source.read_bytes()).hexdigest()[:8]}", "date": stamp, "tag": ""}


def package_info(root: Path) -> dict[str, str]:
    info = source_info(root)
    info["date"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if os.environ.get("GITHUB_RUN_NUMBER"):
        info["id"] = f"{os.environ['GITHUB_RUN_NUMBER']}.{os.environ.get('GITHUB_RUN_ATTEMPT', '1')} · {info['id']}"
        info["tag"] = os.environ.get("GITHUB_REF_NAME", "") if os.environ.get("GITHUB_REF_TYPE") == "tag" else ""
    return info


def installed_info() -> dict[str, str]:
    if getattr(sys, "frozen", False):
        try:
            return json.loads(Path(resource("build.json")).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"id": "неизвестна", "date": "", "tag": ""}
    return source_info(Path(__file__).resolve().parents[1])
