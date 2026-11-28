"""Typed read-only T01 source-profile presentation, independent of Qt.

This is an adapter for compass.source-profile/1, not a second backend API.
Document status never becomes scientific readiness. No scientific imports.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
import re
from typing import Any, Mapping

SCHEMA = "compass.source-profile/1"
SOURCE_IDS = frozenset(f"P{i:02}" for i in range(1, 20))
NOTICE_RU = "Профиль источников. Научные расчёты не выполнялись (NOT_RUN)."

_STATUS_RU = {
    "USER_REQUESTED_DOCUMENT_REVISION": "Обновление документов поручено; научная квалификация не подтверждена",
    "FROZEN_METHOD_DEFINITION": "Определение метода зафиксировано",
    "FROZEN_PRELIMINARY": "Предварительная спецификация зафиксирована",
    "PRELIMINARY_UNQUALIFIED": "Предварительный метод; не квалифицирован",
    "PRELIMINARY_AUTOMATIC_LINEAR_SPECIFICATION_NOT_EXECUTED":
        "Предварительная спецификация автоматической подготовки; не выполнялась",
    "PROPOSED_UNQUALIFIED": "Предлагаемый метод; не квалифицирован",
    "PROPOSED_NOT_IMPLEMENTED_NOT_EXECUTED": "Предложено; не реализовано, не выполнялось",
    "PROPOSAL_NOT_IMPLEMENTED_NOT_EXECUTED": "Предложение; не реализовано, не выполнялось",
    "SPECIFIED_NOT_IMPLEMENTED_NOT_EXECUTED": "Описано; не реализовано, не выполнялось",
    "SPECIFIED_NOT_IMPLEMENTED_NOT_RUN_ON_PROJECT":
        "Описано; не реализовано, на проекте не выполнялось",
    "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED":
        "Предварительно описано; не реализовано, не выполнялось",
    "PROVISIONAL_NOT_BIOLOGICALLY_QUALIFIED":
        "Предварительный метод; биологическая квалификация не проведена",
    "PENDING_ROUTE_QUALIFICATION": "Квалификация маршрута не проведена",
    "OWNER_REQUESTED_DOCUMENT_SCOPE; PREPARED_NOT_ACTIVATED":
        "Документальная область поручена; подготовлено, не активировано",
    "USER_ACCEPTED_CAPABILITY; IMPLEMENTATION_AND_QUALIFICATION_NOT_RUN":
        "Возможность принята владельцем; реализация и квалификация не выполнялись",
    "NOT_RUN": "Не выполнялось",
    "USER_ACCEPTED": "Принято владельцем",
    "USER_ACCEPTED / SCOPE_RESOLUTION": "Принято владельцем; уточнение области действия",
    "SCOPE_RESOLUTION": "Уточнение области действия",
    "DOCUMENT_ERRATUM / SCOPE_RESOLUTION": "Исправление ссылки; уточнение области действия",
    "PROPOSED_SCIENTIFIC_AMENDMENT": "Предлагаемая научная поправка",
    "OPEN_SCIENTIFIC_POLICY": "Научная политика не определена",
    "OPEN_RESOLVED_INFERENCE_PROFILE": "Явный профиль применения не зафиксирован",
    "OPEN_RUNTIME_QUALIFICATION": "Квалификация окружения не проведена",
    "PLATFORM_ASSUMPTION": "Предположение о платформе",
    "SOURCE_PROVISIONAL_QUALIFICATION": "Квалификация предварительного источника открыта",
}

# These are display translations, not parsers of acceptance or readiness.
_OPEN_RU = {
    "OPEN_ACQUISITION_CORRECTIONS": "Поправки съёмки не определены",
    "OPEN_ACTUAL_REGISTRY": "Фактический реестр не заполнен",
    "OPEN_CAPACITY_AND_EFFORT": "Ресурсы и трудоёмкость не подтверждены",
    "OPEN_COUNTING_DOMAIN": "Область подсчёта не определена",
    "OPEN_DISTRIBUTION_REVIEW": "Распространение требует проверки",
    "OPEN_GENERALIZATION_EVIDENCE": "Нет свидетельств генерализации",
    "OPEN_MEASUREMENT_REFERENCE": "Измерительный эталон не квалифицирован",
    "OPEN_MODEL_IDENTITY": "Идентичность модели не подтверждена",
    "OPEN_REFERENCE": "Эталон не зафиксирован",
    "OPEN_REPORT_CONTRACT": "Контракт отчёта открыт",
    "OPEN_RESOURCE_RECOVERY_QUALIFICATION": "Восстановление ресурсов не квалифицировано",
}
_STATUS_RU.update(_OPEN_RU)
_STATUS_RU.update({
    "OPEN_IMPLEMENTATION_CONTRACT O17": "Контракт реализации открыт (O17)",
    "OPEN_REFERENCE O08 / SCOPE_RESOLUTION": "Эталон не зафиксирован (O08); уточнение области действия",
    "OPEN_SCIENTIFIC_POLICY O07": "Научная политика не определена (O07)",
    "PROPOSED_IMPLEMENTATION / COMPATIBILITY_OPEN O02,O17": "Реализация предложена; совместимость открыта (O02, O17)",
    "PROPOSED_IMPLEMENTATION / OPEN_IDENTITY O11": "Реализация предложена; идентичность не подтверждена (O11)",
    "PROPOSED_IMPLEMENTATION / QUALIFICATION_REQUIRED": "Реализация предложена; требуется квалификация",
    "PROPOSED_IMPLEMENTATION / SCOPE_RESOLUTION": "Реализация предложена; уточнение области действия",
    "PROPOSED_IMPLEMENTATION / SOURCE_ALGORITHM_PRESERVED": "Реализация предложена; исходный алгоритм сохранён",
    "PROPOSED_IMPLEMENTATION_STRENGTHENING": "Предлагаемое усиление реализации",
    "PROPOSED_SCIENTIFIC_AMENDMENT O03": "Предлагаемая научная поправка (O03)",
    "PROPOSED_SCIENTIFIC_AMENDMENT O04": "Предлагаемая научная поправка (O04)",
    "PROPOSED_SCIENTIFIC_AMENDMENT O05": "Предлагаемая научная поправка (O05)",
    "PROPOSED_SCIENTIFIC_AMENDMENT O06": "Предлагаемая научная поправка (O06)",
    "PROPOSED_SCIENTIFIC_AMENDMENT O21": "Предлагаемая научная поправка (O21)",
    "SCOPE_RESOLUTION / PROPOSED_PRODUCT_METHOD_ONLY_IF_APPROVED": "Уточнение области; предлагаемый продуктовый метод требует принятия",
    "SCOPE_RESOLUTION / SOURCE_PROVISIONAL": "Уточнение области; источник предварительный",
    "SOURCE_PROVISIONAL_PRESERVED": "Предварительный статус источника сохранён",
    "SOURCE_PROVISIONAL_PRESERVED / OPEN O09,O10": "Предварительный статус источника сохранён; O09/O10 открыты",
    "SOURCE_PROVISIONAL_PRESERVED / QUALIFICATION_REQUIRED": "Предварительный статус источника сохранён; требуется квалификация",
    "USER_PLATFORM_OVERRIDE / PROPOSED_IMPLEMENTATION O01,O02": "Платформа по требованию владельца; реализация предложена (O01, O02)"
})


class PresentationError(ValueError):
    def __init__(self, code: str, detail: str):
        self.code, self.detail = code, detail
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True)
class StatusText:
    raw: str | None
    label_ru: str
    known: bool

    @property
    def text(self) -> str:
        return self.label_ru if self.raw is None else f"{self.label_ru} [{self.raw}]"


def status_text(raw: str | None) -> StatusText:
    if raw is None:
        return StatusText(None, "Статус не указан в источнике", False)
    if not isinstance(raw, str) or not raw:
        raise PresentationError("INVALID_SOURCE_PROFILE", "empty status")
    label = _STATUS_RU.get(raw)
    return StatusText(raw, label or "Неизвестный статус источника — неподдерживаемое значение (UNSUPPORTED)", label is not None)


def _text(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PresentationError("INVALID_SOURCE_PROFILE", key)
    return value


def _hash(value: Any, label: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value) is None:
        raise PresentationError("INVALID_SOURCE_PROFILE", label)
    return value


def _strings(row: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = row.get(key)
    if not isinstance(value, list) or any(not isinstance(x, str) or not x for x in value):
        raise PresentationError("INVALID_SOURCE_PROFILE", key)
    return tuple(value)


def bounded_source_file(root: Path, relative: str) -> Path:
    """Resolve only existing project-local files, including symlink containment."""
    root = Path(root).resolve(strict=True)
    if not isinstance(relative, str) or not relative or "\0" in relative:
        raise PresentationError("UNSAFE_SOURCE_LINK", str(relative))
    path = Path(relative)
    if path.is_absolute() or "://" in relative:
        raise PresentationError("UNSAFE_SOURCE_LINK", relative)
    try:
        resolved = (root / path).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise PresentationError("SOURCE_LINK_UNAVAILABLE", relative) from exc
    if not resolved.is_relative_to(root):
        raise PresentationError("UNSAFE_SOURCE_LINK", relative)
    if not resolved.is_file():
        raise PresentationError("SOURCE_LINK_UNAVAILABLE", relative)
    return resolved


@dataclass(frozen=True)
class ProtocolRow:
    source_id: str
    protocol_id: str
    revision: str
    title_ru: str
    path: str
    html_path: str
    sha256: str
    document_status: StatusText
    scientific_status: StatusText
    execution_status: StatusText
    requirement_ids: tuple[str, ...]
    authority_note: str


@dataclass(frozen=True)
class DecisionRow:
    id: str
    status: StatusText
    text: str
    protocol_ids: tuple[str, ...]
    task_ids: tuple[str, ...]
    requirement_ids: tuple[str, ...]
    details_json: str


@dataclass(frozen=True)
class QuestionRow:
    id: str
    status: StatusText
    resolved: bool
    proposal: str
    missing: str
    next_action: str
    boundary: str
    task_ids: tuple[str, ...]


@dataclass(frozen=True)
class IntegrationRule:
    id: str
    title_ru: str
    text: str


@dataclass(frozen=True)
class SourceProfileView:
    project_id: str
    source_fingerprint: str
    profile_sha256: str
    protocols: tuple[ProtocolRow, ...]
    scoped_decisions: tuple[DecisionRow, ...]
    accepted_decisions: tuple[DecisionRow, ...]
    open_questions: tuple[QuestionRow, ...]
    integration_rules: tuple[IntegrationRule, ...]
    input_hashes: tuple[tuple[str, str], ...]
    root: Path
    evidence_kind: str = "SOURCE_PROFILE"
    scientific_execution: str = "NOT_RUN"

    @classmethod
    def from_dto(cls, dto: Mapping[str, Any], *, root: Path,
                 expected_fingerprint: str, expected_project_id: str) -> SourceProfileView:
        if dto.get("schema_version") != SCHEMA:
            raise PresentationError("UNSUPPORTED_SOURCE_SCHEMA", str(dto.get("schema_version")))
        if dto.get("source_fingerprint") != expected_fingerprint:
            raise PresentationError("SOURCE_FINGERPRINT_MISMATCH", "explicit source pin")
        if dto.get("project_id") != expected_project_id:
            raise PresentationError("PROJECT_ID_MISMATCH", "explicit project identity")
        if dto.get("evidence_kind") != "SOURCE_PROFILE" or dto.get("scientific_execution") != "NOT_RUN":
            raise PresentationError("INVALID_SOURCE_EVIDENCE", "source profile is not execution evidence")
        root = Path(root).resolve(strict=True)
        protocols = []
        for row in dto["protocols"]:
            for key in ("path", "html_path"):
                bounded_source_file(root, _text(row, key))
            if row.get("execution_status") != "NOT_RUN":
                raise PresentationError("INVALID_SOURCE_EVIDENCE", row.get("source_id", "?"))
            requirements = _strings(row, "requirement_ids")
            if not requirements:
                raise PresentationError("UNMAPPED_PROTOCOL", row.get("source_id", "?"))
            protocols.append(ProtocolRow(
                _text(row, "source_id"), _text(row, "protocol_id"), _text(row, "revision"),
                _text(row, "title_ru"), row["path"], row["html_path"],
                _hash(row["sha256"], "protocol sha256"), status_text(row["status"]),
                status_text(row["scientific_status"]), status_text(row["execution_status"]),
                requirements, _text(row, "authority_note")))
        if len(protocols) != 19 or {p.source_id for p in protocols} != SOURCE_IDS:
            raise PresentationError("INVALID_SOURCE_PROFILE", "19 unique protocol families required")
        registry = dto["decisions_and_open_questions"]
        questions = []
        for row in registry["open_questions"]:
            if type(row.get("resolved")) is not bool:
                raise PresentationError("INVALID_SOURCE_PROFILE", "resolved must be explicit boolean")
            questions.append(QuestionRow(
                _text(row, "id"), status_text(row["status"]), row["resolved"],
                _text(row, "proposal_or_assumption"), _text(row, "missing_information"),
                _text(row, "resolution_owner_and_independent_work"), _text(row, "boundary"),
                _strings(row, "task_ids")))

        def decision(row, accepted=False):
            return DecisionRow(
                _text(row, "id"),
                status_text(_text(row, "authority" if accepted else "decision_status")),
                _text(row, "decision"),
                () if accepted else _strings(row, "protocol_ids"),
                () if accepted else _strings(row, "task_ids"),
                _strings(row, "requirement_ids") if accepted else (),
                json.dumps(row, ensure_ascii=False, indent=2, allow_nan=False))

        hashes = dto["input_hashes"]
        if not isinstance(hashes, dict) or not hashes:
            raise PresentationError("INVALID_SOURCE_PROFILE", "input hashes missing")
        return cls(
            expected_project_id, _hash(expected_fingerprint, "source fingerprint"),
            _hash(dto["profile_sha256"], "profile sha256"), tuple(protocols),
            tuple(decision(row) for row in dto["scoped_decisions"]),
            tuple(decision(row, True) for row in registry["accepted_user_decisions"]),
            tuple(questions),
            tuple(IntegrationRule(_text(row, "id"), _text(row, "title_ru"), _text(row, "rule"))
                  for row in dto["integration_rules"]["rules"]),
            tuple(sorted((name, _hash(value, name)) for name, value in hashes.items())), root)

    def source_file(self, source_id: str, *, html: bool = False) -> Path:
        for row in self.protocols:
            if row.source_id == source_id:
                return bounded_source_file(self.root, row.html_path if html else row.path)
        raise PresentationError("UNKNOWN_PROTOCOL", source_id)


def read_source_profile(root: Path, *, expected_fingerprint: str,
                        expected_project_id: str) -> SourceProfileView:
    """Use DEV's real read-only loader; do not infer a pin from mutable files."""
    from compass_czi63x.sources import load_profile
    dto = load_profile(root, expected_fingerprint=expected_fingerprint).to_dict()
    try:
        return SourceProfileView.from_dto(
            dto, root=root, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id)
    except (KeyError, TypeError) as exc:
        raise PresentationError("INVALID_SOURCE_PROFILE", "required DTO field or type") from exc


class ProfilePhase(str, Enum):
    IDLE = "IDLE"
    LOADING = "LOADING"
    LOADED = "LOADED"
    BLOCKED = "BLOCKED"
    ERROR = "ERROR"


_BLOCKERS = frozenset({
    "SOURCE_FINGERPRINT_MISMATCH", "PROJECT_ID_MISMATCH", "SOURCE_HASH_MISMATCH",
    "STALE_PROTOCOL_REFERENCE", "UNSUPPORTED_SOURCE_SCHEMA", "UNSAFE_SOURCE_LINK",
    "SOURCE_LINK_UNAVAILABLE", "SOURCE_UNAVAILABLE", "INVALID_SOURCE_PROFILE",
    "INVALID_SOURCE_EVIDENCE",
})


@dataclass(frozen=True)
class ProfileState:
    phase: ProfilePhase = ProfilePhase.IDLE
    request_id: int = 0
    profile: SourceProfileView | None = None
    reason_code: str | None = None
    reason_ru: str | None = None


class ProfileRequests:
    """Latest-request-wins state reducer, shared by future async UI adapters."""
    def __init__(self):
        self.state = ProfileState()

    def begin(self) -> int:
        self.state = ProfileState(ProfilePhase.LOADING, self.state.request_id + 1,
                                  self.state.profile)
        return self.state.request_id

    def complete(self, request_id: int, profile: SourceProfileView) -> bool:
        if request_id != self.state.request_id or self.state.phase != ProfilePhase.LOADING:
            return False
        self.state = ProfileState(ProfilePhase.LOADED, request_id, profile)
        return True

    def fail(self, request_id: int, *, code: str, reason_ru: str) -> bool:
        if request_id != self.state.request_id or self.state.phase != ProfilePhase.LOADING:
            return False
        phase = ProfilePhase.BLOCKED if code in _BLOCKERS else ProfilePhase.ERROR
        self.state = ProfileState(phase, request_id, self.state.profile, code, reason_ru)
        return True
