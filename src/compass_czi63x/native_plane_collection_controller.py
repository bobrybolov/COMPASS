"""Opt-in bounded native collection queue pump in the existing HTTP controller thread.

No service, scheduler thread or detached worker is created. Without an explicit
configuration, the application remains a metadata-only administrative server.
The dispatcher persists one exact ordered RAW_NATIVE collection under one source interval.
No preparation, model, geometry conversion or scientific qualification is granted.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import time
import uuid

from .contracts import ContractError, canonical, closed, identifier, integer, require
from .records import sha
from .resource_contract import ResourcePolicy, ResourceDemand, vector
from .runtime_contract import resource_observation
from .queue_contract import JobSpec
from .native_plane_collection_plan import OPERATION
from .native_plane_collection_admission import SCOPE, WORKER_PROFILE, RUNTIME_PROFILE, EVIDENCE_KIND, MIN_ADDRESS_BYTES
from .native_plane_collection_dispatcher import NativePlaneCollectionDispatcher
from .sources import parse_json
from .native_plane_collection_queue_status import NativeCollectionQueueStatus


@dataclass(frozen=True)
class NativeCollectionQueueConfiguration:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "id", "source_fingerprint", "namespace_id", "environment_kind",
                       "runtime_python", "resource_policy", "resources", "blas_threads",
                       "operation_timeout_seconds", "max_attempts", "max_dispatch_seconds", "wait_poll_seconds", "resource_lease_seconds"})
        require(value["schema_version"] == "native-plane-collection-queue-configuration/1"
                and identifier(value["id"]) and identifier(value["namespace_id"])
                and sha(value["source_fingerprint"]) and isinstance(value["environment_kind"], str)
                and value["environment_kind"] in {"REAL", "SYNTHETIC"},
                "Exact native collection queue identity/namespace required.")
        require(isinstance(value["runtime_python"], str) and Path(value["runtime_python"]).is_absolute(),
                "Explicit pinned native interpreter path required.")
        policy = ResourcePolicy.from_dict(value["resource_policy"]).to_dict()
        require(policy["source_fingerprint"] == value["source_fingerprint"] and SCOPE in policy["allowed_scopes"],
                "Explicit engineering native collection IO policy required.")
        resources = vector(value["resources"], positive=True)
        require(resources["vram_bytes"] == 0 and resources["io_slots"] == 1
                and resources["cpu_tokens"] == 1 and resources["ram_bytes"] >= MIN_ADDRESS_BYTES
                and type(value["blas_threads"]) is int and value["blas_threads"] == 1,
                "Explicit CPU/RAM/IO bound required; no model/GPU fallback.")
        require(type(value["operation_timeout_seconds"]) is int and 1 <= value["operation_timeout_seconds"] <= 60
                and type(value["max_dispatch_seconds"]) is int and
                    value["operation_timeout_seconds"] + 6 <= value["max_dispatch_seconds"] <= 110
                and type(value["max_attempts"]) is int and 1 <= value["max_attempts"] <= 100
                and type(value["wait_poll_seconds"]) is int and 1 <= value["wait_poll_seconds"] <= 5,
                "Explicit bounded engineering dispatch/attempt/wait limits required.")
        require(type(value["resource_lease_seconds"]) is int
                and value["operation_timeout_seconds"] <= value["resource_lease_seconds"] <= 3600,
                "Explicit native resource lease must cover the operation timeout.")
        body = canonical(value)
        require(len(body.encode()) <= 16384, "Native plane queue configuration byte limit.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def revision(self):
        return sha256(self.data_json.encode()).hexdigest()


class NativeCollectionQueueController:
    def __init__(self, server, configuration):
        self.server = server
        if isinstance(configuration, (str, Path)):
            with Path(configuration).open("rb") as stream:
                raw = stream.read(16385)
            require(len(raw) <= 16384, "Native plane queue configuration byte limit.")
            configuration = parse_json(raw, "native-plane-collection-queue-configuration")
        self.configuration = NativeCollectionQueueConfiguration.from_dict(configuration)
        self.config = self.configuration.to_dict()
        require(self.config["source_fingerprint"] == server.profile.source_fingerprint
                and self.config["namespace_id"] == server.profile.project_id
                and self.config["environment_kind"] == server.registry.environment_kind,
                "Native plane queue configuration belongs to another source/workspace.",
                code="NATIVE_COLLECTION_QUEUE_CONFIGURATION_MISMATCH")
        self.resources = server.resource_store()
        self.jobs = server.job_store()
        self.dispatcher = NativePlaneCollectionDispatcher(self.jobs, self.resources,
            runtime_python=self.config["runtime_python"], source_root=server.source_root)
        self.policy = ResourcePolicy.from_dict(self.config["resource_policy"])
        current = self.resources.read()
        if current["data"]["policy_revision"] is None:
            self.resources.execute("policy", dict(
                command_id="native-collection-queue-policy-" + self.configuration.revision,
                expected_revision=current["revision"], environment_kind=server.registry.environment_kind,
                payload=dict(policy=self.policy.to_dict())),
                observation=resource_observation(server.registry.directory, server.registry.filesystem))
        else:
            require(current["data"]["policy_revision"] == self.policy.revision,
                    "Installed policy differs from explicit native collection queue configuration.",
                    code="NATIVE_COLLECTION_QUEUE_POLICY_MISMATCH", status=409)
        self.started_monotonic = time.monotonic()
        self.retry_after = self.started_monotonic
        self.seen_attempts = set()
        self.terminal_attempts = set()
        self.state, self.reason = "IDLE", None
        self.last_job_id = None
        self.last_result = None
        self.running = False
        self.enabled = True

    def status(self):
        return NativeCollectionQueueStatus.from_dict({
            "schema_version": "native-plane-collection-queue-status/1", "configuration_state": "CONFIGURED",
            "configuration_revision": self.configuration.revision,
            "source_fingerprint": self.server.profile.source_fingerprint,
            "namespace_id": self.server.profile.project_id, "environment_kind": self.server.registry.environment_kind,
            "operation": OPERATION, "scope": SCOPE, "dispatch_state": self.state,
            "workspace_revision": self.server.workspace_identity.read()["revision"],
            "enqueue_capability": "SOURCE_FENCED_CREATE_COMMAND_SUPPORTED",
            "enqueue_method": "POST", "enqueue_path": "/v1/jobs", "enqueue_reason_code": None,
            "reason_code": self.reason, "last_job_id": self.last_job_id,
            "started_attempts": len(self.seen_attempts), "terminal_attempts": len(self.terminal_attempts),
            "max_attempts": self.config["max_attempts"],
            "bound_policy_revision": self.policy.revision,
            "scientific_dispatch": "NOT_QUALIFIED", "native_collection_scope": "NATIVE_NONMOSAIC_GRAY16_EXPLICIT_ORDERED_COLLECTION_ONLY",
            "pixel_dispatch": "RESOURCE_ADMISSION_REQUIRED", "array_delivery": "NOT_INCLUDED", "runtime_qualification": "NOT_ESTABLISHED_BY_CONFIGURATION",
        }).to_dict()

    def _collect_attempts(self, job_id, before):
        for attempt in self.jobs.leases.attempts(job_id):
            aid = attempt["attempt_id"]
            if aid not in before:
                self.seen_attempts.add(aid)
                if attempt["terminal_receipt"] is not None:
                    self.terminal_attempts.add(aid)

    def _pump_control_requests(self, job_id, before):
        self._collect_attempts(job_id, before)
        self.state = "RUNNING"
        if self.server.native_collection_queue_closing:
            record = self.jobs.get(job_id)
            if record["desired_intent"] != "CANCEL":
                self.jobs.execute("intent", dict(
                    command_id=str(uuid.uuid4()), expected_revision=record["revision"],
                    environment_kind=self.server.registry.environment_kind,
                    payload=dict(desired_intent="CANCEL")), job_id=job_id)
            return
        # Same controller/SQLite thread. Worker is waiting for the explicit
        # progress control reply; no recursive service_actions/second dispatch.
        original_timeout = self.server.timeout
        try:
            self.server.timeout = 0
            for _ in range(4):
                import select
                if not select.select([self.server], [], [], 0)[0]:
                    break
                self.server.handle_request()
        finally:
            self.server.timeout = original_timeout

    def _wait_reason(self, job_id, reason):
        record = self.jobs.get(job_id)
        if record["observed_state"] == "WAITING_RESOURCES" and record["reason_code"] != reason:
            spec = self.jobs.spec(job_id)
            record["reason_code"] = reason
            self.jobs.db.execute("BEGIN IMMEDIATE")
            try:
                self.jobs._write(spec, record, event_type="job.state_changed")
                self.jobs.db.execute("COMMIT")
            except BaseException:
                self.jobs.db.execute("ROLLBACK")
                raise

    def _close_admission_if_bound(self):
        # Publish exhausted admission in the same controller boundary as terminal
        # collection, before another HTTP status read can observe an idle queue.
        if self.server.native_collection_queue_closing:
            reason = "SERVER_SHUTDOWN"
        elif (len(self.seen_attempts) >= self.config["max_attempts"]
              or self.config["max_dispatch_seconds"] - (time.monotonic() - self.started_monotonic)
                 < self.config["operation_timeout_seconds"] + 6):
            reason = "NATIVE_COLLECTION_QUEUE_DISPATCH_BOUND_REACHED"
        else:
            return False
        self.state, self.reason, self.enabled = "ADMISSION_CLOSED", reason, False
        return True

    def tick(self):
        if not self.enabled or self.running:
            return
        if self._close_admission_if_bound():
            return
        if time.monotonic() < self.retry_after:
            return
        policy_revision = self.resources.read()["data"]["policy_revision"]
        if policy_revision != self.policy.revision:
            self.state, self.reason = "BLOCKED", "NATIVE_COLLECTION_QUEUE_POLICY_CHANGED"
            self.enabled = False
            return
        self.jobs.refresh()
        candidates = []
        for record in self.jobs.view()["jobs"]:
            if record["desired_intent"] == "RUN" and record["observed_state"] == "WAITING_RESOURCES":
                spec = self.jobs.spec(record["id"])
                if spec["task_spec"]["operation"] == OPERATION:
                    candidates.append((record, spec))
        if not candidates:
            self.state, self.reason = "IDLE", None
            return
        record, spec = candidates[0]
        job_id = record["id"]
        self.last_job_id = job_id
        before = {a["attempt_id"] for a in self.jobs.leases.attempts(job_id)}
        next_fence = 1 + max([a["fencing_token"] for a in self.jobs.leases.attempts(job_id)], default=0)
        demand = ResourceDemand.from_dict(dict(
            schema_version="resource-demand/1",
            request_id="native-collection-queue-" + sha256(canonical([job_id, self.configuration.revision, next_fence]).encode()).hexdigest(),
            job_id=job_id, task_spec_sha256=JobSpec.from_dict(spec).task_spec_sha256,
            source_fingerprint=self.server.profile.source_fingerprint,
            environment_kind=self.server.registry.environment_kind, scope=SCOPE,
            worker_profile_id=WORKER_PROFILE, runtime_profile_id=RUNTIME_PROFILE, priority="BATCH",
            resources=self.config["resources"], blas_threads=self.config["blas_threads"],
            estimate_evidence=dict(kind=EVIDENCE_KIND, id="native-collection-queue-config-" + self.configuration.revision),
            lease_seconds=self.config["resource_lease_seconds"])).to_dict()
        self.running, self.state, self.reason = True, "ADMITTING", None
        try:
            result = self.dispatcher.run_one(job_id, demand, expected_policy_revision=self.policy.revision,
                timeout_seconds=self.config["operation_timeout_seconds"],
                on_progress=lambda value: self._pump_control_requests(job_id, before))
            self.last_result = result
            self._collect_attempts(job_id, before)
            if result["decision"] == "WAIT":
                self.state, self.reason = "WAITING_RESOURCES", result["reason"]
                self._wait_reason(job_id, result["reason"])
                self.retry_after = time.monotonic() + self.config["wait_poll_seconds"]
            else:
                self.state, self.reason = "IDLE", None
        except Exception as error:
            self._collect_attempts(job_id, before)
            attempts = [a for a in self.jobs.leases.attempts(job_id) if a["attempt_id"] not in before]
            known_input_failure = (
                isinstance(error, ContractError)
                and error.code in {"NATIVE_READER_FAILED", "NATIVE_MOSAIC_PLANE_UNSUPPORTED",
                    "NATIVE_PIXEL_TYPE_UNSUPPORTED", "NATIVE_FULL_SELECTOR_REQUIRED",
                    "NATIVE_PLANE_RANGE_AMBIGUOUS", "NATIVE_PLANE_BYTE_LIMIT",
                    "NATIVE_PLANE_OUTPUT_MISMATCH", "NATIVE_PLANE_OBSERVATION_OUTPUT_LIMIT",
                    "NATIVE_PLANE_MEMORY_BOUND_EXCEEDED"}
                and self.jobs.get(job_id)["observed_state"] == "FAILED"
                and len(attempts) == 1 and attempts[0]["state"] == "EXITED"
                and attempts[0]["terminal_receipt"] is not None
                and attempts[0]["terminal_receipt"]["actual_process_exited"])
            if known_input_failure:
                # Preserve FAILED source job, move only to another explicit queued job.
                # No retry, profile change or manufactured successful empty result.
                self.state, self.reason = "IDLE", error.code
                self.last_result = dict(decision="KNOWN_TERMINAL_INPUT_FAILURE", job_id=job_id,
                                        reason_code=error.code)
            else:
                self.state, self.reason = "BLOCKED", getattr(error, "code", "NATIVE_COLLECTION_QUEUE_WORKER_FAILURE")
                # Unknown launch/outcome/protocol never becomes a self-poll replay.
                self.enabled = False
        finally:
            self.running = False
            if self.enabled:
                self._close_admission_if_bound()
