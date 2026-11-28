"""RAW_NATIVE snapshot storage profile, not a registered worker or binary reader.

A pre-export hash observation is embedded as historical proof of the preceding
decode/byte checks. Snapshot persistence is a separate stage; its immutable
descriptor never claims that physical geometry or scientific use is qualified.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, require
from .artifact_storage_contract import ArtifactSpec
from .artifact_staging import hash_regular, read_json_payload
from .native_plane_operation import NativePlaneObservationPlan, ENVELOPE_BYTE_LIMIT
from .native_plane_contract import validate_native_plane_success, validate_plane_metadata
from .native_plane_profile import current_plan
from .native_plane_snapshot import (
    HEADER_FILENAME, PAYLOAD_FILENAME, HEADER_ALLOWANCE, FLAGS, validate_snapshot_digest)
from .byte_io_profile import require_observation_current
from .sources import parse_json, SourceError

OPERATION = "capture-declared-source-native-plane/1"
PLAN_SCHEMA = "native-plane-snapshot-plan/1"
VALIDATOR = "raw-native-plane-snapshot-v1"
PROOF_FILENAME = "native-plane-preexport-proof.json"
ERROR = "NATIVE_PLANE_SNAPSHOT_PROFILE_INVALID"


def _check(condition, message):
    require(condition, message, code=ERROR)


@dataclass(frozen=True)
class NativePlaneSnapshotPlan:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "operation", "observation_plan",
                       "expected_returned_axes", "expected_dtype"})
        _check(value["schema_version"] == PLAN_SCHEMA and value["operation"] == OPERATION,
               "Exact snapshot plan schema/operation required.")
        observation = NativePlaneObservationPlan.from_dict(value["observation_plan"])
        axes = value["expected_returned_axes"]
        needed = set(observation.to_dict()["selector"]) | {"Y", "X"}
        _check(isinstance(axes, str) and len(axes) == len(set(axes))
               and set(axes) == needed and value["expected_dtype"] in ("<u2", ">u2"),
               "Explicit exact returned native axes and endian dtype required.")
        return cls(canonical(value))

    @classmethod
    def create(cls, observation_plan, *, expected_returned_axes, expected_dtype):
        return cls.from_dict(dict(
            schema_version=PLAN_SCHEMA, operation=OPERATION,
            observation_plan=observation_plan.to_dict(),
            expected_returned_axes=expected_returned_axes, expected_dtype=expected_dtype))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def plan_sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

    @property
    def observation_plan(self):
        return NativePlaneObservationPlan.from_dict(self.to_dict()["observation_plan"])

    @property
    def source_plan(self):
        return self.observation_plan.source_plan


def task_spec(plan):
    plan = NativePlaneSnapshotPlan.from_dict(plan.to_dict())
    return dict(operation=OPERATION, plan=plan.to_dict())


def snapshot_spec(plan):
    plan = NativePlaneSnapshotPlan.from_dict(plan.to_dict())
    value = plan.to_dict()
    observation = plan.observation_plan.to_dict()
    source = plan.observation_plan.source_plan.to_dict()
    header_limit = observation["max_metadata_bytes"] + HEADER_ALLOWANCE
    proof_limit = observation["max_metadata_bytes"] + ENVELOPE_BYTE_LIMIT + 1024
    return ArtifactSpec.from_dict(dict(
        schema_version="artifact-spec/1", logical_key="raw-native-plane-snapshot",
        expected_unit_key="native-plane-snapshot-" + plan.plan_sha256,
        task_spec_sha256=sha256(canonical(task_spec(plan)).encode()).hexdigest(),
        validator_id=VALIDATOR,
        byte_limit=observation["plane_limits"]["max_array_bytes"] + header_limit + proof_limit,
        metadata=dict(
            id="raw-native-plane-" + plan.plan_sha256, role="RAW_NATIVE",
            format="raw-native-plane-snapshot/1", dtype=value["expected_dtype"],
            axes=list(value["expected_returned_axes"]),
            unit="native_digital_value_calibration_unresolved",
            grid_id=None, domain_ids=[], transform_ids=[],
            dependency_ids=[source["source_fingerprint"], source["registry_revision"],
                            source["source_manifest_revision"],
                            plan.observation_plan.plan_sha256, plan.plan_sha256],
            environment_kind=source["source_record"]["environment_kind"]),
        geometry=dict(grid=None, related_grids=[], transforms=[], domains=[]))).to_dict()


def preexport_proof(result):
    """Label preceding observation explicitly; this is not a persistence receipt."""
    return canonical(dict(schema_version="native-plane-preexport-proof/1", result=result)).encode()


def _json(path, *, limit):
    raw = read_json_payload(path, limit=limit)
    try:
        value = parse_json(raw, "native plane snapshot profile")
    except SourceError as error:
        from .contracts import ContractError
        raise ContractError(ERROR, "Invalid snapshot profile JSON.") from error
    _check(canonical(value).encode() == raw, "Canonical snapshot profile JSON required.")
    return value


def validate_snapshot_files(spec, files):
    """Stream payload readback; no NumPy import, raw access or controller mutation."""
    spec = ArtifactSpec.from_dict(spec).to_dict()
    _check(set(files) == {HEADER_FILENAME, PAYLOAD_FILENAME, PROOF_FILENAME},
           "Exact snapshot header, payload and pre-export proof required.")
    # A bounded header contains the observation plan, not any large image bytes.
    header = _json(files[HEADER_FILENAME], limit=2097152 + HEADER_ALLOWANCE)
    closed(header, {"schema_version", "plan", "plan_sha256", "plane_metadata", "storage"} | set(FLAGS))
    observation = NativePlaneObservationPlan.from_dict(header["plan"])
    metadata = validate_plane_metadata(observation, header["plane_metadata"])
    plan = NativePlaneSnapshotPlan.create(
        observation, expected_returned_axes=metadata["returned_axes"], expected_dtype=metadata["dtype"])
    _check(canonical(spec) == canonical(snapshot_spec(plan)),
           "Snapshot spec differs from its immutable returned-axis/dtype plan.")
    closed(header["storage"], {"filename", "dtype", "axes", "shape", "order",
                               "representation", "size_bytes", "sha256"})
    validate_snapshot_digest(header, size_bytes=metadata["array_nbytes"],
                             payload_sha256=header["storage"]["sha256"])
    size, digest = hash_regular(files[PAYLOAD_FILENAME],
                                limit=observation.to_dict()["plane_limits"]["max_array_bytes"])
    validate_snapshot_digest(header, size_bytes=size, payload_sha256=digest)
    proof = _json(files[PROOF_FILENAME],
                  limit=observation.to_dict()["max_metadata_bytes"] + ENVELOPE_BYTE_LIMIT + 1024)
    closed(proof, {"schema_version", "result"})
    _check(proof["schema_version"] == "native-plane-preexport-proof/1",
           "Pre-export observation timing must be explicit.")
    result = validate_native_plane_success(observation, proof["result"])
    _check(canonical(result["plane_metadata"]) == canonical(metadata)
           and result["array_sha256"] == digest,
           "Snapshot payload differs from its preceding native observation.")
    return plan, result


def snapshot_validators(registry, profile):
    def validate(spec, files):
        plan, result = validate_snapshot_files(spec, files)
        _check(result["environment_kind"] == registry.environment_kind,
               "Snapshot source environment differs from its writer.")

    def check_acceptance(spec, directory):
        plan, result = validate_snapshot_files(
            spec, {name: directory / name for name in
                   (HEADER_FILENAME, PAYLOAD_FILENAME, PROOF_FILENAME)})
        _check(result["environment_kind"] == registry.environment_kind,
               "Snapshot source environment differs from its writer.")
        current_plan(registry, profile, plan.observation_plan)
        require_observation_current(plan.observation_plan.source_plan, result["byte_after"])

    validate.requires_owned_job = True
    validate.check_acceptance = check_acceptance
    return {VALIDATOR: validate}


def current_snapshot_plan(registry, profile, plan):
    plan = NativePlaneSnapshotPlan.from_dict(plan.to_dict())
    current_plan(registry, profile, plan.observation_plan)
    return plan


def plan_from_spec(spec, profile):
    """Exact snapshot job/profile binding; parsing does not admit a process."""
    from .native_plane_snapshot_admission import SCOPE, WORKER_PROFILE, RUNTIME_PROFILE

    closed(spec["task_spec"], {"operation", "plan"})
    _check(spec["task_spec"]["operation"] == OPERATION, "Exact snapshot task operation required.")
    plan = NativePlaneSnapshotPlan.from_dict(spec["task_spec"]["plan"])
    source = plan.observation_plan.source_plan.to_dict()
    _check(spec["scope"] == SCOPE
           and spec["namespace_id"] == profile.project_id == source["namespace_id"]
           and spec["source_fingerprint"] == profile.source_fingerprint == source["source_fingerprint"]
           and spec["environment_kind"] == source["source_record"]["environment_kind"]
           and spec["worker_profile_id"] == WORKER_PROFILE
           and spec["runtime_profile_id"] == RUNTIME_PROFILE
           and canonical(spec["expected_artifacts"]) == canonical([snapshot_spec(plan)])
           and not spec["expected_child_ids"]
           and plan.observation_plan.to_dict()["plane_limits"]["decoder_cores"] == 1,
           "Exact single-core snapshot job/profile/RAW_NATIVE artifact binding required.")
    return plan
