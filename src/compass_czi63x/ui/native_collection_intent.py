"""Explicit immutable collection intent; no IO, selector expansion or admission."""
from dataclasses import dataclass
import re

from compass_czi63x.contracts import canonical, require
from compass_czi63x.native_plane_operation import NativePlaneObservationPlan
from compass_czi63x.native_plane_snapshot_profile import NativePlaneSnapshotPlan
from compass_czi63x.native_plane_sequence import NativePlaneSequencePlan
from compass_czi63x.native_plane_collection_plan import NativePlaneCollectionPlan

CAPACITY_FIELDS = (
    ("max_plans", "Предел числа плоскостей"),
    ("max_serialized_bytes", "Предел полного JSON (байт)"),
    ("max_total_declared_array_bytes", "Предел суммы объявленных массивов (байт)"),
    ("max_report_bytes", "Предел отчёта (байт)"),
    ("max_staged_bytes", "Предел staged-файлов (байт)"),
)
# Only an explicit visible profile choice copies these declared capacities.
ENGINEERING_PROFILE = dict(max_plans="32", max_serialized_bytes="2097152",
    max_total_declared_array_bytes="2147483648", max_report_bytes="2097152",
    max_staged_bytes="2149580800")
FIELD_KEYS = frozenset({"sequence_id"} | {key for key, _ in CAPACITY_FIELDS})


@dataclass(frozen=True)
class CollectionMember:
    snapshot: NativePlaneSnapshotPlan

    @classmethod
    def capture(cls, plan, *, returned_axes, dtype):
        require(isinstance(plan, NativePlaneObservationPlan),
                "Нужен независимый исходный план плоскости.",
                code="UI_COLLECTION_ORIGINAL_REQUIRED")
        plan = NativePlaneObservationPlan.from_dict(plan.to_dict())
        return cls(NativePlaneSnapshotPlan.create(plan,
            expected_returned_axes=returned_axes, expected_dtype=dtype))

    @property
    def plan(self):
        return self.snapshot.observation_plan

    @property
    def expected(self):
        body = self.snapshot.to_dict()
        return dict(plan_sha256=self.plan.plan_sha256,
            returned_axes=body["expected_returned_axes"], dtype=body["expected_dtype"])


def validate_members(members):
    require(isinstance(members, tuple) and all(isinstance(m, CollectionMember) for m in members),
            "Нужен конечный явный список исходных плоскостей.",
            code="UI_COLLECTION_MEMBERS_REQUIRED")
    if not members:
        return members
    plans = tuple(m.plan for m in members)
    require(all(p.source_plan.data_json == plans[0].source_plan.data_json for p in plans),
            "Все плоскости должны ссылаться на один точный исходный план.",
            code="NATIVE_SEQUENCE_SOURCE_MISMATCH", status=409)
    require(len({p.plan_sha256 for p in plans}) == len(plans),
            "Исходный план уже добавлен; дубликат не заменён.",
            code="NATIVE_SEQUENCE_DUPLICATE_PLAN", status=409)
    reader = plans[0].to_dict()["reader_identity"]
    require(all(canonical(p.to_dict()["reader_identity"]) == canonical(reader) for p in plans),
            "Для общего интервала нужен один точный reader.",
            code="NATIVE_COLLECTION_READER_MISMATCH", status=409)
    return members


def append_member(members, member):
    return validate_members(tuple(members) + (member,))


def move_member(members, index, offset):
    require(type(index) is int and type(offset) is int and offset in (-1, 1)
            and 0 <= index < len(members) and 0 <= index + offset < len(members),
            "Выберите существующую позицию и соседнюю позицию.",
            code="UI_COLLECTION_ORDER_INVALID")
    rows = list(members)
    rows[index], rows[index + offset] = rows[index + offset], rows[index]
    return validate_members(tuple(rows))


def _capacity(text, key):
    require(isinstance(text, str) and re.fullmatch(r"-?(?:0|[1-9][0-9]*)", text) is not None,
            "Лимит не предоставлен или записан не целым числом: " + key,
            code="UI_COLLECTION_CAPACITY_NOT_PROVIDED")
    try:
        return int(text)
    except ValueError as error:
        require(False, "Полное число не удалось прочитать: " + key,
                code="UI_COLLECTION_CAPACITY_INVALID")


def build_collection(members, fields):
    validate_members(members)
    require(isinstance(fields, dict) and set(fields) == FIELD_KEYS,
            "Нужны все явные поля без дополнительных ключей.",
            code="UI_COLLECTION_FIELDS_INVALID")
    require(isinstance(fields["sequence_id"], str) and fields["sequence_id"] != "",
            "ID списка не предоставлен.", code="UI_COLLECTION_ID_NOT_PROVIDED")
    caps = {key: _capacity(fields[key], key) for key, _ in CAPACITY_FIELDS}
    sequence = NativePlaneSequencePlan.create(tuple(m.plan for m in members),
        sequence_id=fields["sequence_id"], max_plans=caps["max_plans"],
        max_serialized_bytes=caps["max_serialized_bytes"],
        max_total_declared_array_bytes=caps["max_total_declared_array_bytes"])
    return NativePlaneCollectionPlan.create(sequence,
        expected_planes=[m.expected for m in members],
        max_report_bytes=caps["max_report_bytes"], max_staged_bytes=caps["max_staged_bytes"])


def declared_sizes(members):
    sizes = tuple(m.plan.to_dict()["plane_limits"]["max_array_bytes"] for m in members)
    return sum(sizes), max(sizes) if sizes else None
