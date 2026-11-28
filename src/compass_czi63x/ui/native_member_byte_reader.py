"""One explicit persisted member chunk; independent originals, no fetch loop."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote
import base64
import math
import socket
import time
from http.client import HTTPConnection, HTTPResponse
from threading import Lock, Timer

from compass_czi63x.contracts import canonical, require, ContractError
from compass_czi63x.native_collection_byte_chunk import (
    NativeCollectionByteChunkRequest, NativeCollectionByteChunkView)
from compass_czi63x.sources import load_profile
from .foundation_client import Snapshot, ClientError, FoundationClient
from .native_collection_client import (
    CollectionHeaderReadResult, CollectionHeaderPresentation, checked_snapshot, endpoint, _Session)


def wire(value):
    return dict(schema_version="snapshot/1", resource_id=value.resource_id,
        revision=value.revision, environment_kind=value.environment_kind,
        state=value.state, data=value.data, blockers=list(value.blockers))


def error(code, message, status=409):
    raise ClientError(code, message, status=status)


def originals(value):
    require(type(value) is CollectionHeaderReadResult, "Independent header read required.")
    p=value.presentation
    rebuilt=CollectionHeaderPresentation.parse(original=p.original,parent=p.parent,job=p.job,
        request=p.request,snapshot=p.snapshot)
    require(canonical(p.view.to_dict())==canonical(rebuilt.view.to_dict()),
        "Separately stored header view differs.",code="UI_BYTE_HEADER_VIEW_CHANGED",status=409)
    producer=checked_snapshot(value.producer_snapshot,"job-spec/"+p.job.to_dict()["id"],
        p.original.context.environment_kind)
    require(canonical(producer.data)==canonical(p.job.to_dict())
        and type(value.endpoint) is tuple and type(value.cache_generation) is int
        and value.cache_generation>=0,
        "Independent producer/connection differs.",code="UI_BYTE_ORIGINALS_CHANGED",status=409)
    require(len(canonical(wire(p.snapshot)).encode())<=p.request.to_dict()["max_output_bytes"],
        "Complete original header exceeds its bound.",code="UI_BYTE_HEADER_LIMIT",status=413)
    return dict(intent_key=p.original.key,plan=p.original.plan.to_dict(),
        header_request=p.request.to_dict(),header=wire(p.snapshot),stored_view=p.view.to_dict(),
        parent=p.parent.to_dict(),job=p.job.to_dict(),producer=wire(producer),
        profile=p.original.context.profile.to_dict(),
        workspace=p.original.context.workspace.to_dict(),
        endpoint=value.endpoint,cache_generation=value.cache_generation)


def transport_limits(*,max_transport_calls,per_call_seconds,max_elapsed_seconds):
    require(type(max_transport_calls) is int and 1<=max_transport_calls<=2**31-1,
        "Explicit bounded helper call budget required.",code="UI_BYTE_CALL_BUDGET",status=400)
    for value in (per_call_seconds,max_elapsed_seconds):
        try:valid=type(value) in (int,float) and math.isfinite(value) and value>0
        except OverflowError:valid=False
        require(valid,"Explicit finite time limits required.",code="UI_BYTE_TIME_LIMIT",status=400)
    require(per_call_seconds<=max_elapsed_seconds,"Per-call budget exceeds total.",
        code="UI_BYTE_TIME_LIMIT",status=400)
    return dict(max_transport_calls=max_transport_calls,per_call_seconds=per_call_seconds,
        max_elapsed_seconds=max_elapsed_seconds)


@dataclass(frozen=True)
class NativeMemberByteAttempt:
    original: CollectionHeaderReadResult
    request: NativeCollectionByteChunkRequest
    transport_json: str
    original_key: str

    @classmethod
    def capture(cls,*,original,member_index,byte_offset,byte_count,max_member_bytes,
                max_output_bytes,max_transport_calls,per_call_seconds,max_elapsed_seconds):
        facts=originals(original)
        request=NativeCollectionByteChunkRequest.from_dict(dict(
            schema_version="native-collection-byte-chunk-request/1",
            header_request=original.presentation.request.to_dict(),member_index=member_index,
            byte_offset=byte_offset,byte_count=byte_count,max_member_bytes=max_member_bytes,
            max_output_bytes=max_output_bytes))
        members=facts["stored_view"]["report"]["members"]
        require(member_index<len(members),"Member outside independent header.",code="UI_BYTE_RANGE_INVALID",status=416)
        size=members[member_index]["storage"]["size_bytes"]
        require(size<=max_member_bytes,"Full member exceeds explicit cap.",code="UI_BYTE_MEMBER_LIMIT",status=413)
        require(byte_offset+byte_count<=size,"Range outside independent member.",code="UI_BYTE_RANGE_INVALID",status=416)
        limits=transport_limits(max_transport_calls=max_transport_calls,
            per_call_seconds=per_call_seconds,max_elapsed_seconds=max_elapsed_seconds)
        return cls(original,request,canonical(limits),sha256(canonical(facts).encode()).hexdigest())

    @property
    def key(self):
        return sha256(canonical(dict(original=self.original_key,request=self.request.to_dict(),
            transport=self.transport_json)).encode()).hexdigest()

    def validated(self):
        import json
        options=self.request.to_dict();limits=json.loads(self.transport_json)
        rebuilt=type(self).capture(original=self.original,
            **{k:options[k] for k in ("member_index","byte_offset","byte_count",
                "max_member_bytes","max_output_bytes")},**limits)
        require(self.request.data_json==rebuilt.request.data_json
            and self.transport_json==rebuilt.transport_json and self.original_key==rebuilt.original_key,
            "Full immutable byte attempt changed.",code="UI_BYTE_ATTEMPT_CHANGED",status=409)
        return rebuilt


@dataclass(frozen=True)
class NativeMemberBytePresentation:
    snapshot: Snapshot
    attempt: NativeMemberByteAttempt
    view: NativeCollectionByteChunkView
    data: bytes

    @classmethod
    def parse(cls,snapshot,attempt):
        attempt=attempt.validated();o=attempt.request.to_dict()
        p=attempt.original.presentation
        resource="native-collection-byte-chunk/"+p.view.to_dict()["artifact_id"]+"/"+"/".join(
            str(o[k]) for k in ("member_index","byte_offset","byte_count"))
        checked_snapshot(snapshot,resource,p.original.context.environment_kind)
        require(len(canonical(wire(snapshot)).encode())<=o["max_output_bytes"],
            "WHOLE byte Snapshot exceeds explicit capacity.",
            code="UI_BYTE_SNAPSHOT_LIMIT",status=413)
        view=NativeCollectionByteChunkView.from_dict(snapshot.data,
            request=attempt.request,header=p.view)
        data=base64.b64decode(view.to_dict()["bytes_base64"].encode("ascii"),validate=True)
        return cls(snapshot,attempt,view,data)

    def validated(self):
        rebuilt=type(self).parse(self.snapshot,self.attempt)
        require(type(self.view) is NativeCollectionByteChunkView and type(self.data) is bytes
            and canonical(self.view.to_dict())==canonical(rebuilt.view.to_dict())
            and self.data==rebuilt.data,"Stored partial view/bytes differs.",
            code="UI_BYTE_STORED_VIEW_CHANGED",status=409)
        return rebuilt

    @property
    def integrity(self):
        return "PARTIAL_CLIENT_INTEGRITY_NOT_FULL_MEMBER"


@dataclass(frozen=True)
class NativeMemberByteReadResult:
    presentation: NativeMemberBytePresentation
    endpoint: tuple
    cache_generation: int
    transport_calls: int
    declared_server_full_member_read_bytes: int


class _DeadlineConnection(HTTPConnection):
    """One owned socket and timer; release also closes HTTP/1.0 response ownership."""
    def __init__(self, host, port, *, timeout, seconds):
        super().__init__(host, port, timeout=min(timeout, seconds))
        self._deadline = time.monotonic() + seconds
        self._gate = Lock()
        self._expired = False
        self._abort_socket = None
        self._owned_response = None
        self._timer = Timer(seconds, self._expire)
        self._timer.name = "compass-one-chunk-deadline"
        self._timer.daemon = False
        self.response_class = self._response
        self._timer.start()

    def _response(self, *args, **kwargs):
        response = HTTPResponse(*args, **kwargs)
        self._owned_response = response
        return response

    def _expire(self):
        with self._gate:
            self._expired = True
            sock, self._abort_socket = self._abort_socket, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            finally:
                sock.close()

    def connect(self):
        super().connect()
        with self._gate:
            late = self._expired or time.monotonic() >= self._deadline
            if not late:
                # A dup retains shutdown ownership when HTTPConnection auto-closes
                # its socket after handing an HTTP/1.0 body to HTTPResponse.
                self._abort_socket = self.sock.dup()
        if late:
            self._expire()
            super().close()
            raise TimeoutError("one chunk absolute deadline")

    def release(self):
        if time.monotonic() >= self._deadline:
            self._expire()
        self._timer.cancel()
        self._timer.join()
        try:
            if self._owned_response is not None:
                self._owned_response.close()
        finally:
            try:
                super().close()
            finally:
                with self._gate:
                    sock, self._abort_socket = self._abort_socket, None
                if sock is not None:
                    sock.close()
        return self._expired


class _ReadonlyDeadlineClient:
    """Reuse the unchanged authenticated Foundation request with private ownership."""
    def __init__(self, client, *, seconds, producer_path, payload_path):
        self._host, self._port = client._host, client._port
        self._token, self._timeout = client._token, client._timeout
        self._seconds = seconds
        self._producer_path, self._payload_path = producer_path, payload_path
        self._connection = None

    def _new_connection(self):
        if self._connection is not None:
            error("UI_BYTE_ONE_REQUEST_ONLY", "Повторный сетевой запрос запрещён.")
        self._connection = _DeadlineConnection(self._host, self._port,
            timeout=self._timeout, seconds=self._seconds)
        return self._connection

    def _response_byte_capacity(self):
        return FoundationClient._response_byte_capacity(self)

    def _request(self, method, path, **kwargs):
        allowed = (method == "GET" and path in {
            "/v1/platform/workspace", "/v1/profiles/source", self._producer_path}
            or method == "POST" and path == self._payload_path)
        if not allowed or kwargs.get("command_id") is not None or kwargs.get("accepted_job_create"):
            error("UI_BYTE_READONLY_ROUTE", "Нужен один разрешённый read-only route.")
        try:
            return FoundationClient._request(self, method, path, **kwargs)
        finally:
            if self._connection is not None and self._connection.release():
                error("UI_BYTE_HARD_DEADLINE", "Абсолютный предел сетевого вызова исчерпан.")

    def workspace_identity(self, **kwargs):
        return FoundationClient.workspace_identity(self, **kwargs)

    def snapshot(self, path, *, force=False):
        if force is not True:
            error("UI_BYTE_FRESH_SNAPSHOT_REQUIRED", "Нужен полный свежий snapshot.")
        _, value = self._request("GET", path)
        return Snapshot.parse(value)


class _BudgetClient:
    """Only readonly helpers exposed. Counts helper calls, including workspace."""
    def __init__(self,client,root,attempt,selection_guard,monotonic,start):
        import json
        self.client,self.root,self.attempt=client,Path(root),attempt
        self.selection_guard,self.clock=selection_guard,monotonic
        self.limits=json.loads(attempt.transport_json)
        self.expected_endpoint=attempt.original.endpoint
        self.expected_generation=attempt.original.cache_generation
        self.profile=attempt.original.presentation.original.context.profile
        self.timeout=client._timeout
        self.calls=0;self.last=self.start=start
        self.guard()

    def now(self):
        try:value=self.clock()
        except Exception:error("UI_BYTE_CLOCK_INVALID","Монотонное время не подтверждено.")
        try:valid=type(value) in (int,float) and math.isfinite(value)
        except OverflowError:valid=False
        if not valid:
            error("UI_BYTE_CLOCK_INVALID","Монотонное время не подтверждено.")
        return value

    def guard(self):
        now=self.now()
        if now<self.last or now-self.start>=self.limits["max_elapsed_seconds"]:
            error("UI_BYTE_ELAPSED_LIMIT","Монотонный предел чтения исчерпан.")
        self.last=now
        if (self.selection_guard() is not True or endpoint(self.client)!=self.expected_endpoint
                or self.client.snapshot_cache_info()["generation"]!=self.expected_generation):
            error("UI_BYTE_CONTEXT_CHANGED","Контекст чтения изменился; поздние байты не приняты.")
        timeout=self.client._timeout
        if (type(timeout) not in (int,float) or not math.isfinite(timeout)
                or not 0<timeout<=self.limits["per_call_seconds"] or timeout!=self.timeout):
            error("UI_BYTE_SOCKET_BUDGET","Явный socket timeout не помещается в предел вызова.")
        self.check_time()
        return True

    def check_time(self):
        now=self.now()
        if now<self.last or now-self.start>=self.limits["max_elapsed_seconds"]:
            error("UI_BYTE_ELAPSED_LIMIT","Монотонный предел чтения исчерпан.")
        self.last=now

    def verify_local(self):
        require(canonical(load_profile(self.root,
            expected_fingerprint=self.profile.source_fingerprint).to_dict())
            ==canonical(self.profile.to_dict()),"Accepted local profile changed.",
            code="UI_BYTE_PROFILE_CHANGED",status=409)

    def invoke(self,name,*args,**kwargs):
        self.guard();self.verify_local();self.guard()
        if self.calls>=self.limits["max_transport_calls"]:
            error("UI_BYTE_CALL_BUDGET","Предел сетевых helper-вызовов исчерпан.")
        self.calls+=1;start=self.now()
        p=self.attempt.original.presentation
        adapter=_ReadonlyDeadlineClient(self.client,
            seconds=min(self.limits["per_call_seconds"],
                self.limits["max_elapsed_seconds"]-(start-self.start)),
            producer_path="/v1/jobs/"+quote(p.job.to_dict()["id"],safe="")+"/spec",
            payload_path="/v1/artifacts/"+quote(p.view.to_dict()["artifact_id"],safe="")+"/native-collection-byte-chunk")
        try:return getattr(adapter,name)(*args,**kwargs)
        finally:
            self.guard();self.verify_local();self.guard()
            if self.now()-start>self.limits["per_call_seconds"]:
                error("UI_BYTE_PER_CALL_LIMIT","Ответ пришёл после явного предела вызова.")

    def workspace_identity(self,**kwargs):return self.invoke("workspace_identity",**kwargs)
    def snapshot(self,*args,**kwargs):return self.invoke("snapshot",*args,**kwargs)
    def _request(self,*args,**kwargs):return self.invoke("_request",*args,**kwargs)
    def connection_endpoint(self):return self.client.connection_endpoint()
    def snapshot_cache_info(self):return self.client.snapshot_cache_info()


@dataclass(frozen=True)
class NativeMemberByteReader:
    client: object
    profile_root: Path

    def read(self,*,original,member_index,byte_offset,byte_count,max_member_bytes,max_output_bytes,
             max_transport_calls,per_call_seconds,max_elapsed_seconds,monotonic,selection_guard,
             previous=None):
        try:
            require(callable(monotonic) and callable(selection_guard),
                "Explicit clock and pure selection guard required.",code="UI_BYTE_GUARD_REQUIRED")
            start=monotonic()
            try:valid_clock=type(start) in (int,float) and math.isfinite(start)
            except OverflowError:valid_clock=False
            require(valid_clock,"Finite monotonic start required.",code="UI_BYTE_CLOCK_INVALID")
            attempt=NativeMemberByteAttempt.capture(original=original,member_index=member_index,
                byte_offset=byte_offset,byte_count=byte_count,max_member_bytes=max_member_bytes,
                max_output_bytes=max_output_bytes,max_transport_calls=max_transport_calls,
                per_call_seconds=per_call_seconds,max_elapsed_seconds=max_elapsed_seconds)
            if previous is not None:
                require(type(previous) is NativeMemberByteReadResult
                    and previous.endpoint==original.endpoint
                    and previous.cache_generation==original.cache_generation
                    and previous.presentation.attempt.key==attempt.key,
                    "Previous partial reply belongs to another full attempt.",
                    code="UI_BYTE_PREVIOUS_CHANGED",status=409)
                previous.presentation.validated()
            bounded=_BudgetClient(self.client,self.profile_root,attempt,selection_guard,monotonic,start)
            session=_Session(bounded,self.profile_root,original.presentation.original,bounded.guard)
            session.profile()
            p=original.presentation
            producer_path="/v1/jobs/"+quote(p.job.to_dict()["id"],safe="")+"/spec"
            def producer():
                session.workspace()
                value=session.call(lambda:bounded.snapshot(producer_path,force=True))
                require(canonical(wire(value))==canonical(wire(original.producer_snapshot)),
                    "Independent original producer changed.",code="UI_BYTE_PRODUCER_CHANGED",status=409)
                return value
            producer()
            session.workspace()
            path="/v1/artifacts/"+quote(p.view.to_dict()["artifact_id"],safe="")+"/native-collection-byte-chunk"
            status,body=session.call(lambda:bounded._request("POST",path,
                body=attempt.request.data_json.encode(),
                workspace_revision=p.original.context.workspace.revision,require_snapshot_etag=True,
                etag=None if previous is None else previous.presentation.snapshot.revision))
            if status==304 and body is None and previous is not None:
                snapshot=previous.presentation.snapshot
            elif status==200 and body is not None:
                snapshot=Snapshot.parse(body)
            else:error("UI_BYTE_RESPONSE_REQUIRED","Нужен полный явный ответ или точный исходный 304.")
            presentation=NativeMemberBytePresentation.parse(snapshot,attempt)
            producer();session.workspace();session.profile();session.workspace()
            require(sha256(canonical(originals(original)).encode()).hexdigest()==attempt.original_key,
                "Independent stored originals changed.",code="UI_BYTE_ORIGINALS_CHANGED",status=409)
            presentation= presentation.validated()
            bounded.verify_local();bounded.guard()
            size=p.view.to_dict()["report"]["members"][member_index]["storage"]["size_bytes"]
            result=NativeMemberByteReadResult(presentation,bounded.expected_endpoint,
                bounded.expected_generation,bounded.calls,size)
            bounded.guard()
            return result
        except ContractError as exc:
            raise ClientError(exc.code,exc.message_ru,status=exc.status) from exc
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise ClientError("UI_BYTE_ORIGINALS_INVALID","Оригиналы или полный байтовый ответ не подтверждены.") from exc
