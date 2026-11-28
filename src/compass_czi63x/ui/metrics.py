"""T04 presentation of the existing shared metric-value/1 contract.

No measurements, aggregation, qualification or readiness are computed here.
The raw contract supplies values, units, lineage, coverage and qualification.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from compass_czi63x.contracts import (
    AVAILABILITY, ENVIRONMENTS, QUALIFICATION, ContractError,
    Coverage, Denominator, MetricValue, canonical,
)


from .status_labels import (AVAILABILITY_RU as _AVAILABILITY_RU,
                            QUALIFICATION_RU as _QUALIFICATION_RU,
                            environment_text as _environment)


def _raw_text(value: Any, missing: str) -> str:
    return value if isinstance(value, str) and value else missing




def _coverage(value: Coverage) -> str:
    expected = (str(value.expected) if value.expected is not None
                else "неизвестен (ожидаемый состав не установлен)")
    completed = str(value.completed) if value.completed is not None else "неизвестно"
    return (f"Ожидаемый состав: {expected}; допустимо: {value.eligible}; "
            f"численно доступно: {value.numeric}; завершено: {completed}")


def _denominator(value: Denominator) -> str:
    number = str(value.value) if value.value is not None else "недоступен"
    scope = "известна" if value.expected_scope_known else "неизвестна"
    return f"{value.kind}: {number} {value.unit}; область наблюдения {scope}"


@dataclass(frozen=True)
class MetricPresentation:
    value_text: str
    availability: str
    availability_text: str
    reason_text: str
    unit_text: str
    denominator_text: str
    coverage_text: str
    qualification_text: str
    environment_text: str
    lineage_text: str
    evidence_text: str
    details_json: str
    error_code: str | None = None

    @classmethod
    def from_metric(cls, metric: MetricValue) -> MetricPresentation:
        if not isinstance(metric, MetricValue):
            raise TypeError("Expected the shared MetricValue DTO")
        if metric.availability == "NUMERIC":
            value = str(metric.value)  # Retain measured zero/negative values; no rounding or clipping.
        elif metric.availability == "STALE" and metric.value is not None:
            value = f"Историческое значение: {metric.value}"
        else:
            value = _AVAILABILITY_RU[metric.availability]
        reason = metric.reason_code if metric.reason_code is not None else "Нет причины недоступности"
        return cls(
            value, metric.availability,
            f"{_AVAILABILITY_RU[metric.availability]} [{metric.availability}]",
            reason, metric.unit, _denominator(metric.denominator), _coverage(metric.coverage),
            f"{_QUALIFICATION_RU[metric.qualification]} [{metric.qualification}]",
            _environment(metric.environment_kind),
            f"Метрика: {metric.metric_id}; определение: {metric.metric_definition_revision}\n"
            f"Объект наблюдения: {metric.subject_id}; область: {metric.domain_id}\n"
            f"Поколение: {metric.source_generation_id}",
            ", ".join(metric.evidence_ids) if metric.evidence_ids else "Свидетельства не приложены",
            canonical(metric.to_dict()))

    @classmethod
    def from_payload(cls, payload: Any) -> MetricPresentation:
        """Use the shared validator. Unsupported semantics never display a numeric success."""
        try:
            if isinstance(payload, dict):
                unknown = []
                if payload.get("schema_version") != "metric-value/1":
                    unknown.append("schema_version=" + str(payload.get("schema_version")))
                for key, allowed in (("availability", AVAILABILITY),
                                     ("qualification", QUALIFICATION),
                                     ("environment_kind", ENVIRONMENTS)):
                    value = payload.get(key)
                    if isinstance(value, str) and value not in allowed:
                        unknown.append(key + "=" + value)
                if unknown:
                    return cls._rejected(
                        payload, "UNSUPPORTED", "UI_UNSUPPORTED_METRIC_SEMANTICS",
                        "Неподдерживаемая семантика: " + "; ".join(unknown))
            return cls.from_metric(MetricValue.from_dict(payload))
        except (ContractError, KeyError, TypeError, ValueError) as exc:
            return cls._rejected(
                payload, "ERROR", getattr(exc, "code", "UI_INVALID_METRIC_CONTRACT"),
                getattr(exc, "message_ru", str(exc)))

    @classmethod
    def _rejected(cls, payload: Any, availability: str, code: str, reason: str):
        row = payload if isinstance(payload, dict) else {}
        # Preserve separately validated metadata; do not coerce invalid or unknown counts to zero.
        try:
            coverage = _coverage(Coverage.from_dict(row.get("coverage")))
        except (ContractError, TypeError, ValueError, KeyError):
            coverage = "Покрытие недоступно: контракт не подтверждён"
        try:
            denominator = _denominator(Denominator.from_dict(row.get("denominator")))
        except (ContractError, TypeError, ValueError, KeyError):
            denominator = "Знаменатель недоступен: контракт не подтверждён"
        try:
            details = canonical(payload)
        except ContractError:
            details = "Некорректное JSON-значение; подробности не сериализованы."
        qualification = _raw_text(row.get("qualification"), "не указана")
        old_reason = row.get("reason_code")
        reason_text = f"{code}: {reason}"
        if isinstance(old_reason, str) and old_reason:
            reason_text += f"\nИсходная причина: {old_reason}"
        return cls(
            "Неподдерживаемое значение (UNSUPPORTED)" if availability == "UNSUPPORTED"
            else "Ошибка контракта; значение недоступно",
            availability, f"{_AVAILABILITY_RU[availability]} [{availability}]",
            reason_text, _raw_text(row.get("unit"), "Единицы не указаны"),
            denominator, coverage, f"Квалификация из ответа: {qualification}",
            _environment(row.get("environment_kind")),
            "Поколение из ответа: " + _raw_text(row.get("source_generation_id"), "не указано"),
            "Свидетельства контракта не подтверждены", details, code)
