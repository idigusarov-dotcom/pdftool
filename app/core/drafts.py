"""Локальный черновик. Манифест указывает только на полностью записанный PDF."""
from __future__ import annotations

import errno
import json
import os
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import uuid4

from . import image_export
from .intake import opened_from
from .pdfutil import PdfError, check_output_path, file_stamp, open_pdf, same_file

TOOLS = ("pages", "text", "fragment", "stamps")
_REVISION = re.compile(r"[a-f0-9]{32}\.pdf")


class _PublishedError(PdfError):
    """Имя файла уже заменено. Удалять опубликованную ревизию при обработке ошибки нельзя."""


class DraftSyncError(_PublishedError):
    """Редактор может повторно подтвердить именно этот снимок, сохранив историю отмены."""

    def __init__(self, draft):
        super().__init__("Черновик записан, но диск не подтвердил сохранение. "
                         "Проверьте диск и нажмите «Сохранить черновик» ещё раз.")
        self.draft = draft


def _sync_dir(folder: Path):
    if os.name == "nt":  # Windows не поддерживает os.open/fsync для каталогов.
        return
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise
    finally:
        os.close(fd)


def _publish(tmp: Path, target: Path):
    os.replace(tmp, target)
    try:
        _sync_dir(target.parent)
    except OSError as exc:
        raise _PublishedError(f"Файл «{target.name}» записан, но диск не подтвердил сохранение. "
                              "Проверьте свободное место и откройте файл заново.") from exc


def _verify_pdf(path):
    with open_pdf(os.fspath(path)):
        pass
    with open(path, "r+b") as stream:
        os.fsync(stream.fileno())


def copy_pdf(source, destination, progress=None):
    stamp = file_stamp(source)
    if progress is None:
        shutil.copyfile(source, destination)
    else:
        done, total = 0, stamp[2]
        progress(done, total)
        with open(source, "rb") as reader, open(destination, "wb") as writer:
            while chunk := reader.read(1024 * 1024):
                writer.write(chunk)
                done += len(chunk)
                progress(done, total)
    if file_stamp(source) != stamp:
        raise PdfError("Документ изменился во время копирования. Откройте его заново.")


def _protected_paths(paths):
    protected = set()
    for path in paths:
        for name in (os.fspath(path), opened_from(os.fspath(path))):
            protected.update((os.path.abspath(name), os.path.realpath(name)))
    return protected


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
    def _read(cls, folder: Path):
        try:
            manifest = folder / "draft.json"
            if folder.is_symlink() or os.path.isjunction(folder) or manifest.is_symlink():
                raise ValueError()
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError()
            original, revision = data.get("original"), data.get("revision")
            sources = data.get("sources", [])
            if (not isinstance(original, str) or not os.path.isabs(original) or "\0" in original
                    or not isinstance(revision, str) or not _REVISION.fullmatch(revision)
                    or not isinstance(sources, list)
                    or not all(isinstance(p, str) and os.path.isabs(p) and "\0" not in p for p in sources)):
                raise ValueError()
            path = folder / revision
            if path.is_symlink() or not path.is_file():
                raise ValueError()
            tool = data.get("tool")
            page = data.get("page")
            return cls(folder, original, revision, tool if tool in TOOLS else "pages",
                       page if type(page) is int and 0 <= page < 2**31 - 1 else 0, tuple(sources)), data
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            raise PdfError("Не удалось прочитать локальный черновик.") from exc

    @classmethod
    def load(cls, folder: Path):
        return cls._read(folder)[0]

    @classmethod
    def create(cls, root: Path, source: str, original: str | None = None, progress=None):
        new_root = not root.exists()
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if new_root:
            _sync_dir(root.parent)
        original = os.path.abspath(opened_from(os.fspath(original or source)))
        protected = _protected_paths((source, original)) - {original}
        folder = Path(tempfile.mkdtemp(dir=root))
        draft = cls(folder, original, uuid4().hex + ".pdf", sources=tuple(sorted(protected)))
        try:
            copy_pdf(source, draft.pdf, progress)
            _verify_pdf(draft.pdf)
            _sync_dir(root)
            draft._write()
            return draft
        except _PublishedError:
            raise
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def _current_data(self):
        current, data = self._read(self.folder)
        if current != self:
            raise PdfError("Черновик уже изменился. Откройте его заново из библиотеки.")
        return data

    def _write(self, previous=None):
        # Поля более новых версий сохраняются при смене страницы или инструмента.
        data = previous._current_data() if previous is not None else {}
        state = asdict(self)
        del state["folder"]
        data.update(state)
        fd, name = tempfile.mkstemp(dir=self.folder, prefix=".draft-", suffix=".tmp")
        tmp = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            _sync_dir(self.folder)  # Новая ревизия должна пережить сбой до публикации указателя.
            _publish(tmp, self.folder / "draft.json")
        except _PublishedError as exc:
            if previous is None:
                raise
            raise DraftSyncError(self) from exc
        finally:
            tmp.unlink(missing_ok=True)

    def confirm(self):
        """Повторить последний fsync после ошибки публикации, сверив ревизию на диске."""
        self._current_data()
        with open_pdf(self.pdf):
            pass
        try:
            _sync_dir(self.folder)
        except OSError as exc:
            raise PdfError("Диск пока не подтвердил сохранение черновика. Проверьте диск и попробуйте ещё раз.") from exc

    def checkpoint(self, tool, page, render=None, sources=()):
        if tool not in TOOLS:
            raise PdfError("Неизвестный инструмент черновика.")
        if type(page) is not int or page >= 2**31 - 1:
            raise PdfError("Неверный номер страницы черновика.")
        self._current_data()
        protected = set(self.sources) | _protected_paths(sources)
        next_state = replace(self, tool=tool, page=max(0, page), sources=tuple(sorted(protected)))
        if render is None:
            if next_state != self:
                next_state._write(self)
            return next_state
        base_stamp = file_stamp(self.pdf)
        next_state = replace(next_state, revision=uuid4().hex + ".pdf")
        try:
            render(next_state.pdf)
            _verify_pdf(next_state.pdf)
            if file_stamp(self.pdf) != base_stamp:
                raise PdfError("PDF черновика изменился во время сохранения. Откройте его заново.")
            next_state._write(self)
        except _PublishedError:
            raise
        except Exception:
            Path(next_state.pdf).unlink(missing_ok=True)
            raise
        return next_state

    def _obsolete(self, keep):
        retained = {os.path.normcase(os.path.abspath(path)) for path in (self.pdf, self.original, *self.sources, *keep)}
        return [path for path in self.folder.iterdir() if os.path.normcase(os.path.abspath(path)) not in retained
                and (_REVISION.fullmatch(path.name) or (path.name.startswith(".draft-") and path.suffix == ".tmp"))]

    def prune(self, keep=()):
        """Вызывать под блокировкой, сохраняя исходник активного инструмента для отмены."""
        if self.load(self.folder) != self:
            return
        obsolete = self._obsolete(keep)
        if not obsolete:
            return
        try:
            _sync_dir(self.folder)  # Прежние ревизии больше не нужны только после фиксации манифеста.
        except OSError:
            return
        for path in obsolete:
            try:
                path.unlink()
            except OSError:
                pass  # миниатюра ещё открыта в Windows, повторим при следующем открытии

    def delete(self):
        """Вызывать под editor.lock. При ошибке удаления PDF восстанавливаем манифест."""
        self._current_data()
        for path in self._obsolete(()):
            path.unlink()
        manifest = self.folder / "draft.json"
        removed = self.folder / (".removed-" + uuid4().hex)
        os.replace(manifest, removed)
        try:
            _sync_dir(self.folder)
            Path(self.pdf).unlink()
        except OSError:
            os.replace(removed, manifest)
            _sync_dir(self.folder)
            raise
        removed.unlink()

    def check_export(self, out):
        check_output_path(os.fspath(out), (self.pdf, self.original, *self.sources))
        target = Path(out)
        root = self.folder.parent.resolve()
        parent = target.parent.resolve()
        # os.replace меняет саму ссылку в каталоге, даже когда её цель лежит снаружи.
        if (target.resolve().is_relative_to(root) or
                any(same_file(path, root) for path in (parent, *parent.parents))):
            raise PdfError("Сохраните результат за пределами папки черновиков.")

    def export(self, out: str, progress=None):
        def verify():
            self._current_data()
            self.check_export(out)

        verify()
        if image_export.output_format(out) != "PDF":
            image_export.save_pages(self.pdf, out, self.page, progress=progress, before_publish=verify)
            return
        with tempfile.NamedTemporaryFile(dir=Path(out).parent, delete=False) as f:
            tmp = Path(f.name)
        try:
            copy_pdf(self.pdf, tmp, progress)
            _verify_pdf(tmp)
            verify()
            _publish(tmp, Path(out))
        finally:
            tmp.unlink(missing_ok=True)
