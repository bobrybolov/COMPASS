"""Exact owned byte-copy report profile; no source registration or native/scientific grant."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from .contracts import canonical, closed, identifier, integer, require
from .records import sha
from .artifact_storage_contract import ArtifactSpec
from .artifact_staging import read_json_payload
from .input_copy_contract import InputCacheCopyPlan, assess_input_copy_capacity

OPERATION = "copy-declared-source-to-input-cache/1"
SCOPE = "INPUT_CACHE_COPY_IO"
WORKER_PROFILE = "input-cache-copy-v1"
RUNTIME_PROFILE = "controller-py312-document-v1"
EVIDENCE_KIND = "ENFORCED_INPUT_COPY_ADDRESS_BOUND"
ADMISSION_MODE = "INPUT_COPY_RESOURCE_ADMITTED"
CAP_SCOPE = "INPUT_CACHE_COPY_ADDRESS_BOUND_NO_CZI_OR_SCIENCE"
VALIDATOR = "input-cache-copy-report-json-v1"
FILENAME = "input-cache-copy.json"
REPORT_LIMIT = 131072
RESTART_POLICY = "CONFIRMED_ABSENCE_EXACT_CACHE_OR_SOURCE_RESTART"


@dataclass(frozen=True)
class InputCopyTask:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"operation", "plan", "resume", "registry_revision",
                       "request_generation", "restart_policy", "cpu_time_limit_seconds"})
        require(value["operation"] == OPERATION and type(value["resume"]) is bool
            and sha(value["registry_revision"]) and identifier(value["request_generation"])
            and len(value["request_generation"]) <= 128
            and value["restart_policy"] == RESTART_POLICY
            and type(value["cpu_time_limit_seconds"]) is int
            and 1 <= value["cpu_time_limit_seconds"] <= 60,
            "Exact copy task, explicit start/resume, registry and request generation required.")
        InputCacheCopyPlan.from_dict(value["plan"])
        body = canonical(value)
        require(len(body.encode()) <= 33792, "Bounded immutable copy task required.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

    @property
    def plan(self):
        return InputCacheCopyPlan.from_dict(self.to_dict()["plan"])


def report_spec(task):
    task = InputCopyTask.from_dict(task.to_dict())
    plan = task.plan.to_dict()
    return ArtifactSpec.from_dict(dict(schema_version="artifact-spec/1",
        logical_key="input-cache-copy-report", expected_unit_key="input-copy-task-" + task.sha256,
        task_spec_sha256=task.sha256, validator_id=VALIDATOR, byte_limit=REPORT_LIMIT,
        metadata=dict(id="input-copy-proof-" + task.sha256, role="REPORT",
            format="input-cache-copy-report+json/1", dtype="json", axes=[],
            unit="not_applicable", grid_id=None, domain_ids=[], transform_ids=[],
            dependency_ids=list(dict.fromkeys([plan["source_fingerprint"], plan["input_manifest_revision"],
                            task.to_dict()["registry_revision"], task.sha256])),
            environment_kind=plan["environment_kind"]),
        geometry=dict(grid=None, related_grids=[], transforms=[], domains=[]))).to_dict()


def task_from_spec(spec, profile):
    task = InputCopyTask.from_dict(spec["task_spec"])
    plan = task.plan.to_dict()
    require(spec["scope"] == SCOPE
        and spec["namespace_id"] == profile.project_id == plan["namespace_id"]
        and spec["source_fingerprint"] == profile.source_fingerprint == plan["source_fingerprint"]
        and spec["environment_kind"] == plan["environment_kind"]
        and spec["worker_profile_id"] == WORKER_PROFILE and spec["runtime_profile_id"] == RUNTIME_PROFILE
        and spec["expected_artifacts"] == [report_spec(task)] and not spec["expected_child_ids"]
        and task.to_dict()["cpu_time_limit_seconds"] <= spec["lease_policy"]["expiry_seconds"],
        "Exact input-copy operation/profile/task binding required.", code="JOB_PROFILE_MISMATCH")
    return task


def current_task(registry, profile, task):
    task = InputCopyTask.from_dict(task.to_dict())
    plan = task.plan.to_dict()
    revision, state = registry._state()
    require(plan["namespace_id"] == profile.project_id
        and plan["source_fingerprint"] == profile.source_fingerprint
        and plan["environment_kind"] == registry.environment_kind
        and task.to_dict()["registry_revision"] == revision,
        "Copy task registry/source/environment changed.", code="STALE_INPUT_COPY_TASK", status=409)
    require(plan["biological_project_id"] in state["projects"],
        "Copy task biological project is not registered.", code="NOT_FOUND", status=404)
    return task


def validate_success(task, result):
    task = InputCopyTask.from_dict(task.to_dict())
    plan = task.plan.to_dict()
    total = plan["source_record"]["identity"]["size_bytes"]
    closed(result, {"schema_version", "status", "reason", "plan_sha256", "environment_kind",
        "verified_bytes", "total_bytes", "bytes_copied_this_step", "bytes_recovered_this_step",
        "complete_receipt", "capacity", "current_original_source_freshness",
        "application_worker_admission", "source_registration", "native_reader", "source_format_validation",
        "scientific_execution", "physical_geometry", "channel_role_mapping", "raw_mutation",
        "biological_assignment"})
    status = result["status"]
    require(isinstance(status, str) and status in {
        "COPIED_BYTES_VERIFIED", "RECOVERED_VERIFIED_COPY", "CACHED_VERIFIED_COPY"}
        and result["schema_version"] == "input-cache-copy-step/2" and result["reason"] is None
        and result["plan_sha256"] == task.plan.sha256
        and result["environment_kind"] == plan["environment_kind"]
        and integer(result["verified_bytes"]) and result["verified_bytes"] == total
        and integer(result["total_bytes"]) and result["total_bytes"] == total
        and all(integer(result[k]) for k in ("bytes_copied_this_step", "bytes_recovered_this_step"))
        and result["bytes_copied_this_step"] + result["bytes_recovered_this_step"] <= plan["max_step_bytes"]
        and result["bytes_copied_this_step"] <= total,
        "Copy success needs exact complete-byte lineage, not partial/cancelled/unknown state.",
        code="INPUT_COPY_REPORT_MISMATCH")
    flags = dict(application_worker_admission="NOT_GRANTED_BY_PRIMITIVE",
        source_registration="NOT_PERFORMED", native_reader="NOT_RUN", source_format_validation="NOT_RUN",
        scientific_execution="NOT_RUN", physical_geometry="NOT_QUALIFIED",
        channel_role_mapping="NOT_RESOLVED", raw_mutation="NOT_PERFORMED",
        biological_assignment="NOT_VERIFIED_BY_COPY")
    freshness = ("COPY_PLAN_STAT_IDENTITY_CHECKED" if status == "COPIED_BYTES_VERIFIED"
                 else "NOT_REVALIDATED")
    require(all(result[k] == v for k, v in flags.items())
        and result["current_original_source_freshness"] == freshness,
        "Copy bytes cannot confer admission, registration, geometry or science.",
        code="INPUT_COPY_REPORT_MISMATCH")
    receipt = result["complete_receipt"]
    closed(receipt, {"schema_version", "plan", "plan_sha256", "file",
        "source_stream_sha256", "destination_sha256", "source_registration",
        "native_reader", "scientific_execution"})
    entry = receipt["file"]
    closed(entry, {"path", "size_bytes", "sha256"})
    require(receipt["schema_version"] == "input-cache-copy-complete/1"
        and receipt["plan"] == plan and receipt["plan_sha256"] == task.plan.sha256
        and entry["path"] == Path(plan["source_record"]["relative_path"]).name
        and integer(entry["size_bytes"]) and entry["size_bytes"] == total
        and sha(entry["sha256"]) and receipt["source_stream_sha256"] == entry["sha256"]
        and receipt["destination_sha256"] == entry["sha256"]
        and (plan["expected_sha256"] is None or plan["expected_sha256"] == entry["sha256"])
        and receipt["source_registration"] == "NOT_PERFORMED"
        and receipt["native_reader"] == receipt["scientific_execution"] == "NOT_RUN",
        "Exact immutable completed cache receipt required.", code="INPUT_COPY_REPORT_MISMATCH")
    capacity = result["capacity"]
    if status == "CACHED_VERIFIED_COPY":
        require(capacity is None and result["bytes_copied_this_step"] == 0
            and result["bytes_recovered_this_step"] == 0,
            "Cached verification cannot claim new copy IO.", code="INPUT_COPY_REPORT_MISMATCH")
    else:
        require(isinstance(capacity, dict) and integer(capacity.get("observed_available_bytes")),
            "Original capacity observation required.", code="INPUT_COPY_REPORT_MISMATCH")
        expected = assess_input_copy_capacity([total],
            reusable_bytes=total-result["bytes_copied_this_step"],
            available_bytes=capacity["observed_available_bytes"],
            reserve_bytes=plan["destination_reserve_bytes"])
        require(capacity == expected and capacity["state"] == "CAPACITY_OBSERVED_SUFFICIENT",
            "Completed copy capacity observation differs.", code="INPUT_COPY_REPORT_MISMATCH")
    return result


def _payload(spec, path):
    raw = read_json_payload(path, limit=REPORT_LIMIT)
    value = json.loads(raw)
    closed(value, {"schema_version", "task", "result", "completed_copy_steps"})
    require(value["schema_version"] == "input-cache-copy-report/1"
        and canonical(value).encode() == raw and integer(value["completed_copy_steps"])
        and value["completed_copy_steps"] > 0, "Canonical bounded copy report required.")
    task = InputCopyTask.from_dict(value["task"])
    require(spec == report_spec(task), "Copy report spec differs.", code="INPUT_COPY_REPORT_MISMATCH")
    validate_success(task, value["result"])
    return task, value


def input_copy_report_validators(registry, profile):
    def validate(spec, files):
        require(set(files) == {FILENAME}, "Exact input-copy report file required.",
                code="INPUT_COPY_REPORT_MISMATCH")
        task, _ = _payload(spec, files[FILENAME])
        require(task.plan.to_dict()["environment_kind"] == registry.environment_kind,
            "Copy report environment differs.", code="INPUT_COPY_REPORT_MISMATCH")

    def check_acceptance(spec, directory):
        # Fresh cache verification belongs only to new acceptance; historical
        # immutable report reads never open the original source or the cache.
        task, value = _payload(spec, directory / FILENAME)
        current_task(registry, profile, task)
        from .input_copy import verify_cached_input_copy
        receipt = verify_cached_input_copy(task.plan)
        require(receipt == value["result"]["complete_receipt"],
            "Completed cache changed before report acceptance.",
            code="INPUT_COPY_CACHE_CORRUPT", status=409)

    validate.requires_owned_job = True
    validate.check_acceptance = check_acceptance
    return {VALIDATOR: validate}
