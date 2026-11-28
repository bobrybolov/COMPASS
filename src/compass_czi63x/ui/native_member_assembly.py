"""Pure bounded ONE-member byte assembly; transport validation is external."""
from dataclasses import dataclass
from functools import wraps
from threading import RLock
from hashlib import sha256
import json
import math

from compass_czi63x.contracts import ContractError, canonical, closed, require
from compass_czi63x.records import sha
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.native_plane_collection_view import (
    NativeCollectionHeaderRequest, NativeCollectionHeaderView)

MAX_MEMBER_BYTES = 16 * 1024 * 1024
MAX_CHUNK_BYTES = 65536
_ACTIVE = {"PARTIAL", "READ_PENDING"}
_PROOF_FLAGS = dict(
    coverage="COMPLETE_EXACT_ONE_MEMBER_BYTES_ONLY",
    client_member_integrity="FULL_MEMBER_SHA256_VERIFIED",
    other_members_integrity="NOT_VERIFIED",
    chunk_response_validation="EXTERNAL_QUALIFIED_TRANSPORT_REQUIRED",
    generic_binary_artifact_grant=False,
    physical_geometry="NOT_QUALIFIED",
    channel_role_mapping="NOT_RESOLVED",
    current_source_freshness="NOT_REVALIDATED",
    preparation="NOT_GRANTED",
    scientific_execution="NOT_RUN",
    scientific_qualification="NOT_RUN",
    raw_czi_io="NOT_RUN",
    native_decoder="NOT_RUN",
    array_decode="NOT_RUN",
    mask_array_io="NOT_RUN",
    xy512="NOT_APPLIED")


def check(condition, message, code="UI_MEMBER_ASSEMBLY_INVALID", status=409):
    require(condition, message, code=code, status=status)


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def serialized(function):
    @wraps(function)
    def call(self, *args, **kwargs):
        with self._lock:
            return function(self, *args, **kwargs)
    return call


@dataclass(frozen=True)
class MemberAssemblyLimits:
    max_member_bytes: int
    max_chunk_bytes: int
    max_requests: int
    max_server_full_member_read_bytes: int
    max_elapsed_seconds: float

    @classmethod
    def from_dict(cls, value):
        closed(value, {"max_member_bytes", "max_chunk_bytes", "max_requests",
            "max_server_full_member_read_bytes", "max_elapsed_seconds"})
        for key, high in (("max_member_bytes", MAX_MEMBER_BYTES),
                ("max_chunk_bytes", MAX_CHUNK_BYTES), ("max_requests", 2**63 - 1),
                ("max_server_full_member_read_bytes", 2**63 - 1)):
            check(type(value[key]) is int and 1 <= value[key] <= high,
                "Все инженерные пределы должны быть заданы явно и точно.",
                code="UI_MEMBER_ASSEMBLY_LIMITS_INVALID", status=400)
        seconds = value["max_elapsed_seconds"]
        try:
            finite = type(seconds) in (int, float) and math.isfinite(seconds)
        except OverflowError:
            finite = False
        check(finite and seconds > 0,
            "Нужен явный положительный конечный предел времени.",
            code="UI_MEMBER_ASSEMBLY_LIMITS_INVALID", status=400)
        return cls(**value)

    def to_dict(self):
        return dict(max_member_bytes=self.max_member_bytes, max_chunk_bytes=self.max_chunk_bytes,
            max_requests=self.max_requests,
            max_server_full_member_read_bytes=self.max_server_full_member_read_bytes,
            max_elapsed_seconds=self.max_elapsed_seconds)

    def validated(self):
        return type(self).from_dict(self.to_dict())


@dataclass(frozen=True)
class MemberAssemblyAnchor:
    data_json: str

    @classmethod
    def capture(cls, *, header_request, header, parent, member_index,
                context_key_sha256, limits):
        check(type(header_request) is NativeCollectionHeaderRequest
            and type(header) is NativeCollectionHeaderView
            and type(parent) is ArtifactStorageStatus
            and type(limits) is MemberAssemblyLimits,
            "Нужны независимые типизированные оригиналы коллекции.",
            code="UI_MEMBER_ASSEMBLY_ORIGINALS_REQUIRED")
        request = NativeCollectionHeaderRequest.from_dict(header_request.to_dict())
        selected = ArtifactStorageStatus.from_dict(parent.to_dict())
        view = NativeCollectionHeaderView.from_dict(header.to_dict()).require_request(
            request).require_artifact(selected.to_dict())
        limits = limits.validated()
        h, p = view.to_dict(), selected.to_dict()
        check(canonical(header_request.to_dict()) == canonical(request.to_dict())
            and canonical(header.to_dict()) == canonical(h)
            and canonical(parent.to_dict()) == canonical(p),
            "Оригинальные записи изменились при проверке.",
            code="UI_MEMBER_ASSEMBLY_ORIGINALS_CHANGED")
        check(sha(context_key_sha256), "Нужен независимо заданный ключ контекста.",
            code="UI_MEMBER_ASSEMBLY_CONTEXT_REQUIRED")
        members = h["report"]["members"]
        check(type(member_index) is int and 0 <= member_index < len(members),
            "Нужно явно выбрать порядковый номер участника.",
            code="UI_MEMBER_ASSEMBLY_MEMBER_INVALID", status=400)
        member = members[member_index]
        size = member["storage"]["size_bytes"]
        # Current strict gray16 collection header requires positive native shape.
        check(type(size) is int and 1 <= size <= limits.max_member_bytes,
            "Пустой или слишком большой участник не принят; пустой кадр не создаётся.",
            code="UI_MEMBER_ASSEMBLY_MEMBER_LIMIT", status=413)
        check(p["descriptor"]["binary_readable"] is False and p["descriptor"]["grid"] is None,
            "Общий binary/Grid допуск не получен.", code="UI_MEMBER_ASSEMBLY_GRANT_INVALID")
        return cls(canonical(dict(schema_version="ui-member-assembly-anchor/1",
            header_request=request.to_dict(), header=h, parent=p,
            member_index=member_index, context_key_sha256=context_key_sha256,
            limits=limits.to_dict())))

    def to_dict(self):
        return json.loads(self.data_json)

    def validated(self):
        d = self.to_dict()
        closed(d, {"schema_version", "header_request", "header", "parent",
            "member_index", "context_key_sha256", "limits"})
        check(d["schema_version"] == "ui-member-assembly-anchor/1", "Неизвестная привязка сборки.")
        rebuilt = type(self).capture(
            header_request=NativeCollectionHeaderRequest.from_dict(d["header_request"]),
            header=NativeCollectionHeaderView.from_dict(d["header"]),
            parent=ArtifactStorageStatus.from_dict(d["parent"]),
            member_index=d["member_index"], context_key_sha256=d["context_key_sha256"],
            limits=MemberAssemblyLimits.from_dict(d["limits"]))
        check(rebuilt.data_json == self.data_json, "Полная привязка сборки изменена.",
            code="UI_MEMBER_ASSEMBLY_ORIGINALS_CHANGED")
        return rebuilt

    @property
    def key(self):
        return sha256(self.data_json.encode()).hexdigest()

    def member(self):
        d = self.to_dict()
        return d["header"]["report"]["members"][d["member_index"]]

    def metadata(self):
        d = self.to_dict()
        h, member = d["header"], self.member()
        return dict(anchor_key_sha256=self.key, context_key_sha256=d["context_key_sha256"],
            header_request_sha256=digest(d["header_request"]), header_sha256=digest(h),
            parent_sha256=digest(d["parent"]),
            namespace_id=h["namespace_id"], source_fingerprint=h["source_fingerprint"],
            environment_kind=h["environment_kind"], workspace_revision=h["workspace_revision"],
            artifact_id=h["artifact_id"], manifest_sha256=h["manifest_sha256"],
            content_sha256=h["content_sha256"], collection_plan_sha256=h["collection_plan_sha256"],
            task_spec_sha256=h["task_spec_sha256"], member_index=d["member_index"],
            member_sha256=digest(member), native_selector=member["plane_metadata"]["selector"],
            storage=member["storage"])


@dataclass(frozen=True)
class MemberReadTicket:
    data_json: str

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def key(self):
        return sha256(self.data_json.encode()).hexdigest()


@dataclass(frozen=True)
class CompleteMemberBytes:
    anchor: MemberAssemblyAnchor
    data: bytes

    def validated(self):
        check(type(self.anchor) is MemberAssemblyAnchor and type(self.data) is bytes,
            "Нужно полное неизменённое доказательство байтов.")
        anchor = self.anchor.validated()
        storage = anchor.member()["storage"]
        check(len(self.data) == storage["size_bytes"]
            and sha256(self.data).hexdigest() == storage["sha256"],
            "Полные байты не совпали с независимым исходным SHA256.",
            code="UI_MEMBER_ASSEMBLY_HASH_MISMATCH")
        return self

    def metadata(self):
        self.validated()
        return dict(schema_version="ui-complete-member-bytes/1",
            **self.anchor.metadata(), byte_count=len(self.data),
            sha256=sha256(self.data).hexdigest(), **_PROOF_FLAGS)


class NativeMemberAssembly:
    """One disposable assembly. No retries, rebinding, partial export or IO."""
    def __init__(self, *, monotonic):
        self._lock = RLock()
        check(callable(monotonic), "Нужен явно переданный монотонный таймер.",
            code="UI_MEMBER_ASSEMBLY_CLOCK_REQUIRED", status=400)
        self._clock = monotonic
        self._anchor = None
        self._anchor_key = None
        self._metadata_json = None
        self._limits = None
        self._buffer = bytearray()
        self._hasher = sha256()
        self._pending = None
        self._pending_json = None
        self._start = self._last = None
        self._elapsed = 0
        self._issued_requests = self._reserved_server_bytes = self._received_total = 0
        self._was_complete = False
        self.phase, self.reason_code = "NOT_PROVIDED", "ORIGINALS_NOT_PROVIDED"

    @classmethod
    def capture(cls, *, header_request, header, parent, member_index,
                context_key_sha256, limits, monotonic):
        value = cls(monotonic=monotonic)
        value._anchor = MemberAssemblyAnchor.capture(
            header_request=header_request, header=header, parent=parent,
            member_index=member_index, context_key_sha256=context_key_sha256, limits=limits)
        value._anchor_key = value._anchor.key
        value._metadata_json = canonical(value._anchor.metadata())
        value._limits = limits.validated()
        value.phase, value.reason_code = "PARTIAL", None
        now = value._clock_value()
        value._start = value._last = now
        return value

    @property
    def anchor(self):
        return self._anchor

    @serialized
    def status(self):
        return dict(phase=self.phase, reason_code=self.reason_code,
            current_scope=self.phase in _ACTIVE or self.phase == "COMPLETE",
            current_received_bytes=len(self._buffer),
            historical_received_bytes=self._received_total,
            issued_requests=self._issued_requests,
            reserved_server_full_member_read_bytes=self._reserved_server_bytes,
            accounting_basis="PLANNED_FULL_MEMBER_SIZE_PER_ISSUED_REQUEST_NOT_OBSERVED_IO",
            elapsed_seconds=self._elapsed, complete_member_previously_verified=self._was_complete,
            pending_ticket_key=None if self._pending is None else self._pending.key,
            anchor_metadata=None if self._metadata_json is None else json.loads(self._metadata_json))

    def _clear(self, phase, code):
        self._buffer.clear()
        self._hasher = sha256()
        self._pending = self._pending_json = None
        self.phase, self.reason_code = phase, code

    def _error(self, code, message, *, phase="ERROR", status=409):
        self._clear(phase, code)
        raise ContractError(code, message, status=status)

    def _clock_value(self):
        try:
            value = self._clock()
            check(type(value) in (int, float) and math.isfinite(value),
                "Монотонное время не подтверждено.")
            return value
        except Exception:
            self._error("UI_MEMBER_ASSEMBLY_CLOCK_INVALID",
                "Сборка остановлена: монотонное время не подтверждено.")

    def _tick(self):
        now = self._clock_value()
        if now < self._last:
            self._error("UI_MEMBER_ASSEMBLY_CLOCK_REGRESSED",
                "Сборка остановлена: монотонный таймер пошёл назад.")
        self._last = now
        self._elapsed = now - self._start
        if self._elapsed >= self._limits.max_elapsed_seconds:
            self._error("UI_MEMBER_ASSEMBLY_TIMEOUT", "Явный предел времени исчерпан.")

    def _guard(self, context_key_sha256):
        if self.phase not in _ACTIVE:
            raise ContractError("UI_MEMBER_ASSEMBLY_NOT_ACTIVE",
                "Сборка не активна; повторного запуска или выдачи байтов нет.", status=409)
        try:
            check(type(self._anchor) is MemberAssemblyAnchor, "Нужна полная привязка.")
            # Full typed originals were validated once at capture. Exact immutable
            # bytes/digest are checked on every operation; never normalize/rebase.
            anchor = self._anchor
            check(type(anchor.data_json) is str and anchor.key == self._anchor_key
                and canonical(self._limits.to_dict()) == canonical(anchor.to_dict()["limits"]),
                "Привязка или явные пределы заменены.")
        except Exception:
            self._error("UI_MEMBER_ASSEMBLY_ORIGINALS_CHANGED",
                "Исходная привязка изменена; вся сборка отброшена.",
                phase="INVALIDATED_SCOPE")
        if not sha(context_key_sha256) or context_key_sha256 != anchor.to_dict()["context_key_sha256"]:
            self._error("UI_MEMBER_ASSEMBLY_CONTEXT_CHANGED",
                "Контекст изменился; вся незавершённая сборка отброшена.",
                phase="INVALIDATED_SCOPE")
        self._tick()
        if self.phase not in _ACTIVE:
            raise ContractError("UI_MEMBER_ASSEMBLY_NOT_ACTIVE",
                "Сборка отменена или отозвана во время проверки.", status=409)

    @serialized
    def check_context(self, *, context_key_sha256):
        self._guard(context_key_sha256)
        return self.status()

    @serialized
    def begin_request(self, *, byte_offset, byte_count, context_key_sha256):
        self._guard(context_key_sha256)
        if self._pending is not None:
            self._error("UI_MEMBER_ASSEMBLY_REQUEST_PENDING",
                "Одна заявка уже ожидает ответа; параллельных заявок нет.")
        size = self._anchor.member()["storage"]["size_bytes"]
        if (type(byte_offset) is not int or type(byte_count) is not int
                or byte_offset != len(self._buffer) or not 1 <= byte_count <= self._limits.max_chunk_bytes
                or byte_offset + byte_count > size):
            self._error("UI_MEMBER_ASSEMBLY_RANGE_INVALID",
                "Нужен следующий непрерывный диапазон без пропусков, повторов и округления.",
                status=416)
        if (self._issued_requests + 1 > self._limits.max_requests
                or self._reserved_server_bytes + size > self._limits.max_server_full_member_read_bytes):
            self._error("UI_MEMBER_ASSEMBLY_REQUEST_BUDGET",
                "Предел запросов или повторного чтения полного участника исчерпан.", status=413)
        self._issued_requests += 1
        self._reserved_server_bytes += size
        text = canonical(dict(schema_version="ui-member-read-ticket/1",
            ordinal=self._issued_requests, metadata=json.loads(self._metadata_json),
            byte_offset=byte_offset, byte_count=byte_count))
        self._pending = MemberReadTicket(text)
        self._pending_json = text
        self.phase = "READ_PENDING"
        return self._pending

    def _ticket(self, ticket):
        if (type(ticket) is not MemberReadTicket or ticket is not self._pending
                or ticket.data_json != self._pending_json):
            self._error("UI_MEMBER_ASSEMBLY_TICKET_INVALID",
                "Чужой, изменённый или поздний билет; вся сборка отброшена.")
        return json.loads(self._pending_json)

    @serialized
    def receive(self, ticket, data, *, context_key_sha256):
        self._guard(context_key_sha256)
        issued = self._ticket(ticket)
        if type(data) is not bytes or len(data) != issued["byte_count"]:
            self._error("UI_MEMBER_ASSEMBLY_CHUNK_INVALID",
                "Нужны точные bytes указанной длины; пустота или усечение не принимаются.")
        if issued["byte_offset"] != len(self._buffer):
            self._error("UI_MEMBER_ASSEMBLY_RANGE_INVALID", "Непрерывность сборки нарушена.")
        self._buffer.extend(data)
        self._hasher.update(data)
        self._received_total += len(data)
        self._pending = self._pending_json = None
        self.phase = "PARTIAL"
        self._tick()
        return self.status()

    @serialized
    def finish(self, *, context_key_sha256):
        self._guard(context_key_sha256)
        storage = self._anchor.member()["storage"]
        if self._pending is not None or len(self._buffer) != storage["size_bytes"]:
            self._error("UI_MEMBER_ASSEMBLY_INCOMPLETE",
                "Полный участник не собран; частичные байты не выдаются.")
        if self._hasher.hexdigest() != storage["sha256"]:
            self._error("UI_MEMBER_ASSEMBLY_HASH_MISMATCH",
                "Итоговый SHA256 не совпал с независимым исходным SHA256.")
        data = bytes(self._buffer)
        self._tick()
        result = CompleteMemberBytes(self._anchor, data).validated()
        self._guard(context_key_sha256)
        self._was_complete = True
        self._clear("COMPLETE", None)
        return result

    @serialized
    def fail_request(self, ticket, *, context_key_sha256, reason_code):
        self._guard(context_key_sha256)
        self._ticket(ticket)
        if (type(reason_code) is not str or not 1 <= len(reason_code) <= 256
                or not reason_code.isascii()):
            self._error("UI_MEMBER_ASSEMBLY_REASON_INVALID", "Нужна явная причина ошибки чтения.")
        self._error("UI_MEMBER_ASSEMBLY_REMOTE_ERROR",
            "Чтение не завершено; весь накопленный участник отброшен: " + reason_code)

    @serialized
    def cancel(self):
        self._clear("CANCELLED", "UI_MEMBER_ASSEMBLY_CANCELLED")
        return self.status()

    @serialized
    def invalidate_scope(self):
        self._clear("INVALIDATED_SCOPE", "UI_MEMBER_ASSEMBLY_SCOPE_INVALIDATED")
        return self.status()

    @serialized
    def retire(self):
        self._clear("HISTORICAL", "UI_MEMBER_ASSEMBLY_RETIRED")
        return self.status()
