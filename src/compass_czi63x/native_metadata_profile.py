"""Future owned native metadata artifact format; no dispatcher or API grant."""
from hashlib import sha256
from .contracts import ContractError, canonical, closed, require
from .sources import SourceError,parse_json
from .artifact_storage_contract import ArtifactSpec
from .artifact_staging import read_json_payload
from .native_metadata_operation import (NativeMetadataPlan, OPERATION, ENVELOPE_BYTE_LIMIT,
    PLAN_BYTE_LIMIT, require_current_native_metadata_plan, validate_native_metadata_success)
from .byte_io_profile import current_plan as current_byte_plan, require_observation_current
from .source_registry import inventory_view

VALIDATOR = "declared-native-metadata-report-json-v1"
FILENAME = "native-metadata.json"


def task_spec(plan):
    plan = NativeMetadataPlan.from_dict(plan.to_dict())
    return {"operation": OPERATION, "plan": plan.to_dict()}


def report_spec(plan):
    plan = NativeMetadataPlan.from_dict(plan.to_dict())
    value = plan.to_dict()
    source = plan.source_plan.to_dict()
    return ArtifactSpec.from_dict(dict(
        schema_version="artifact-spec/1", logical_key="declared-native-metadata",
        expected_unit_key="native-metadata-plan-" + plan.plan_sha256,
        task_spec_sha256=sha256(canonical(task_spec(plan)).encode()).hexdigest(),
        validator_id=VALIDATOR,
        byte_limit=value["output_limits"]["max_output_bytes"] + ENVELOPE_BYTE_LIMIT + PLAN_BYTE_LIMIT + 1024,
        metadata=dict(id="native-metadata-proof-" + plan.plan_sha256, role="REPORT",
            format="declared-native-metadata-report+json/1", dtype="json", axes=[],
            unit="not_applicable", grid_id=None, domain_ids=[], transform_ids=[],
            dependency_ids=[source["source_fingerprint"], source["registry_revision"],
                            source["source_manifest_revision"], plan.plan_sha256],
            environment_kind=source["source_record"]["environment_kind"]),
        geometry=dict(grid=None, related_grids=[], transforms=[], domains=[]))).to_dict()


def current_plan(registry, profile, plan):
    revision, state = registry._state()
    plan = require_current_native_metadata_plan(plan,
        inventory_view(state, plan.source_plan.to_dict()["project_id"]),
        namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
        registry_revision=revision)
    # Existing byte gates: declared SHA, usable status, filename, explicit file budget.
    current_byte_plan(registry, profile, plan.source_plan)
    return plan


def _payload(spec, path):
    raw = read_json_payload(path, limit=spec["byte_limit"])
    try:
        value=parse_json(raw,"native metadata report")
    except SourceError as error:
        raise ContractError("NATIVE_METADATA_REPORT_INVALID","Invalid native metadata JSON.") from error
    closed(value, {"schema_version", "plan", "result"})
    require(value["schema_version"] == "declared-native-metadata-report/1"
            and canonical(value).encode() == raw, "Canonical native metadata report required.",
            code="NATIVE_METADATA_REPORT_INVALID")
    plan = NativeMetadataPlan.from_dict(value["plan"])
    require(spec == report_spec(plan), "Native metadata artifact spec differs from its plan.",
            code="NATIVE_METADATA_REPORT_INVALID")
    validate_native_metadata_success(plan, value["result"])
    return plan, value["result"]


def native_metadata_report_validators(registry, profile):
    def validate(spec, files):
        require(set(files) == {FILENAME}, "Exact native metadata output filename required.",
                code="NATIVE_METADATA_REPORT_INVALID")
        plan, result = _payload(spec, files[FILENAME])
        require(result["environment_kind"] == registry.environment_kind,
                "Native metadata environment differs from its writer.",
                code="NATIVE_METADATA_REPORT_INVALID")

    def check_acceptance(spec, directory):
        # A stale/offline raw source never makes historical immutable bytes CORRUPT.
        plan, result = _payload(spec, directory / FILENAME)
        require(result["environment_kind"] == registry.environment_kind,
                "Native metadata environment differs from its writer.",
                code="NATIVE_METADATA_REPORT_INVALID")
        current_plan(registry, profile, plan)
        require_observation_current(plan.source_plan, result["byte_after"])

    validate.requires_owned_job = True
    validate.check_acceptance = check_acceptance
    return {VALIDATOR: validate}


def plan_from_spec(spec, profile):
    from .native_metadata_admission import SCOPE,WORKER_PROFILE,RUNTIME_PROFILE
    closed(spec["task_spec"], {"operation","plan"})
    require(spec["task_spec"]["operation"] == OPERATION,
            "Exact native metadata operation required.",code="JOB_PROFILE_MISMATCH")
    plan = NativeMetadataPlan.from_dict(spec["task_spec"]["plan"])
    source = plan.source_plan.to_dict()
    require(spec["scope"] == SCOPE
            and spec["namespace_id"] == profile.project_id == source["namespace_id"]
            and spec["source_fingerprint"] == profile.source_fingerprint == source["source_fingerprint"]
            and spec["environment_kind"] == source["source_record"]["environment_kind"]
            and spec["worker_profile_id"] == WORKER_PROFILE and spec["runtime_profile_id"] == RUNTIME_PROFILE
            and spec["expected_artifacts"] == [report_spec(plan)] and not spec["expected_child_ids"],
            "Exact native metadata job/profile binding required.",code="JOB_PROFILE_MISMATCH")
    return plan
