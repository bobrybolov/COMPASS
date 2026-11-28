"""Pure local stored-window handoff; caller supplies current in-memory context."""
from dataclasses import dataclass
from hashlib import sha256
import json
import math

from compass_czi63x.contracts import canonical, require, ContractError
from compass_czi63x.native_member_array import NativeMemberArrayView
from compass_czi63x.native_stored_window import NativeStoredWindowRequest, NativeStoredWindowView
from .foundation_client import ClientError
from .native_collection_client import endpoint
from .native_member_byte_reader import originals

MAX_VISIBLE_CELLS = 4096


def check(condition, message, code="UI_WINDOW_CONTEXT_CHANGED", status=409):
    require(condition, message, code=code, status=status)


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def capacity(value):
    check(type(value) is int and 1 <= value <= MAX_VISIBLE_CELLS,
        "Нужен явный предел от 1 до 4096 ячеек.", code="UI_WINDOW_CELL_LIMIT", status=413)
    return value


def options(request, max_visible_cells):
    check(type(request) is NativeStoredWindowRequest, "Нет исходного запроса окна.")
    checked = NativeStoredWindowRequest.from_dict(request.to_dict())
    check(checked.data_json == request.data_json, "Запрос окна изменён.")
    o = checked.to_dict()
    capacity(max_visible_cells)
    check(o["width"]*o["height"] <= max_visible_cells,
        "Окно превышает выбранный предел ячеек. Уменьшение автоматически не выполняется.",
        code="UI_WINDOW_CELL_LIMIT", status=413)
    return checked


@dataclass(frozen=True)
class NativeStoredWindowPresentation:
    original: object
    request: NativeStoredWindowRequest
    member_view: NativeMemberArrayView
    max_visible_cells: int
    original_key: str
    metadata_json: str
    rows: tuple

    @classmethod
    def capture(cls, *, original, request, member_view, max_visible_cells):
        request = options(request, max_visible_cells)
        facts = originals(original)
        check(type(member_view) is NativeMemberArrayView, "Нет отдельно проверенного полного массива.",
            code="UI_WINDOW_FULL_PROOF_REQUIRED")
        check(canonical(request.to_dict()["header_request"])
            == canonical(original.presentation.request.to_dict()),
            "Запрос окна относится к другому исходному header.")
        view = NativeStoredWindowView.from_member(request=request,
            header=original.presentation.view, member_view=member_view)
        metadata = view.metadata()
        array = view.array()
        o = request.to_dict()
        axes = metadata["window_axes"]
        rows = tuple(tuple(int(array[tuple(
            x if axis == "X" else y if axis == "Y" else 0 for axis in axes)])
            for x in range(o["width"])) for y in range(o["height"]))
        return cls(original, request, view.member_view, max_visible_cells,
            digest(facts), canonical(metadata), rows)

    @property
    def key(self):
        return digest(dict(original=self.original_key, request=self.request.data_json,
            max_visible_cells=self.max_visible_cells, metadata=self.metadata_json))

    def metadata(self):
        return json.loads(self.metadata_json)

    def validated(self):
        rebuilt = type(self).capture(original=self.original, request=self.request,
            member_view=self.member_view, max_visible_cells=self.max_visible_cells)
        check(type(self.rows) is tuple and all(type(row) is tuple for row in self.rows)
            and all(type(v) is int and 0 <= v <= 65535 for row in self.rows for v in row)
            and canonical(self.rows) == canonical(rebuilt.rows)
            and self.original_key == rebuilt.original_key
            and self.metadata_json == rebuilt.metadata_json,
            "Значения или отдельно сохранённое происхождение окна изменены.",
            code="UI_WINDOW_PRESENTATION_CHANGED")
        return rebuilt


class NativeStoredWindowFence:
    """No polling or IO. Explicit callbacks must be pure current metadata getters."""
    def __init__(self, *, client, original, request, max_visible_cells,
                 context_key_sha256, current_context_key, current_original,
                 current_profile, selection_guard, monotonic, max_elapsed_seconds):
        self.clock = monotonic
        check(all(callable(v) for v in (current_context_key, current_original,
            current_profile, selection_guard, monotonic)), "Нет явных проверок контекста.",
            code="UI_WINDOW_GUARDS_REQUIRED", status=400)
        try:
            finite = type(max_elapsed_seconds) in (int, float) and math.isfinite(max_elapsed_seconds)
        except OverflowError:
            finite = False
        check(finite and max_elapsed_seconds > 0, "Нужен явный конечный предел времени.",
            code="UI_WINDOW_TIME_LIMIT", status=400)
        self.max_elapsed_seconds = max_elapsed_seconds
        self.start = self.last = self._now()
        self.request = options(request, max_visible_cells)
        self.max_visible_cells = max_visible_cells
        self.original_key = digest(originals(original))
        self.profile = original.presentation.original.context.profile
        self.profile_json = canonical(self.profile.to_dict())
        self.endpoint = original.endpoint
        self.generation = original.cache_generation
        check(type(context_key_sha256) is str and len(context_key_sha256) == 64
            and all(c in "0123456789abcdef" for c in context_key_sha256),
            "Нет точного ключа текущей локальной передачи.")
        self.context_key = context_key_sha256
        self.client = client
        self.current_context_key, self.current_original = current_context_key, current_original
        self.current_profile, self.selection_guard = current_profile, selection_guard
        self.guard()

    def _now(self):
        try:
            value = self.clock()
            valid = type(value) in (int, float) and math.isfinite(value)
        except Exception:
            valid = False
        check(valid, "Монотонные часы не подтверждены.", code="UI_WINDOW_CLOCK_INVALID")
        return value

    def _time(self):
        now = self._now()
        check(now >= self.last and now-self.start < self.max_elapsed_seconds,
            "Время локальной передачи истекло или часы отступили.", code="UI_WINDOW_TIME_LIMIT")
        self.last = now

    def guard(self, presentation=None):
        self._time()
        try:
            profile = self.current_profile()
            current_key = digest(originals(self.current_original()))
            selected = self.selection_guard()
            epoch = self.current_context_key()
            address = endpoint(self.client)
            generation = self.client.snapshot_cache_info()["generation"]
            valid = (type(profile) is type(self.profile)
                and canonical(profile.to_dict()) == self.profile_json
                and current_key == self.original_key and selected is True
                and epoch == self.context_key and address == self.endpoint
                and type(generation) is int and generation == self.generation)
        except Exception:
            valid = False
        check(valid, "Текущий полный профиль, выбор или исходное происхождение окна изменены.")
        if presentation is not None:
            check(type(presentation) is NativeStoredWindowPresentation
                and presentation.original_key == self.original_key
                and presentation.request.data_json == self.request.data_json
                and presentation.max_visible_cells == self.max_visible_cells,
                "Представление относится к другой локальной передаче.")
        self._time()
        return True


def failure(exc):
    if isinstance(exc, ClientError):
        return exc
    if isinstance(exc, ContractError):
        return ClientError(exc.code, exc.message_ru, status=exc.status)
    return ClientError("UI_WINDOW_INVALID", "Окно или независимые исходные данные не подтверждены.")
