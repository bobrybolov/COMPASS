"""Immutable event/artifact records. Acceptance is separate from qualification."""
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
from .contracts import ContractError, ENVIRONMENTS, canonical, closed, require, integer, text

HASH = re.compile(r"[a-f0-9]{64}\Z")
ROLES = {"RAW_NATIVE", "WORKING", "PRESENTATION", "LABELS", "FUSED_FIELDS", "UNFUSED_YX",
         "VALID_SUPPORT", "GT", "MODEL", "REPORT", "VIEW_CACHE", "MEASUREMENT_TABLE", "CHECKPOINT"}


def sha(value):
    return isinstance(value, str) and bool(HASH.fullmatch(value))


def environment(value):
    return isinstance(value, str) and value in ENVIRONMENTS


def strings(values):
    return isinstance(values, list) and all(text(x) for x in values) and len(set(values)) == len(values)


@dataclass(frozen=True)
class ArtifactRecord:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"id", "content_sha256", "role", "format", "dtype", "axes", "unit", "grid_id",
                       "domain_ids", "transform_ids", "dependency_ids", "manifest_sha256", "commit_state",
                       "environment_kind"})
        require(all(text(value[k]) for k in ["id", "format", "dtype", "unit"]), "Artifact identity/format/units обязательны.")
        require(sha(value["content_sha256"]) and sha(value["manifest_sha256"]), "Нужны actual full hashes.")
        require(isinstance(value["role"], str) and value["role"] in ROLES, "Неизвестная scientific artifact role.")
        require(isinstance(value["commit_state"], str) and value["commit_state"] in {"STAGING", "COMMITTED", "QUARANTINED"},
                "Неизвестный commit state.")
        require(environment(value["environment_kind"]), "Нужен явный environment.")
        require(value["grid_id"] is None or text(value["grid_id"]), "Некорректный grid ref.")
        require(all(strings(value[k]) for k in ["axes", "domain_ids", "transform_ids", "dependency_ids"]),
                "Artifact refs/axes должны быть уникальными strings.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    def require_readable(self, *, allowed_roles):
        value = self.to_dict()
        require(value["commit_state"] == "COMMITTED", "Artifact ещё не принят controller.", code="ARTIFACT_NOT_COMMITTED")
        require(value["role"] in allowed_roles, "Artifact role не подходит потребителю.", code="ARTIFACT_ROLE_MISMATCH")
        return value

    def validate_references(self, *, grid_ids, domain_ids, transform_ids):
        value = self.to_dict()
        require(value["grid_id"] is None or value["grid_id"] in grid_ids, "Artifact grid ref отсутствует.")
        require(set(value["domain_ids"]) <= set(domain_ids) and set(value["transform_ids"]) <= set(transform_ids),
                "Artifact domain/transform refs отсутствуют.")
        return True


@dataclass(frozen=True)
class EventRecord:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "event_id", "seq", "occurred_at_utc", "aggregate_type", "aggregate_id",
                       "previous_revision", "revision", "job_id", "attempt_id", "event_type",
                       "environment_kind", "payload", "causal_command_id"})
        require(value["schema_version"] == "event/1" and integer(value["seq"]), "Неизвестная event schema/seq.")
        require(all(text(value[k]) for k in ["event_id", "occurred_at_utc", "aggregate_type",
                                             "aggregate_id", "revision", "event_type"]), "Event lineage обязательна.")
        for key in ["previous_revision", "job_id", "attempt_id", "causal_command_id"]:
            require(value[key] is None or text(value[key]), "Некорректный event reference.")
        require(value["attempt_id"] is None or value["job_id"] is not None, "Attempt требует job ID.")
        require(environment(value["environment_kind"]) and isinstance(value["payload"], dict), "Некорректный event scope/payload.")
        try:
            occurred = datetime.fromisoformat(value["occurred_at_utc"].replace("Z", "+00:00"))
        except ValueError as exc:
            raise ContractError("INVALID_EVENT_UTC", "Некорректный event timestamp.") from exc
        require(occurred.tzinfo is not None and occurred.utcoffset() == timezone.utc.utcoffset(occurred),
                "Event timestamp должен иметь явный UTC offset.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)
