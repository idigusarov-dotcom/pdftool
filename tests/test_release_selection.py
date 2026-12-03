"""Выбор только опубликованного и совместимого установщика из выпуска GitHub."""
from types import SimpleNamespace

import pytest

from app.ui import updates


def published():
    names = ("PdfTool-1.5.3-mac-AppleSilicon.dmg", "PdfTool-1.5.3-mac-Intel.dmg", "PdfTool.exe")
    return {"tag_name": "v1.5.3", "assets": [{"name": n, "state": "uploaded", "size": 32768} for n in names]}


@pytest.mark.parametrize("state,size", [("starter", 32768), ("uploaded", 0), ("uploaded", "32768"), (None, None)])
def test_incomplete_mac_asset_is_not_offered_even_when_intel_download_is_ready(state, size):
    data = published()
    data["assets"][0].update(state=state, size=size)
    release = updates.parse_release(data, "darwin", "arm64", os_version=(15, 0))
    assert not release.installer and release.unavailable_reason
    assert release.page == updates.GITHUB + "/releases/tag/v1.5.3"
    assert updates.parse_release(data, "darwin", "x86_64", os_version=(15, 0)).installer.endswith("Intel.dmg")


@pytest.mark.parametrize("system,arch,version,asset", [
    ("win32", "ARM64", (10, 0, 19045), ""),
    ("win32", "arm64", (), ""),
    ("win32", "ARM64", (10, 0, 22000), "PdfTool.exe"),
    ("win32", "AMD64", (10, 0, 14393), ""),
    ("win32", "AMD64", (10, 0, 17763), "PdfTool.exe"),
    ("win32", "x86", (10, 0, 19045), ""),
    ("darwin", "aarch64", (11, 6), ""),
    ("darwin", "ARM64", (12, 0), "AppleSilicon.dmg"),
])
def test_compatible_version_and_hardware(system, arch, version, asset):
    release = updates.parse_release(published(), system, arch, os_version=version)
    if asset:
        assert release.installer.endswith(asset) and not release.unavailable_reason
    else:
        assert not release.installer and release.unavailable_reason


@pytest.mark.parametrize("translated,returncode,arch", [(b"1", 0, "arm64"), (b"0", 0, "x86_64"),
                                                       (b"1", 1, "x86_64")])
def test_real_mac_selection_uses_rosetta_and_host_os(monkeypatch, translated, returncode, arch):
    monkeypatch.setattr(updates.sys, "platform", "darwin")
    monkeypatch.setattr(updates.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(updates.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=translated, returncode=returncode))
    monkeypatch.setattr(updates.platform, "mac_ver", lambda: ("11.6", (), ""))
    assert updates.system_arch() == arch
    assert not updates.parse_release(published(), "darwin", updates.system_arch()).installer


def test_windows_native_architecture_and_build_in_emulated_process(monkeypatch):
    monkeypatch.setattr(updates.sys, "platform", "win32")
    monkeypatch.setattr(updates.platform, "machine", lambda: "x86")
    monkeypatch.setenv("PROCESSOR_ARCHITEW6432", "ARM64")
    monkeypatch.setattr(updates.sys, "getwindowsversion",
                        lambda: SimpleNamespace(platform_version=(10, 0, 19045)), raising=False)
    assert updates.system_arch() == "arm64"
    assert not updates.parse_release(published(), "win32", updates.system_arch()).installer


def test_prerelease_and_build_metadata_do_not_offer_an_older_release():
    release = updates.parse_release(published(), "darwin", "arm64", os_version=(13,))
    assert updates.version_status(release, "1.5.3-beta1+ci.7", "v1.5.3-beta1")[1]
    assert not updates.version_status(release, "1.5.3+ci-7", "v1.5.3")[1]
    assert not updates.version_status(release, "1.6.0-rc.2+ci.7", "")[1]
    message, offer = updates.version_status(release, "unversioned", "")
    assert not offer and "установленной версией" in message
