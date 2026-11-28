"""T04 immutable job/progress wire records; no scheduler or worker execution.

A desired intent never proves its observed state. Numeric progress proves
neither scientific availability nor a committed result. T06 owns transitions,
leases, reconciliation and checkpoint verification.
"""
from dataclasses import dataclass
import json
from .contracts import canonical, closed, identifier, integer, number, require, text
from .records import environment, sha

INTENTS = frozenset({"RUN", "PAUSE", "CANCEL"})
STATES = frozenset({
    "CREATED", "WAITING_DEPENDENCIES", "WAITING_RESOURCES", "RUNNING",
    "CHECKPOINTING", "PAUSED", "RECOVERING", "SUCCEEDED", "FAILED",
    "CANCELLED", "BLOCKED_INPUT", "BLOCKED_POLICY", "UNSUPPORTED",
})


@dataclass(frozen=True)
class ProgressRecord:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "stage_id", "unit", "completed", "total",
                       "elapsed_seconds", "eta_seconds", "cost_model_evidence_id"})
        require(value["schema_version"] == "job-progress/1", "Неизвестная progress schema.")
        require(identifier(value["stage_id"]) and text(value["unit"]), "Нужны stage и work-unit.")
        require(integer(value["completed"]) and
                (value["total"] is None or integer(value["total"])), "Некорректный progress count.")
        require(value["total"] is None or value["completed"] <= value["total"],
                "Progress completed превышает total.")
        require(number(value["elapsed_seconds"]) and value["elapsed_seconds"] >= 0,
                "Elapsed должен быть конечным неотрицательным числом секунд.")
        require(value["cost_model_evidence_id"] is None or identifier(value["cost_model_evidence_id"]),
                "Некорректный cost-model evidence ref.")
        eta = value["eta_seconds"]
        require(eta is None or (number(eta) and eta >= 0), "Некорректный ETA.")
        require(eta is None or (value["total"] is not None and value["cost_model_evidence_id"] is not None),
                "ETA требует известный total и evidence измеренной cost model.",
                code="UNMEASURED_ETA")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


def validate_capabilities(capabilities):
    closed(capabilities, {"pause_mode", "resume_mode", "retryable", "reason_code"})
    require(isinstance(capabilities["pause_mode"], str) and
            capabilities["pause_mode"] in {"SAFE_BOUNDARY", "UNSUPPORTED"},
            "Неизвестная pause capability.")
    require(isinstance(capabilities["resume_mode"], str) and
            capabilities["resume_mode"] in {"CHECKPOINT", "RESTART_ONLY", "UNSUPPORTED"},
            "Неизвестная resume capability.")
    require(type(capabilities["retryable"]) is bool, "Retryability должна быть явной.")
    require(capabilities["reason_code"] is None or identifier(capabilities["reason_code"]),
            "Некорректная capability reason.")
    if "UNSUPPORTED" in (capabilities["pause_mode"], capabilities["resume_mode"]):
        require(capabilities["reason_code"] is not None, "Unsupported capability требует причину.")
    return dict(capabilities)


@dataclass(frozen=True)
class JobRecord:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "id", "revision", "task_spec_sha256", "desired_intent",
                       "observed_state", "attempt_id", "reason_code", "capabilities", "progress",
                       "checkpoint_artifact_id", "environment_kind"})
        require(value["schema_version"] == "job/1", "Неизвестная job schema.")
        require(identifier(value["id"]) and identifier(value["revision"]) and sha(value["task_spec_sha256"]),
                "Job identity/revision и immutable spec hash обязательны.")
        require(isinstance(value["desired_intent"], str) and value["desired_intent"] in INTENTS,
                "Неизвестный desired intent.")
        require(isinstance(value["observed_state"], str) and value["observed_state"] in STATES,
                "Неизвестное observed state.")
        require(environment(value["environment_kind"]), "Нужен явный environment.")
        for key in ("attempt_id", "reason_code", "checkpoint_artifact_id"):
            require(value[key] is None or identifier(value[key]), "Некорректный job reference/reason.")
        if value["observed_state"] in {"BLOCKED_INPUT", "BLOCKED_POLICY", "UNSUPPORTED", "FAILED"}:
            require(value["reason_code"] is not None, "Blocked/failed job требует точную причину.")
        validate_capabilities(value["capabilities"])
        if value["progress"] is not None:
            ProgressRecord.from_dict(value["progress"])
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)
