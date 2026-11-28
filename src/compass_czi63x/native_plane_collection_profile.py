"""Separate RAW_NATIVE collection storage validator; no worker admission.

A collection is a container of individually named native arrays, not a new array
axis or a physical stack. Aggregate dtype/axes are explicitly not assigned;
every member preserves its own exact native representation in the report.
"""
from hashlib import sha256

from .artifact_storage_contract import ArtifactSpec
from .artifact_staging import hash_regular, read_json_payload
from .byte_io_profile import require_observation_current
from .contracts import ContractError, canonical, require
from .native_plane_collection_plan import NativePlaneCollectionPlan, OPERATION
from .native_plane_collection_contract import (
    REPORT_FILENAME, member_filename, validate_collection_success)
from .native_plane_profile import current_plan as current_original_plane_plan
from .sources import parse_json, SourceError

PLAN_FILENAME = "native-plane-collection-plan.json"
VALIDATOR = "raw-native-plane-collection-v1"
ERROR = "NATIVE_COLLECTION_STORAGE_INVALID"
MAX_PLAN_BYTES = 2 * 1024 * 1024


def _check(condition, message):
    require(condition, message, code=ERROR)


def task_spec(plan):
    plan = NativePlaneCollectionPlan.from_dict(plan.to_dict())
    return dict(operation=OPERATION, plan=plan.to_dict())


def collection_spec(plan):
    plan = NativePlaneCollectionPlan.from_dict(plan.to_dict())
    source = plan.source_plan.to_dict()
    total_cap = plan.to_dict()["max_staged_bytes"] + len(plan.data_json.encode())
    _check(total_cap < 2**63, "Collection artifact capacity exceeds signed storage accounting.")
    return ArtifactSpec.from_dict(dict(
        schema_version="artifact-spec/1", logical_key="raw-native-plane-collection",
        expected_unit_key="native-plane-collection-" + plan.plan_sha256,
        task_spec_sha256=sha256(canonical(task_spec(plan)).encode()).hexdigest(),
        validator_id=VALIDATOR,
        # The explicit private-staging budget covers all arrays and the report.
        # This immutable plan is persisted separately with an exact known size.
        byte_limit=total_cap,
        metadata=dict(id="raw-native-collection-" + plan.plan_sha256,
            role="RAW_NATIVE", format="raw-native-plane-collection/1",
            dtype="per_member_native_uint16_endian_recorded_in_manifest", axes=[],
            unit="native_digital_value_calibration_unresolved", grid_id=None,
            domain_ids=[], transform_ids=[],
            dependency_ids=[source["source_fingerprint"], source["registry_revision"],
                source["source_manifest_revision"], plan.source_plan.plan_sha256,
                plan.sequence.plan_sha256, plan.plan_sha256],
            environment_kind=source["source_record"]["environment_kind"]),
        geometry=dict(grid=None, related_grids=[], transforms=[], domains=[]))).to_dict()


def _json(path, *, limit):
    raw = read_json_payload(path, limit=limit)
    try:
        value = parse_json(raw, "native plane collection storage")
    except SourceError as error:
        raise ContractError(ERROR, "Invalid collection storage JSON.") from error
    _check(canonical(value).encode() == raw, "Canonical collection JSON required.")
    return value


def collection_filenames(plan):
    plan = NativePlaneCollectionPlan.from_dict(plan.to_dict())
    return (PLAN_FILENAME, REPORT_FILENAME) + tuple(
        member_filename(index) for index, _ in enumerate(plan.sequence.plans()))


def validate_collection_files(spec, files):
    """Stream independent regular payloads; no NumPy, decoder, raw or DB access."""
    spec = ArtifactSpec.from_dict(spec).to_dict()
    _check(isinstance(files, dict) and PLAN_FILENAME in files and REPORT_FILENAME in files,
           "Explicit collection plan and report files required.")
    plan = NativePlaneCollectionPlan.from_dict(_json(files[PLAN_FILENAME], limit=MAX_PLAN_BYTES))
    _check(set(files) == set(collection_filenames(plan)),
           "All and only the declared flat collection files are required.")
    _check(canonical(spec) == canonical(collection_spec(plan)),
           "Collection storage spec differs from the exact immutable plan.")
    report = _json(files[REPORT_FILENAME], limit=plan.to_dict()["max_report_bytes"])
    validate_collection_success(plan, report)
    total = len(plan.data_json.encode()) + len(canonical(report).encode())
    for original, member in zip(plan.sequence.plans(), report["members"]):
        size, digest = hash_regular(files[member["storage"]["filename"]],
            limit=original.to_dict()["plane_limits"]["max_array_bytes"])
        _check(size == member["storage"]["size_bytes"]
               and digest == member["storage"]["sha256"],
               "Streamed collection member differs from its recorded bytes.")
        total += size
    _check(total <= spec["byte_limit"], "Collection exceeds its immutable artifact byte capacity.")
    return plan, report


def current_collection_plan(registry, profile, plan):
    plan = NativePlaneCollectionPlan.from_dict(plan.to_dict())
    # Collection validation already requires byte-identical source plans and
    # reader identities for all members. The common input fence is checked once.
    current_original_plane_plan(registry, profile, plan.sequence.plans()[0])
    return plan


def collection_validators(registry, profile):
    def validate(spec, files):
        plan, report = validate_collection_files(spec, files)
        _check(plan.source_plan.to_dict()["source_record"]["environment_kind"] == registry.environment_kind,
               "Collection environment differs from its writer.")

    def check_acceptance(spec, directory):
        # Read the bounded plan to establish the complete exact file inventory.
        plan = NativePlaneCollectionPlan.from_dict(_json(directory / PLAN_FILENAME, limit=MAX_PLAN_BYTES))
        # ArtifactStore._inspect verifies the sealed controller manifest, ticket,
        # full inventory and hashes before this hook. It is not a member payload.
        payload_names = {p.name for p in directory.iterdir()} - {"manifest.json"}
        _check(payload_names == set(collection_filenames(plan)),
               "Unexpected or missing files in the collection acceptance directory.")
        plan, report = validate_collection_files(spec,
            {name: directory / name for name in collection_filenames(plan)})
        _check(plan.source_plan.to_dict()["source_record"]["environment_kind"] == registry.environment_kind,
               "Collection environment differs from its writer.")
        current_collection_plan(registry, profile, plan)
        require_observation_current(plan.source_plan, report["byte_after"])

    validate.requires_owned_job = True
    validate.check_acceptance = check_acceptance
    return {VALIDATOR: validate}


def plan_from_spec(spec, profile):
    """Exact bounded collection job binding; no single-plane grant reuse."""
    from .contracts import closed
    from .native_plane_collection_admission import (
        SCOPE, WORKER_PROFILE, RUNTIME_PROFILE, MAX_WORKER_PLAN_BYTES)
    closed(spec["task_spec"], {"operation", "plan"})
    _check(spec["task_spec"]["operation"] == OPERATION, "Exact collection task operation required.")
    plan = NativePlaneCollectionPlan.from_dict(spec["task_spec"]["plan"])
    source = plan.source_plan.to_dict()
    _check(spec["scope"] == SCOPE
           and spec["namespace_id"] == profile.project_id == source["namespace_id"]
           and spec["source_fingerprint"] == profile.source_fingerprint == source["source_fingerprint"]
           and spec["environment_kind"] == source["source_record"]["environment_kind"]
           and spec["worker_profile_id"] == WORKER_PROFILE
           and spec["runtime_profile_id"] == RUNTIME_PROFILE
           and canonical(spec["expected_artifacts"]) == canonical([collection_spec(plan)])
           and not spec["expected_child_ids"]
           and all(p.to_dict()["plane_limits"]["decoder_cores"] == 1 for p in plan.sequence.plans()),
           "Exact collection job/runtime/RAW_NATIVE container binding required.")
    require(len(plan.data_json.encode()) <= MAX_WORKER_PLAN_BYTES,
            "Collection exceeds this worker's explicit plan IPC capacity; no truncation.",
            code="NATIVE_COLLECTION_WORKER_PLAN_LIMIT", status=413)
    return plan
