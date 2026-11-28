"""One authenticated complete RAW_NATIVE member; no assembly, retries or supplier wiring."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote
import json
import math

from compass_czi63x.contracts import canonical, require, ContractError
from compass_czi63x.native_collection_member import (
    NativeCollectionMemberRequest, NativeCollectionMemberView, context, require_capacity)
from compass_czi63x.native_member_array import NativeMemberArrayView
from .foundation_client import Snapshot, ClientError
from .native_collection_client import CollectionHeaderReadResult, checked_snapshot, _Session
from .native_member_byte_reader import (
    originals, wire, transport_limits, error, _BudgetClient, _ReadonlyDeadlineClient)


@dataclass(frozen=True)
class NativeMemberFullAttempt:
    original: CollectionHeaderReadResult
    request: NativeCollectionMemberRequest
    transport_json: str
    original_key: str

    @classmethod
    def capture(cls, *, original, member_index, max_member_bytes, max_output_bytes,
                max_transport_calls, per_call_seconds, max_elapsed_seconds):
        facts = originals(original)
        request = NativeCollectionMemberRequest.from_dict(dict(
            schema_version="native-collection-member-request/1",
            header_request=original.presentation.request.to_dict(), member_index=member_index,
            max_member_bytes=max_member_bytes, max_output_bytes=max_output_bytes))
        request, header, member = context(request, original.presentation.view)
        require_capacity(request, header, member)
        limits = transport_limits(max_transport_calls=max_transport_calls,
            per_call_seconds=per_call_seconds, max_elapsed_seconds=max_elapsed_seconds)
        return cls(original, request, canonical(limits), sha256(canonical(facts).encode()).hexdigest())

    @property
    def key(self):
        return sha256(canonical(dict(original=self.original_key,
            request=self.request.to_dict(), transport=self.transport_json)).encode()).hexdigest()

    def validated(self):
        require(type(self) is NativeMemberFullAttempt, "Exact full-member attempt required.")
        options = self.request.to_dict()
        rebuilt = type(self).capture(original=self.original,
            **{k:options[k] for k in ("member_index","max_member_bytes","max_output_bytes")},
            **json.loads(self.transport_json))
        require(self.request.data_json == rebuilt.request.data_json
            and self.transport_json == rebuilt.transport_json and self.original_key == rebuilt.original_key,
            "Independent complete-member attempt differs.", code="UI_FULL_MEMBER_ATTEMPT_CHANGED")
        return rebuilt


@dataclass(frozen=True)
class NativeMemberFullPresentation:
    snapshot: Snapshot
    attempt: NativeMemberFullAttempt
    view: NativeCollectionMemberView
    member_view: NativeMemberArrayView

    @classmethod
    def parse(cls, snapshot, attempt):
        attempt = attempt.validated()
        options = attempt.request.to_dict()
        p = attempt.original.presentation
        resource = "native-collection-member/" + p.view.to_dict()["artifact_id"] + "/" + str(options["member_index"])
        checked_snapshot(snapshot, resource, p.original.context.environment_kind)
        require(len(canonical(wire(snapshot)).encode()) <= options["max_output_bytes"],
            "WHOLE complete-member Snapshot exceeds explicit capacity.",
            code="UI_FULL_MEMBER_SNAPSHOT_LIMIT", status=413)
        view = NativeCollectionMemberView.from_dict(snapshot.data,
            request=attempt.request, header=p.view)
        member_view = view.member_array(request=attempt.request, header=p.view)
        return cls(snapshot, attempt, view, member_view)

    def validated(self):
        require(type(self) is NativeMemberFullPresentation, "Exact complete-member presentation required.")
        rebuilt = type(self).parse(self.snapshot, self.attempt)
        require(type(self.view) is NativeCollectionMemberView
            and type(self.member_view) is NativeMemberArrayView
            and self.view.data_json == rebuilt.view.data_json
            and self.member_view == rebuilt.member_view,
            "Separately stored full-member view or bytes differs.",
            code="UI_FULL_MEMBER_STORED_VIEW_CHANGED")
        return rebuilt

    @property
    def integrity(self):
        return "FULL_MEMBER_SHA256_VERIFIED"


@dataclass(frozen=True)
class NativeMemberFullReadResult:
    presentation: NativeMemberFullPresentation
    endpoint: tuple
    cache_generation: int
    transport_calls: int
    declared_server_full_member_read_bytes: int

    def validated(self):
        require(type(self) is NativeMemberFullReadResult, "Exact complete-member result required.")
        presentation = self.presentation.validated()
        attempt = presentation.attempt
        limits = json.loads(attempt.transport_json)
        require(type(self.endpoint) is tuple and self.endpoint == attempt.original.endpoint
            and type(self.cache_generation) is int and self.cache_generation >= 0
            and self.cache_generation == attempt.original.cache_generation
            and type(self.transport_calls) is int and 1 <= self.transport_calls <= limits["max_transport_calls"]
            and type(self.declared_server_full_member_read_bytes) is int
            and self.declared_server_full_member_read_bytes == len(presentation.member_view.payload),
            "Stored complete-member result accounting or connection differs.",
            code="UI_FULL_MEMBER_RESULT_CHANGED")
        return type(self)(presentation, self.endpoint, self.cache_generation,
            self.transport_calls, self.declared_server_full_member_read_bytes)


class _FullDeadlineClient(_ReadonlyDeadlineClient):
    """Per-call owned adapter; only this selected payload may exceed the legacy cap."""
    def __init__(self, client, *, response_capacity, **kwargs):
        super().__init__(client, **kwargs)
        self._response_capacity = response_capacity

    def _response_byte_capacity(self):
        return self._response_capacity


class _FullBudgetClient(_BudgetClient):
    def invoke(self, name, *args, **kwargs):
        self.guard()
        self.verify_local()
        self.guard()
        if name not in {"workspace_identity","snapshot","_request"}:
            error("UI_FULL_MEMBER_READONLY_ROUTE", "Нужен один явно разрешённый read-only вызов.")
        if self.calls >= self.limits["max_transport_calls"]:
            error("UI_BYTE_CALL_BUDGET", "Предел сетевых helper-вызовов исчерпан.")
        self.calls += 1
        self.check_time()
        start = self.last
        p = self.attempt.original.presentation
        path = "/v1/artifacts/" + quote(p.view.to_dict()["artifact_id"],safe="") + "/native-collection-member"
        capacity = (self.attempt.request.to_dict()["max_output_bytes"]
            if name == "_request" and args == ("POST",path) else 2*1024*1024)
        adapter = _FullDeadlineClient(self.client,
            response_capacity=capacity,
            seconds=min(self.limits["per_call_seconds"],
                self.limits["max_elapsed_seconds"] - (start-self.start)),
            producer_path="/v1/jobs/" + quote(p.job.to_dict()["id"],safe="") + "/spec",
            payload_path=path)
        try:
            return getattr(adapter,name)(*args,**kwargs)
        finally:
            self.guard()
            self.verify_local()
            self.guard()
            self.check_time()
            if self.last-start >= self.limits["per_call_seconds"]:
                error("UI_BYTE_PER_CALL_LIMIT", "Ответ пришёл после явного предела вызова.")


@dataclass(frozen=True)
class NativeMemberFullReader:
    client: object
    profile_root: Path

    def read(self, *, original, member_index, max_member_bytes, max_output_bytes,
             max_transport_calls, per_call_seconds, max_elapsed_seconds,
             monotonic, selection_guard, previous=None):
        try:
            require(callable(monotonic) and callable(selection_guard),
                "Explicit clock and pure selection guard required.",code="UI_BYTE_GUARD_REQUIRED")
            start = monotonic()
            try:
                finite = type(start) in (int,float) and math.isfinite(start)
            except OverflowError:
                finite = False
            require(finite,"Finite monotonic start required.",code="UI_BYTE_CLOCK_INVALID")
            attempt = NativeMemberFullAttempt.capture(original=original,member_index=member_index,
                max_member_bytes=max_member_bytes,max_output_bytes=max_output_bytes,
                max_transport_calls=max_transport_calls,per_call_seconds=per_call_seconds,
                max_elapsed_seconds=max_elapsed_seconds)
            if previous is not None:
                require(type(previous) is NativeMemberFullReadResult,
                    "Exact previous full-member result required.",code="UI_FULL_MEMBER_PREVIOUS_CHANGED")
                previous = previous.validated()
                require(previous.presentation.attempt.key == attempt.key
                    and previous.endpoint == original.endpoint
                    and previous.cache_generation == original.cache_generation,
                    "Previous complete member belongs to another full attempt.",
                    code="UI_FULL_MEMBER_PREVIOUS_CHANGED")
            bounded = _FullBudgetClient(self.client,self.profile_root,attempt,selection_guard,monotonic,start)
            session = _Session(bounded,self.profile_root,original.presentation.original,bounded.guard)
            session.profile()
            p = original.presentation
            producer_path = "/v1/jobs/" + quote(p.job.to_dict()["id"],safe="") + "/spec"
            def producer():
                session.workspace()
                value = session.call(lambda:bounded.snapshot(producer_path,force=True))
                require(canonical(wire(value)) == canonical(wire(original.producer_snapshot)),
                    "Independent original producer changed.",code="UI_FULL_MEMBER_PRODUCER_CHANGED")
            producer()
            session.workspace()
            path = "/v1/artifacts/" + quote(p.view.to_dict()["artifact_id"],safe="") + "/native-collection-member"
            status, body = session.call(lambda:bounded._request("POST",path,
                body=attempt.request.data_json.encode(),
                workspace_revision=p.original.context.workspace.revision,require_snapshot_etag=True,
                etag=None if previous is None else previous.presentation.snapshot.revision))
            if status == 304 and body is None and previous is not None:
                snapshot = previous.presentation.snapshot
            elif status == 200 and body is not None:
                snapshot = Snapshot.parse(body)
            else:
                error("UI_FULL_MEMBER_RESPONSE_REQUIRED","Нужен полный ответ или точный исходный 304.")
            presentation = NativeMemberFullPresentation.parse(snapshot,attempt)
            producer()
            session.workspace()
            session.profile()
            session.workspace()
            require(sha256(canonical(originals(original)).encode()).hexdigest() == attempt.original_key,
                "Independent stored originals changed.",code="UI_FULL_MEMBER_ORIGINALS_CHANGED")
            presentation = presentation.validated()
            bounded.verify_local()
            bounded.guard()
            result = NativeMemberFullReadResult(presentation,bounded.expected_endpoint,
                bounded.expected_generation,bounded.calls,len(presentation.member_view.payload))
            bounded.guard()
            return result
        except ContractError as exc:
            raise ClientError(exc.code,exc.message_ru,status=exc.status) from exc
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise ClientError("UI_FULL_MEMBER_ORIGINALS_INVALID",
                "Независимые оригиналы или полный массив не подтверждены.") from exc
