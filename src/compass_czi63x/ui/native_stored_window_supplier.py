"""S15 explicit complete-member supplier. Worker callbacks use immutable data and Event only."""
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
import json

from PySide6.QtCore import QObject, Signal
from compass_czi63x.contracts import require
from compass_czi63x.records import sha
from compass_czi63x.native_stored_window import NativeStoredWindowRequest
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .native_collection_client import CollectionHeaderReadResult
from .native_member_full_reader import NativeMemberFullAttempt, NativeMemberFullReader


@dataclass(frozen=True, eq=False)
class FullMemberSupplyTicket:
    """Identity-hashable immutable input; cancellation is the sole mutable control."""
    handoff: object
    attempt: NativeMemberFullAttempt
    context_key: str
    _cancelled: Event = field(default_factory=Event, repr=False)

    @classmethod
    def capture(cls, *, handoff, context_key, max_output_bytes, max_transport_calls, per_call_seconds):
        require(type(handoff.original) is CollectionHeaderReadResult
            and type(handoff.request) is NativeStoredWindowRequest
            and type(handoff.serial) is int and sha(context_key),
            "Independent immutable window handoff required.")
        window = handoff.request.to_dict()
        attempt = NativeMemberFullAttempt.capture(original=handoff.original,
            member_index=window["member_index"],max_member_bytes=window["max_member_bytes"],
            max_output_bytes=max_output_bytes,max_transport_calls=max_transport_calls,
            per_call_seconds=per_call_seconds,max_elapsed_seconds=handoff.max_elapsed_seconds)
        return cls(handoff,attempt,context_key)

    def current(self):
        # Intentionally no QObject, QWidget, profile getter or UI state access.
        return not self._cancelled.is_set()

    def cancel(self):
        self._cancelled.set()


def read_supply_ticket(reader, ticket, *, monotonic, previous):
    """Called in the owned worker. All arguments are captured before queueing."""
    if type(reader) is not NativeMemberFullReader or type(ticket) is not FullMemberSupplyTicket:
        raise ClientError("UI_FULL_SUPPLIER_INPUT","Нужны проверенные параметры полного чтения.")
    if not ticket.current():
        raise ClientError("UI_FULL_SUPPLIER_CANCELLED","Получение отозвано.")
    options = ticket.attempt.request.to_dict()
    limits = json.loads(ticket.attempt.transport_json)
    result = reader.read(original=ticket.attempt.original,
        **{key:options[key] for key in ("member_index","max_member_bytes","max_output_bytes")},
        **limits,monotonic=monotonic,selection_guard=ticket.current,previous=previous)
    if not ticket.current():
        raise ClientError("UI_FULL_SUPPLIER_CANCELLED","Поздние данные не принимаются.")
    return result


class NativeStoredWindowSupplier(QObject):
    done = Signal(object, object)
    failed = Signal(object, object)

    def __init__(self, client, profile_root, parent=None):
        super().__init__(parent)
        self.reader = NativeMemberFullReader(client,Path(profile_root))
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self.done.emit)
        self.calls.failed.connect(self.failed.emit)

    def submit(self, ticket, *, monotonic, previous=None):
        if type(ticket) is not FullMemberSupplyTicket or not ticket.current():
            raise ClientError("UI_FULL_SUPPLIER_CANCELLED","Получение отозвано до отправки.")
        # Do not capture self or any widget/getter in the runnable.
        reader = self.reader
        self.calls.submit_latest(ticket,
            lambda:read_supply_ticket(reader,ticket,monotonic=monotonic,previous=previous))

    def discard_pending(self):
        self.calls.discard_pending_reads()

    def drain(self, timeout_ms):
        require(type(timeout_ms) is int and 0 <= timeout_ms <= 120000,
            "Explicit bounded drain milliseconds required.")
        return self.calls.pool.waitForDone(timeout_ms)
