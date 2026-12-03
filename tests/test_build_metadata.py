"""Метаданные из установленной копии, архива исходников и чистого или изменённого Git-клона."""
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from app import build_info


@pytest.fixture
def frozen_manifest(monkeypatch, tmp_path):
    monkeypatch.setattr(build_info.sys, "frozen", True, raising=False)
    monkeypatch.setattr(build_info.sys, "_MEIPASS", tmp_path, raising=False)
    directory = tmp_path / "app"
    directory.mkdir()
    return directory / "build.json"


@pytest.mark.parametrize("contents", [None, b"{", b'null', b"[]", b'"222"', b"\xff", b" " * 9000])
def test_unreadable_or_wrong_manifest_is_safe(frozen_manifest, contents):
    if contents is not None:
        frozen_manifest.write_bytes(contents)
    assert build_info.installed_info() == {"id": "неизвестна", "date": "", "tag": ""}


def test_legacy_or_partial_manifest_preserves_valid_fields(frozen_manifest):
    frozen_manifest.write_text(json.dumps({"id": 221, "date": None}), encoding="utf-8")
    assert build_info.installed_info() == {"id": "221", "date": "", "tag": ""}
    frozen_manifest.write_text(json.dumps({"id": [], "date": "2023-08-03T10:00:00+00:00", "tag": "v98.0.0"}))
    assert build_info.installed_info() == {"id": "неизвестна", "date": "2023-08-03T10:00:00+00:00", "tag": ""}
    frozen_manifest.write_text(json.dumps({"id": "12.3 · abcdef", "date": "27:63", "tag": f"v{build_info.__version__}"}))
    assert build_info.installed_info() == {"id": "12.3 · abcdef", "date": "", "tag": f"v{build_info.__version__}"}


def test_archive_or_missing_git_shows_last_python_source_date(tmp_path, monkeypatch):
    assert build_info.source_info(tmp_path) == {"id": "исходники без Git", "date": "", "tag": ""}
    package = tmp_path / "app"
    package.mkdir()
    module = package / "core.py"
    module.write_text("", encoding="utf-8")
    os.utime(module, (1700000000, 1700000000))
    (tmp_path / ".git").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path))
    result = build_info.source_info(tmp_path)
    assert result["id"] == "исходники без Git" and result["tag"] == ""
    assert datetime.fromisoformat(result["date"]).timestamp() == 1700000000


def test_exact_release_checkout_ci_and_modified_sources(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "--quiet")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "test")
    git("config", "log.decorate", "no")
    package = tmp_path / "app"
    package.mkdir()
    module = package / "__init__.py"
    module.write_text(f'__version__ = "{build_info.__version__}"', encoding="utf-8")
    git("add", "app")
    git("commit", "-qm", "test release")
    sha = git("rev-parse", "HEAD")
    git("tag", "v-other")
    git("tag", "v99.8.7")
    assert not build_info.source_info(tmp_path)["tag"]
    tag = f"v{build_info.__version__}"
    git("tag", "-a", tag, "-m", "release")
    assert build_info.source_info(tmp_path)["tag"] == tag
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "222")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", tag)
    monkeypatch.setenv("GITHUB_SHA", sha)
    result = build_info.package_info(tmp_path)
    assert result["id"] == f"222.2 · {sha[:12]}" and result["tag"] == tag
    monkeypatch.setenv("GITHUB_REF_TYPE", "branch")
    assert not build_info.package_info(tmp_path)["tag"]
    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", "v99.8.7")
    assert not build_info.package_info(tmp_path)["tag"]
    monkeypatch.setenv("GITHUB_REF_NAME", tag)
    monkeypatch.setenv("GITHUB_SHA", "0" * 40)
    assert not build_info.package_info(tmp_path)["tag"]
    monkeypatch.setenv("GITHUB_SHA", sha)
    module.write_text("changed = True", encoding="utf-8")
    result = build_info.source_info(tmp_path)
    assert result["id"].startswith(sha[:12]) and "изменены" in result["id"] and not result["tag"]
    assert not build_info.package_info(tmp_path)["tag"]
    # Сборка в CI из архива, без файлов Git.
    result = build_info.package_info(tmp_path / "unpacked")
    assert result["id"] == f"222.2 · {sha[:12]}" and result["tag"] == tag


def test_bundle_spec_embeds_same_metadata_for_finder_and_app(tmp_path, monkeypatch):
    root = Path(build_info.__file__).resolve().parents[1]
    spec = root / "pdftool.spec"
    analysis, bundle = Mock(), Mock()
    monkeypatch.setattr(build_info.sys, "platform", "darwin")
    monkeypatch.setenv("GITHUB_RUN_NUMBER", "953")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")
    monkeypatch.syspath_prepend(str(root))
    monkeypatch.chdir(tmp_path)
    namespace = {"SPECPATH": str(root), "workpath": str(tmp_path), "Analysis": analysis, "BUNDLE": bundle,
                 "EXE": Mock(), "PYZ": Mock(), "COLLECT": Mock()}
    exec(compile(spec.read_bytes(), str(spec), "exec"), namespace)
    assert (str(tmp_path / "build.json"), "app") in analysis.call_args.kwargs["datas"]
    metadata = json.loads((tmp_path / "build.json").read_text(encoding="utf-8"))
    plist = bundle.call_args.kwargs["info_plist"]
    assert plist["CFBundleVersion"] == "953.3"
    assert plist["CFBundleShortVersionString"] == build_info.__version__.partition("-")[0]
    assert plist["PdfToolBuildId"] == metadata["id"]
