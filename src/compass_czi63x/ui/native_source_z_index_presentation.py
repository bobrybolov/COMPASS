"""Independent literal Source-Z presentation/READ_RPC; never a physical grid."""
from dataclasses import dataclass
from pathlib import Path
import re
from urllib.parse import quote

from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import ContractError, canonical, require
from compass_czi63x.metadata_scalar_extraction import XmlExtractionLimits
from compass_czi63x.native_source_z_index import (
    NativeSourceZIndexRequest, NativeSourceZIndexView,
    MAX_CAPTURED_RECORDS, MAX_OUTPUT_BYTES)
from compass_czi63x.queue_contract import JobSpec, hash_value
from compass_czi63x.sources import load_profile
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import ClientError, Snapshot
from .native_report_presentation import NativeReportPresentation
from .native_geometry_metadata_presentation import (
    GeometryMetadataAttempt, checked_snapshot, endpoint, wire_body)


def failure(error):
    if isinstance(error, ClientError):
        return error
    if isinstance(error, ContractError):
        return ClientError(error.code, error.message_ru, status=error.status)
    return ClientError("UI_SOURCE_Z_ORIGINALS_INVALID",
        "Исходные записи, явный выбор осей или полный ответ не совпали.", status=409)


def parse_selector_text(axis, text):
    require(type(text) is str and text != "",
        "Нужно явно задать каждую исходную ось; пустое поле не означает ноль.",
        code="UI_SOURCE_Z_SELECTOR_NOT_PROVIDED")
    require(len(text) <= 20 and re.fullmatch(r"[+-]?(?:0|[1-9][0-9]*)", text) is not None,
        "Нужен целый исходный индекс без дробей, пробелов или округления.",
        code="UI_SOURCE_Z_SELECTOR_INVALID")
    value = int(text)
    require(-(2**63) <= value <= 2**63 - 1 and (axis != "M" or value >= 0),
        "Индекс вне допустимого int64; индекс мозаики M не может быть отрицательным.",
        code="UI_SOURCE_Z_SELECTOR_INVALID")
    return value


def capacities(limits, max_captured_records, max_output_bytes):
    checked = XmlExtractionLimits.from_dict(limits).to_dict()
    require(type(max_captured_records) is int and 1 <= max_captured_records <= MAX_CAPTURED_RECORDS
        and type(max_output_bytes) is int and 1 <= max_output_bytes <= MAX_OUTPUT_BYTES,
        "Предел записей и размер полного ответа должны быть заданы явно.",
        code="UI_SOURCE_Z_CAPACITY_NOT_PROVIDED")
    return checked


@dataclass(frozen=True)
class SourceZIndexAttempt:
    anchor: GeometryMetadataAttempt
    request: NativeSourceZIndexRequest
    endpoint: tuple
    cache_generation: int

    @classmethod
    def capture(cls, *, anchor, selector, max_captured_records, max_output_bytes,
                connection_endpoint, cache_generation):
        require(isinstance(anchor, GeometryMetadataAttempt),
            "Independent full metadata anchor required.", code="UI_SOURCE_Z_ANCHOR_REQUIRED", status=409)
        anchor = anchor.validated()
        require(type(connection_endpoint) is tuple and bool(connection_endpoint)
            and type(cache_generation) is int and cache_generation >= 0,
            "Independent endpoint/cache context required.", code="UI_SOURCE_Z_CONTEXT_REQUIRED", status=409)
        require(anchor.request.to_dict()["max_output_bytes"] == max_output_bytes,
            "Anchor and full snapshot capacity differ.", code="UI_SOURCE_Z_CAPACITY_MISMATCH", status=409)
        request = NativeSourceZIndexRequest.from_dict(dict(
            schema_version="native-source-z-index-request/1",
            metadata_request=anchor.request.to_dict(), selector=selector,
            max_captured_records=max_captured_records, max_output_bytes=max_output_bytes))
        return cls(anchor, request, connection_endpoint, cache_generation)

    def validated(self):
        options = self.request.to_dict()
        rebuilt = type(self).capture(anchor=self.anchor, selector=options["selector"],
            max_captured_records=options["max_captured_records"],
            max_output_bytes=options["max_output_bytes"],
            connection_endpoint=self.endpoint, cache_generation=self.cache_generation)
        require(rebuilt.request.data_json == self.request.data_json,
            "Source-Z request differs from independent full anchor.",
            code="UI_SOURCE_Z_ATTEMPT_CHANGED", status=409)
        return rebuilt

    @property
    def key(self):
        return hash_value(dict(anchor=self.anchor.key, request=self.request.to_dict(),
            endpoint=self.endpoint, cache_generation=self.cache_generation))


@dataclass(frozen=True)
class SourceZIndexPresentation:
    snapshot: Snapshot
    attempt: SourceZIndexAttempt
    view: NativeSourceZIndexView

    @classmethod
    def parse(cls, snapshot, attempt):
        try:
            require(isinstance(attempt, SourceZIndexAttempt),
                "Independent Source-Z attempt required.", code="UI_SOURCE_Z_ATTEMPT_REQUIRED")
            attempt = attempt.validated()
            saved = attempt.anchor.report.report.to_dict()
            checked_snapshot(snapshot, "native-source-z-index/" + saved["artifact_id"],
                saved["environment_kind"])
            require(len(canonical(wire_body(snapshot)).encode()) <=
                attempt.request.to_dict()["max_output_bytes"],
                "Whole Source-Z snapshot exceeds the explicit bound.",
                code="SOURCE_Z_INDEX_OUTPUT_LIMIT", status=413)
            view = NativeSourceZIndexView.from_dict(snapshot.data, request=attempt.request,
                report=attempt.anchor.report.report, dictionary=attempt.anchor.dictionary.dictionary)
            return cls(snapshot, attempt, view)
        except (ContractError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error

    def validated(self):
        checked = type(self).parse(self.snapshot, self.attempt)
        require(type(self.view) is NativeSourceZIndexView
            and self.view.data_json == checked.view.data_json,
            "Stored Source-Z view differs from independently validated snapshot.",
            code="UI_SOURCE_Z_VIEW_CHANGED", status=409)
        return checked


@dataclass(frozen=True)
class SourceZIndexReadResult:
    presentation: SourceZIndexPresentation
    endpoint: tuple
    cache_generation: int


@dataclass(frozen=True)
class SourceZIndexReader:
    client: object
    profile_root: Path

    def read(self, *, report, parent, namespace_id, fingerprint, selector, limits,
             max_captured_records, max_output_bytes, project_id=None, previous=None,
             selection_guard=None):
        try:
            def selection():
                require(selection_guard is None or selection_guard() is True,
                    "Source-Z selection was revoked.", code="UI_SOURCE_Z_READ_REVOKED", status=409)
            selection()
            limits = capacities(limits, max_captured_records, max_output_bytes)
            require(isinstance(report, NativeReportPresentation) and isinstance(parent, ArtifactStorageStatus),
                "Independent retained full report and parent required.", code="UI_SOURCE_Z_ANCHOR_REQUIRED")
            saved = report.report.to_dict()
            selected = ArtifactStorageStatus.from_dict(parent.to_dict()).to_dict()
            require(selected["state"] == "COMMITTED" and selected["reason_code"] is None
                and selected["descriptor"] is not None
                and selected["spec"]["metadata"]["id"] == saved["artifact_id"],
                "Exact independent COMMITTED metadata parent required.", code="UI_SOURCE_Z_PARENT_REQUIRED")
            report = NativeReportPresentation.from_snapshot(Snapshot(
                "artifact-report/" + saved["artifact_id"], hash_value(saved),
                saved["environment_kind"], "READY", canonical(saved), "[]"),
                parent=parent, namespace_id=namespace_id, fingerprint=fingerprint)
            require(project_id is None or report.source["project_id"] == project_id,
                "Retained report belongs to another project.", code="UI_SOURCE_Z_PROJECT_CHANGED", status=409)
            original_endpoint = endpoint(self.client)
            generation = self.client.snapshot_cache_info()["generation"]
            identity = dict(namespace_id=namespace_id, source_fingerprint=fingerprint,
                environment_kind=saved["environment_kind"])
            profile = load_profile(Path(self.profile_root), expected_fingerprint=fingerprint)
            require(profile.project_id == namespace_id, "Foreign source namespace.")

            def guard():
                selection()
                require(endpoint(self.client) == original_endpoint
                    and self.client.snapshot_cache_info()["generation"] == generation,
                    "Source-Z endpoint/cache changed.", code="UI_SOURCE_Z_READ_REVOKED", status=409)

            def workspace():
                guard()
                try:
                    value = self.client.workspace_identity(**identity)
                except Exception:
                    guard()
                    raise
                guard()
                value = WorkspaceIdentityView.from_dict(value.to_dict())
                require(all(value.to_dict()[k] == v for k, v in identity.items()),
                    "Full Source-Z workspace identity differs.",
                    code="UI_SOURCE_Z_WORKSPACE_CHANGED", status=409)
                return value

            before = workspace()

            def http(call, *args, **kwargs):
                guard()
                try:
                    value = call(*args, **kwargs)
                except Exception:
                    guard()
                    raise
                guard()
                require(workspace().to_dict() == before.to_dict(),
                    "Full workspace changed during Source-Z read.",
                    code="UI_SOURCE_Z_WORKSPACE_CHANGED", status=409)
                require(load_profile(Path(self.profile_root), expected_fingerprint=fingerprint).to_dict()
                    == profile.to_dict(), "Accepted local profile changed.",
                    code="UI_SOURCE_Z_PROFILE_CHANGED", status=409)
                return value

            source = http(self.client.snapshot, "/v1/profiles/source", force=True)
            dictionary = http(self.client.snapshot, "/v1/profiles/metadata-dictionary", force=True)
            job_path = "/v1/jobs/" + quote(selected["job_id"], safe="") + "/spec"
            producer = checked_snapshot(http(self.client.snapshot, job_path, force=True),
                "job-spec/" + selected["job_id"], identity["environment_kind"])
            anchor = GeometryMetadataAttempt.capture(report=report, parent=parent,
                job=JobSpec.from_dict(producer.data), profile=profile, workspace=before,
                profile_snapshot=source, dictionary_snapshot=dictionary,
                limits=limits, max_output_bytes=max_output_bytes)
            attempt = SourceZIndexAttempt.capture(anchor=anchor, selector=selector,
                max_captured_records=max_captured_records, max_output_bytes=max_output_bytes,
                connection_endpoint=original_endpoint, cache_generation=generation)
            if previous is not None:
                require(isinstance(previous, SourceZIndexReadResult)
                    and previous.endpoint == original_endpoint
                    and previous.cache_generation == generation
                    and previous.presentation.attempt.key == attempt.key,
                    "Previous Source-Z snapshot belongs to another full attempt.",
                    code="UI_SOURCE_Z_PREVIOUS_STALE", status=409)
                previous.presentation.validated()
                SourceZIndexPresentation.parse(previous.presentation.snapshot, attempt)
            path = "/v1/artifacts/" + quote(saved["artifact_id"], safe="") + "/source-z-index"
            status, body = http(self.client._request, "POST", path,
                body=attempt.request.data_json.encode(), workspace_revision=before.revision,
                require_snapshot_etag=True,
                etag=None if previous is None else previous.presentation.snapshot.revision)
            if status == 304 and body is None and previous is not None:
                snapshot = previous.presentation.snapshot
            elif status == 200 and body is not None:
                snapshot = Snapshot.parse(body)
            else:
                raise ValueError("Exact complete Source-Z snapshot required.")
            presentation = SourceZIndexPresentation.parse(snapshot, attempt)
            after_job = http(self.client.snapshot, job_path, force=True)
            after_source = http(self.client.snapshot, "/v1/profiles/source", force=True)
            after_dictionary = http(self.client.snapshot, "/v1/profiles/metadata-dictionary", force=True)
            require(after_job == producer and after_source == source and after_dictionary == dictionary
                and workspace().to_dict() == before.to_dict(),
                "Independent Source-Z originals changed.",
                code="UI_SOURCE_Z_ORIGINALS_CHANGED", status=409)
            guard()
            return SourceZIndexReadResult(presentation, original_endpoint, generation)
        except (ContractError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error
