"""Pure T04 remote observation declarations, never a remote executor or authority.

Connection loss preserves command/job/attempt identity and the last reported
state. Even a matching CONNECTED declaration cannot prove authentication,
freshness, process exit, artifact acceptance, or permission to retry.
Existing job/1 and remote-server/1 wire records are reused without alteration.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, identifier, require
from .job_contract import JobRecord
from .records import environment, sha
from .remote_identity_contract import (
    IDENTITY_FIELDS, RemoteServerSnapshot, compare_declared_identity,
)

CONNECTIONS = frozenset({"CONNECTED", "DISCONNECTED", "RECONNECTING"})


@dataclass(frozen=True)
class RemoteCommandContext:
    """An immutable caller-owned reference, not a server acknowledgement."""
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "project_id", "command_id", "payload_sha256",
                       "task_spec_sha256", "job_id", "attempt_id", "environment_kind"})
        require(value["schema_version"] == "remote-command-context/1",
                "Unsupported remote command context schema.")
        require(identifier(value["project_id"]) and identifier(value["command_id"])
                and sha(value["payload_sha256"]) and sha(value["task_spec_sha256"])
                and environment(value["environment_kind"]),
                "Explicit project, original command, payload/spec hashes and namespace required.")
        require(all(value[k] is None or identifier(value[k]) for k in ("job_id", "attempt_id"))
                and (value["attempt_id"] is None or value["job_id"] is not None),
                "Attempt requires a known job; unknown IDs remain explicit null.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


@dataclass(frozen=True)
class RemoteJobObservation:
    """Validated consistency of supplied declarations; no external trust implied."""
    data_json: str

    @classmethod
    def from_dict(cls, value, *, expected_context, expected_server,
                  current_source_fingerprint):
        closed(value, {"schema_version", "context", "server_snapshot",
                       "connection_state", "job"})
        require(value["schema_version"] == "remote-job-observation/1",
                "Unsupported remote job observation schema.")
        require(type(expected_context) is RemoteCommandContext
                and type(expected_server) is RemoteServerSnapshot,
                "Independent typed expected command and server references required.")
        context = RemoteCommandContext.from_dict(expected_context.to_dict()).to_dict()
        reported_context = RemoteCommandContext.from_dict(value["context"]).to_dict()
        require(reported_context == context,
                "Observation belongs to another original command/job/attempt/payload/spec.",
                code="REMOTE_OBSERVATION_CONTEXT_MISMATCH")
        expected_server = RemoteServerSnapshot.from_dict(expected_server.to_dict())
        actual_server = RemoteServerSnapshot.from_dict(value["server_snapshot"])
        expected = expected_server.to_dict()
        comparison = compare_declared_identity(
            actual_server, expected={k: expected[k] for k in IDENTITY_FIELDS},
            current_source_fingerprint=current_source_fingerprint)
        require(comparison.verdict == "DECLARATIONS_MATCH_ONLY",
                "Remote target, boot, build, source, profile or namespace differs.",
                code="REMOTE_OBSERVATION_SERVER_MISMATCH")
        require(expected["project_id"] == context["project_id"]
                and expected["environment_kind"] == context["environment_kind"],
                "Command and selected server belong to different project/namespace.",
                code="REMOTE_OBSERVATION_CONTEXT_MISMATCH")
        require(isinstance(value["connection_state"], str)
                and value["connection_state"] in CONNECTIONS,
                "Unknown connection state cannot be normalized into connected.")
        if value["job"] is not None:
            job = JobRecord.from_dict(value["job"]).to_dict()
            require(context["job_id"] is not None
                    and job["id"] == context["job_id"]
                    and job["attempt_id"] == context["attempt_id"]
                    and job["task_spec_sha256"] == context["task_spec_sha256"]
                    and job["environment_kind"] == context["environment_kind"],
                    "Reported job differs from the independently selected original.",
                    code="REMOTE_OBSERVATION_JOB_MISMATCH")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def revision(self):
        return sha256(self.data_json.encode()).hexdigest()

    @property
    def allows_mutations(self):
        return False


def remote_observation_view(observation, *, expected_context, expected_server,
                            current_source_fingerprint):
    """Revalidate even directly constructed records before producing a view.

    This is deliberately a declaration-only projection. A future authenticated
    transport must separately reconcile the original command and actual worker;
    this function never becomes the application admission or acceptance gate.
    """
    require(type(observation) is RemoteJobObservation,
            "Exact remote observation record required.")
    checked = RemoteJobObservation.from_dict(
        observation.to_dict(), expected_context=expected_context,
        expected_server=expected_server,
        current_source_fingerprint=current_source_fingerprint)
    data = checked.to_dict()
    context, job = data["context"], data["job"]
    unknown = data["connection_state"] != "CONNECTED" or job is None
    return {
        "schema_version": "remote-job-observation-view/1",
        "observation_revision": checked.revision,
        "project_id": context["project_id"],
        "command_id": context["command_id"],
        "payload_sha256": context["payload_sha256"],
        "task_spec_sha256": context["task_spec_sha256"],
        "job_id": context["job_id"],
        "attempt_id": context["attempt_id"],
        "connection_state": data["connection_state"],
        "reported_observed_state": None if job is None else job["observed_state"],
        "reported_desired_intent": None if job is None else job["desired_intent"],
        "reported_job_revision": None if job is None else job["revision"],
        "reported_checkpoint_artifact_id": None if job is None else job["checkpoint_artifact_id"],
        "outcome": "REMOTE_OUTCOME_UNKNOWN" if unknown else "DECLARED_SNAPSHOT_ONLY",
        "reason": "CONNECTION_UNCONFIRMED" if data["connection_state"] != "CONNECTED"
                  else "ORIGINAL_JOB_UNOBSERVED" if job is None
                  else "AUTHENTICITY_FRESHNESS_AND_WORKER_OUTCOME_UNVERIFIED",
        "required_action": "RECONCILE_ORIGINAL_IDS_NO_RESUBMIT",
        "allows_mutations": False,
        "may_resubmit": False,
        "may_signal": False,
        "job_exit_proven": False,
        "artifact_acceptance": "NOT_IMPLIED_BY_OBSERVATION",
        "environment_kind": context["environment_kind"],
    }
