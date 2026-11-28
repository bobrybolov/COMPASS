"""Read accepted source-declaration -> committed copy REPORT lineage, never CZI/cache bytes.

An exact stored registry command fingerprint and its historical revision are
required. No scan of registry history, filenames, source roots or cache paths.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, identifier, require, validate_command
from .records import sha
from .sources import parse_json
from .queue_contract import hash_value
from .source_contract import RawSourceRecord
from .source_registry import inventory_view
from .input_copy_profile import InputCopyTask, REPORT_LIMIT
from .input_copy_report_contract import InputCopyReportView, FORMAT
from .input_copy_report import read_input_copy_report
from .input_copy_location_contract import InputCopyLocationRequest, InputCopyLocation, FLAGS as LOCATION_FLAGS
from .cached_source_declaration import CachedSourceDeclarationRequest, prepare_cached_source_declaration
from .cached_source_expectation import CachedSourceHashExpectationRequest, prepare_cached_source_hash_expectation

FLAGS = dict(lineage_scope="ACCEPTED_ADMINISTRATIVE_SOURCE_TO_COMMITTED_COPY_REPORT",
    source_read_verification="NOT_VERIFIED", source_registration="DECLARED_NOT_READER_VERIFIED",
    copy_report_integrity="VERIFIED_COMMITTED_REPORT_ONLY",
    current_source_freshness="NOT_REVALIDATED", current_cache_freshness="NOT_REVALIDATED",
    current_location_freshness="NOT_REVALIDATED", current_process_presence="NOT_REVALIDATED",
    current_resource_enforcement="NOT_REVALIDATED", native_format_validation="NOT_RUN",
    physical_geometry="NOT_QUALIFIED", channel_role_mapping="NOT_RESOLVED",
    biological_assignment="ORIGINAL_PLAN_NOT_VERIFIED_BY_LINEAGE",
    import_admission="NOT_GRANTED", source_array_access="NOT_GRANTED",
    mask_array_access="NOT_GRANTED", scientific_execution="NOT_RUN")


@dataclass(frozen=True)
class SourceCopyLineageRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
            "biological_project_id", "source_revision_id", "expected_workspace_revision",
            "expected_registry_revision", "expected_source_manifest_revision", "expected_registration_revision",
            "original_source_command", "expected_source_command_sha256"})
        require(value["schema_version"] == "source-copy-lineage-request/1"
                and all(identifier(value[k]) for k in ("namespace_id", "biological_project_id", "source_revision_id"))
                and isinstance(value["environment_kind"], str) and value["environment_kind"] in {"REAL", "SYNTHETIC"}
                and all(sha(value[k]) for k in ("source_fingerprint", "expected_workspace_revision",
                    "expected_registry_revision", "expected_source_manifest_revision", "expected_registration_revision", "expected_source_command_sha256")),
                "Explicit source/command/registry/recipient lineage identities required.")
        command = value["original_source_command"]
        require(isinstance(command,dict) and isinstance(command.get("environment_kind"),str),
                "Typed source command environment required.")
        validate_command(command)
        closed(command["payload"], {"record", "reason"})
        record = RawSourceRecord.from_dict(command["payload"]["record"]).to_dict()
        require(identifier(command["command_id"]) and sha(command["expected_revision"])
                and command["environment_kind"] == value["environment_kind"] == record["environment_kind"]
                and record["id"] == value["source_revision_id"] and record["read_status"] == "PROVISIONAL"
                and record["read_receipt_id"] is None and isinstance(command["payload"]["reason"], str)
                and value["expected_source_command_sha256"] == hash_value(command),
                "Exact original provisional source command required.",
                code="SOURCE_COPY_LINEAGE_MISMATCH", status=409)
        body = canonical(value)
        require(len(body.encode()) <= 65536, "Complete lineage request exceeds existing HTTP byte budget.",
                code="COMMAND_TOO_LARGE", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return hash_value(self.to_dict())


def _provenance(command):
    try:
        value = parse_json(command["payload"]["reason"].encode(), "source-copy-provenance")
    except ValueError as error:
        from .contracts import ContractError
        raise ContractError("SOURCE_COPY_LINEAGE_NOT_ESTABLISHED",
            "This administrative source has no structured copy lineage.",status=501) from error
    require(isinstance(value, dict) and isinstance(value.get("schema_version"),str) and value.get("schema_version") in {
            "cached-source-declaration-provenance/1", "cached-source-hash-expectation-provenance/1"},
            "This source has no supported explicit copy lineage.",
            code="SOURCE_COPY_LINEAGE_NOT_ESTABLISHED", status=501)
    require(canonical(value) == command["payload"]["reason"], "Canonical complete copy lineage required.",
            code="SOURCE_COPY_LINEAGE_MISMATCH", status=409)
    return value


def _rebuild(request, report):
    r = request.to_dict()
    command = r["original_source_command"]
    p = _provenance(command)
    try:
        original = InputCopyLocationRequest.from_dict(p["original_location_request"])
        task = InputCopyTask.from_dict(p["copy_task"])
        report = InputCopyReportView.from_dict(report.to_dict())
        original.require_report(report)
        location = InputCopyLocation.from_dict(dict(schema_version="input-copy-location/1",
            state="OBSERVED_CACHED_FILE_METADATA", request=original.to_dict(),
            request_sha256=original.sha256, copy_report=report.to_dict(),
            location=p["recorded_cache_metadata"],
            expected_content_sha256=p["recorded_copy_content_sha256"], **LOCATION_FLAGS)).require_original(original, task)
        record = command["payload"]["record"]
        declaration = CachedSourceDeclarationRequest.from_dict(dict(
            schema_version="cached-source-declaration-request/1", copy_task=task.to_dict(),
            location_request=original.to_dict(), location=location.to_dict(),
            biological_project_id=r["biological_project_id"], expected_registry_revision=command["expected_revision"],
            source_revision_id=record["id"], source_registry_id=record["registry_id"],
            intended_reader=record["reader"], command_id=command["command_id"], reason=p["user_reason"]))
        expectation = None
        if p["schema_version"] == "cached-source-hash-expectation-provenance/1":
            selected = CachedSourceHashExpectationRequest.from_dict(dict(
                schema_version="cached-source-hash-expectation-request/1",
                declaration_request=declaration.to_dict(), declared_expected_sha256=record["content_sha256"]))
            rebuilt = prepare_cached_source_hash_expectation(selected).to_dict()
            expectation = selected.sha256
        else:
            rebuilt = prepare_cached_source_declaration(declaration).to_dict()
        require(rebuilt["command"] == command and location.sha256 == p["recorded_location_sha256"]
                and declaration.sha256 == p["declaration_request_sha256"]
                and original.to_dict()["namespace_id"] == r["namespace_id"]
                and original.to_dict()["source_fingerprint"] == r["source_fingerprint"]
                and original.to_dict()["environment_kind"] == r["environment_kind"],
                "Registered source command differs from full original copy lineage.",
                code="SOURCE_COPY_LINEAGE_MISMATCH", status=409)
        return declaration.sha256, expectation
    except (KeyError, TypeError, AttributeError) as error:
        from .contracts import ContractError
        raise ContractError("SOURCE_COPY_LINEAGE_MISMATCH",
            "Registered source has incomplete original copy lineage.", status=409) from error


@dataclass(frozen=True)
class SourceCopyLineage:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "request", "request_sha256", "registration_receipt",
            "registration_manifest_revision", "current_manifest_revision", "source_record",
            "copy_report", "declaration_request_sha256", "hash_expectation_request_sha256"} | set(FLAGS))
        require(value["schema_version"] == "source-copy-lineage/1"
                and all(value[k] == v for k, v in FLAGS.items()), "Lineage cannot promote read/scientific claims.")
        request = SourceCopyLineageRequest.from_dict(value["request"]); r = request.to_dict()
        receipt = value["registration_receipt"]
        closed(receipt, {"command_id", "accepted", "job_id", "plan_id", "new_revision", "environment_kind", "blockers"})
        require(receipt["accepted"] is True and receipt == dict(command_id=r["original_source_command"]["command_id"], accepted=True,
                job_id=None, plan_id=None, new_revision=r["expected_registration_revision"],
                environment_kind=r["environment_kind"], blockers=[])
                and value["request_sha256"] == request.sha256
                and all(sha(value[k]) for k in ("registration_manifest_revision", "current_manifest_revision"))
                and value["current_manifest_revision"] == r["expected_source_manifest_revision"]
                and value["source_record"] == r["original_source_command"]["payload"]["record"],
                "Lineage receipt/source record differs from original declaration.",
                code="SOURCE_COPY_LINEAGE_MISMATCH", status=409)
        report = InputCopyReportView.from_dict(value["copy_report"])
        declaration, expectation = _rebuild(request, report)
        require(value["declaration_request_sha256"] == declaration
                and value["hash_expectation_request_sha256"] == expectation,
                "Lineage original request digest differs.", code="SOURCE_COPY_LINEAGE_MISMATCH", status=409)
        body = canonical(value); require(len(body.encode()) <= 262144, "Bounded complete source copy lineage required.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return hash_value(self.to_dict())

    def require_request(self, request):
        request = SourceCopyLineageRequest.from_dict(request.to_dict())
        checked = type(self).from_dict(self.to_dict())
        require(checked.to_dict()["request"] == request.to_dict(), "Independent source lineage request required.",
                code="SOURCE_COPY_LINEAGE_MISMATCH", status=409)
        return self


def read_source_copy_lineage(registry, store, *, profile, workspace_revision, project_id, source_id, request):
    request = SourceCopyLineageRequest.from_dict(request.to_dict()); r = request.to_dict()
    require(r["namespace_id"] == profile.project_id and r["source_fingerprint"] == profile.source_fingerprint
            and r["environment_kind"] == registry.environment_kind and r["biological_project_id"] == project_id
            and r["source_revision_id"] == source_id and r["expected_workspace_revision"] == workspace_revision,
            "Source lineage recipient changed.", code="SOURCE_COPY_LINEAGE_MISMATCH", status=409)
    revision, state = registry._state()
    require(revision == r["expected_registry_revision"], "Refresh registry before source lineage read.",
            code="STALE_SOURCE_COPY_LINEAGE", status=409)
    original_command = r["original_source_command"]
    server_command = json.loads(canonical(original_command))
    server_command["payload"]["project_id"] = project_id
    fingerprint = sha256(canonical(dict(action="register_source_revision", command=server_command)).encode()).hexdigest()
    row = registry.db.execute("SELECT fingerprint,receipt FROM commands WHERE id=?",
        (original_command["command_id"],)).fetchone()
    require(row is not None and row[0] == fingerprint, "Exact source command was not accepted by this registry.",
            code="SOURCE_COPY_COMMAND_NOT_ACCEPTED", status=409)
    receipt = json.loads(row[1])
    require(receipt["new_revision"] == r["expected_registration_revision"],
            "Original source registration revision differs.", code="SOURCE_COPY_LINEAGE_MISMATCH", status=409)
    current = inventory_view(state, project_id)
    record = original_command["payload"]["record"]
    require(current["source_manifest_revision"] == r["expected_source_manifest_revision"]
            and record in current["source_revisions"], "Source revision is no longer current.",
            code="STALE_SOURCE_COPY_LINEAGE", status=409)
    historical = registry.read(r["expected_registration_revision"])["data"]
    old_inventory = inventory_view(historical, project_id)
    manifest = historical["source_manifests"][old_inventory["source_manifest_revision"]]
    require(record in old_inventory["source_revisions"] and manifest["reason"] == original_command["payload"]["reason"],
            "Historical source declaration differs.", code="SOURCE_COPY_LINEAGE_MISMATCH", status=409)
    p = _provenance(original_command)
    require(isinstance(p.get("original_location_request"),dict),
            "Source copy lineage lacks its independent request.",code="SOURCE_COPY_LINEAGE_MISMATCH",status=409)
    original = InputCopyLocationRequest.from_dict(p["original_location_request"])
    status = store.get_committed_bounded(original.to_dict()["artifact_id"],
        expected_spec_sha256=original.to_dict()["expected_spec_sha256"],
        expected_manifest_sha256=original.to_dict()["expected_manifest_sha256"],
        expected_content_sha256=original.to_dict()["expected_content_sha256"],
        max_payload_bytes=REPORT_LIMIT, allowed_roles={"REPORT"}, allowed_formats={FORMAT})
    require(status["state"] == "COMMITTED", "Original copy REPORT is unavailable.",
            code="ARTIFACT_REPORT_NOT_AVAILABLE", status=409)
    report = InputCopyReportView.from_dict(read_input_copy_report(store, status))
    declaration, expectation = _rebuild(request, report)
    return SourceCopyLineage.from_dict(dict(schema_version="source-copy-lineage/1",
        request=r, request_sha256=request.sha256, registration_receipt=receipt,
        registration_manifest_revision=old_inventory["source_manifest_revision"],
        current_manifest_revision=current["source_manifest_revision"], source_record=record,
        copy_report=report.to_dict(), declaration_request_sha256=declaration,
        hash_expectation_request_sha256=expectation, **FLAGS)).require_request(request)
