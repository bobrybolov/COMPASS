"""Owned native-plane hash report; validation alone grants no worker or API admission.

Content validation is historical and does not stat source files. Current-input
checks run only before a future controller acceptance, never during cached get().
"""
from hashlib import sha256
from .contracts import ContractError, canonical, closed, require
from .sources import SourceError, parse_json
from .artifact_storage_contract import ArtifactSpec
from .artifact_staging import read_json_payload
from .native_plane_operation import (
    NativePlaneObservationPlan, OPERATION, ENVELOPE_BYTE_LIMIT,
    require_current_native_plane_plan)
from .native_plane_contract import validate_native_plane_success
from .byte_io_profile import current_plan as current_byte_plan, require_observation_current
from .source_registry import inventory_view

VALIDATOR = "declared-native-plane-report-json-v1"
FILENAME = "native-plane-observation.json"
PLAN_BYTE_LIMIT = 32768


def task_spec(plan):
    plan = NativePlaneObservationPlan.from_dict(plan.to_dict())
    return {"operation": OPERATION, "plan": plan.to_dict()}


def report_spec(plan):
    plan = NativePlaneObservationPlan.from_dict(plan.to_dict())
    source = plan.source_plan.to_dict()
    return ArtifactSpec.from_dict(dict(
        schema_version="artifact-spec/1", logical_key="declared-native-plane-observation",
        expected_unit_key="native-plane-plan-" + plan.plan_sha256,
        task_spec_sha256=sha256(canonical(task_spec(plan)).encode()).hexdigest(),
        validator_id=VALIDATOR,
        byte_limit=plan.to_dict()["max_metadata_bytes"] + ENVELOPE_BYTE_LIMIT + PLAN_BYTE_LIMIT + 1024,
        metadata=dict(id="native-plane-proof-" + plan.plan_sha256, role="REPORT",
            format="declared-native-plane-report+json/1", dtype="json", axes=[],
            unit="not_applicable", grid_id=None, domain_ids=[], transform_ids=[],
            dependency_ids=[source["source_fingerprint"], source["registry_revision"],
                            source["source_manifest_revision"], plan.plan_sha256],
            environment_kind=source["source_record"]["environment_kind"]),
        geometry=dict(grid=None, related_grids=[], transforms=[], domains=[]))).to_dict()


def current_plan(registry, profile, plan):
    revision, state = registry._state()
    plan = require_current_native_plane_plan(plan,
        inventory_view(state, plan.source_plan.to_dict()["project_id"]),
        namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
        registry_revision=revision)
    current_byte_plan(registry, profile, plan.source_plan)
    return plan


def _payload(spec, path):
    raw = read_json_payload(path, limit=spec["byte_limit"])
    try:
        payload = parse_json(raw, "native plane observation report")
    except SourceError as error:
        raise ContractError("NATIVE_PLANE_REPORT_INVALID", "Invalid native plane report JSON.") from error
    closed(payload, {"schema_version", "plan", "result"})
    require(payload["schema_version"] == "declared-native-plane-report/1"
            and canonical(payload).encode() == raw, "Canonical native plane report required.",
            code="NATIVE_PLANE_REPORT_INVALID")
    plan = NativePlaneObservationPlan.from_dict(payload["plan"])
    require(canonical(spec) == canonical(report_spec(plan)), "Native plane report spec differs from immutable plan.",
            code="NATIVE_PLANE_REPORT_INVALID")
    validate_native_plane_success(plan, payload["result"])
    return plan, payload["result"]


def native_plane_report_validators(registry, profile):
    def validate(spec, files):
        require(set(files) == {FILENAME}, "Exact native plane report filename required.",
                code="NATIVE_PLANE_REPORT_INVALID")
        plan, result = _payload(spec, files[FILENAME])
        require(result["environment_kind"] == registry.environment_kind,
                "Native plane report environment differs from its writer.",
                code="NATIVE_PLANE_REPORT_INVALID")

    def check_acceptance(spec, directory):
        plan, result = _payload(spec, directory / FILENAME)
        require(result["environment_kind"] == registry.environment_kind,
                "Native plane report environment differs from its writer.",
                code="NATIVE_PLANE_REPORT_INVALID")
        current_plan(registry, profile, plan)
        require_observation_current(plan.source_plan, result["byte_after"])

    validate.requires_owned_job = True
    validate.check_acceptance = check_acceptance
    return {VALIDATOR: validate}


def plan_from_spec(spec, profile):
    """Exact future job binding; no operation registration or admission."""
    from .native_plane_admission import SCOPE, WORKER_PROFILE, RUNTIME_PROFILE
    closed(spec["task_spec"], {"operation", "plan"})
    require(spec["task_spec"]["operation"] == OPERATION,
            "Exact native plane operation required.", code="JOB_PROFILE_MISMATCH")
    plan = NativePlaneObservationPlan.from_dict(spec["task_spec"]["plan"])
    source = plan.source_plan.to_dict()
    require(spec["scope"] == SCOPE
            and spec["namespace_id"] == profile.project_id == source["namespace_id"]
            and spec["source_fingerprint"] == profile.source_fingerprint == source["source_fingerprint"]
            and spec["environment_kind"] == source["source_record"]["environment_kind"]
            and spec["worker_profile_id"] == WORKER_PROFILE and spec["runtime_profile_id"] == RUNTIME_PROFILE
            and canonical(spec["expected_artifacts"]) == canonical([report_spec(plan)])
            and not spec["expected_child_ids"] and plan.to_dict()["plane_limits"]["decoder_cores"] == 1,
            "Exact single-core native plane job/profile binding required.", code="JOB_PROFILE_MISMATCH")
    return plan
