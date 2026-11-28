"""Versioned foundation DTOs; scientific availability is never inferred."""
from __future__ import annotations
from dataclasses import dataclass, asdict
import json
import math
from typing import Any

ENVIRONMENTS = frozenset({"REAL", "SYNTHETIC", "DOCUMENT_ONLY"})
AVAILABILITY = frozenset({"NUMERIC", "EMPTY_POPULATION", "UNAVAILABLE", "UNSUPPORTED",
                         "ERROR", "NOT_COMPUTED", "IN_PROGRESS", "CANCELLED", "STALE"})
QUALIFICATION = frozenset({"NOT_QUALIFIED", "QUALIFIED_WITH_LIMITS", "QUALIFIED", "NOT_APPLICABLE"})


class ContractError(ValueError):
    def __init__(self, code, message_ru, *, status=400, category=None, retryable=False,
                 stage=None, affected_unit_ids=(), expected_dependencies=None,
                 actual_dependencies=None, evidence_id=None):
        self.code, self.message_ru, self.status = code, message_ru, status
        self.category = category if category is not None else ("CONFLICT" if status == 409 else "INPUT")
        self.retryable, self.stage, self.evidence_id = retryable, stage, evidence_id
        self.affected_unit_ids = tuple(affected_unit_ids)
        # Copy context now; later mutation of caller dictionaries cannot alter an error receipt.
        self.expected_dependencies = None if expected_dependencies is None else canonical(expected_dependencies)
        self.actual_dependencies = None if actual_dependencies is None else canonical(actual_dependencies)
        super().__init__(f"{code}: {message_ru}")

    def to_dict(self):
        result = {"code": self.code, "category": self.category, "message_ru": self.message_ru,
                  "retryable": self.retryable, "affected_unit_ids": list(self.affected_unit_ids)}
        if self.stage is not None:
            result["stage"] = self.stage
        if self.evidence_id is not None:
            result["evidence_id"] = self.evidence_id
        for key in ("expected_dependencies", "actual_dependencies"):
            body = getattr(self, key)
            if body is not None:
                result[key] = json.loads(body)
        return result


def require(ok, message, code="INVALID_CONTRACT", status=400, **error_context):
    if not ok:
        raise ContractError(code, message, status=status, **error_context)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def identifier(value):
    """Opaque route component; titles/specimen locators remain separate text."""
    return text(value) and value not in {".", ".."} and "/" not in value and chr(92) not in value and all(ord(c) >= 32 and ord(c) != 127 for c in value)


def integer(value):
    return type(value) is int and value >= 0


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def closed(value, required, optional=()):
    require(isinstance(value, dict), "Ожидается JSON object.")
    require(set(required) <= value.keys() <= set(required) | set(optional),
            "Неизвестные или отсутствующие поля контракта.")


def canonical(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ContractError("INVALID_JSON_VALUE", "Значение нельзя сериализовать без потерь.") from exc


@dataclass(frozen=True)
class Coverage:
    expected: int | None
    eligible: int
    numeric: int
    completed: int | None = None

    def __post_init__(self):
        require(self.expected is None or integer(self.expected), "Некорректный expected denominator.")
        require(integer(self.eligible) and integer(self.numeric), "Coverage counts должны быть целыми.")
        require(self.numeric <= self.eligible, "numeric превышает eligible.")
        require(self.expected is None or self.eligible <= self.expected, "eligible превышает expected.")
        require(self.completed is None or integer(self.completed), "Некорректный completed.")
        if self.completed is not None:
            require(self.numeric <= self.completed, "numeric превышает completed.")
            require(self.expected is None or self.completed <= self.expected, "completed превышает expected.")

    @classmethod
    def from_dict(cls, value):
        closed(value, {"expected", "eligible", "numeric"}, {"completed"})
        return cls(**value)


@dataclass(frozen=True)
class Denominator:
    kind: str
    value: float | None
    unit: str
    expected_scope_known: bool

    def __post_init__(self):
        require(self.kind in {"OBJECT_COUNT", "SCENE_COUNT", "PROJECT_COUNT", "PHYSICAL_VOLUME",
                              "RAW_WEIGHT", "REFERENCE_VALUE", "EVENT_COUNT", "NONE"}, "Неизвестный denominator kind.")
        require(text(self.unit) and type(self.expected_scope_known) is bool, "Denominator units/scope обязательны.")
        require(self.value is None or number(self.value), "Неконечный denominator.")
        if self.kind in {"PHYSICAL_VOLUME", "OBJECT_COUNT", "SCENE_COUNT", "PROJECT_COUNT", "RAW_WEIGHT", "EVENT_COUNT"}:
            require(self.value is None or self.value >= 0, "Отрицательный объём/счёт/вес недопустим.")

    @classmethod
    def from_dict(cls, value):
        closed(value, {"kind", "value", "unit", "expected_scope_known"})
        return cls(**value)


@dataclass(frozen=True)
class MetricValue:
    metric_id: str
    metric_definition_revision: str
    subject_id: str
    domain_id: str
    value: float | None
    unit: str
    availability: str
    reason_code: str | None
    denominator: Denominator
    coverage: Coverage
    qualification: str
    source_generation_id: str
    evidence_ids: tuple[str, ...]
    environment_kind: str
    schema_version: str = "metric-value/1"

    def __post_init__(self):
        require(self.schema_version == "metric-value/1", "Неподдерживаемая metric schema.")
        require(all(text(x) for x in [self.metric_id, self.metric_definition_revision, self.subject_id,
                                     self.domain_id, self.unit, self.source_generation_id]), "Metric lineage/units обязательны.")
        require(self.environment_kind in ENVIRONMENTS, "Неизвестный environment_kind.")
        require(self.availability in AVAILABILITY and self.qualification in QUALIFICATION, "Неподдерживаемый scientific enum.")
        require(isinstance(self.coverage, Coverage) and isinstance(self.denominator, Denominator), "Нужны typed coverage/denominator.")
        require(type(self.evidence_ids) is tuple and all(text(x) for x in self.evidence_ids)
                and len(set(self.evidence_ids)) == len(self.evidence_ids), "Некорректные evidence refs.")
        require(self.value is None or number(self.value), "Metric value должен быть конечным числом или null.")
        if self.availability == "NUMERIC":
            require(self.value is not None and self.reason_code is None, "NUMERIC требует число и reason=null.")
            require(self.coverage.numeric > 0, "Нет наблюдения, подтверждающего numeric value.")
        elif self.availability == "STALE":
            require(text(self.reason_code), "STALE требует причину.")
        else:
            require(self.value is None and text(self.reason_code), "Отсутствие требует null и конкретную причину.")

    def to_dict(self):
        value = asdict(self)
        value["evidence_ids"] = list(self.evidence_ids)
        return value

    @classmethod
    def from_dict(cls, value):
        required = set(cls.__dataclass_fields__)
        closed(value, required)
        require(isinstance(value["evidence_ids"], list), "evidence_ids должен быть JSON array.")
        return cls(**(value | {"coverage": Coverage.from_dict(value["coverage"]),
                              "denominator": Denominator.from_dict(value["denominator"]),
                              "evidence_ids": tuple(value["evidence_ids"])}))


def validate_command(value):
    closed(value, {"command_id", "expected_revision", "environment_kind", "payload"})
    require(text(value["command_id"]) and text(value["expected_revision"]), "Command ID/revision обязательны.")
    require(value["environment_kind"] in ENVIRONMENTS and isinstance(value["payload"], dict),
            "Некорректный command environment/payload.")
    canonical(value)


def snapshot(resource_id, revision, environment_kind, data, *, state="READY", blockers=()):
    require(environment_kind in ENVIRONMENTS and text(resource_id) and text(revision), "Некорректный snapshot.")
    return {"schema_version": "snapshot/1", "resource_id": resource_id, "revision": revision,
            "environment_kind": environment_kind, "state": state, "data": data,
            "blockers": list(blockers)}
