"""Bounded source-publication reads and local candidate preparation; no source/DB IO."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from compass_czi63x.contracts import canonical, require
from compass_czi63x.job_attempt_view import RecordedAttemptPage
from compass_czi63x.native_producer_proof_contract import NativeProducerProofRequest, NativeProducerProofView
from compass_czi63x.native_source_publication_contract import NativeSourcePublicationRequest, NativeSourcePublicationCandidate
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.records import sha
from compass_czi63x.source_read_receipt_view import SourceReadReceiptRequest, SourceReadReceiptView
from compass_czi63x.sources import load_profile
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import ClientError, Command, Snapshot
from .source_publication_form import SourcePublicationFields
from .source_publication_original import PublicationOriginal


def endpoint(client):
    return tuple(sorted(client.connection_endpoint().items()))


def wire(snapshot):
    return dict(schema_version="snapshot/1", resource_id=snapshot.resource_id, revision=snapshot.revision,
        environment_kind=snapshot.environment_kind, state=snapshot.state, data=snapshot.data,
        blockers=snapshot.blockers)


def checked_snapshot(snapshot, *, resource, environment, capacity):
    require(isinstance(snapshot, Snapshot) and snapshot.resource_id == resource
        and snapshot.environment_kind == environment and snapshot.state == "READY"
        and not snapshot.blockers and snapshot.revision == hash_value(snapshot.data),
        "Exact complete content-specific publication snapshot required.",
        code="UI_SOURCE_PUBLICATION_SNAPSHOT_MISMATCH", status=409)
    require(len(canonical(wire(snapshot)).encode()) <= capacity,
        "Full publication snapshot exceeds explicit capacity; no truncation.",
        code="UI_SOURCE_PUBLICATION_CAPACITY", status=413)
    return snapshot


class PublicationSession:
    """One explicit operation; full sealed context, no current-source/CAS retry gate."""
    def __init__(self, client, profile_root, *, profile, workspace, expected_endpoint=None, guard=None):
        self.client, self.profile_root = client, Path(profile_root)
        self.profile = profile
        self.workspace = WorkspaceIdentityView.from_dict(workspace.to_dict())
        self.recipient = endpoint(client) if expected_endpoint is None else expected_endpoint
        self.generation = client.snapshot_cache_info()["generation"]
        self.guard = guard
        self.identity = {key:self.workspace.to_dict()[key] for key in
            ("namespace_id","source_fingerprint","environment_kind")}
        require(self.identity["namespace_id"] == profile.project_id
            and self.identity["source_fingerprint"] == profile.source_fingerprint,
            "Full source profile/workspace binding differs.")
        self.check()

    def check(self):
        require((self.guard is None or self.guard()) and endpoint(self.client) == self.recipient
            and self.client.snapshot_cache_info()["generation"] == self.generation,
            "Publication selection/history/endpoint/cache was revoked.",
            code="UI_SOURCE_PUBLICATION_READ_REVOKED", status=409)
        require(load_profile(self.profile_root,
            expected_fingerprint=self.profile.source_fingerprint).to_dict() == self.profile.to_dict(),
            "Full accepted local profile changed.",
            code="UI_SOURCE_PUBLICATION_PROFILE_CHANGED", status=409)

    def http(self, call, *args, **kwargs):
        self.check()
        try:
            result = call(*args, **kwargs)
        except Exception:
            self.check()
            raise
        self.check()
        return result

    def verify(self):
        current = self.http(self.client.workspace_identity, **self.identity)
        current = WorkspaceIdentityView.from_dict(current.to_dict())
        require(current.to_dict() == self.workspace.to_dict(),
            "Exact authenticated original workspace differs.",
            code="UI_SOURCE_PUBLICATION_WORKSPACE_CHANGED", status=409)
        p = self.http(self.client.snapshot, "/v1/profiles/source", force=True)
        require(isinstance(p, Snapshot) and p.resource_id == "source-profile"
            and p.environment_kind == "DOCUMENT_ONLY" and p.state == "READY" and not p.blockers
            and p.revision == self.profile.profile_sha256 and p.data == self.profile.to_dict(),
            "Full authenticated profile differs.", code="UI_SOURCE_PUBLICATION_PROFILE_CHANGED", status=409)
        after = self.http(self.client.workspace_identity, **self.identity)
        require(after.to_dict() == self.workspace.to_dict(),
            "Workspace changed during profile reply.", code="UI_SOURCE_PUBLICATION_WORKSPACE_CHANGED", status=409)
        self.check()
        return p

    def query(self, path, request, *, resource, environment, previous=None):
        self.verify()
        capacity = request.to_dict()["max_output_bytes"]
        if previous is not None:
            require(previous.request.data_json == request.data_json and previous.endpoint == self.recipient
                and previous.cache_generation == self.generation,
                "Previous publication view has another exact request/context/capacity.",
                code="UI_SOURCE_PUBLICATION_CACHE_MISMATCH", status=409)
            checked_snapshot(previous.snapshot, resource=resource, environment=environment, capacity=capacity)
        status, body = self.http(self.client._request, "POST", path,
            body=request.data_json.encode(), workspace_revision=self.workspace.revision,
            require_snapshot_etag=True, etag=None if previous is None else previous.snapshot.revision)
        if status == 304 and body is None and previous is not None:
            value = previous.snapshot
        else:
            require(status == 200 and body is not None, "Exact complete publication query reply required.")
            value = Snapshot.parse(body)
        checked_snapshot(value, resource=resource, environment=environment, capacity=capacity)
        self.verify()
        return value


@dataclass(frozen=True)
class ProducerObservation:
    original: PublicationOriginal
    request: NativeProducerProofRequest
    snapshot: Snapshot
    view: NativeProducerProofView
    endpoint: tuple
    cache_generation: int

    def validated(self):
        original = self.original.validated()
        request = producer_request(original, self.request.to_dict()["max_output_bytes"])
        require(request.data_json == self.request.data_json, "Producer original request changed.")
        checked_snapshot(self.snapshot, resource="native-producer-proof/" + original.report.report.to_dict()["artifact_id"],
            environment=original.bindings()["environment_kind"], capacity=request.to_dict()["max_output_bytes"])
        view = NativeProducerProofView.from_dict(self.snapshot.data, request=request)
        require(view.data_json == self.view.data_json, "Producer projection differs from full independent request.")
        return self


def producer_request(original, capacity):
    require(type(capacity) is int and 1 <= capacity <= 131072,
        "Explicit producer wire capacity required.", code="UI_SOURCE_PUBLICATION_CAPACITY", status=413)
    original = original.validated()
    b = original.bindings()
    keys = ("namespace_id","source_fingerprint","environment_kind","project_id","expected_workspace_revision",
        "expected_parent","original_native_plan","original_job_spec")
    return NativeProducerProofRequest.from_dict(dict(
        schema_version="native-producer-proof-request/1", **{k:b[k] for k in keys},
        after_fence=b["expected_parent"]["fencing_token"]-1, limit=1, max_output_bytes=capacity))


@dataclass(frozen=True)
class PublicationPrepared:
    original: PublicationOriginal
    proof: ProducerObservation
    request: NativeSourcePublicationRequest
    command: Command
    candidate: NativeSourcePublicationCandidate

    @classmethod
    def create(cls, *, original, proof, fields):
        require(isinstance(original, PublicationOriginal) and isinstance(proof, ProducerObservation)
            and isinstance(fields, SourcePublicationFields), "Independent originals/proof/explicit fields required.")
        original = original.validated()
        proof = proof.validated()
        require(proof.original.key == original.key, "Producer proof belongs to another independently selected original.")
        fields = SourcePublicationFields.from_text(dict(fields.request_fields(), command_id=fields.command_id,
            max_receipt_bytes=str(fields.max_receipt_bytes)))
        request = NativeSourcePublicationRequest.from_dict(dict(schema_version="native-source-publication-request/1",
            **original.bindings(), **fields.request_fields()))
        command = Command.create(dict(request=request.to_dict()),
            expected_revision=request.to_dict()["expected_registry_revision"],
            environment_kind=request.to_dict()["environment_kind"], command_id=fields.command_id)
        data = proof.view.to_dict()
        candidate = NativeSourcePublicationCandidate.create(request=request, report=original.report.report,
            job_record=data["job_record"], attempts=RecordedAttemptPage.from_dict(data["attempts"]), profile=original.profile)
        NativeSourcePublicationCandidate.from_dict(candidate.to_dict(), request=request, report=original.report.report,
            job_record=data["job_record"], attempts=RecordedAttemptPage.from_dict(data["attempts"]), profile=original.profile)
        return cls(original, proof, request, command, candidate)

    def validated(self):
        r = self.request.to_dict()
        fields = SourcePublicationFields.from_text({k:r[k] for k in
            ("new_source_revision_id","read_receipt_id","reason")} | dict(
            command_id=self.command.command_id, max_receipt_bytes=str(r["max_receipt_bytes"])))
        rebuilt = type(self).create(original=self.original, proof=self.proof, fields=fields)
        require(rebuilt.request.data_json == self.request.data_json
            and rebuilt.command.to_bytes() == self.command.to_bytes()
            and rebuilt.candidate.data_json == self.candidate.data_json,
            "Prepared candidate/command changed; no replacement.")
        return rebuilt


@dataclass(frozen=True)
class ReceiptObservation:
    request: SourceReadReceiptRequest
    snapshot: Snapshot
    view: SourceReadReceiptView
    endpoint: tuple
    cache_generation: int

    def validated(self):
        r = SourceReadReceiptRequest.from_dict(self.request.to_dict())
        v = r.to_dict()
        receipt_id = v["original_command"]["payload"]["request"]["read_receipt_id"]
        checked_snapshot(self.snapshot, resource="source-read-receipt/" + receipt_id,
            environment=v["environment_kind"], capacity=v["max_output_bytes"])
        parsed = SourceReadReceiptView.from_dict(self.snapshot.data, request=r)
        require(parsed.data_json == self.view.data_json, "Receipt view changed.")
        return self


class SourcePublicationClient:
    def __init__(self, client, profile, profile_root):
        self.client, self.profile, self.profile_root = client, profile, Path(profile_root)

    def session(self, workspace, *, expected_endpoint=None, guard=None):
        return PublicationSession(self.client, self.profile_root, profile=self.profile,
            workspace=workspace, expected_endpoint=expected_endpoint, guard=guard)

    def observe_context(self, *, report, parent, job, plan, inventory, source_id, guard=None):
        # One explicit metadata observation; nothing is inferred from producer/receipt replies.
        require(guard is None or guard(), "Publication selection revoked before workspace READ.")
        start = endpoint(self.client)
        generation = self.client.snapshot_cache_info()["generation"]
        identity = dict(namespace_id=self.profile.project_id, source_fingerprint=self.profile.source_fingerprint,
            environment_kind=plan.source_plan.to_dict()["source_record"]["environment_kind"])
        def selection():
            return (guard is None or guard()) and endpoint(self.client) == start and self.client.snapshot_cache_info()["generation"] == generation
        require(selection(), "Publication recipient changed before workspace READ.")
        workspace = self.client.workspace_identity(**identity)
        require(selection(), "Publication recipient changed after workspace READ.")
        session = self.session(workspace, expected_endpoint=start, guard=selection)
        profile_snapshot = session.verify()
        original = PublicationOriginal.capture(report=report, parent=parent, job=job, plan=plan,
            profile=self.profile, workspace=workspace, profile_snapshot=profile_snapshot,
            inventory=inventory, source_id=source_id)
        session.check()
        return original

    def producer(self, original, *, max_output_bytes, previous=None, guard=None):
        original = original.validated()
        request = producer_request(original, max_output_bytes)
        if previous is not None:
            previous.validated()
            require(previous.original.key == original.key, "Previous producer observation has another original.")
        session = self.session(original.workspace, guard=guard)
        aid = original.report.report.to_dict()["artifact_id"]
        snapshot = session.query("/v1/artifacts/" + quote(aid,safe="") + "/native-producer-proof",
            request, resource="native-producer-proof/" + aid,
            environment=original.bindings()["environment_kind"], previous=previous)
        view = NativeProducerProofView.from_dict(snapshot.data, request=request)
        session.check()
        return ProducerObservation(original,request,snapshot,view,session.recipient,session.generation).validated()

    def receipt(self, record, *, expected_registry_revision, max_output_bytes, previous=None, guard=None):
        from .pending_source_publication_command import PendingSourcePublicationCommand
        record = PendingSourcePublicationCommand.parse(record.data)
        record.require_profile(self.profile)
        require(sha(expected_registry_revision), "Separate current registry CAS required.")
        request = SourceReadReceiptRequest.from_dict(dict(schema_version="source-read-receipt-request/1",
            **record.identity, project_id=record.request.to_dict()["project_id"],
            expected_workspace_revision=record.workspace.revision, expected_registry_revision=expected_registry_revision,
            original_command=record.command_dict, max_output_bytes=max_output_bytes))
        if previous is not None:previous.validated()
        session = self.session(record.workspace, expected_endpoint=record.endpoint, guard=guard)
        rid = record.request.to_dict()["read_receipt_id"]
        pid = record.request.to_dict()["project_id"]
        snapshot = session.query("/v1/projects/" + quote(pid,safe="") + "/source-read-receipt-views",
            request, resource="source-read-receipt/" + rid,
            environment=record.identity["environment_kind"], previous=previous)
        view = SourceReadReceiptView.from_dict(snapshot.data,request=request)
        session.check()
        return ReceiptObservation(request,snapshot,view,session.recipient,session.generation).validated()

    def current_registry_revision(self, record, *, guard=None):
        record.require_profile(self.profile)
        session = self.session(record.workspace,expected_endpoint=record.endpoint,guard=guard)
        session.verify()
        value = session.http(self.client.snapshot,"/v1/registry",force=True)
        require(value.resource_id == "registry" and value.environment_kind == record.identity["environment_kind"]
            and value.state == "READY" and not value.blockers and sha(value.revision),
            "Separate current registry snapshot required.")
        session.verify()
        return value.revision
