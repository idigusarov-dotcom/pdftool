"""В выпуск должны попадать именно те EXE и DMG, что прошли проверку на своих ОС."""
import hashlib

import pytest

from app import __version__
from tools.check_packages import verify_release, write_checksum


@pytest.fixture
def packages(tmp_path):
    names = (f"PdfTool-{__version__}-mac-AppleSilicon.dmg", f"PdfTool-{__version__}-mac-Intel.dmg", "PdfTool.exe")
    for name in names:
        path = tmp_path / name
        path.write_bytes(name.encode())
        write_checksum(path)
    return names


def test_release_manifest(tmp_path, packages):
    verify_release(tmp_path, f"v{__version__}")
    assert (tmp_path / "SHA256SUMS").read_bytes() == b"".join(
        f"{hashlib.sha256(name.encode()).hexdigest()}  {name}\n".encode() for name in packages
    )


@pytest.mark.parametrize("problem", ("missing", "extra", "modified", "empty", "wrong_tag", "missing_hash"))
def test_bad_release_is_blocked(tmp_path, packages, problem):
    tag = f"v{__version__}"
    if problem == "missing":
        (tmp_path / packages[1]).unlink()
    elif problem == "extra":
        (tmp_path / "old.dmg").write_bytes(b"old")
    elif problem == "modified":
        (tmp_path / packages[2]).write_bytes(b"changed")
    elif problem == "empty":
        (tmp_path / packages[0]).write_bytes(b"")
    elif problem == "wrong_tag":
        tag = "v0.0.0"
    elif problem == "missing_hash":
        (tmp_path / (packages[2] + ".sha256")).unlink()
    with pytest.raises(ValueError):
        verify_release(tmp_path, tag)
    assert not (tmp_path / "SHA256SUMS").exists()
