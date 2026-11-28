"""S10 snapshot bindings to shared JobRecord/JobSpec/JobsView."""
from dataclasses import dataclass

from compass_czi63x.job_contract import JobRecord
from compass_czi63x.job_control import JobControlView as SharedJobControlView
from compass_czi63x.queue_contract import JobSpec, JobsView
from .foundation_client import ClientError, Snapshot


@dataclass(frozen=True)
class QueueView:
    snapshot: Snapshot
    view: JobsView

    @property
    def jobs(self):
        return tuple(JobRecord.from_dict(row) for row in self.view.to_dict()["jobs"])

    @classmethod
    def parse(cls, snapshot):
        try:
            if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != "jobs"
                    or snapshot.state != "READY" or snapshot.blockers):
                raise ValueError("unconfirmed queue resource/state")
            view = JobsView.from_dict(snapshot.data, environment_kind=snapshot.environment_kind)
            return cls(snapshot, view)
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise ClientError("UI_INVALID_QUEUE_SNAPSHOT", "Список jobs повреждён или не поддерживается.") from exc


@dataclass(frozen=True)
class JobDetailView:
    snapshot: Snapshot
    spec_snapshot: Snapshot
    record: JobRecord
    spec: JobSpec
    source_matches: bool

    @classmethod
    def parse(cls, snapshot, spec_snapshot, *, job_id, environment, expected_fingerprint):
        try:
            if (not isinstance(snapshot, Snapshot) or not isinstance(spec_snapshot, Snapshot)
                    or snapshot.state != "READY" or spec_snapshot.state != "READY"
                    or snapshot.blockers or spec_snapshot.blockers
                    or snapshot.resource_id != "job/" + job_id
                    or spec_snapshot.resource_id != "job-spec/" + job_id
                    or snapshot.environment_kind != spec_snapshot.environment_kind
                    or snapshot.environment_kind != environment):
                raise ValueError("job context mismatch")
            record = JobRecord.from_dict(snapshot.data)
            spec = JobSpec.from_dict(spec_snapshot.data)
            data, immutable = record.to_dict(), spec.to_dict()
            if (data["id"] != immutable["id"] or data["id"] != job_id
                    or data["revision"] != snapshot.revision
                    or data["environment_kind"] != environment
                    or immutable["environment_kind"] != environment
                    or data["task_spec_sha256"] != spec.task_spec_sha256):
                raise ValueError("job/spec identity, revision or hash mismatch")
            return cls(snapshot, spec_snapshot, record, spec,
                       immutable["source_fingerprint"] == expected_fingerprint)
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise ClientError("UI_INVALID_JOB_DETAIL", "Job и immutable spec не согласованы.") from exc


@dataclass(frozen=True)
class ControlView:
    """Exact shared control DTO bound to the separately observed job/spec."""
    snapshot: Snapshot
    view: SharedJobControlView

    @classmethod
    def parse(cls, snapshot, detail):
        try:
            job = detail.record.to_dict()
            if (not isinstance(snapshot, Snapshot)
                    or snapshot.resource_id != "job-control/" + job["id"]
                    or snapshot.environment_kind != detail.snapshot.environment_kind
                    or snapshot.state != "READY" or snapshot.blockers):
                raise ValueError("unconfirmed control resource/state")
            view = SharedJobControlView.from_dict(snapshot.data)
            data = view.to_dict()
            parent = detail.spec.to_dict()["parent_id"]
            lineage = data["parent_control_lineage"]
            if (data["job_id"] != job["id"]
                    or data["environment_kind"] != job["environment_kind"]
                    or data["task_spec_sha256"] != job["task_spec_sha256"]
                    or snapshot.revision != data["control_revision"]
                    or any(data[k] != job[k] for k in
                           ("desired_intent", "observed_state", "attempt_id", "capabilities"))
                    or (not lineage if parent is not None else bool(lineage))
                    or (parent is not None and lineage[0]["job_id"] != parent)):
                raise ValueError("control/job/spec context mismatch")
            return cls(snapshot, view)
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise ClientError("UI_INVALID_JOB_CONTROL",
                              "Управление задачей не связано с текущими job и spec.") from exc
