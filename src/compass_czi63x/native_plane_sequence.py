"""Explicit immutable native-plane sequences and recorded-report projections.

This module performs no source, decoder, registry, queue or array IO. A sequence
is an ordered list of original single-plane plans, not permission to execute
them or an inferred full-stack selector. Every future dispatch must use the
existing per-plan current-source, admission and owned-artifact gates.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, identifier, require
from .native_plane_operation import NativePlaneObservationPlan
from .native_plane_report_contract import NativePlaneReportView

SCHEMA = "native-plane-sequence-plan/1"
MAX_PLAN_COUNT = 256
MAX_SERIALIZED_BYTES = 2 * 1024 * 1024
MAX_TOTAL_DECLARED_ARRAY_BYTES = 2**63 - 1


@dataclass(frozen=True)
class NativePlaneSequencePlan:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "id", "plans", "limits"})
        require(value["schema_version"] == SCHEMA and identifier(value["id"])
                and len(value["id"]) <= 128, "Explicit native sequence identity required.")
        limits = value["limits"]
        closed(limits, {"max_plans", "max_serialized_bytes", "max_total_declared_array_bytes"})
        for key, cap in (("max_plans", MAX_PLAN_COUNT),
                         ("max_serialized_bytes", MAX_SERIALIZED_BYTES),
                         ("max_total_declared_array_bytes", MAX_TOTAL_DECLARED_ARRAY_BYTES)):
            require(type(limits[key]) is int and 1 <= limits[key] <= cap,
                    "Explicit bounded native sequence limits required.",
                    code="NATIVE_SEQUENCE_INVALID_LIMIT")
        raw_plans = value["plans"]
        require(isinstance(raw_plans, list) and 1 <= len(raw_plans) <= limits["max_plans"],
                "Nonempty explicit plane list exceeds sequence capacity; no expansion.",
                code="NATIVE_SEQUENCE_PLAN_LIMIT", status=413)
        plans = [NativePlaneObservationPlan.from_dict(p) for p in raw_plans]
        source = plans[0].source_plan.data_json
        require(all(p.source_plan.data_json == source for p in plans),
                "One exact source byte plan is required; no cross-source rebinding.",
                code="NATIVE_SEQUENCE_SOURCE_MISMATCH", status=409)
        require(len({p.plan_sha256 for p in plans}) == len(plans),
                "The same original plane plan cannot occupy two sequence positions.",
                code="NATIVE_SEQUENCE_DUPLICATE_PLAN", status=409)
        # These are declared per-plane upper bounds, not observed array sizes,
        # process memory bounds or a runtime capacity qualification.
        declared = sum(p.to_dict()["plane_limits"]["max_array_bytes"] for p in plans)
        require(declared <= limits["max_total_declared_array_bytes"],
                "Sequence declared array-byte budget exceeded.",
                code="NATIVE_SEQUENCE_DECLARED_ARRAY_LIMIT", status=413)
        body = canonical(dict(schema_version=SCHEMA, id=value["id"],
                              plans=[p.to_dict() for p in plans], limits=dict(limits)))
        require(len(body.encode()) <= limits["max_serialized_bytes"],
                "Complete native sequence exceeds its explicit serialized capacity.",
                code="NATIVE_SEQUENCE_SERIALIZED_LIMIT", status=413)
        value = cls(body)
        # Reuse only validated immutable derived DTOs, never live IO/admission.
        object.__setattr__(value, "_validated_plans", (body, tuple(plans)))
        return value

    @classmethod
    def create(cls, plans, *, sequence_id, max_plans, max_serialized_bytes,
               max_total_declared_array_bytes):
        require(isinstance(plans, (list, tuple)),
                "Explicit finite original plane plans required; no lazy selector expansion.")
        return cls.from_dict(dict(schema_version=SCHEMA, id=sequence_id,
            plans=[p.to_dict() for p in plans],
            limits=dict(max_plans=max_plans, max_serialized_bytes=max_serialized_bytes,
                        max_total_declared_array_bytes=max_total_declared_array_bytes)))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def plan_sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

    def plans(self):
        cached = getattr(self, "_validated_plans", None)
        if cached is not None and cached[0] == self.data_json:
            return cached[1]
        # The immutable stored order is the only iteration order.
        return tuple(NativePlaneObservationPlan.from_dict(p) for p in self.to_dict()["plans"])

    @property
    def declared_array_byte_upper_bound(self):
        return sum(p.to_dict()["plane_limits"]["max_array_bytes"] for p in self.plans())


def project_recorded_native_sequence(sequence, observations, *, max_output_bytes):
    """Match independently supplied report/artifact/job bindings to exact plans.

    Missing input means NO_REPORT_PROVIDED, never a claim that a job did not run.
    Artifact acceptance and a recorded producer do not establish a process
    terminal, current bytes, current resources or scientific qualification.
    """
    sequence = NativePlaneSequencePlan.from_dict(sequence.to_dict())
    require(type(max_output_bytes) is int and 1 <= max_output_bytes <= MAX_SERIALIZED_BYTES,
            "Explicit bounded sequence projection output required.",
            code="NATIVE_SEQUENCE_INVALID_LIMIT")
    require(isinstance(observations, list), "Explicit recorded observation list required.")
    plans = sequence.plans()
    require(len(observations) <= len(plans), "Too many recorded bindings for this sequence.",
            code="NATIVE_SEQUENCE_REPORT_LIMIT", status=413)
    by_index = {}
    for item in observations:
        closed(item, {"index", "report", "artifact_status", "job_spec"})
        index = item["index"]
        require(type(index) is int and 0 <= index < len(plans) and index not in by_index,
                "Unique in-range explicit sequence position required.",
                code="NATIVE_SEQUENCE_REPORT_INDEX")
        report = NativePlaneReportView.from_dict(item["report"])
        report.require_plan(plans[index]).require_artifact(item["artifact_status"]).require_job(item["job_spec"])
        by_index[index] = report.to_dict()
    rows = []
    for index, plan in enumerate(plans):
        request = plan.to_dict()
        report = by_index.get(index)
        row = dict(index=index, plan_sha256=plan.plan_sha256,
            selector=request["selector"], execution_generation=request["execution_generation"],
            declared_array_byte_upper_bound=request["plane_limits"]["max_array_bytes"],
            status="NO_REPORT_PROVIDED", reason_code="NO_RECORDED_REPORT_PROVIDED",
            recorded_report=None)
        if report is not None:
            observation = report["payload"]["result"]
            row.update(status="RECORDED_COMMITTED_REPORT_AVAILABLE", reason_code=None,
                recorded_report=dict(artifact_id=report["artifact_id"],
                    manifest_sha256=report["manifest_sha256"],
                    payload_sha256=report["payload_sha256"],
                    task_spec_sha256=report["task_spec_sha256"], producer=report["producer"],
                    array_sha256=observation["array_sha256"],
                    plane_metadata=observation["plane_metadata"]))
        rows.append(row)
    source = plans[0].source_plan.to_dict()
    result = dict(schema_version="native-plane-sequence-projection/1",
        sequence_id=sequence.to_dict()["id"], sequence_plan_sha256=sequence.plan_sha256,
        namespace_id=source["namespace_id"], project_id=source["project_id"],
        source_fingerprint=source["source_fingerprint"],
        registry_revision=source["registry_revision"],
        source_manifest_revision=source["source_manifest_revision"],
        source_plan_sha256=plans[0].source_plan.plan_sha256,
        requested_plan_count=len(plans), recorded_report_count=len(by_index),
        missing_report_count=len(plans)-len(by_index), rows=rows,
        status=("ALL_REQUESTED_RECORDED_REPORTS_AVAILABLE" if len(by_index)==len(plans)
                else "PARTIAL_REQUESTED_RECORDED_REPORTS"),
        coverage_scope="ONLY_EXPLICIT_ORIGINAL_PLANS_NOT_SOURCE_PIXEL_OR_STACK_COVERAGE",
        declared_array_byte_upper_bound=sequence.declared_array_byte_upper_bound,
        array_delivery="NOT_INCLUDED", source_io="NOT_RUN", native_worker="NOT_RUN",
        source_registration="NOT_PERFORMED", current_source_freshness="NOT_REVALIDATED",
        current_process_presence="NOT_REVALIDATED", current_resource_enforcement="NOT_REVALIDATED",
        actual_process_terminal="NOT_ESTABLISHED_BY_REPORT_VIEW",
        scientific_qualification="NOT_RUN", biological_n="NOT_INFERRED",
        channel_role_mapping="NOT_RESOLVED", physical_geometry="NOT_QUALIFIED")
    require(len(canonical(result).encode()) <= max_output_bytes,
            "Complete recorded sequence projection exceeds capacity; no truncation.",
            code="NATIVE_SEQUENCE_PROJECTION_LIMIT", status=413)
    return result
