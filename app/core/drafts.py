"""Локальный черновик. Манифест указывает только на полностью записанный PDF."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import uuid4

from .pdfutil import PdfError, check_output_path, open_pdf

TOOLS = ("pages", "text", "fragment")


def _copy(source, destination, progress):
    if progress is None:
        shutil.copyfile(source, destination)
        return
    total = os.path.getsize(source)
    done = 0
    progress(done, total)
    with open(source, "rb") as reader, open(destination, "wb") as writer:
        while chunk := reader.read(1024 * 1024):
            writer.write(chunk)
            done += len(chunk)
            progress(done, total)


@dataclass(frozen=True)
class Draft:
    folder: Path
    original: str
    revision: str
    tool: str = "pages"
    page: int = 0
    sources: tuple[str, ...] = ()

    @property
    def pdf(self) -> str:
        return str(self.folder / self.revision)

    @classmethod
    def load(cls, folder: Path):
        try:
            data = json.loads((folder / "draft.json").read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError()
            sources = data.pop("sources", [])
            if not isinstance(sources, list) or not all(isinstance(p, str) for p in sources):
                raise ValueError()
            draft = cls(folder=folder, sources=tuple(sources), **data)
            if (not isinstance(draft.original, str) or not re.fullmatch(r"[a-f0-9]{32}\.pdf", draft.revision)
                    or draft.tool not in TOOLS or not isinstance(draft.page, int) or draft.page < 0
                    or not Path(draft.pdf).is_file()):
                raise ValueError()
            return draft
        except (OSError, ValueError, TypeError) as exc:
            raise PdfError("Не удалось прочитать локальный черновик.") from exc

    @classmethod
    def create(cls, root: Path, source: str, original: str, progress=None):
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        folder = Path(tempfile.mkdtemp(dir=root))
        draft = cls(folder, os.path.abspath(original), uuid4().hex + ".pdf")
        try:
            _copy(source, draft.pdf, progress)
            with open_pdf(draft.pdf):
                pass
            draft._write()
            return draft
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def _write(self):
        data = asdict(self)
        del data["folder"]
        fd, name = tempfile.mkstemp(dir=self.folder)
        tmp = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.folder / "draft.json")
        finally:
            tmp.unlink(missing_ok=True)

    def checkpoint(self, tool, page, render=None, sources=()):
        next_state = replace(self, tool=tool, page=max(0, page),
                             sources=tuple(sorted(set(self.sources).union(sources))))
        if render is None:
            if next_state != self:
                next_state._write()
            return next_state
        next_state = replace(next_state, revision=uuid4().hex + ".pdf")
        try:
            render(next_state.pdf)
            with open_pdf(next_state.pdf):
                pass
            next_state._write()
        except Exception:
            Path(next_state.pdf).unlink(missing_ok=True)
            raise
        return next_state

    def prune(self, keep=()):
        """Вызывать под блокировкой, сохраняя исходник активного инструмента для отмены."""
        retained = {self.pdf, *keep}
        for path in self.folder.glob("*.pdf"):
            if str(path) not in retained and re.fullmatch(r"[a-f0-9]{32}\.pdf", path.name):
                try:
                    path.unlink()
                except OSError:
                    pass  # миниатюра ещё открыта в Windows, повторим при следующем открытии

    def export(self, out: str, progress=None):
        check_output_path(out, (self.pdf, self.original, *self.sources))
        if Path(out).resolve().is_relative_to(self.folder.parent.resolve()):
            raise PdfError("Сохраните итоговый PDF за пределами папки черновиков.")
        with tempfile.NamedTemporaryFile(dir=Path(out).parent, delete=False) as f:
            tmp = Path(f.name)
        try:
            _copy(self.pdf, tmp, progress)
            os.replace(tmp, out)
        finally:
            tmp.unlink(missing_ok=True)
