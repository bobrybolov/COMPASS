"""Exact saved-header support read; independent plan/report/parent/producer, no native IO."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import ContractError, canonical, identifier
from compass_czi63x.native_metadata_profile import plan_from_spec, report_spec
from compass_czi63x.native_plane_recorded_support_api import RecordedNativePlaneSupportRequest
from compass_czi63x.native_plane_recorded_support_view import RecordedNativePlaneSupportView
from compass_czi63x.queue_contract import JobSpec, hash_value
from compass_czi63x.sources import load_profile
from .foundation_client import ClientError, Snapshot
from .native_report_presentation import NativeReportPresentation
from .native_plane_queue_presentation import NativePlanePreparationAttempt


def failure(error):
    if isinstance(error, ClientError):
        return error
    if isinstance(error, ContractError):
        return ClientError(error.code, error.message_ru, status=error.status)
    return ClientError("UI_RECORDED_SUPPORT_ORIGINALS_MISMATCH",
        "Исходный план, metadata-отчёт, родитель и producer не подтверждены; перепривязки нет.")


def endpoint(client):
    return tuple(sorted(client.connection_endpoint().items()))


def checked_plane(plane):
    if not isinstance(plane, NativePlanePreparationAttempt):
        raise failure(ValueError("Independent explicit plane attempt required"))
    rebuilt = plane.validated()
    if plane.key != rebuilt.key or plane.plan.data_json != rebuilt.plan.data_json:
        raise failure(ValueError("Typed plane differs from the exact original request"))
    return rebuilt


@dataclass(frozen=True)
class RecordedSupportPlaneChoice:
    plane: NativePlanePreparationAttempt
    endpoint: tuple
    cache_generation: int

    @classmethod
    def capture(cls, plane, client):
        if not isinstance(plane, NativePlanePreparationAttempt):
            raise failure(ValueError("Independent explicit native plane attempt required"))
        return cls(checked_plane(plane), endpoint(client), client.snapshot_cache_info()["generation"])

    @property
    def key(self):
        return self.plane.key + (self.endpoint, self.cache_generation)

    def require_current(self, client):
        try:
            if (type(self.cache_generation) is not int or self.cache_generation < 0
                    or self.endpoint != endpoint(client)
                    or self.cache_generation != client.snapshot_cache_info()["generation"]):
                raise ValueError("Original endpoint/cache changed")
            return type(self)(checked_plane(self.plane), self.endpoint, self.cache_generation)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error


@dataclass(frozen=True)
class RecordedSupportAttempt:
    choice: RecordedSupportPlaneChoice
    metadata_report: NativeReportPresentation
    metadata_parent: ArtifactStorageStatus
    metadata_job: JobSpec
    request: RecordedNativePlaneSupportRequest

    @classmethod
    def capture(cls, *, choice, metadata_report, metadata_parent, metadata_job, max_output_bytes):
        try:
            if (not isinstance(choice, RecordedSupportPlaneChoice)
                    or not isinstance(metadata_report, NativeReportPresentation)
                    or not isinstance(metadata_parent, ArtifactStorageStatus)
                    or not isinstance(metadata_job, JobSpec)):
                raise ValueError("Independent typed originals are required")
            plane = checked_plane(choice.plane)
            if type(choice.cache_generation) is not int or choice.cache_generation < 0 or not isinstance(choice.endpoint, tuple):
                raise ValueError("Invalid original cache/endpoint identity")
            choice = RecordedSupportPlaneChoice(plane, choice.endpoint, choice.cache_generation)
            parent = ArtifactStorageStatus.from_dict(metadata_parent.to_dict())
            job = JobSpec.from_dict(metadata_job.to_dict())
            data, status = metadata_report.report.to_dict(), parent.to_dict()
            profile = plane.context.profile
            # Recheck the original report against its independently retained parent.
            report = NativeReportPresentation.from_snapshot(Snapshot(
                "artifact-report/" + data["artifact_id"], hash_value(data), data["environment_kind"],
                "READY", canonical(data), "[]"), parent=parent,
                namespace_id=profile.project_id, fingerprint=profile.source_fingerprint)
            original_metadata = plan_from_spec(job.to_dict(), profile)
            if (status["job_id"] != job.to_dict()["id"] or not identifier(status["attempt_id"])
                    or len(status["attempt_id"]) > 256 or type(status["fencing_token"]) is not int
                    or not 1 <= status["fencing_token"] <= 2**63-1
                    or status["reason_code"] is not None
                    or status["spec"] != report_spec(original_metadata)
                    or data["task_spec_sha256"] != job.task_spec_sha256
                    or canonical(data["payload"]["plan"]) != original_metadata.data_json
                    or plane.source_plan.data_json != original_metadata.source_plan.data_json
                    or plane.plan.to_dict()["reader_identity"] != original_metadata.to_dict()["reader_identity"]):
                raise ValueError("Independent original metadata producer/source/reader differs")
            request = RecordedNativePlaneSupportRequest.from_dict(dict(
                schema_version="recorded-native-plane-support-request/1",
                namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
                environment_kind=plane.context.environment_kind,
                expected_manifest_sha256=data["manifest_sha256"],
                expected_payload_sha256=data["payload_sha256"],
                plane_plan=plane.plan.to_dict(), max_output_bytes=max_output_bytes)).require_report(report.report)
            return cls(choice, report, parent, job, request)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error

    def validated(self):
        rebuilt = type(self).capture(choice=self.choice, metadata_report=self.metadata_report,
            metadata_parent=self.metadata_parent, metadata_job=self.metadata_job,
            max_output_bytes=self.request.to_dict()["max_output_bytes"])
        if rebuilt.request.data_json != self.request.data_json or rebuilt.choice.key != self.choice.key:
            raise failure(ValueError("Original support request/plane differs; no rebinding"))
        return rebuilt

    @property
    def key(self):
        return hash_value(dict(plane_key=self.choice.key,
            request=self.request.to_dict(), metadata_report=self.metadata_report.report.to_dict(),
            metadata_parent=self.metadata_parent.to_dict(), metadata_job=self.metadata_job.to_dict()))


@dataclass(frozen=True)
class RecordedSupportPresentation:
    snapshot: Snapshot
    attempt: RecordedSupportAttempt
    view: RecordedNativePlaneSupportView

    @classmethod
    def parse(cls, snapshot, attempt):
        try:
            if not isinstance(attempt, RecordedSupportAttempt):
                raise ValueError("Original independent support attempt required")
            attempt = attempt.validated()
            report = attempt.metadata_report.report.to_dict()
            resource = "recorded-native-plane-support/" + report["artifact_id"] + "/" + attempt.choice.plane.plan.plan_sha256
            if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != resource
                    or snapshot.environment_kind != attempt.choice.plane.context.environment_kind
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.revision != hash_value(snapshot.data)):
                raise ValueError("Support envelope/digest differs")
            view = RecordedNativePlaneSupportView.from_dict(snapshot.data,
                request=attempt.request, metadata_report=report,
                metadata_artifact_status=attempt.metadata_parent.to_dict(),
                metadata_job_spec=attempt.metadata_job.to_dict())
            return cls(snapshot, attempt, view)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error

    @staticmethod
    def status_text(status):
        text = {
            "MATCHES_RECORDED_NATIVE_HEADER": "Соответствует только записанному заголовку",
            "NOT_ESTABLISHED": "Поддержка по записанным данным не установлена",
            "UNSUPPORTED_BY_NATIVE_PLANE_ROUTE": "Этот native route не поддерживает записанный тип",
            "EXPLICIT_SELECTOR_REQUIRED": "Нужны полные явные координаты",
            "BLOCKED_BY_EXPLICIT_LIMIT": "Превышен объявленный предел",
        }.get(status, "Неизвестное состояние")
        return text + " [" + str(status) + "]"

    def rows(self):
        d = self.view.to_dict()
        matches = d["matched_dimension_set_indices"]
        byte_count = d["predicted_native_plane_bytes"]
        return (
            ("Состояние — только saved header", self.status_text(d["status"])),
            ("Причина", d["reason_code"] if d["reason_code"] is not None else "Причина не записана [null]"),
            ("Среда", d["environment_kind"]),
            ("Явно запрошенные native индексы", canonical(d["requested_selector"])),
            ("Selector сохранённых metadata", canonical(d["recorded_metadata_selector"])),
            ("Записанные оси / тип / mosaic", d["recorded_axes"] + " / " + d["recorded_pixel_type"] + " / " + canonical(d["recorded_mosaic"])),
            ("Обязательные не-XY оси", canonical(d["required_nonspatial_axes"])),
            ("Отсутствуют / лишние явные оси", canonical(d["missing_explicit_axes"]) + " / " + canonical(d["unexpected_explicit_axes"])),
            ("Совпавшие dimension set indices", "Не установлены [null]" if matches is None else canonical(matches)),
            ("Gray16 storage по записанным XY, байт", "Не вычислен [null]" if byte_count is None else str(byte_count)),
            ("Причина отсутствия byte count", d["predicted_byte_count_reason"] if d["predicted_byte_count_reason"] is not None else "[null]"),
            ("Объявленный предел массива, байт", str(d["declared_max_array_bytes"])),
            ("Текущий CZI / reader", d["current_source_freshness"] + " / " + d["current_reader_identity"]),
            ("Worker admission / native / pixels", d["admission"] + " / " + d["native_worker"] + " / " + d["pixel_read"]),
            ("Pixel coverage / geometry / science", d["pixel_coverage"] + " / " + d["physical_geometry"] + " / " + d["scientific_qualification"]),
            ("Producer metadata — записанный", canonical(d["metadata_provenance"]["producer"])),
            ("SHA256 исходного плана плоскости", d["plane_plan_sha256"]),
        )


@dataclass(frozen=True)
class RecordedSupportReadResult:
    presentation: RecordedSupportPresentation
    workspace_revision: str


@dataclass(frozen=True)
class RecordedSupportReader:
    client: object
    profile_root: Path

    @staticmethod
    def _snapshot(value, resource, environment):
        if (not isinstance(value, Snapshot) or value.resource_id != resource
                or value.environment_kind != environment or value.state != "READY" or value.blockers
                or value.revision != hash_value(value.data)):
            raise failure(ValueError("Independent metadata snapshot mismatch"))
        return value

    def read(self, *, choice, metadata_report, metadata_parent, max_output_bytes, previous=None):
        if not isinstance(choice, RecordedSupportPlaneChoice) or not isinstance(metadata_parent, ArtifactStorageStatus):
            raise failure(ValueError("Explicit original plan and metadata parent required"))
        choice = choice.require_current(self.client)
        original = choice.plane
        context = original.context
        identity = dict(namespace_id=context.profile.project_id,
            source_fingerprint=context.profile.source_fingerprint, environment_kind=context.environment_kind)
        before = self.client.workspace_identity(**identity)
        if before.revision != context.workspace.revision:
            raise failure(ValueError("Original plane workspace differs"))
        profile = load_profile(Path(self.profile_root), expected_fingerprint=context.profile.source_fingerprint)
        source = self.client.snapshot("/v1/profiles/source", force=True)
        if (profile.to_dict() != context.profile.to_dict() or source.resource_id != "source-profile"
                or source.environment_kind != "DOCUMENT_ONLY" or source.state != "READY" or source.blockers
                or source.revision != profile.profile_sha256 or source.data != profile.to_dict()):
            raise failure(ValueError("Full accepted local/server source profile differs"))
        selected = metadata_parent.to_dict()
        aid = selected["spec"]["metadata"]["id"]
        parent_path = "/v1/artifacts/" + quote(aid, safe="")
        parent_snapshot = self._snapshot(self.client.snapshot(parent_path, force=True),
            "artifact/" + aid, context.environment_kind)
        if parent_snapshot.data != selected:
            raise failure(ValueError("Selected independent metadata parent changed"))
        job_id = selected["job_id"]
        if not identifier(job_id):
            raise failure(ValueError("Independent original metadata producer job unavailable"))
        job_path = "/v1/jobs/" + quote(job_id, safe="") + "/spec"
        job_snapshot = self._snapshot(self.client.snapshot(job_path, force=True),
            "job-spec/" + job_id, context.environment_kind)
        attempt = RecordedSupportAttempt.capture(choice=choice, metadata_report=metadata_report,
            metadata_parent=metadata_parent, metadata_job=JobSpec.from_dict(job_snapshot.data),
            max_output_bytes=max_output_bytes)
        if previous is not None:
            if (not isinstance(previous, RecordedSupportReadResult)
                    or previous.workspace_revision != before.revision
                    or previous.presentation.attempt.key != attempt.key):
                raise failure(ValueError("Previous snapshot belongs to another exact support attempt"))
            RecordedSupportPresentation.parse(previous.presentation.snapshot, attempt)
        choice.require_current(self.client)
        status, body = self.client._request("POST", parent_path + "/recorded-native-plane-support",
            body=attempt.request.data_json.encode(), workspace_revision=before.revision,
            etag=None if previous is None else previous.presentation.snapshot.revision,
            require_snapshot_etag=True)
        if status == 304 and previous is not None and body is None:
            snapshot = previous.presentation.snapshot
        elif status == 200 and body is not None:
            snapshot = Snapshot.parse(body)
        else:
            raise failure(ValueError("Support response has no exact original snapshot"))
        result = RecordedSupportPresentation.parse(snapshot, attempt)
        after_parent = self.client.snapshot(parent_path, force=True)
        after_job = self.client.snapshot(job_path, force=True)
        after_source = self.client.snapshot("/v1/profiles/source", force=True)
        after = self.client.workspace_identity(**identity)
        choice.require_current(self.client)
        if (after.revision != before.revision or after_parent != parent_snapshot
                or after_job != job_snapshot or after_source != source):
            raise failure(ValueError("Independent originals or workspace changed during support read"))
        return RecordedSupportReadResult(result, before.revision)
