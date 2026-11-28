"""Metadata-only RAW_NATIVE header projection; shared contract adoption required before wiring."""
from dataclasses import dataclass
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import ContractError, canonical
from compass_czi63x.native_plane_snapshot_profile import plan_from_spec, snapshot_spec
from compass_czi63x.native_plane_snapshot_view import NativePlaneSnapshotRequest, NativePlaneSnapshotView
from compass_czi63x.queue_contract import JobSpec, hash_value
from compass_czi63x.sources import SourceProfile
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import ClientError, Snapshot


def failure(error):
    if isinstance(error, ClientError):
        return error
    if isinstance(error, ContractError):
        return ClientError(error.code, error.message_ru, status=error.status)
    return ClientError("UI_NATIVE_SNAPSHOT_ORIGINALS_INVALID",
        "Независимые профиль, workspace, RAW_NATIVE артефакт и исходная задача не совпали.")


@dataclass(frozen=True)
class NativeSnapshotHeaderAttempt:
    profile: SourceProfile
    workspace: WorkspaceIdentityView
    artifact: ArtifactStorageStatus
    job: JobSpec
    request: NativePlaneSnapshotRequest

    @classmethod
    def capture(cls, *, profile, workspace, artifact, job, max_output_bytes):
        try:
            if (not isinstance(profile, SourceProfile) or not isinstance(workspace, WorkspaceIdentityView)
                    or not isinstance(artifact, ArtifactStorageStatus) or not isinstance(job, JobSpec)):
                raise ValueError("Independent typed profile/workspace/artifact/original producer required")
            workspace = WorkspaceIdentityView.from_dict(workspace.to_dict())
            artifact = ArtifactStorageStatus.from_dict(artifact.to_dict())
            job = JobSpec.from_dict(job.to_dict())
            w, parent, spec = workspace.to_dict(), artifact.to_dict(), job.to_dict()
            if (w["namespace_id"] != profile.project_id or w["source_fingerprint"] != profile.source_fingerprint
                    or w["environment_kind"] != spec["environment_kind"]
                    or spec["namespace_id"] != profile.project_id
                    or spec["source_fingerprint"] != profile.source_fingerprint):
                raise ValueError("Original recipient/source differs")
            plan = plan_from_spec(spec, profile)
            expected = snapshot_spec(plan)
            if (parent["state"] != "COMMITTED" or parent["reason_code"] is not None
                    or parent["spec"] != expected or parent["job_id"] != spec["id"]
                    or parent["descriptor"] is None
                    or parent["descriptor"]["artifact"]["role"] != "RAW_NATIVE"
                    or parent["descriptor"]["artifact"]["format"] != "raw-native-plane-snapshot/1"
                    or parent["descriptor"]["binary_readable"] is not False
                    or parent["descriptor"]["byte_limit"] != 0):
                raise ValueError("Selected committed RAW_NATIVE original differs; no report/binary fallback")
            request = NativePlaneSnapshotRequest.from_dict(dict(
                schema_version="native-plane-snapshot-request/1", namespace_id=profile.project_id,
                source_fingerprint=profile.source_fingerprint, environment_kind=spec["environment_kind"],
                expected_workspace_revision=workspace.revision,
                expected_manifest_sha256=parent["manifest_sha256"],
                expected_content_sha256=parent["descriptor"]["artifact"]["content_sha256"],
                expected_task_spec_sha256=expected["task_spec_sha256"],
                expected_plan_sha256=plan.plan_sha256, max_output_bytes=max_output_bytes))
            return cls(profile, workspace, artifact, job, request)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error

    def validated(self):
        rebuilt = type(self).capture(profile=self.profile, workspace=self.workspace,
            artifact=self.artifact, job=self.job, max_output_bytes=self.request.to_dict()["max_output_bytes"])
        if rebuilt.request.data_json != self.request.data_json:
            raise failure(ValueError("Original header request differs; no rebinding"))
        return rebuilt

    @property
    def key(self):
        return hash_value(dict(profile=self.profile.profile_sha256, workspace=self.workspace.to_dict(),
            artifact=self.artifact.to_dict(), producer=self.job.to_dict(), request=self.request.to_dict()))


@dataclass(frozen=True)
class NativeSnapshotHeaderPresentation:
    snapshot: Snapshot
    attempt: NativeSnapshotHeaderAttempt
    view: NativePlaneSnapshotView

    @classmethod
    def parse(cls, snapshot, attempt):
        try:
            if not isinstance(attempt, NativeSnapshotHeaderAttempt):
                raise ValueError("Independent original header attempt required")
            attempt = attempt.validated()
            aid = attempt.artifact.to_dict()["spec"]["metadata"]["id"]
            if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != "native-plane-snapshot/" + aid
                    or snapshot.environment_kind != attempt.request.to_dict()["environment_kind"]
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.revision != hash_value(snapshot.data)):
                raise ValueError("RAW_NATIVE header envelope/resource/digest differs")
            view = NativePlaneSnapshotView.from_dict(snapshot.data).require_request(attempt.request).require_artifact(
                attempt.artifact.to_dict()).require_job(attempt.job.to_dict())
            return cls(snapshot, attempt, view)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error

    def rows(self):
        d = self.view.to_dict()
        storage = d["header"]["storage"]
        observation = d["snapshot_plan"]["observation_plan"]
        source = observation["source_plan"]
        return (
            ("Среда / роль / формат", d["environment_kind"] + " / RAW_NATIVE / " + d["format"]),
            ("Файл из исходного плана", source["source_record"]["relative_path"]),
            ("Биологический проект приложения", source["project_id"]),
            ("Записанные native индексы — не marker/scene ID", canonical(observation["selector"])),
            ("Порядок всех native осей", storage["axes"]),
            ("Размерности, включая singleton", canonical(storage["shape"])),
            ("Исходный dtype / byte order", storage["dtype"]),
            ("Порядок сериализации", storage["order"] + " / " + storage["representation"]),
            ("Сохранено payload байт", str(storage["size_bytes"])),
            ("SHA256 payload — серверная проверка", storage["sha256"]),
            ("Передача массива клиенту", d["array_delivery"]),
            ("Целостность файлов", d["payload_integrity"]),
            ("Физическая геометрия / channel role", d["physical_geometry"] + " / " + d["channel_role_mapping"]),
            ("Текущий источник / процесс / ресурсы", d["current_source_freshness"] + " / "
                + d["current_process_presence"] + " / " + d["current_resource_enforcement"]),
            ("Квалификация обработки исходника", d["source_processing_qualification"]),
            ("Raw/working/presentation", "RAW_NATIVE; W/N/M/V и XY512 не создавались этим чтением"),
            ("Научное выполнение / квалификация", d["scientific_execution"] + " / " + d["scientific_qualification"]),
            ("Producer — сохранённый", canonical(d["producer"])),
            ("Snapshot plan SHA256", d["snapshot_plan_sha256"]),
            ("Manifest / content / task SHA256", d["manifest_sha256"] + " / " + d["content_sha256"]
                + " / " + d["task_spec_sha256"]),
        )


def endpoint(client):
    return tuple(sorted(client.connection_endpoint().items()))


@dataclass(frozen=True)
class NativeSnapshotHeaderReadResult:
    presentation: NativeSnapshotHeaderPresentation
    producer_snapshot: Snapshot
    producer_request: object
    workspace_revision: str
    endpoint: tuple
    cache_generation: int
    project_id: str | None


@dataclass(frozen=True)
class NativeSnapshotHeaderReader:
    client: object
    profile_root: object

    @staticmethod
    def _snapshot(value, resource, environment):
        if (not isinstance(value, Snapshot) or value.resource_id != resource
                or value.environment_kind != environment or value.state != "READY" or value.blockers
                or value.revision != hash_value(value.data)):
            raise failure(ValueError("Independent saved snapshot envelope/resource/digest differs"))
        return value

    def _rpc(self, path, request, resource, environment, *, previous=None):
        status, body = self.client._request("POST", path, body=request.data_json.encode(),
            workspace_revision=request.to_dict()["expected_workspace_revision"],
            etag=None if previous is None else previous.revision, require_snapshot_etag=True)
        if status == 304 and previous is not None and body is None:
            snapshot = previous
        elif status == 200 and body is not None:
            snapshot = Snapshot.parse(body)
        else:
            raise failure(ValueError("Saved response has no exact original snapshot"))
        return self._snapshot(snapshot, resource, environment)

    def read(self, *, parent, namespace_id, fingerprint, max_producer_output_bytes,
             max_output_bytes, project_id=None, previous=None):
        from pathlib import Path
        from urllib.parse import quote
        from compass_czi63x.sources import load_profile
        from compass_czi63x.native_plane_snapshot_producer import (
            NativePlaneSnapshotProducerRequest, NativePlaneSnapshotProducerView)
        try:
            if not isinstance(parent, ArtifactStorageStatus):
                raise ValueError("Independent typed selected parent required")
            parent = ArtifactStorageStatus.from_dict(parent.to_dict())
            selected = parent.to_dict()
            metadata = selected["spec"]["metadata"]
            if (selected["state"] != "COMMITTED" or selected["reason_code"] is not None
                    or metadata["role"] != "RAW_NATIVE"
                    or metadata["format"] != "raw-native-plane-snapshot/1"
                    or selected["descriptor"] is None):
                raise ValueError("Independent committed RAW_NATIVE snapshot required")
            environment = metadata["environment_kind"]
            original_endpoint = endpoint(self.client)
            generation = self.client.snapshot_cache_info()["generation"]
            identity = dict(namespace_id=namespace_id, source_fingerprint=fingerprint,
                            environment_kind=environment)
            before = self.client.workspace_identity(**identity)
            profile = load_profile(Path(self.profile_root), expected_fingerprint=fingerprint)
            source = self.client.snapshot("/v1/profiles/source", force=True)
            if (profile.project_id != namespace_id or source.resource_id != "source-profile"
                    or source.environment_kind != "DOCUMENT_ONLY" or source.state != "READY" or source.blockers
                    or source.revision != profile.profile_sha256 or source.data != profile.to_dict()):
                raise ValueError("Full accepted local/server source profile differs")
            aid = metadata["id"]
            parent_path = "/v1/artifacts/" + quote(aid, safe="")
            parent_snapshot = self._snapshot(self.client.snapshot(parent_path, force=True),
                                            "artifact/" + aid, environment)
            if parent_snapshot.data != selected:
                raise ValueError("Selected committed artifact changed")
            producer_request = NativePlaneSnapshotProducerRequest.from_dict(dict(
                schema_version="native-plane-snapshot-producer-request/1", **identity,
                expected_workspace_revision=before.revision,
                expected_manifest_sha256=selected["manifest_sha256"],
                expected_content_sha256=selected["descriptor"]["artifact"]["content_sha256"],
                expected_task_spec_sha256=selected["spec"]["task_spec_sha256"],
                max_output_bytes=max_producer_output_bytes))
            # Validate both explicit capacities before either read RPC.
            from compass_czi63x.native_plane_snapshot_view import _capacity
            _capacity(max_output_bytes)
            if previous is not None:
                if (not isinstance(previous, NativeSnapshotHeaderReadResult)
                        or previous.endpoint != original_endpoint or previous.cache_generation != generation
                        or previous.workspace_revision != before.revision or previous.project_id != project_id
                        or previous.producer_request.data_json != producer_request.data_json
                        or previous.presentation.attempt.artifact.to_dict() != selected
                        or previous.presentation.attempt.profile.to_dict() != profile.to_dict()
                        or previous.presentation.attempt.request.to_dict()["max_output_bytes"] != max_output_bytes):
                    raise ValueError("Previous header belongs to another exact selection/context/capacity")
            producer_resource = "native-plane-snapshot-producer/" + aid
            producer_path = parent_path + "/native-plane-snapshot-producer"
            producer_snapshot = self._rpc(producer_path, producer_request, producer_resource, environment,
                previous=None if previous is None else previous.producer_snapshot)
            producer = NativePlaneSnapshotProducerView.from_dict(producer_snapshot.data).require_request(
                producer_request).require_artifact(selected)
            job = JobSpec.from_dict(producer.to_dict()["job_spec"])
            plan = plan_from_spec(job.to_dict(), profile)
            actual_project = plan.to_dict()["observation_plan"]["source_plan"]["project_id"]
            if project_id is not None and project_id != actual_project:
                raise ValueError("Original producer belongs to another selected biological project")
            attempt = NativeSnapshotHeaderAttempt.capture(profile=profile, workspace=before, artifact=parent,
                job=job, max_output_bytes=max_output_bytes)
            if attempt.request.to_dict()["expected_plan_sha256"] != producer.to_dict()["snapshot_plan_sha256"]:
                raise ValueError("Header original plan differs from independent producer read")
            if previous is not None:
                if (previous.presentation.attempt.key != attempt.key
                        or previous.producer_snapshot != producer_snapshot):
                    raise ValueError("Original producer changed; no conditional header rebinding")
                NativeSnapshotHeaderPresentation.parse(previous.presentation.snapshot, attempt)
            snapshot = self._rpc(parent_path + "/native-plane-snapshot", attempt.request,
                "native-plane-snapshot/" + aid, environment,
                previous=None if previous is None else previous.presentation.snapshot)
            presentation = NativeSnapshotHeaderPresentation.parse(snapshot, attempt)
            # Re-read independently retained originals with the same SELECT-only producer RPC.
            after_parent = self.client.snapshot(parent_path, force=True)
            after_producer = self._rpc(producer_path, producer_request, producer_resource, environment,
                                      previous=producer_snapshot)
            NativePlaneSnapshotProducerView.from_dict(after_producer.data).require_request(
                producer_request).require_artifact(selected)
            after_source = self.client.snapshot("/v1/profiles/source", force=True)
            after = self.client.workspace_identity(**identity)
            after_profile = load_profile(Path(self.profile_root), expected_fingerprint=fingerprint)
            if (after.revision != before.revision or after_parent != parent_snapshot
                    or after_source != source or after_producer != producer_snapshot
                    or after_profile.to_dict() != profile.to_dict()
                    or endpoint(self.client) != original_endpoint
                    or self.client.snapshot_cache_info()["generation"] != generation):
                raise ValueError("Independent originals/workspace/profile/endpoint/cache changed during header read")
            return NativeSnapshotHeaderReadResult(presentation, producer_snapshot, producer_request,
                before.revision, original_endpoint, generation, project_id)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error
