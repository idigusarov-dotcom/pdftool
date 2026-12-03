"""Файлы черновика остаются согласованными при отмене, сбое диска и перезапуске."""
import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest

from app.core import drafts, intake
from app.core.drafts import Draft
from app.core.pdfutil import PdfError


def pdf_at(path, text="Original"):
    with pymupdf.open() as doc:
        for i in range(2):
            doc.new_page().insert_text((72, 72), f"{text} {i + 1}")
        doc.save(path)


@pytest.fixture
def draft(tmp_path):
    source = tmp_path / "Договор.pdf"
    pdf_at(source)
    return Draft.create(tmp_path / "library", str(source), str(source))


def link(target, name):
    try:
        name.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        pytest.skip(f"На этом томе нельзя создать ссылку: {exc}")


def test_stale_revision_cannot_replace_remove_or_export_newer_work(draft, tmp_path):
    current = draft.checkpoint("stamps", 1, lambda path: pdf_at(path, "Stamped"))
    draft.prune()
    with pytest.raises(PdfError, match="изменился"):
        draft.checkpoint("pages", 0)
    with pytest.raises(PdfError, match="изменился"):
        draft.export(tmp_path / "stale.pdf")
    with pytest.raises(PdfError, match="изменился"):
        draft.delete()
    current.prune([Path(draft.pdf)])
    assert Path(current.pdf).is_file() and Path(draft.pdf).is_file()
    current.export(tmp_path / "result.pdf")
    with pymupdf.open(tmp_path / "result.pdf") as doc:
        assert [p.get_text().strip() for p in doc] == ["Stamped 1", "Stamped 2"]


def test_crash_before_manifest_replacement_keeps_saved_revision(draft):
    script = """
import os, shutil, sys
from pathlib import Path
from app.core.drafts import Draft
draft = Draft.load(Path(sys.argv[1]))
os.replace = lambda *_: os._exit(39)
draft.checkpoint("text", 0, lambda out: shutil.copyfile(draft.pdf, out))
"""
    process = subprocess.run([sys.executable, "-c", script, str(draft.folder)],
                             cwd=Path(drafts.__file__).resolve().parents[2], timeout=45)
    assert process.returncode == 39
    assert Draft.load(draft.folder) == draft
    assert len(list(draft.folder.glob("*.pdf"))) == 2
    draft.prune()
    assert set(draft.folder.iterdir()) == {Path(draft.pdf), draft.folder / "draft.json"}


def test_sync_failure_before_publication_keeps_previous_revision(draft, monkeypatch):
    real_fsync = os.fsync
    def fail_sync_for_new_pdf(fd):
        for path in draft.folder.glob("*.pdf"):
            if str(path) != draft.pdf and os.path.samestat(os.fstat(fd), path.stat()):
                raise OSError(errno.ENOSPC, "no space")
        return real_fsync(fd)
    monkeypatch.setattr(os, "fsync", fail_sync_for_new_pdf)
    with pytest.raises(OSError, match="no space"):
        draft.checkpoint("text", 0, lambda path: pdf_at(path, "Changed"))
    assert Draft.load(draft.folder) == draft
    assert list(draft.folder.glob("*.pdf")) == [Path(draft.pdf)]


def test_failed_directory_sync_after_replace_retains_both_revisions(draft, monkeypatch):
    def fail_after_commit(folder):
        if Draft.load(folder).revision != draft.revision:
            raise OSError(errno.EIO, "disk I/O error")
    monkeypatch.setattr(drafts, "_sync_dir", fail_after_commit)
    with pytest.raises(PdfError, match="диск не подтвердил"):
        draft.checkpoint("text", 1, lambda path: pdf_at(path, "Changed"))
    committed = Draft.load(draft.folder)
    assert committed.revision != draft.revision and Path(draft.pdf).is_file()
    with pymupdf.open(committed.pdf) as result:
        assert result[1].get_text().strip() == "Changed 2"


def test_create_rejects_source_replaced_during_copy(tmp_path):
    source, replacement = tmp_path / "src.pdf", tmp_path / "other.pdf"
    pdf_at(source)
    pdf_at(replacement, "Different")
    def replace_source(done, total):
        if not done:
            os.replace(replacement, source)
    with pytest.raises(PdfError, match="изменился"):
        Draft.create(tmp_path / "library", str(source), str(source), replace_source)
    assert not list((tmp_path / "library").iterdir())


def test_legacy_metadata_and_bad_required_paths(draft):
    manifest = draft.folder / "draft.json"
    original = json.loads(manifest.read_text(encoding="utf-8"))
    for key in ("tool", "page", "sources"):
        original.pop(key, None)
    original["custom"] = {"setting": "kept"}
    manifest.write_text(json.dumps(original), encoding="utf-8")
    assert Draft.load(draft.folder) == draft
    original.update(tool="older-tool", page=-9)
    manifest.write_text(json.dumps(original), encoding="utf-8")
    resumed = Draft.load(draft.folder).checkpoint("stamps", 1)
    assert Draft.load(draft.folder) == resumed
    assert json.loads(manifest.read_text(encoding="utf-8"))["custom"] == original["custom"]
    for invalid in ({"revision": "../source.pdf"}, {"original": ""}, {"sources": "invalid"}):
        manifest.write_text(json.dumps(original | invalid), encoding="utf-8")
        with pytest.raises(PdfError):
            Draft.load(draft.folder)
    assert Path(draft.pdf).is_file()


def test_converted_input_and_donor_stay_protected_across_reopen(draft, tmp_path):
    source = tmp_path / "Таблица.csv"
    source.write_text("name,value\ninvoice,27\n", encoding="utf-8")
    converted = intake.ensure_pdf_path(str(source))
    copy = Draft.create(draft.folder.parent, converted)
    assert copy.original == str(source)
    donor = tmp_path / "donor.pdf"
    pdf_at(donor)
    copy = copy.checkpoint("fragment", 0, sources=[str(donor)])
    for out in (source, converted, donor):
        with pytest.raises(PdfError, match="поверх исходного"):
            Draft.load(copy.folder).export(out)
    output = tmp_path / "spreadsheet.pdf"
    copy.export(output)
    with pymupdf.open(output) as doc:
        assert "invoice" in doc[0].get_text()
    assert source.read_text(encoding="utf-8") == "name,value\ninvoice,27\n"


def test_export_blocks_donor_even_after_original_symlink_was_removed(draft, tmp_path):
    donor = tmp_path / "drawing.pdf"
    pdf_at(donor)
    alias = tmp_path / "drawing-alias.pdf"
    link(donor, alias)
    copy = draft.checkpoint("fragment", 0, sources=[str(alias)])
    alias.unlink()
    for out in (donor, alias):
        with pytest.raises(PdfError, match="поверх исходного"):
            Draft.load(copy.folder).export(out)


def test_export_blocks_hard_link_to_current_revision(draft, tmp_path):
    alias = tmp_path / "copy.pdf"
    try:
        os.link(draft.pdf, alias)
    except OSError as exc:
        pytest.skip(f"На этом томе нельзя создать жёсткую ссылку: {exc}")
    with pytest.raises(PdfError, match="поверх исходного"):
        draft.export(alias)
    assert alias.samefile(draft.pdf)


def test_export_blocks_both_sides_of_library_symlinks(draft, tmp_path):
    outside = tmp_path / "saved.pdf"
    pdf_at(outside, "Keep")
    inside_link = draft.folder / "alias.pdf"
    link(outside, inside_link)
    outside_link = tmp_path / "inside.pdf"
    link(draft.folder / "draft.json", outside_link)
    for target in (inside_link, outside_link):
        with pytest.raises(PdfError, match="за пределами"):
            draft.export(target)
        assert target.is_symlink()
    with pymupdf.open(outside) as doc:
        assert doc[0].get_text().strip() == "Keep 1"


def test_failed_export_or_damaged_revision_leaves_existing_output(draft, tmp_path, monkeypatch):
    out = tmp_path / "saved.pdf"
    pdf_at(out, "Keep")
    original = out.read_bytes()
    with monkeypatch.context() as patch:
        def fail(*_):
            raise OSError(errno.EACCES, "busy")
        patch.setattr(os, "replace", fail)
        with pytest.raises(OSError, match="busy"):
            draft.export(out)
    Path(draft.pdf).write_bytes(b"invalid revision")
    with pytest.raises(PdfError):
        draft.export(out)
    assert out.read_bytes() == original


def test_delete_restores_manifest_on_locked_revision_and_leaves_foreign_files(draft, monkeypatch):
    foreign = draft.folder / "personal.pdf"
    pdf_at(foreign, "Keep")
    real_unlink = Path.unlink
    def locked(path, *args, **kwargs):
        if str(path) == draft.pdf:
            raise PermissionError("locked file")
        return real_unlink(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", locked)
        with pytest.raises(PermissionError, match="locked"):
            draft.delete()
    assert Draft.load(draft.folder) == draft
    draft.delete()
    assert set(draft.folder.iterdir()) == {foreign}


@pytest.mark.parametrize("edit_again", [False, True])
def test_editor_retries_unconfirmed_disk_write_and_preserves_further_edits(draft, win, monkeypatch, edit_again):
    from app.ui import draft_editor

    messages = []
    monkeypatch.setattr(draft_editor, "error", lambda _, text: messages.append(text))
    editor = draft_editor.DraftEditor(win, draft)
    editor.tab.grid.setCurrentRow(0)
    editor.tab.rotate(90)
    real_sync = drafts._sync_dir
    def disk_error(folder):
        if Draft.load(folder).revision != draft.revision:
            raise OSError(errno.EIO, "disk I/O error")
        return real_sync(folder)
    with monkeypatch.context() as patch:
        patch.setattr(drafts, "_sync_dir", disk_error)
        assert not editor.checkpoint()
        published = Draft.load(draft.folder)
        assert published.revision != draft.revision and not editor.checkpoint()
        assert editor.draft == draft and Path(draft.pdf).is_file()
        if edit_again:
            editor.tab.grid.setCurrentRow(1)
            editor.tab.rotate(180)
    assert editor.checkpoint()
    assert len(messages) == 2
    assert (editor.draft.revision != published.revision) == edit_again
    with pymupdf.open(editor.draft.pdf) as doc:
        assert [p.rotation for p in doc] == [90, 180 if edit_again else 0]
    editor.reject()
