"""Explicit native snapshot collection intent; no IO or admission.

The existing sequence retains its one-plan-at-a-time meaning. This separate
operation requests one shared source-verification interval and requires its own
future worker/resource/artifact profile. It cannot use the single-plane grant.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, require
from .native_plane_sequence import NativePlaneSequencePlan
from .native_plane_snapshot_profile import NativePlaneSnapshotPlan

SCHEMA = "native-plane-collection-plan/1"
OPERATION = "capture-declared-source-native-plane-collection/1"
MAX_REPORT_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class NativePlaneCollectionPlan:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "operation", "sequence_plan",
                       "expected_planes", "max_report_bytes", "max_staged_bytes"})
        require(value["schema_version"] == SCHEMA and value["operation"] == OPERATION,
                "Exact collection schema/operation required.")
        sequence = NativePlaneSequencePlan.from_dict(value["sequence_plan"])
        plans = sequence.plans()
        identity = plans[0].to_dict()["reader_identity"]
        require(all(canonical(p.to_dict()["reader_identity"]) == canonical(identity)
                    for p in plans),
                "A shared interval requires one exact pinned reader identity.",
                code="NATIVE_COLLECTION_READER_MISMATCH", status=409)
        expected = value["expected_planes"]
        require(isinstance(expected, list) and len(expected) == len(plans),
                "One ordered explicit storage expectation per original plan required.")
        normalized = []
        for plan, row in zip(plans, expected):
            closed(row, {"plan_sha256", "returned_axes", "dtype"})
            require(row["plan_sha256"] == plan.plan_sha256,
                    "Storage expectations cannot reorder or substitute original plans.",
                    code="NATIVE_COLLECTION_PLAN_ORDER_MISMATCH", status=409)
            snapshot = NativePlaneSnapshotPlan.create(plan,
                expected_returned_axes=row["returned_axes"], expected_dtype=row["dtype"])
            normalized.append(dict(plan_sha256=plan.plan_sha256,
                returned_axes=snapshot.to_dict()["expected_returned_axes"],
                dtype=snapshot.to_dict()["expected_dtype"]))
        report_cap, staged_cap = value["max_report_bytes"], value["max_staged_bytes"]
        require(type(report_cap) is int and 1 <= report_cap <= MAX_REPORT_BYTES
                and type(staged_cap) is int and 1 <= staged_cap < 2**63,
                "Explicit bounded report and staged-byte limits required.")
        require(sequence.declared_array_byte_upper_bound + report_cap <= staged_cap,
                "Staged budget must cover all declared arrays and the full report capacity.",
                code="NATIVE_COLLECTION_STAGED_BYTE_LIMIT", status=413)
        body = canonical(value | dict(sequence_plan=sequence.to_dict(), expected_planes=normalized))
        require(len(body.encode()) <= sequence.to_dict()["limits"]["max_serialized_bytes"],
                "The complete collection plan exceeds the explicit serialized capacity.",
                code="NATIVE_COLLECTION_PLAN_BYTE_LIMIT", status=413)
        value = cls(body)
        # Reuse only validated immutable derived DTOs, never live IO/admission.
        object.__setattr__(value, "_validated_sequence", (body, sequence))
        return value

    @classmethod
    def create(cls, sequence, *, expected_planes, max_report_bytes, max_staged_bytes):
        return cls.from_dict(dict(schema_version=SCHEMA, operation=OPERATION,
            sequence_plan=sequence.to_dict(), expected_planes=expected_planes,
            max_report_bytes=max_report_bytes, max_staged_bytes=max_staged_bytes))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def plan_sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

    @property
    def sequence(self):
        cached = getattr(self, "_validated_sequence", None)
        if cached is not None and cached[0] == self.data_json:
            return cached[1]
        return NativePlaneSequencePlan.from_dict(self.to_dict()["sequence_plan"])

    @property
    def source_plan(self):
        return self.sequence.plans()[0].source_plan


def require_current_collection_plan(plan, inventory, **current_binding):
    """A controller acceptance fence; not an atomic DB transaction or grant."""
    from .source_byte_binding import require_current_byte_plan
    plan = NativePlaneCollectionPlan.from_dict(plan.to_dict())
    require_current_byte_plan(plan.source_plan, inventory, **current_binding)
    return plan
