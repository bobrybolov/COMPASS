"""Immutable job references against the last queue snapshot; no dependency readiness inference."""
from dataclasses import dataclass
from .foundation_client import ClientError
from .queue_view import JobDetailView, QueueView


@dataclass(frozen=True)
class JobRelationship:
    kind: str
    job_id: str
    expected_sha256: str | None
    artifact_ids: tuple[str, ...]
    actual_sha256: str | None
    observed_state: str | None
    in_snapshot: bool
    binding_status: str


def job_relationships(detail, queue):
    if not isinstance(detail, JobDetailView) or not isinstance(queue, QueueView):
        raise TypeError("Expected shared validated job detail and queue views")
    if detail.snapshot.environment_kind != queue.snapshot.environment_kind:
        raise ClientError("UI_JOB_RELATION_NAMESPACE_MISMATCH",
                          "Связи job не сопоставляются с queue другого namespace.")
    spec = detail.spec.to_dict()
    records = {record.to_dict()["id"]: record.to_dict() for record in queue.jobs}
    refs = []
    if spec["parent_id"] is not None:
        refs.append(("PARENT", spec["parent_id"], None, ()))
    refs.extend(("CHILD", child, None, ()) for child in spec["expected_child_ids"])
    refs.extend(("DEPENDENCY", dep["job_id"], dep["task_spec_sha256"], tuple(dep["artifact_ids"]))
                for dep in spec["dependencies"])
    rows = []
    for kind, job_id, expected, artifacts in refs:
        record = records.get(job_id)
        actual = record["task_spec_sha256"] if record is not None else None
        status = ("NOT_LISTED_IN_SNAPSHOT" if record is None else
                  "TASK_SPEC_HASH_MISMATCH" if expected is not None and actual != expected else
                  "RECORD_PRESENT_OUTPUTS_NOT_VERIFIED")
        rows.append(JobRelationship(kind, job_id, expected, artifacts, actual,
                                    record["observed_state"] if record is not None else None,
                                    record is not None, status))
    return tuple(rows)
