"""Typed failures at explicit calls into the pinned native reader.

No exception message parsing, automatic retry, fallback reader or empty result.
Unknown Python failures and cancellation propagate to the owned-process layer.
"""
from contextlib import contextmanager
import sys

from .contracts import ContractError, require

STAGES = frozenset({"NATIVE_OPEN", "NATIVE_HEADER", "NATIVE_GLOBAL_METADATA",
                    "NATIVE_SUBBLOCK_METADATA", "NATIVE_PLANE_DECODE"})

_NATIVE_TYPES = {
    "PylibCZI_ImageCopyAllocFailed": "ALLOCATION",
    "PylibCZI_BytesIO2FilePtrException": "IO",
    "PylibCZI_CDimCoordinatesOverspecifiedException": "SELECTION",
    "PylibCZI_CDimCoordinatesUnderspecifiedException": "SELECTION",
    "PylibCZI_CDimSpecSelectedNoImagesException": "SELECTION",
    "PylibCZI_ImageAccessUnderspecifiedException": "SELECTION",
    "PylibCZI_RegionSelectionException": "SELECTION",
    "PylibCZI_PixelTypeException": "PIXEL_TYPE",
    "PylibCZI_ImageIteratorException": "NATIVE",
    "PylibCZI_ImageSplitChannelException": "NATIVE",
}
_FAILURES = {
    "ALLOCATION": ("NATIVE_READER_ALLOCATION_FAILED", "RESOURCE", 503,
                   "Native reader не смог выделить память в заданном процессе."),
    "IO": ("NATIVE_READER_IO_FAILED", "RUNTIME", 503,
           "Native reader не смог прочитать источник; результат не получен."),
    "SELECTION": ("NATIVE_READER_SELECTION_REJECTED", "INPUT", 422,
                  "Native reader отклонил явный селектор; другой селектор не выбран."),
    "PIXEL_TYPE": ("NATIVE_READER_PIXEL_TYPE_REJECTED", "SUPPORT", 501,
                   "Native reader не поддержал исходный pixel type; преобразование не выполнено."),
    "NATIVE": ("NATIVE_READER_FAILED", "RUNTIME", 502,
               "Native reader завершил вызов ошибкой; причина повреждения источника не установлена."),
}


def _failure_kind(exc):
    if isinstance(exc, MemoryError):
        return "ALLOCATION"
    if isinstance(exc, OSError):
        return "IO"
    if isinstance(exc, RuntimeError):
        # libCZI uses RuntimeError for invalid/truncated inputs too. This does not
        # establish corruption: never classify by its unversioned message text.
        return "NATIVE"
    native = sys.modules.get("_aicspylibczi")
    for name, kind in _NATIVE_TYPES.items():
        error_type = getattr(native, name, None)
        if isinstance(error_type, type) and isinstance(exc, error_type):
            return kind
    return None


@contextmanager
def native_reader_boundary(stage):
    """Map only observed pinned-reader error types, preserving contract errors."""
    require(stage in STAGES, "Explicit native error stage required.")
    try:
        yield
    except ContractError:
        raise
    except Exception as exc:
        kind = _failure_kind(exc)
        if kind is None:
            raise
        code, category, status, message = _FAILURES[kind]
        raise ContractError(code, message, category=category, status=status,
                            retryable=False, stage=stage) from exc
