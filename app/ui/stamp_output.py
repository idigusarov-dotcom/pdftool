"""Расстановка поверх результата текущего инструмента и атомарный экспорт PDF."""
from __future__ import annotations

import os
import tempfile
import weakref
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtGui import QUndoCommand

from ..core import stamps
from ..core.intake import opened_from
from ..core.pdfutil import PdfError, check_output_path, file_stamp, human_error
from .widgets import progress_window


@dataclass(frozen=True)
class _Layer:
    context: tuple
    layout: tuple
    placements: tuple
    names: tuple
    inputs: tuple


def _slot(screen, mode=None):
    if mode == "merge" or (mode is None and hasattr(screen, "merge_list") and screen.modes.currentIndex() == 1):
        return "merge"
    return "document"


def _layer(screen, mode=None):
    return getattr(screen, "_stamp_layers", {}).get(_slot(screen, mode))


def count_for_screen(screen, mode=None):
    return len(placements_for_screen(screen, mode))


def stamp_suffix(screen, mode=None):
    return "со_штампами" if count_for_screen(screen, mode) else "без_штампов"


def _saved_layer(screen, mode=None):
    return getattr(screen, "_saved_stamp_layers", {}).get(_slot(screen, mode))


def has_stamp_output(screen, mode=None):
    """Есть оттиски или удалены последние оттиски, ранее сохранённые для этого документа."""
    if _layer(screen, mode) is not None:
        return True
    saved = _saved_layer(screen, mode)
    if saved is None:
        return False
    from .stamp_target import key_for_screen
    key = key_for_screen(screen, mode=mode)
    return key is not None and key[0] == saved.context


def placements_for_screen(screen, mode=None):
    layer = _layer(screen, mode)
    return layer.placements if layer else ()


def preview_placements(screen, layout=None, *, mode=None):
    layer = _layer(screen, mode)
    if layer is None or (layout is not None and layer.layout != layout):
        return ()
    return layer.placements


def changed_target(screen, target):
    layer = _layer(screen, target.context[0])
    return layer is not None and (layer.context, layer.layout) != (target.context, target.layout)


def current(screen, target):
    layer = _layer(screen, target.context[0])
    if layer is None or changed_target(screen, target):
        return (), ()
    return layer.placements, layer.names


class _Change(QUndoCommand):
    def __init__(self, screen, slot, before, after):
        super().__init__("расстановка штампов")
        self.screen = weakref.proxy(screen)
        self.slot = slot
        self.before, self.after = before, after

    def _set(self, layer):
        if layer is None:
            self.screen._stamp_layers.pop(self.slot, None)
        else:
            self.screen._stamp_layers[self.slot] = layer
        self.screen.header.state_changed.emit()

    def undo(self):
        self._set(self.before)

    def redo(self):
        self._set(self.after)


def accept(screen, target, placements, names):
    """Запомнить целиком состояние диалога как одно изменение исходного экрана."""
    from .stamp_target import key_for_screen
    mode = target.context[0]
    if key_for_screen(screen, mode=mode, verify=True) != (target.context, target.layout):
        raise PdfError("Документ или порядок страниц изменился. Откройте расстановку штампов заново.")
    placements, names = tuple(placements), tuple(names)
    if len(placements) != len(names):
        raise PdfError("Для каждого штампа требуется название.")
    if not hasattr(screen, "_stamp_layers"):
        screen._stamp_layers = {}
    slot = _slot(screen, mode)
    before = screen._stamp_layers.get(slot)
    after = _Layer(target.context, target.layout, placements, names, tuple(target.inputs)) if placements else None
    if before != after:
        screen.undo_stack.push(_Change(screen, slot, before, after))


def reset(screen, mode=None):
    """Вызывается после принятой смены рабочего файла, перед сбросом истории."""
    slot = _slot(screen, mode)
    getattr(screen, "_stamp_layers", {}).pop(slot, None)
    getattr(screen, "_saved_stamp_layers", {}).pop(slot, None)
    if hasattr(screen, "_pages_stamp_source"):
        del screen._pages_stamp_source


def mark_saved(screen, mode=None):
    if not hasattr(screen, "_saved_stamp_layers"):
        screen._saved_stamp_layers = {}
    screen._saved_stamp_layers[_slot(screen, mode)] = _layer(screen, mode)


def is_dirty(screen, mode=None):
    return _saved_layer(screen, mode) != _layer(screen, mode)


def restore_undo(screen):
    """При смене донора новая история переноса сохраняет правку штампов на прежней цели."""
    layer = _layer(screen)
    if is_dirty(screen):
        slot = _slot(screen)
        saved = getattr(screen, "_saved_stamp_layers", {}).get(slot)
        screen.undo_stack.push(_Change(screen, slot, saved, layer))


def _check_layout(screen, mode, expected):
    from .stamp_target import key_for_screen
    current = key_for_screen(screen, mode=mode, verify=True)
    if expected is not None and current != expected:
        raise PdfError("Изменился документ или порядок страниц. Проверьте расстановку и повторите сохранение.")
    return current


def write(screen, out, writer=None, *, source=None, inputs=(), mode=None, selected_pages=None, run=None):
    """writer(path) сохраняет обычный результат; при writer=None основой служит source.

    selected_pages задаёт соответствие при извлечении части страниц из полного результата.
    """
    layer = _layer(screen, mode)
    has_output = has_stamp_output(screen, mode)
    if not has_output:
        if writer is None:
            raise PdfError("Нечего сохранять. Сначала поставьте штамп.")
        if mode not in ("pages", "merge"):
            return writer(out)
    expected = _check_layout(screen, mode, (layer.context, layer.layout) if layer else None)
    out = os.fspath(out)
    protected_layer = (layer or _saved_layer(screen, mode)) if has_output else None
    layer_inputs = protected_layer.inputs if protected_layer else ()
    paths = tuple(dict.fromkeys(os.fspath(p) for p in (*inputs, *layer_inputs, source) if p))
    protected = tuple(dict.fromkeys((*paths, *(opened_from(p) for p in paths))))
    check_output_path(out, protected)
    originals = {p: file_stamp(p) for p in protected if os.path.isfile(p)}
    placements = layer.placements if layer else ()
    if layer and selected_pages is not None:
        positions = {page: index for index, page in enumerate(selected_pages)}
        placements = tuple(stamps.StampPlacement(positions[item.page], item.rect, item.png,
                                                 getattr(item, "angle", 0) or 0)
                           for item in placements if item.page in positions)
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(out))) as folder:
        base = source
        result = None
        if writer is not None:
            base = os.path.join(folder, "document.pdf")
            result = writer(base)
        final = base
        if placements or writer is None:
            final = os.path.join(folder, "stamped.pdf")
            if run is None:
                with progress_window(screen, "Сохраняю PDF со штампами…") as job:
                    job.run(stamps.apply_stamps, base, final, placements)
            else:
                run(stamps.apply_stamps, base, final, placements)
        _check_layout(screen, mode, expected)
        if _layer(screen, mode) != layer:
            raise PdfError("Расстановка штампов изменилась во время сохранения. Повторите сохранение.")
        for path, original in originals.items():
            if not os.path.isfile(path) or file_stamp(path) != original:
                raise PdfError(f"Файл «{Path(path).name}» изменился во время сохранения. Проверьте документ.")
        check_output_path(out, protected)
        try:
            os.replace(final, out)
        except OSError as exc:
            raise PdfError(f"Не удалось сохранить «{Path(out).name}». {human_error(exc)}") from exc
    return result
