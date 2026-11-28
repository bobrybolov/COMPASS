"""Typed compass.api/1 loopback client; no automatic mutation retries.

HTTP calls are synchronous building blocks for the existing UI threadpool.
No scientific backend/worker or Qt dependency is imported by this module.
"""
from __future__ import annotations
from dataclasses import dataclass
from collections import OrderedDict
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import stat
from threading import RLock
from urllib.parse import urlsplit
from uuid import uuid4

from compass_czi63x.contracts import ENVIRONMENTS, canonical, closed, validate_command
from compass_czi63x.sources import parse_json
from compass_czi63x.error_contract import ErrorRecord
from compass_czi63x.records import EventRecord, sha
from compass_czi63x.workspace_identity import WorkspaceIdentityView, HEADER as WORKSPACE_HEADER


class ClientError(RuntimeError):
    def __init__(self, code, message_ru, *, status=None, current_snapshot=None, command_id=None,
                 backend_error: ErrorRecord | None = None):
        if backend_error is not None and not isinstance(backend_error, ErrorRecord):
            raise TypeError("backend_error must use the shared ErrorRecord")
        self.code, self.message_ru, self.status = code, message_ru, status
        self.current_snapshot, self.command_id = current_snapshot, command_id
        self.backend_error = backend_error
        super().__init__(f"{code}: {message_ru}")

    @classmethod
    def from_envelope(cls, value, *, status, command_id=None):
        try:
            closed(value, {"schema_version", "error"}, {"current_snapshot"})
            if value["schema_version"] != "error-envelope/1":
                raise ValueError("Unsupported error envelope")
            record = ErrorRecord.from_dict(value["error"])
            data = record.to_dict()
            current = value.get("current_snapshot")
            snapshot = Snapshot.parse(current) if current is not None else None
            return cls(data["code"], data["message_ru"], status=status,
                       command_id=command_id, current_snapshot=snapshot, backend_error=record)
        except (ValueError, TypeError, KeyError, RecursionError, ClientError):
            return cls("UI_INVALID_ERROR_RESPONSE",
                       "Контекст ошибки API повреждён или не поддерживается.",
                       status=status, command_id=command_id)


@dataclass(frozen=True)
class Snapshot:
    resource_id: str
    revision: str
    environment_kind: str
    state: str
    data_json: str
    blockers_json: str

    @property
    def data(self):
        return json.loads(self.data_json)

    @property
    def blockers(self):
        return json.loads(self.blockers_json)

    @classmethod
    def parse(cls, value):
        try:
            closed(value, {"schema_version", "resource_id", "revision", "environment_kind",
                           "state", "data", "blockers"})
            if value["schema_version"] != "snapshot/1":
                raise ClientError("UI_UNSUPPORTED_SCHEMA", "Неподдерживаемый snapshot.")
            if (value["environment_kind"] not in ENVIRONMENTS or
                    not all(isinstance(value[k], str) and value[k]
                            for k in ("resource_id", "revision", "state")) or
                    not isinstance(value["data"], dict) or not isinstance(value["blockers"], list)):
                raise ValueError("snapshot fields")
            return cls(value["resource_id"], value["revision"], value["environment_kind"],
                       value["state"], canonical(value["data"]), canonical(value["blockers"]))
        except ClientError:
            raise
        except (ValueError, TypeError, KeyError) as exc:
            raise ClientError("UI_INVALID_RESPONSE", "Некорректный snapshot.") from exc


@dataclass(frozen=True)
class Command:
    command_id: str
    expected_revision: str
    environment_kind: str
    payload_json: str

    @classmethod
    def create(cls, payload, *, expected_revision, environment_kind, command_id=None):
        value = {"command_id": command_id if command_id is not None else str(uuid4()), "expected_revision": expected_revision,
                 "environment_kind": environment_kind, "payload": payload}
        validate_command(value)
        result = cls(value["command_id"], expected_revision, environment_kind, canonical(payload))
        if len(result.to_bytes()) > 65536:
            raise ClientError("UI_COMMAND_TOO_LARGE", "Команда превышает 64 KiB.",
                              command_id=result.command_id)
        return result

    def to_bytes(self):
        return canonical({"command_id": self.command_id, "expected_revision": self.expected_revision,
                          "environment_kind": self.environment_kind,
                          "payload": json.loads(self.payload_json)}).encode()


@dataclass(frozen=True)
class AdministrativeReceipt:
    command_id: str
    new_revision: str
    environment_kind: str
    body_json: str
    http_status: int = 200

    @property
    def body(self):
        return json.loads(self.body_json)


class FoundationClient:
    def __init__(self, port: int, token_file: Path, *, host="127.0.0.1", timeout=5,
                 snapshot_cache_bytes=8 * 1024 * 1024, snapshot_cache_entries=128,
                 pending_directory=None):
        if host != "127.0.0.1" or type(port) is not int or not 1 <= port <= 65535:
            raise ClientError("UI_INVALID_ENDPOINT", "Нужен фактический loopback port.")
        if type(timeout) not in (int, float) or not 0 < timeout <= 30:
            raise ClientError("UI_INVALID_TIMEOUT", "Нужен ограниченный request timeout.")
        if (type(snapshot_cache_bytes) is not int or not 0 <= snapshot_cache_bytes <= 64 * 1024 * 1024
                or type(snapshot_cache_entries) is not int or not 0 <= snapshot_cache_entries <= 4096):
            raise ClientError("UI_INVALID_CACHE_BUDGET", "Нужны ограниченные byte/entry budgets кэша.")
        path = Path(token_file)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "r", encoding="ascii") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                        or info.st_uid != os.geteuid() or info.st_size > 4096):
                    raise ValueError("token permissions")
                token = stream.read(4097).strip()
            if not token.isascii() or not 32 <= len(token) <= 4096:
                raise ValueError("token format")
        except (OSError, ValueError, UnicodeError) as exc:
            raise ClientError("UI_AUTH_FILE_INVALID", "Local token недоступен или не имеет mode0600.") from exc
        self._host, self._port, self._token, self._timeout = host, port, token, timeout
        self.pending_directory = (Path(pending_directory) if pending_directory is not None else
                                  Path.home() / ".local/state/compass-czi63x/ui-pending")
        self._byte_origin = None  # One original record + original token reference, MEMORY ONLY.
        self._cache = OrderedDict()
        self._cache_sizes = {}
        self._cache_bytes = 0
        self._cache_byte_limit = snapshot_cache_bytes
        self._cache_entry_limit = snapshot_cache_entries
        self._cache_generation = 0
        self._lock = RLock()

    def connection_endpoint(self):
        """Configured local address only, with no secret or workspace identity claim."""
        return dict(host=self._host, port=self._port)

    def byte_submission_recipient(self):
        """Transport address only; never evidence of stable server workspace identity."""
        return dict(host=self._host, port=self._port, method="POST", path="/v1/jobs")

    def remember_byte_origin(self, record):
        """Confirm only this original live auth context; never persist authentication material."""
        if record.workspace_revision is None:
            raise ClientError("UI_UNGUARDED_BYTE_ORIGIN", "Исходный запрос не содержит workspace guard.")
        self._byte_origin = (record.record_json, self._token)

    def confirms_byte_origin(self, record):
        return (self._byte_origin is not None
                and self._byte_origin[0] == record.record_json
                and self._byte_origin[1] is self._token
                and self.byte_submission_recipient() == record.data["recipient"])

    def forget_byte_origin(self, record):
        if self._byte_origin is not None and self._byte_origin[0] == record.record_json:
            self._byte_origin = None

    def workspace_identity(self, *, namespace_id, source_fingerprint, environment_kind):
        """Authenticated fresh read; local recipient binding, never freshness/science proof."""
        _, value = self._request("GET", "/v1/platform/workspace")
        try:
            identity = WorkspaceIdentityView.from_snapshot(value)
            data = identity.to_dict()
            if (data["namespace_id"] != namespace_id
                    or data["source_fingerprint"] != source_fingerprint
                    or data["environment_kind"] != environment_kind):
                raise ValueError("workspace source context differs")
            return identity
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_WORKSPACE_IDENTITY",
                              "Серверное хранилище и исходный контекст не подтверждены.") from error

    def clear_snapshot_cache(self):
        """Invalidate derived snapshots and in-flight reads; never retry a command."""
        with self._lock:
            self._cache.clear()
            self._cache_sizes.clear()
            self._cache_bytes = 0
            self._cache_generation += 1

    def snapshot_cache_info(self):
        """Serialized UTF-8 bytes, not a claim about exact process RSS or artifact cache."""
        with self._lock:
            return {"entries": len(self._cache), "serialized_bytes": self._cache_bytes,
                    "byte_limit": self._cache_byte_limit, "entry_limit": self._cache_entry_limit,
                    "generation": self._cache_generation}

    def _retain_snapshot(self, path, snapshot, size):
        # Called under _lock. Drop the prior value even when its replacement cannot fit.
        if path in self._cache:
            self._cache.pop(path)
            self._cache_bytes -= self._cache_sizes.pop(path)
        if not self._cache_entry_limit or size > self._cache_byte_limit:
            return
        while self._cache and (len(self._cache) >= self._cache_entry_limit
                               or self._cache_bytes + size > self._cache_byte_limit):
            oldest, _ = self._cache.popitem(last=False)
            self._cache_bytes -= self._cache_sizes.pop(oldest)
        self._cache[path] = snapshot
        self._cache_sizes[path] = size
        self._cache_bytes += size

    def _new_connection(self):
        return HTTPConnection(self._host, self._port, timeout=self._timeout)

    def _response_byte_capacity(self):
        # Legacy/default clients retain the exact 2MiB cap. A typed readonly
        # native-member adapter may override within the explicit hard ceiling.
        return 2 * 1024 * 1024

    def _request(self, method, path, *, body=None, etag=None, command_id=None,
                 accepted_job_create=False, workspace_revision=None, require_snapshot_etag=False):
        url = urlsplit(path)
        if url.scheme or url.netloc or url.fragment or not path.startswith("/v1/"):
            raise ClientError("UI_INVALID_ROUTE", "Нужен относительный /v1 route.")
        report_get = (method == "GET" and not url.query
                      and url.path.startswith("/v1/artifacts/") and url.path.endswith("/report")
                      and len(url.path.split("/")) == 5 and bool(url.path.split("/")[3]))
        if workspace_revision is not None and (
                (method not in {"POST", "PATCH"} and not report_get) or not sha(workspace_revision)):
            raise ClientError("UI_INVALID_WORKSPACE_GUARD", "Нужна точная исходная workspace revision.")
        headers = {"Authorization": "Bearer " + self._token}
        if workspace_revision is not None:
            headers[WORKSPACE_HEADER] = workspace_revision
        if body is not None:
            headers["Content-Type"] = "application/json"
        if etag is not None:
            headers["If-None-Match"] = '"' + etag + '"'
        response_capacity = self._response_byte_capacity()
        if type(response_capacity) is not int or not 1 <= response_capacity <= 4 * 1024 * 1024:
            raise ClientError("UI_RESPONSE_CAPACITY_INVALID", "Нужен явный ограниченный размер ответа.")
        connection = self._new_connection()
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            if response.getheader("X-Compass-Schema") != "compass.api/1":
                raise ClientError("UI_UNSUPPORTED_SCHEMA", "Ответ не принадлежит compass.api/1.")
            raw = response.read(response_capacity + 1)
            if len(raw) > response_capacity:
                raise ClientError("UI_RESPONSE_TOO_LARGE", "Ответ превысил ограниченный размер.")
            if response.status == 304:
                if require_snapshot_etag and (etag is None or response.getheader("ETag") != '"' + etag + '"'):
                    raise ClientError("UI_INVALID_SNAPSHOT_ETAG", "304 не содержит точный исходный ETag.")
                return 304, None
            try:
                value = parse_json(raw, "foundation response")
            except ValueError as exc:
                raise ClientError("UI_INVALID_RESPONSE", "Некорректный JSON ответа.") from exc
            if response.status >= 400:
                raise ClientError.from_envelope(
                    value, status=response.status, command_id=command_id)
            if response.status != 200 and not (
                    accepted_job_create and method == "POST" and path == "/v1/jobs"
                    and command_id is not None and body is not None and response.status == 202):
                raise ClientError("UI_UNSUPPORTED_HTTP_STATUS", "Неподдерживаемый HTTP status.",
                                  status=response.status, command_id=command_id)
            if require_snapshot_etag:
                snapshot = Snapshot.parse(value)
                if not sha(snapshot.revision) or response.getheader("ETag") != '"' + snapshot.revision + '"':
                    raise ClientError("UI_INVALID_SNAPSHOT_ETAG", "ETag не совпал с ревизией полного snapshot.")
            return response.status, value
        except (OSError, HTTPException) as exc:
            # Retain command_id for explicit reconciliation; never issue a new POST here.
            raise ClientError("UI_CONNECTION_ERROR", "Связь с локальным API прервана.",
                              command_id=command_id) from exc
        finally:
            connection.close()

    def snapshot(self, path, *, force=False):
        with self._lock:
            previous = self._cache.get(path)
            generation = self._cache_generation
            if previous is not None:
                self._cache.move_to_end(path)
        _, value = self._request("GET", path, etag=previous.revision if previous and not force else None)
        result = Snapshot.parse(value) if value is not None else previous
        with self._lock:
            if generation != self._cache_generation:
                raise ClientError("UI_CACHE_INVALIDATED",
                                  "Контекст чтения сброшен; запросите новый snapshot.")
            if value is None:
                if previous is None or force:
                    raise ClientError("UI_INVALID_RESPONSE", "304 без подтверждённого snapshot.")
                return previous
            size = len(path.encode("utf-8")) + len(canonical(value).encode("utf-8"))
            self._retain_snapshot(path, result, size)
        return result


    def read_native_plane_report(self, artifact_id, *, workspace_revision, previous=None):
        """Explicit guarded committed-report GET; exact previous only, no cache/retry/job."""
        from urllib.parse import quote
        from compass_czi63x.contracts import identifier
        if not identifier(artifact_id):
            raise ClientError("UI_INVALID_NATIVE_PLANE_REPORT", "Нужен исходный ID артефакта.")
        if not sha(workspace_revision):
            raise ClientError("UI_INVALID_WORKSPACE_GUARD", "Нужна исходная workspace revision.")
        resource = "artifact-report/" + artifact_id
        try:
            if previous is not None and (not isinstance(previous, Snapshot)
                    or previous.resource_id != resource or previous.state != "READY"
                    or previous.blockers):
                raise ValueError("Original snapshot absent or foreign")
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_NATIVE_PLANE_PREVIOUS",
                              "Прежний snapshot не связан с исходным артефактом.") from error
        with self._lock:
            generation = self._cache_generation
        _, value = self._request("GET", "/v1/artifacts/" + quote(artifact_id, safe="") + "/report",
            etag=previous.revision if previous is not None else None,
            workspace_revision=workspace_revision)
        with self._lock:
            if generation != self._cache_generation:
                raise ClientError("UI_CACHE_INVALIDATED", "Контекст чтения сброшен.")
        if value is None:
            if previous is None:
                raise ClientError("UI_INVALID_RESPONSE", "304 без исходного snapshot.")
            return previous
        return Snapshot.parse(value)


    def read_native_metadata_scalars(self, artifact_id, request):
        """One explicit metadata READ-RPC; no Command, cache, job or retry."""
        from urllib.parse import quote
        from compass_czi63x.contracts import identifier
        from compass_czi63x.metadata_scalar_view import NativeScalarRequest
        if not identifier(artifact_id) or not isinstance(request, NativeScalarRequest):
            raise ClientError("UI_INVALID_SCALAR_REQUEST", "Нужны exact artifact ID и typed scalar request.")
        request = NativeScalarRequest.from_dict(request.to_dict())
        _, value = self._request("POST", "/v1/artifacts/" + quote(artifact_id, safe="") + "/metadata-scalars",
                                 body=request.data_json.encode("utf-8"))
        return Snapshot.parse(value)


    def read_native_index_census(self, artifact_id, request):
        """One explicit saved-index READ-RPC; no Command, job, cache or retry."""
        from urllib.parse import quote
        from compass_czi63x.contracts import identifier
        from compass_czi63x.native_index_census_view import NativeIndexCensusRequest
        if not identifier(artifact_id) or not isinstance(request, NativeIndexCensusRequest):
            raise ClientError("UI_INVALID_CENSUS_REQUEST", "Нужны exact artifact ID и typed census request.")
        request = NativeIndexCensusRequest.from_dict(request.to_dict())
        _, value = self._request("POST", "/v1/artifacts/" + quote(artifact_id, safe="") + "/metadata-index-census",
                                 body=request.data_json.encode("utf-8"))
        return Snapshot.parse(value)

    def read_native_channel_xml(self, artifact_id, request):
        """One explicit saved raw-channel READ-RPC; no Command, job, cache or retry."""
        from urllib.parse import quote
        from compass_czi63x.contracts import identifier
        from compass_czi63x.native_channel_xml_view import NativeChannelXmlRequest
        if not identifier(artifact_id) or not isinstance(request, NativeChannelXmlRequest):
            raise ClientError("UI_INVALID_CHANNEL_XML_REQUEST", "Нужны exact artifact ID и typed raw-channel request.")
        request = NativeChannelXmlRequest.from_dict(request.to_dict())
        _, value = self._request("POST", "/v1/artifacts/" + quote(artifact_id, safe="") + "/channel-xml-inventory",
                                 body=request.data_json.encode("utf-8"))
        return Snapshot.parse(value)

    def read_native_subblock_fields(self, artifact_id, request):
        """One explicit bounded saved-report READ-RPC; never a Command."""
        from urllib.parse import quote
        from compass_czi63x.contracts import identifier
        from compass_czi63x.native_subblock_fields_view import NativeSubblockFieldsRequest
        if not identifier(artifact_id) or not isinstance(request, NativeSubblockFieldsRequest):
            raise ClientError("UI_INVALID_SUBBLOCK_REQUEST", "Нужны exact artifact и typed subblock request.")
        request=NativeSubblockFieldsRequest.from_dict(request.to_dict())
        _, value=self._request("POST", "/v1/artifacts/"+quote(artifact_id,safe="")+"/subblock-fields",
                              body=request.data_json.encode("utf-8"))
        return Snapshot.parse(value)

    def read_native_metadata_context(self, artifact_id, request):
        """One explicit saved-report raw-context READ-RPC; no Command/cache/retry."""
        from urllib.parse import quote
        from compass_czi63x.contracts import identifier
        from compass_czi63x.native_context_xml_view import NativeContextXmlRequest
        if not identifier(artifact_id) or not isinstance(request, NativeContextXmlRequest):
            raise ClientError("UI_INVALID_CONTEXT_XML_REQUEST", "Нужны exact artifact ID и typed raw context request.")
        request=NativeContextXmlRequest.from_dict(request.to_dict())
        _, value=self._request("POST", "/v1/artifacts/"+quote(artifact_id,safe="")+"/metadata-context",
                              body=request.data_json.encode("utf-8"))
        return Snapshot.parse(value)

    def platform(self):
        _, result = self._request("GET", "/v1/platform")
        if result.get("schema_version") != "platform/1":
            raise ClientError("UI_UNSUPPORTED_SCHEMA", "Неподдерживаемый platform contract.")
        return result

    def submit(self, method, path, command: Command, *, workspace_revision=None):
        if method not in {"POST", "PATCH"}:
            raise ClientError("UI_INVALID_METHOD", "Неизвестная команда.")
        if not isinstance(command, Command):
            raise ClientError("UI_INVALID_COMMAND", "Требуется typed immutable Command.")
        status, result = self._request(
            method, path, body=command.to_bytes(), command_id=command.command_id,
            accepted_job_create=method == "POST" and path == "/v1/jobs",
            workspace_revision=workspace_revision)
        if (not isinstance(result, dict) or result.get("command_id") != command.command_id
                or result.get("accepted") is not True or not isinstance(result.get("new_revision"), str)
                or result.get("environment_kind") != command.environment_kind):
            raise ClientError("UI_INVALID_RESPONSE", "Некорректный receipt принятия команды.",
                              command_id=command.command_id)
        return AdministrativeReceipt(command.command_id, result["new_revision"],
                                     result["environment_kind"], canonical(result), status)

    def read_source_copy_lineage(self, original, *, prior=None):
        """Read-only accepted-command/copy-report lineage; never source IO or submission."""
        from .source_copy_lineage_presentation import read_source_copy_lineage
        return read_source_copy_lineage(self, original, prior=prior)

    def read_input_copy_location(self, original, *, prior=None):
        """Explicit original-bound stat-only query, no CZI byte access/import."""
        from .input_copy_location_presentation import read_copy_location
        return read_copy_location(self, original, prior=prior)

    def prepare_input_copy_job(self, attempt):
        """Metadata-only draft from independent selected plan; never submits."""
        from .input_copy_prepare_presentation import prepare_input_copy
        return prepare_input_copy(self, attempt)

    def input_copy_preflight(self, selection, *, prior=None):
        """Read-only capacity RPC over the exact independent selected plan set."""
        from .input_copy_presentation import read_preflight
        return read_preflight(self, selection, prior=prior)

    def prepare_native_plane_job(self, attempt):
        """One metadata-only RPC bound to independent original source/workspace; never submit."""
        from .native_plane_queue_presentation import NativePlanePreparationAttempt, PreparedNativePlanePresentation
        if not isinstance(attempt, NativePlanePreparationAttempt):
            raise ClientError("UI_INVALID_NATIVE_PLANE_PREPARATION", "Исходный запрос подготовки не предоставлен.")
        attempt = attempt.validated()
        c = attempt.context
        generation = self.snapshot_cache_info()["generation"]
        identity = dict(namespace_id=c.profile.project_id, source_fingerprint=c.profile.source_fingerprint,
                        environment_kind=c.environment_kind)
        before = self.workspace_identity(**identity)
        if before.revision != c.workspace.revision:
            raise ClientError("UI_NATIVE_PLANE_WORKSPACE_CHANGED", "Рабочее пространство изменилось; исходный запрос отозван.")
        if self.snapshot_cache_info()["generation"] != generation:
            raise ClientError("UI_CACHE_INVALIDATED", "Контекст подготовки сброшен.")
        _, value = self._request("POST", attempt.path,
            body=canonical(attempt.request.to_dict()).encode(), workspace_revision=c.workspace.revision)
        result = PreparedNativePlanePresentation.parse(value, attempt=attempt)
        after = self.workspace_identity(**identity)
        if after.revision != c.workspace.revision:
            raise ClientError("UI_NATIVE_PLANE_WORKSPACE_CHANGED", "Рабочее пространство изменилось во время подготовки.")
        if self.snapshot_cache_info()["generation"] != generation:
            raise ClientError("UI_CACHE_INVALIDATED", "Контекст подготовки сброшен.")
        return result

    def prepare_byte_job(self, attempt, *, workspace_revision=None):
        """Metadata-only API1.19 preparation, never an accepted command receipt."""
        from .byte_check_requests import BytePreparationAttempt, PreparedByteCheckView
        if not isinstance(attempt, BytePreparationAttempt):
            raise ClientError("UI_INVALID_BYTE_PREPARATION", "Требуется точный неизменяемый запрос подготовки.")
        _, value = self._request("POST", attempt.path, body=attempt.request_json.encode("utf-8"),
                                 workspace_revision=workspace_revision)
        return PreparedByteCheckView.parse(value, attempt)

    def event_batch(self, cursor):
        if type(cursor) is not int or cursor < 0:
            raise ClientError("UI_INVALID_CURSOR", "Некорректный event cursor.")
        _, value = self._request("GET", f"/v1/events?from_seq={cursor}")
        return value


@dataclass(frozen=True)
class ReplayUpdate:
    events_json: tuple[str, ...]
    cursor: int
    snapshot: Snapshot | None
    snapshot_recovered: bool

    @property
    def events(self):
        return tuple(json.loads(x) for x in self.events_json)


class EventReplay:
    """One shared replay cursor; widgets do not implement their own event engine."""
    def __init__(self, cursor=0):
        if type(cursor) is not int or cursor < 0:
            raise ClientError("UI_INVALID_CURSOR", "Некорректный event cursor.")
        self.cursor = cursor
        self._seen = set()

    def poll(self, client: FoundationClient):
        value = client.event_batch(self.cursor)
        if (not isinstance(value, dict) or value.get("schema_version") != "event-batch/1"
                or type(value.get("last_seq")) is not int or value["last_seq"] < 0
                or (value["last_seq"] < self.cursor and value.get("snapshot_required") is not True)
                or type(value.get("snapshot_required")) is not bool
                or not isinstance(value.get("events"), list)):
            raise ClientError("UI_INVALID_EVENTS", "Неподдерживаемый replay envelope.")
        accepted, seen, previous = [], (set() if value["snapshot_required"] else set(self._seen)), self.cursor
        for event in value["events"]:
            if (not isinstance(event, dict) or event.get("schema_version") != "event/1"
                    or type(event.get("seq")) is not int or event["seq"] < 1
                    or not isinstance(event.get("event_id"), str)
                    or event.get("environment_kind") not in ENVIRONMENTS):
                raise ClientError("UI_INVALID_EVENTS", "Некорректное событие.")
            try:
                event = EventRecord.from_dict(event).to_dict()
            except (ValueError, TypeError, KeyError) as exc:
                raise ClientError("UI_INVALID_EVENTS", "Некорректный полный event contract.") from exc
            seq, identity = event["seq"], event["event_id"]
            if seq <= self.cursor or identity in seen:
                continue
            if seq <= previous or seq > value["last_seq"]:
                raise ClientError("UI_INVALID_EVENTS", "Некорректный порядок событий.")
            accepted.append(canonical(event))
            seen.add(identity)
            previous = seq
        recovery = value["snapshot_required"]
        if not recovery and value["last_seq"] != previous:
            raise ClientError("UI_INVALID_EVENTS", "Cursor продвинут без подтверждённых событий.")
        # Refresh authoritative state before committing cursor; network failure leaves replay retryable.
        snapshot = client.snapshot("/v1/registry", force=True) if accepted or recovery else None
        self.cursor = value["last_seq"]
        # Older duplicate sequence numbers remain rejected by cursor even after bounded ID retention.
        self._seen = seen if len(seen) <= 4096 else {json.loads(x)["event_id"] for x in accepted}
        return ReplayUpdate(tuple(accepted), self.cursor, snapshot, recovery)


@dataclass(frozen=True)
class SourceProfileHTTPReader:
    client: FoundationClient
    root: Path
    expected_fingerprint: str
    expected_project_id: str

    def __call__(self):
        from compass_czi63x_ui.source_profile import SourceProfileView
        snapshot = self.client.snapshot("/v1/profiles/source")
        if snapshot.environment_kind != "DOCUMENT_ONLY":
            raise ClientError("UI_INVALID_SOURCE_SCOPE", "Профиль источников требует DOCUMENT_ONLY.")
        return SourceProfileView.from_dto(
            snapshot.data, root=self.root, expected_fingerprint=self.expected_fingerprint,
            expected_project_id=self.expected_project_id)
