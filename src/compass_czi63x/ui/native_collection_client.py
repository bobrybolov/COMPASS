"""Exact collection preparation and recorded metadata client; no native/array IO."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from compass_czi63x.contracts import ContractError, require
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.native_plane_collection_prepare import (
    PrepareNativeCollectionJobRequest, PreparedNativeCollectionJob)
from compass_czi63x.native_plane_collection_view import (
    NativeCollectionHeaderRequest, NativeCollectionHeaderView, _capacity)
from compass_czi63x.native_plane_collection_profile import plan_from_spec, collection_spec
from compass_czi63x.queue_contract import JobSpec, hash_value
from compass_czi63x.sources import load_profile
from .foundation_client import ClientError, Snapshot
from .native_collection_handoff import NativeCollectionIntentHandoff


def failure(error):
    if isinstance(error, ClientError):
        return error
    if isinstance(error, ContractError):
        return ClientError(error.code, error.message_ru, status=error.status)
    return ClientError("UI_COLLECTION_CONTEXT_INVALID",
        "Независимые план, workspace, producer или полный ответ не совпали.")


def endpoint(client):
    return tuple(sorted(client.connection_endpoint().items()))


def checked_snapshot(value, resource, environment):
    require(isinstance(value, Snapshot) and value.resource_id == resource
        and value.environment_kind == environment and value.state == "READY"
        and not value.blockers and value.revision == hash_value(value.data),
        "Exact collection snapshot/resource/digest required.",
        code="UI_COLLECTION_SNAPSHOT_INVALID", status=409)
    return value


@dataclass(frozen=True)
class CollectionPreparationAttempt:
    original: NativeCollectionIntentHandoff
    request: PrepareNativeCollectionJobRequest

    @classmethod
    def capture(cls, original, *, job_id, command_id, expected_queue_revision,
                heartbeat_seconds, lease_expiry_seconds, max_attempts):
        require(isinstance(original, NativeCollectionIntentHandoff),
            "Independent typed original collection required.",
            code="UI_COLLECTION_ORIGINAL_REQUIRED")
        original = original.validated()
        context = original.context
        request = PrepareNativeCollectionJobRequest.from_dict(dict(
            schema_version="prepare-native-collection-job-request/1",
            namespace_id=context.profile.project_id,
            source_fingerprint=context.profile.source_fingerprint,
            environment_kind=context.environment_kind,
            expected_workspace=context.workspace.to_dict(), original_plan=original.plan.to_dict(),
            job_id=job_id, command_id=command_id, expected_queue_revision=expected_queue_revision,
            lease_parameters=dict(heartbeat_seconds=heartbeat_seconds,
                lease_expiry_seconds=lease_expiry_seconds, max_attempts=max_attempts)))
        return cls(original, request)

    def validated(self):
        d = self.request.to_dict()
        rebuilt = type(self).capture(self.original, job_id=d["job_id"],
            command_id=d["command_id"], expected_queue_revision=d["expected_queue_revision"],
            **d["lease_parameters"])
        require(rebuilt.request.data_json == self.request.data_json,
            "Independent original request changed.", code="UI_COLLECTION_REQUEST_CHANGED", status=409)
        return rebuilt

    @property
    def key(self):
        return self.original.key + (hash_value(self.request.to_dict()),)


@dataclass(frozen=True)
class PreparedCollectionPresentation:
    attempt: CollectionPreparationAttempt
    prepared: PreparedNativeCollectionJob

    @classmethod
    def parse(cls, value, attempt):
        attempt = attempt.validated()
        prepared = PreparedNativeCollectionJob.from_dict(value).require_request(attempt.request,
            project_id=attempt.original.context.biological_project_id,
            expected_plan_sha256=attempt.original.plan.plan_sha256)
        return cls(attempt, prepared)


class CollectionReadFence:
    """Only Python facts/callbacks; callers must never read Qt controls here."""
    def __init__(self, client, guard=None):
        self.client, self.guard = client, guard
        self.endpoint = endpoint(client)
        self.generation = client.snapshot_cache_info()["generation"]

    def check(self):
        require((self.guard is None or self.guard() is True)
            and endpoint(self.client) == self.endpoint
            and self.client.snapshot_cache_info()["generation"] == self.generation,
            "Collection context changed; no further request or late reply acceptance.",
            code="UI_COLLECTION_READ_REVOKED", status=409)

    def call(self, function):
        self.check()
        try:
            return function()
        finally:
            self.check()


class _Session:
    def __init__(self, client, root, original, guard):
        self.client, self.root, self.original = client, Path(root), original.validated()
        self.fence = CollectionReadFence(client, guard)
        c = self.original.context
        self.identity = dict(namespace_id=c.profile.project_id,
            source_fingerprint=c.profile.source_fingerprint, environment_kind=c.environment_kind)
        self.workspace()

    def workspace(self):
        value = self.fence.call(lambda:self.client.workspace_identity(**self.identity))
        require(value.to_dict() == self.original.context.workspace.to_dict(),
            "Original full workspace changed; no rebinding.",
            code="UI_COLLECTION_WORKSPACE_CHANGED", status=409)
        return value

    def call(self, function):
        value = self.fence.call(function)
        # Check full authenticated workspace after each non-workspace response.
        self.workspace()
        return value

    def profile(self):
        local = load_profile(self.root,
            expected_fingerprint=self.original.context.profile.source_fingerprint)
        require(local.to_dict() == self.original.context.profile.to_dict(),
            "Full independent local source profile changed.",
            code="UI_COLLECTION_PROFILE_CHANGED", status=409)
        remote = self.call(lambda:self.client.snapshot("/v1/profiles/source", force=True))
        require(isinstance(remote, Snapshot) and remote.resource_id == "source-profile"
            and remote.environment_kind == "DOCUMENT_ONLY" and remote.state == "READY"
            and not remote.blockers and remote.revision == local.profile_sha256
            and remote.data == local.to_dict(), "Full accepted HTTP source profile differs.",
            code="UI_COLLECTION_PROFILE_CHANGED", status=409)
        require(load_profile(self.root, expected_fingerprint=local.source_fingerprint).to_dict()
            == local.to_dict(), "Local accepted profile changed during response.",
            code="UI_COLLECTION_PROFILE_CHANGED", status=409)
        self.fence.check()


@dataclass(frozen=True)
class CollectionHeaderPresentation:
    original: NativeCollectionIntentHandoff
    parent: ArtifactStorageStatus
    job: JobSpec
    request: NativeCollectionHeaderRequest
    snapshot: Snapshot
    view: NativeCollectionHeaderView

    @classmethod
    def parse(cls, *, original, parent, job, request, snapshot):
        original = original.validated()
        parent = ArtifactStorageStatus.from_dict(parent.to_dict())
        job = JobSpec.from_dict(job.to_dict())
        request = NativeCollectionHeaderRequest.from_dict(request.to_dict())
        aid = parent.to_dict()["spec"]["metadata"]["id"]
        checked_snapshot(snapshot, "native-plane-collection-header/" + aid,
                         original.context.environment_kind)
        require(request.to_dict()["original_plan"] == original.plan.to_dict()
            and request.to_dict()["original_job_spec"] == job.to_dict(),
            "Header cannot supply its own independent originals.",
            code="UI_COLLECTION_ORIGINAL_CHANGED", status=409)
        view = NativeCollectionHeaderView.from_dict(snapshot.data).require_request(
            request).require_artifact(parent.to_dict()).require_job(job.to_dict())
        return cls(original, parent, job, request, snapshot, view)

    def rows(self):
        d = self.view.to_dict()
        return (
            ("Среда / формат", d["environment_kind"] + " / " + d["format"]),
            ("Явных участников — не coverage или biological n", str(len(d["report"]["members"]))),
            ("Collection / sequence SHA256", d["collection_plan_sha256"] + " / "
                + self.original.plan.sequence.plan_sha256),
            ("Сохранённый producer", str(d["producer"])),
            ("Manifest / content / task SHA256", d["manifest_sha256"] + " / "
                + d["content_sha256"] + " / " + d["task_spec_sha256"]),
            ("Проверка metadata / массивов", d["payload_integrity"] + " / "
                + d["array_payload_freshness"]),
            ("Массив клиенту / raw CZI / decoder", d["array_delivery"] + " / "
                + d["raw_czi_io"] + " / " + d["native_decoder"]),
            ("Текущий источник / процесс / ресурсы", d["current_source_freshness"] + " / "
                + d["current_process_presence"] + " / " + d["current_resource_enforcement"]),
            ("Физическая геометрия / channel role", d["physical_geometry"] + " / " + d["channel_role_mapping"]),
            ("Научное выполнение / квалификация", d["scientific_execution"] + " / " + d["scientific_qualification"]),
            ("Состояние report", "Исторические flags этапа; не current admission/terminal или scientific result"),
        )

    def member_rows(self):
        return tuple((str(m["index"]),
            str(p.to_dict()["selector"]), m["storage"]["axes"],
            str(m["storage"]["shape"]), m["storage"]["dtype"],
            str(m["storage"]["size_bytes"]), m["storage"]["sha256"])
            for p, m in zip(self.original.plan.sequence.plans(), self.view.to_dict()["report"]["members"]))


@dataclass(frozen=True)
class CollectionHeaderReadResult:
    presentation: CollectionHeaderPresentation
    producer_snapshot: Snapshot
    endpoint: tuple
    cache_generation: int


@dataclass(frozen=True)
class NativeCollectionClient:
    client: object
    profile_root: object

    def prepare(self, attempt, *, guard=None):
        try:
            attempt = attempt.validated()
            s = _Session(self.client, self.profile_root, attempt.original, guard)
            s.profile()
            context = attempt.original.context
            status, body = s.call(lambda:self.client._request("POST",
                "/v1/projects/" + quote(context.biological_project_id, safe="")
                + "/prepared-native-plane-collection-jobs",
                body=attempt.request.data_json.encode(),
                workspace_revision=context.workspace.revision))
            require(status == 200 and isinstance(body, dict),
                "Preparation requires plain complete JSON200, never a receipt/snapshot.",
                code="UI_COLLECTION_PREPARE_REPLY_INVALID")
            result = PreparedCollectionPresentation.parse(body, attempt)
            s.profile()
            return result
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error

    def read(self, *, original, parent, max_output_bytes, guard=None, previous=None):
        try:
            original = original.validated()
            _capacity(max_output_bytes)
            parent = ArtifactStorageStatus.from_dict(parent.to_dict())
            selected = parent.to_dict()
            require(selected["state"] == "COMMITTED" and selected["reason_code"] is None
                and selected["spec"] == collection_spec(original.plan)
                and selected["descriptor"] is not None,
                "Independent matching COMMITTED collection required; no format fallback.",
                code="UI_COLLECTION_PARENT_REQUIRED", status=409)
            s = _Session(self.client, self.profile_root, original, guard)
            s.profile()
            context = original.context
            jid = selected["job_id"]
            # Independent SELECT-only producer read; never infer originals from header.
            producer = s.call(lambda:self.client.snapshot(
                "/v1/jobs/" + quote(jid, safe="") + "/spec", force=True))
            checked_snapshot(producer, "job-spec/" + jid, context.environment_kind)
            job = JobSpec.from_dict(producer.data)
            bound = plan_from_spec(job.to_dict(), context.profile)
            require(job.to_dict()["id"] == jid and bound.data_json == original.plan.data_json,
                "Original producer/independent intent differs.",
                code="UI_COLLECTION_PRODUCER_CHANGED", status=409)
            request = NativeCollectionHeaderRequest.from_dict(dict(
                schema_version="native-collection-header-request/1", **s.identity,
                expected_workspace_revision=context.workspace.revision,
                expected_manifest_sha256=selected["manifest_sha256"],
                expected_content_sha256=selected["descriptor"]["artifact"]["content_sha256"],
                expected_task_spec_sha256=selected["spec"]["task_spec_sha256"],
                expected_plan_sha256=original.plan.plan_sha256,
                max_output_bytes=max_output_bytes, original_plan=original.plan.to_dict(),
                original_job_spec=job.to_dict()))
            if previous is not None:
                require(isinstance(previous, CollectionHeaderReadResult)
                    and previous.endpoint == s.fence.endpoint
                    and previous.cache_generation == s.fence.generation
                    and previous.presentation.original.key == original.key
                    and previous.presentation.parent.to_dict() == selected
                    and previous.presentation.request.data_json == request.data_json
                    and previous.producer_snapshot == producer,
                    "Previous collection reply belongs to another exact context.",
                    code="UI_COLLECTION_PREVIOUS_CHANGED", status=409)
                CollectionHeaderPresentation.parse(original=original, parent=parent, job=job,
                    request=request, snapshot=previous.presentation.snapshot)
            aid = selected["spec"]["metadata"]["id"]
            status, body = s.call(lambda:self.client._request("POST",
                "/v1/artifacts/" + quote(aid, safe="") + "/native-plane-collection-header",
                body=request.data_json.encode(), workspace_revision=context.workspace.revision,
                require_snapshot_etag=True,
                etag=None if previous is None else previous.presentation.snapshot.revision))
            if status == 304 and body is None and previous is not None:
                snapshot = previous.presentation.snapshot
            elif status == 200 and body is not None:
                snapshot = Snapshot.parse(body)
            else:
                raise ValueError("Full original collection snapshot required; no empty fallback")
            result = CollectionHeaderPresentation.parse(original=original, parent=parent, job=job,
                request=request, snapshot=snapshot)
            after_producer = s.call(lambda:self.client.snapshot(
                "/v1/jobs/" + quote(jid, safe="") + "/spec", force=True))
            require(after_producer == producer, "Independent recorded producer changed.",
                code="UI_COLLECTION_PRODUCER_CHANGED", status=409)
            s.profile()
            return CollectionHeaderReadResult(result, producer, s.fence.endpoint, s.fence.generation)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error
