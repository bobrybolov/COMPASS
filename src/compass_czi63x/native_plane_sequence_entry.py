"""Run one explicitly selected frozen plane step via the existing owned entry.

No loop, scheduler, cursor advancement or numerical worker is introduced.
Original plans are materialized only in an owned private temporary directory;
the existing entry retains current-source, runtime, resource and artifact gates.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile

from .contracts import canonical, closed, identifier, require
from .records import sha
from .job_contract import JobRecord
from .native_plane_sequence import NativePlaneSequencePlan, MAX_PLAN_COUNT
from .native_plane_entry import run_native_plane_job
from .native_plane_profile import report_spec


@dataclass(frozen=True)
class NativePlaneSequenceStep:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "sequence_plan_sha256", "index", "job_id", "request_id"})
        require(value["schema_version"] == "native-plane-sequence-step/1"
                and sha(value["sequence_plan_sha256"])
                and type(value["index"]) is int and 0 <= value["index"] < MAX_PLAN_COUNT
                and all(identifier(value[k]) and len(value[k]) <= 256
                        for k in ("job_id", "request_id")),
                "Explicit sequence digest, position, job and request identities required.",
                code="NATIVE_SEQUENCE_INVALID_STEP")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    def original_plan(self, sequence):
        sequence = NativePlaneSequencePlan.from_dict(sequence.to_dict())
        value = self.to_dict()
        require(value["sequence_plan_sha256"] == sequence.plan_sha256
                and value["index"] < len(sequence.plans()),
                "Step belongs to another sequence/order or an unavailable position.",
                code="NATIVE_SEQUENCE_STEP_CONTEXT_MISMATCH", status=409)
        return sequence.plans()[value["index"]]


def run_native_plane_sequence_step(*, root, workspace, expected_fingerprint, environment_kind,
        sequence, step, policy_path, runtime_python, cpu_tokens, ram_address_bound_bytes,
        io_slots, blas_threads, timeout_seconds, heartbeat_seconds, lease_expiry_seconds,
        max_attempts, on_progress=None):
    """Execute at most one original plan; cached/WAIT outcomes are not fresh exits."""
    sequence = NativePlaneSequencePlan.from_dict(sequence.to_dict())
    step = NativePlaneSequenceStep.from_dict(step.to_dict())
    original = step.original_plan(sequence)
    source = original.source_plan.to_dict()
    require(source["source_fingerprint"] == expected_fingerprint
            and source["source_record"]["environment_kind"] == environment_kind,
            "Sequence source fingerprint/environment differs from the explicit controller.",
            code="NATIVE_SEQUENCE_STEP_CONTEXT_MISMATCH", status=409)
    workspace = Path(workspace)
    require(workspace.is_dir() and (workspace / "registry.sqlite3").is_file(),
            "Existing registered source workspace required.",
            code="REGISTERED_SOURCE_WORKSPACE_REQUIRED")
    request = step.to_dict()
    expected_artifact = report_spec(original)
    # Only this invocation's directory is removed. No shared original or prior
    # result is overwritten, and no second call is attempted after any error.
    with tempfile.TemporaryDirectory(prefix=".native-plane-sequence-step-", dir=workspace) as directory:
        path = Path(directory) / "original-plane-plan.json"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(original.data_json.encode())
            stream.flush()
            os.fsync(stream.fileno())
        execution = run_native_plane_job(root=root, workspace=workspace,
            expected_fingerprint=expected_fingerprint, environment_kind=environment_kind,
            plan_path=path, policy_path=policy_path, runtime_python=runtime_python,
            job_id=request["job_id"], request_id=request["request_id"],
            cpu_tokens=cpu_tokens, ram_address_bound_bytes=ram_address_bound_bytes,
            io_slots=io_slots, blas_threads=blas_threads, timeout_seconds=timeout_seconds,
            heartbeat_seconds=heartbeat_seconds, lease_expiry_seconds=lease_expiry_seconds,
            max_attempts=max_attempts, on_progress=on_progress)
    decision = execution.get("decision")
    terminal = None
    terminal_reason = "NO_NEW_PROCESS_TERMINAL_ESTABLISHED"
    if decision == "CACHED_ACCEPTED_NATIVE_PLANE_REPORT":
        record = JobRecord.from_dict(execution.get("record")).to_dict()
        require(record["id"] == request["job_id"] and record["environment_kind"] == environment_kind
                and record["task_spec_sha256"] == expected_artifact["task_spec_sha256"],
                "Cached step belongs to another job/namespace.",
                code="NATIVE_SEQUENCE_STEP_RESULT_MISMATCH")
        require(execution.get("execution_receipt") == "NOT_INFERRED_FROM_CACHE"
                and record["observed_state"] == "SUCCEEDED"
                and execution.get("artifact", {}).get("state") == "COMMITTED"
                and canonical(execution["artifact"].get("spec")) == canonical(expected_artifact),
                "Cached step must retain its original accepted-report scope.",
                code="NATIVE_SEQUENCE_STEP_RESULT_MISMATCH")
        state = "RECORDED_COMMITTED_STEP_REPORT"
        terminal_reason = "CACHED_RESULT_HAS_NO_FRESH_PROCESS_TERMINAL"
    elif decision == "FINISHED":
        inner = execution.get("result", {})
        terminal = inner.get("terminal")
        require(isinstance(terminal, dict) and set(terminal) == {"exit_code", "actual_process_exited"}
                and type(terminal["exit_code"]) is int and terminal["actual_process_exited"] is True,
                "A finished step requires the original actual child terminal.",
                code="NATIVE_SEQUENCE_STEP_RESULT_MISMATCH")
        record = JobRecord.from_dict(inner.get("record")).to_dict()
        require(record["id"] == request["job_id"] and record["environment_kind"] == environment_kind
                and record["task_spec_sha256"] == expected_artifact["task_spec_sha256"],
                "Finished step belongs to another job/namespace.",
                code="NATIVE_SEQUENCE_STEP_RESULT_MISMATCH")
        state = record["observed_state"]
        require(state in {"SUCCEEDED", "FAILED", "CANCELLED", "PAUSED",
                          "BLOCKED_INPUT", "BLOCKED_POLICY", "UNSUPPORTED"},
                "Explicit original finished job state required.",
                code="NATIVE_SEQUENCE_STEP_RESULT_MISMATCH")
        if state == "SUCCEEDED":
            require(terminal["exit_code"] == 0 and sha(inner.get("manifest_sha256")),
                    "Successful step requires terminal0 and its accepted report manifest.",
                    code="NATIVE_SEQUENCE_STEP_RESULT_MISMATCH")
        terminal_reason = None
    elif decision == "EXISTING":
        require(False, "Original resource request already exists; explicit reconciliation required.",
                code="NATIVE_SEQUENCE_STEP_RECONCILIATION_REQUIRED", status=409)
    else:
        # Preserve the existing admission outcome; it is never converted to a
        # successful step, an empty plane, a retry or an automatic next index.
        require(decision == "WAIT", "Unknown underlying step outcome; no implicit recovery.",
                code="NATIVE_SEQUENCE_STEP_RESULT_MISMATCH")
        state = "WAITING_ADMISSION"
    return dict(schema_version="native-plane-sequence-step-result/1",
        sequence_plan_sha256=sequence.plan_sha256, step=request,
        original_plan_sha256=original.plan_sha256, step_state=state,
        actual_process_terminal=terminal, actual_process_terminal_reason=terminal_reason,
        execution=execution, cursor_advance="NOT_PERFORMED", automatic_retry="NOT_PERFORMED",
        array_delivery="NOT_INCLUDED", source_registration="NOT_PERFORMED",
        scientific_qualification="NOT_RUN", biological_n="NOT_INFERRED")
