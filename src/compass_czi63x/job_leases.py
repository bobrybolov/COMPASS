"""T06 owned attempt leases; no subprocess launcher or real resource admission.

Real dispatch is closed until T07 supplies a qualified adapter. The explicit
SYNTHETIC fixture claim exercises identical persisted fencing/recovery logic.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import resource
import time
import uuid
from .contracts import ContractError, canonical, closed, identifier, require
from .job_contract import ProgressRecord
from .worker_identity import WorkerIdentity, boot_id

ACTIVE = frozenset({"RUNNING", "CHECKPOINTING", "RECOVERING"})


class LeaseEngine:
    def __init__(self, jobs):
        self.jobs, self.db, self.artifacts = jobs, jobs.db, jobs.artifacts
        self.clock = time.monotonic
        self._handles = {}
        self.artifacts.acceptance_guard = self.admit_artifact

    def attempts(self, job_id):
        return [json.loads(row[0]) for row in self.db.execute(
            "SELECT body FROM application_attempts WHERE job_id=? ORDER BY fencing_token", (job_id,))]

    def failed_attempt_count(self, job_id):
        count = 0
        for attempt in self.attempts(job_id):
            receipt = attempt["terminal_receipt"]
            if attempt["state"] in {"LOST", "START_FAILED"}:
                count += 1
            elif receipt is not None and (receipt["exit_code"] != 0 or receipt["reported_outcome"] == "FAILED"):
                count += 1
        return count

    def _attempt(self, job_id, attempt_id=None, fencing_token=None):
        record = self.jobs.get(job_id)
        chosen = record["attempt_id"] if attempt_id is None else attempt_id
        row = self.db.execute("SELECT body FROM application_attempts WHERE attempt_id=? AND job_id=?",
                              (chosen, job_id)).fetchone()
        require(row is not None and record["attempt_id"] == chosen, "Attempt не является current.",
                code="JOB_STALE_ATTEMPT", status=409)
        attempt = json.loads(row[0])
        require(fencing_token is None or (type(fencing_token) is int and fencing_token > 0 and attempt["fencing_token"] == fencing_token),
                "Fencing token не current.", code="JOB_STALE_FENCE", status=409)
        return record, attempt

    def _save(self, spec, record, attempt, *, event_type):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("INSERT INTO application_attempts VALUES(?,?,?,?) ON CONFLICT(attempt_id) DO UPDATE SET body=excluded.body",
                            (attempt["attempt_id"], spec["id"], attempt["fencing_token"], canonical(attempt)))
            result = self.jobs._write(spec, record, event_type=event_type)
            self.jobs._refresh_in_transaction()
            self.db.execute("COMMIT")
            return result
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def _resource_admission(self, job_id, identity, resource_store, lease_id):
        require(resource_store is not None and resource_store is self.jobs.resources and resource_store.registry is self.jobs.registry,
                "Actual resource ledger not connected.", code="JOB_ADMISSION_UNQUALIFIED", status=409)
        resource_store.read()  # Validate persisted policy/lease identities before use.
        lease = resource_store._get(lease_id)
        spec = self.jobs.spec(job_id)
        demand = lease["request"]
        require(lease["state"] in {"BOUND","RELEASED"} and lease["owner"] == identity.to_dict() and
                demand["job_id"] == job_id and demand["task_spec_sha256"] == self.jobs.get(job_id)["task_spec_sha256"]
                and all(demand[k] == spec[k] for k in
                        ("source_fingerprint","environment_kind","scope","worker_profile_id","runtime_profile_id")),
                "Resource lease does not bind current task/owner.", code="JOB_ADMISSION_UNQUALIFIED", status=409)
        return lease

    def claim(self, job_id=None, identity=None, *, resource_store=None, lease_id=None, child=None):
        require(self.jobs.registry.environment_kind == "DOCUMENT_ONLY" and resource_store is not None
                and isinstance(identity,WorkerIdentity) and child is not None,
                "Worker dispatch not qualified for this scope.",code="WORKER_DISPATCH_NOT_QUALIFIED",status=409)
        spec = self.jobs.spec(job_id)
        self.jobs._document_profile(spec)
        require(self.jobs.registry.environment_kind == "DOCUMENT_ONLY" and spec["scope"] == "DOCUMENT_ADMIN"
                and spec["task_spec"]["operation"] == "archive-source-profile/1",
                "Only the qualified document producer may use real admission.", code="WORKER_DISPATCH_NOT_QUALIFIED", status=409)
        lease = self._resource_admission(job_id,identity,resource_store,lease_id)
        require(lease["state"] == "BOUND" and
                lease["request"]["estimate_evidence"]["kind"] == "ENFORCED_DOCUMENT_ADDRESS_BOUND",
                "Live bound enforced document reservation required.", code="JOB_ADMISSION_UNQUALIFIED", status=409)
        return self._claim_owned(job_id,identity,admission_evidence_id="resource-"+lease_id,child=child,
                                 admission_mode="DOCUMENT_RESOURCE_ADMITTED",resource_lease_id=lease_id)

    def claim_byte_io(self, job_id, identity, *, resource_store, lease_id, child):
        require(self.jobs.registry.environment_kind in {"REAL", "SYNTHETIC"}
                and isinstance(identity, WorkerIdentity) and child is not None,
                "Byte IO requires an owned captured child.", code="WORKER_DISPATCH_NOT_QUALIFIED", status=409)
        spec = self.jobs.spec(job_id)
        self.jobs._byte_profile(spec)
        self.jobs._current_byte_plan(spec)
        lease = self._resource_admission(job_id, identity, resource_store, lease_id)
        require(lease["state"] == "BOUND"
                and lease["request"]["estimate_evidence"]["kind"] == "ENFORCED_BYTE_IO_ADDRESS_BOUND",
                "Live bound byte IO resource reservation required.",
                code="JOB_ADMISSION_UNQUALIFIED", status=409)
        return self._claim_owned(job_id, identity, admission_evidence_id="resource-" + lease_id, child=child,
                                 admission_mode="BYTE_IO_RESOURCE_ADMITTED", resource_lease_id=lease_id)

    def claim_native_metadata(self,job_id,identity,*,resource_store,lease_id,child):
        from .native_metadata_admission import EVIDENCE_KIND,ADMISSION_MODE
        require(self.jobs.registry.environment_kind in {"REAL","SYNTHETIC"}
                and isinstance(identity,WorkerIdentity) and child is not None,
                "Native metadata requires an owned captured child.",code="WORKER_DISPATCH_NOT_QUALIFIED",status=409)
        spec=self.jobs.spec(job_id)
        self.jobs._native_metadata_profile(spec)
        self.jobs._current_native_metadata_plan(spec)
        lease=self._resource_admission(job_id,identity,resource_store,lease_id)
        require(lease["state"] == "BOUND" and lease["request"]["estimate_evidence"]["kind"] == EVIDENCE_KIND,
                "Live bound native metadata resource reservation required.",code="JOB_ADMISSION_UNQUALIFIED",status=409)
        return self._claim_owned(job_id,identity,admission_evidence_id="resource-"+lease_id,child=child,
                                 admission_mode=ADMISSION_MODE,resource_lease_id=lease_id)

    def claim_native_plane(self, job_id, identity, *, resource_store, lease_id, child):
        from .native_plane_admission import EVIDENCE_KIND, ADMISSION_MODE
        require(self.jobs.registry.environment_kind in {"REAL", "SYNTHETIC"}
                and isinstance(identity, WorkerIdentity) and child is not None,
                "Native plane requires an owned captured child.",
                code="WORKER_DISPATCH_NOT_QUALIFIED", status=409)
        spec = self.jobs.spec(job_id)
        self.jobs._native_plane_profile(spec)
        self.jobs._current_native_plane_plan(spec)
        lease = self._resource_admission(job_id, identity, resource_store, lease_id)
        require(lease["state"] == "BOUND"
                and lease["request"]["estimate_evidence"]["kind"] == EVIDENCE_KIND,
                "Live bound native plane resource reservation required.",
                code="JOB_ADMISSION_UNQUALIFIED", status=409)
        return self._claim_owned(job_id, identity,
            admission_evidence_id="resource-" + lease_id, child=child,
            admission_mode=ADMISSION_MODE, resource_lease_id=lease_id)

    def claim_native_plane_snapshot(self, job_id, identity, *, resource_store, lease_id, child):
        from .native_plane_snapshot_admission import EVIDENCE_KIND, ADMISSION_MODE
        require(self.jobs.registry.environment_kind in {"REAL", "SYNTHETIC"}
                and isinstance(identity, WorkerIdentity) and child is not None,
                "Native plane snapshot requires an owned captured child.",
                code="WORKER_DISPATCH_NOT_QUALIFIED", status=409)
        spec = self.jobs.spec(job_id)
        self.jobs._native_plane_snapshot_profile(spec)
        self.jobs._current_native_plane_snapshot_plan(spec)
        lease = self._resource_admission(job_id, identity, resource_store, lease_id)
        require(lease["state"] == "BOUND"
                and lease["request"]["estimate_evidence"]["kind"] == EVIDENCE_KIND,
                "Live bound native plane snapshot resource reservation required.",
                code="JOB_ADMISSION_UNQUALIFIED", status=409)
        return self._claim_owned(job_id, identity,
            admission_evidence_id="resource-" + lease_id, child=child,
            admission_mode=ADMISSION_MODE, resource_lease_id=lease_id)

    def claim_native_plane_collection(self, job_id, identity, *, resource_store, lease_id, child):
        from .native_plane_collection_admission import EVIDENCE_KIND, ADMISSION_MODE
        require(self.jobs.registry.environment_kind in {"REAL", "SYNTHETIC"}
                and isinstance(identity, WorkerIdentity) and child is not None,
                "Native collection requires an owned captured child.",
                code="WORKER_DISPATCH_NOT_QUALIFIED", status=409)
        spec = self.jobs.spec(job_id)
        self.jobs._native_plane_collection_profile(spec)
        self.jobs._current_native_plane_collection_plan(spec)
        lease = self._resource_admission(job_id, identity, resource_store, lease_id)
        require(lease["state"] == "BOUND"
                and lease["request"]["estimate_evidence"]["kind"] == EVIDENCE_KIND,
                "Live bound native collection resource reservation required.",
                code="JOB_ADMISSION_UNQUALIFIED", status=409)
        return self._claim_owned(job_id, identity,
            admission_evidence_id="resource-" + lease_id, child=child,
            admission_mode=ADMISSION_MODE, resource_lease_id=lease_id)

    def claim_input_copy(self, job_id, identity, *, resource_store, lease_id, child):
        from .input_copy_profile import EVIDENCE_KIND, ADMISSION_MODE
        require(self.jobs.registry.environment_kind in {"REAL", "SYNTHETIC"}
            and isinstance(identity, WorkerIdentity) and child is not None,
            "Input copy requires an owned captured child.",
            code="WORKER_DISPATCH_NOT_QUALIFIED", status=409)
        spec = self.jobs.spec(job_id)
        self.jobs._input_copy_profile(spec)
        self.jobs._current_input_copy_task(spec)
        lease = self._resource_admission(job_id, identity, resource_store, lease_id)
        require(lease["state"] == "BOUND"
            and lease["request"]["estimate_evidence"]["kind"] == EVIDENCE_KIND,
            "Live bound input-copy resource reservation required.",
            code="JOB_ADMISSION_UNQUALIFIED", status=409)
        return self._claim_owned(job_id, identity, admission_evidence_id="resource-" + lease_id,
            child=child, admission_mode=ADMISSION_MODE, resource_lease_id=lease_id)

    def claim_fixture(self, job_id, identity, *, admission_evidence_id, child):
        require(self.jobs.registry.environment_kind == "SYNTHETIC" and
                identifier(admission_evidence_id) and admission_evidence_id.startswith("SYNTHETIC-"),
                "Fixture admission не используется для REAL/DOCUMENT_ONLY worker.", code="JOB_ADMISSION_UNQUALIFIED", status=409)
        return self._claim_owned(job_id,identity,admission_evidence_id=admission_evidence_id,child=child,
                                 admission_mode="SYNTHETIC_FIXTURE_ONLY",resource_lease_id=None)

    def _claim_owned(self, job_id, identity, *, admission_evidence_id, child, admission_mode, resource_lease_id):
        spec, record = self.jobs.spec(job_id), self.jobs.get(job_id)
        require(record["desired_intent"] == "RUN" and record["observed_state"] == "WAITING_RESOURCES" and
                not spec["expected_child_ids"] and spec["expected_artifacts"],
                "Job не допускает current attempt.", code="JOB_NOT_CLAIMABLE", status=409)
        require(isinstance(identity, WorkerIdentity), "Нужна captured child identity.")
        require(child.pid == identity.pid and child.poll() is None, "Нужен живой own Popen handle.", code="JOB_HANDLE_UNCONFIRMED")
        captured = WorkerIdentity.capture_child(identity.pid, worker_id=identity.worker_id)
        require(captured == identity, "Child identity mismatch.", code="JOB_IDENTITY_UNCONFIRMED", status=409)
        prior = self.attempts(job_id)
        for old in prior:
            presence, _ = WorkerIdentity.from_dict(old["owner"]).presence()
            require(presence == "ABSENT", "Прежний owner жив либо identity не подтверждена; reclaim запрещён.",
                    code="JOB_PREVIOUS_OWNER_NOT_ABSENT", status=409)
        require(self.failed_attempt_count(job_id) < spec["retry_policy"]["max_attempts"], "Retry budget исчерпан.", code="JOB_RETRY_EXHAUSTED", status=409)
        for row in self.db.execute("SELECT body FROM application_attempts"):
            old = json.loads(row[0])
            require(old["owner"] != identity.to_dict() or old["state"] in {"EXITED", "LOST"},
                    "Worker уже привязан к другой активной attempt.", code="JOB_WORKER_ALREADY_CLAIMED", status=409)
        now = self.clock()
        attempt = {"schema_version": "job-attempt/1", "job_id": job_id, "attempt_id": str(uuid.uuid4()),
            "fencing_token": 1 + max([a["fencing_token"] for a in prior], default=0),
            "task_spec_sha256": record["task_spec_sha256"], "owner": identity.to_dict(),
            "state": "STARTING", "started_confirmed": False, "boot_id": boot_id(),
            "last_heartbeat": now, "lease_expiry": now + spec["lease_policy"]["expiry_seconds"],
            "admission_mode": admission_mode, "admission_evidence_id": admission_evidence_id,
            "resource_lease_id": resource_lease_id,
            "tickets": [], "terminal_receipt": None, "error_code": None, "recovery_output_acceptance": False}
        record["attempt_id"] = attempt["attempt_id"]
        # A restart-only attempt starts its own progress epoch; old attempt receipts remain immutable.
        record["progress"] = None
        record["observed_state"], record["reason_code"] = "RECOVERING", "START_CONFIRMATION_REQUIRED"
        self._save(spec, record, attempt, event_type="job.attempt_reserved")
        self._handles[attempt["attempt_id"]] = child
        # Identity is durable before any worker packet can be released.
        try:
            for artifact in spec["expected_artifacts"]:
                key = artifact["metadata"]["id"]
                row = self.db.execute("SELECT ticket,state FROM artifact_reservations WHERE artifact_id=?", (key,)).fetchone()
                if row is not None:
                    old_ticket, old_state = json.loads(row[0]), row[1]
                    require(old_ticket["spec"] == artifact and old_ticket["job_id"] == job_id,
                            "Artifact принадлежит другому immutable producer; automatic takeover запрещён.",
                            code="JOB_ARTIFACT_OWNER_CONFLICT", status=409)
                    require(old_state != "COMMITTED", "Expected output уже committed; cache path должен быть отдельным.",
                            code="JOB_OUTPUT_ALREADY_COMMITTED", status=409)
                    if old_state != "SUPERSEDED":
                        self.artifacts.revoke(old_ticket, reason="T06_CONFIRMED_PREVIOUS_OWNER_ABSENT")
                ticket = self.artifacts.reserve(artifact, attempt_id=attempt["attempt_id"], job_id=job_id)
                attempt["tickets"].append(ticket)
            self._save(spec, record, attempt, event_type="job.attempt_prepared")
        except Exception as exc:
            attempt["error_code"] = getattr(exc, "code", "ARTIFACT_ALLOCATION_IO_FAILURE")
            attempt["state"] = "START_FAILED"
            record["observed_state"], record["reason_code"] = "FAILED", attempt["error_code"]
            self._save(spec, record, attempt, event_type="job.state_changed")
            raise
        return deepcopy(attempt)

    def reattach_live_child(self, job_id, attempt_id, child):
        record, attempt = self._attempt(job_id, attempt_id)
        identity = WorkerIdentity.from_dict(attempt["owner"])
        require(child.pid == identity.pid and child.poll() is None and
                WorkerIdentity.capture_child(child.pid, worker_id=identity.worker_id) == identity,
                "Нельзя восстановить terminal proof по чужому/dead/PID-reused handle.",
                code="JOB_HANDLE_UNCONFIRMED", status=409)
        self._handles[attempt_id] = child

    def confirm_started(self, job_id, ack, *, runtime_caps=None):
        closed(ack, {"attempt_id", "fencing_token", "task_spec_sha256", "owner", "worker_profile_id",
                     "runtime_profile_id", "admission_evidence_id"})
        WorkerIdentity.from_dict(ack["owner"])
        record, attempt = self._attempt(job_id, ack["attempt_id"], ack["fencing_token"])
        spec = self.jobs.spec(job_id)
        require(ack["task_spec_sha256"] == record["task_spec_sha256"] and ack["owner"] == attempt["owner"] and
                ack["worker_profile_id"] == spec["worker_profile_id"] and ack["runtime_profile_id"] == spec["runtime_profile_id"] and
                ack["admission_evidence_id"] == attempt["admission_evidence_id"],
                "Worker ACK не совпадает с admitted immutable packet.", code="JOB_START_ACK_MISMATCH", status=409)
        require(WorkerIdentity.from_dict(attempt["owner"]).presence()[0] == "ALIVE",
                "Worker не подтверждён как живой.", code="JOB_IDENTITY_UNCONFIRMED", status=409)
        require(attempt["state"] in {"STARTING", "RUNNING"} and record["desired_intent"] == "RUN",
                "START ACK не разрешает отменённую/приостановленную работу.", code="JOB_INTENT_BLOCKS_START", status=409)
        if attempt["admission_mode"] in {"DOCUMENT_RESOURCE_ADMITTED", "BYTE_IO_RESOURCE_ADMITTED"}:
            lease = self._resource_admission(job_id,WorkerIdentity.from_dict(attempt["owner"]),
                                             self.jobs.resources,attempt["resource_lease_id"])
            demand = lease["request"]
            closed(runtime_caps,{"python","prefix","cpu_ids","address_space_limit_bytes","peak_rss_bytes","thread_environment","scope"})
            closed(runtime_caps["thread_environment"],{"OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS"})
            expected_scope = ("RAW_BYTE_IO_ADDRESS_SPACE_BOUND_NO_CZI_OR_SCIENCE"
                              if attempt["admission_mode"] == "BYTE_IO_RESOURCE_ADMITTED"
                              else "DOCUMENT_ONLY_ADDRESS_SPACE_BOUND_NOT_MODEL_CAPACITY")
            require(runtime_caps["scope"] == expected_scope, "Worker capability scope mismatch.",
                    code="JOB_RUNTIME_CAP_MISMATCH", status=409)
            pid = attempt["owner"]["pid"]
            cpu_ids = runtime_caps["cpu_ids"]
            require(isinstance(cpu_ids,list) and all(type(v) is int for v in cpu_ids) and
                    cpu_ids == sorted(os.sched_getaffinity(pid)) and len(cpu_ids) == demand["resources"]["cpu_tokens"]
                    and runtime_caps["prefix"] == str(Path.home()/".local/share/compass-czi63x/environments/controller-py312-document-v1")
                    and runtime_caps["python"] == "3.12.15" and
                    runtime_caps["address_space_limit_bytes"] == demand["resources"]["ram_bytes"] and
                    resource.prlimit(pid,resource.RLIMIT_AS) == (demand["resources"]["ram_bytes"],)*2 and
                    type(runtime_caps["peak_rss_bytes"]) is int and 0 <= runtime_caps["peak_rss_bytes"] <= demand["resources"]["ram_bytes"]
                    and all(v == str(demand["blas_threads"]) for v in runtime_caps["thread_environment"].values()),
                    "Actual document execution limits do not match resource admission.",
                    code="DOCUMENT_RUNTIME_CAP_MISMATCH",status=409)
            require(WorkerIdentity.from_dict(attempt["owner"]).presence()[0] == "ALIVE",
                    "Document owner changed during limit verification.",code="JOB_IDENTITY_UNCONFIRMED",status=409)
            attempt["runtime_caps"] = runtime_caps
        if attempt["admission_mode"] == "NATIVE_METADATA_RESOURCE_ADMITTED":
            from .native_metadata_admission import validate_caps
            lease=self._resource_admission(job_id,WorkerIdentity.from_dict(attempt["owner"]),
                                           self.jobs.resources,attempt["resource_lease_id"])
            require(lease["state"] == "BOUND","Native resource lease no longer bound.",
                    code="JOB_ADMISSION_UNQUALIFIED",status=409)
            validate_caps(spec,lease["request"],attempt["owner"]["pid"],runtime_caps)
            require(WorkerIdentity.from_dict(attempt["owner"]).presence()[0] == "ALIVE",
                    "Native owner changed during cap verification.",code="JOB_IDENTITY_UNCONFIRMED",status=409)
            attempt["runtime_caps"]=runtime_caps
        if attempt["admission_mode"] == "NATIVE_PLANE_RESOURCE_ADMITTED":
            from .native_plane_admission import validate_caps
            lease = self._resource_admission(job_id, WorkerIdentity.from_dict(attempt["owner"]),
                                            self.jobs.resources, attempt["resource_lease_id"])
            require(lease["state"] == "BOUND", "Native plane lease no longer bound.",
                    code="JOB_ADMISSION_UNQUALIFIED", status=409)
            validate_caps(spec, lease["request"], attempt["owner"]["pid"], runtime_caps)
            require(WorkerIdentity.from_dict(attempt["owner"]).presence()[0] == "ALIVE",
                    "Native plane owner changed during cap verification.",
                    code="JOB_IDENTITY_UNCONFIRMED", status=409)
            attempt["runtime_caps"] = runtime_caps
        if attempt["admission_mode"] == "NATIVE_PLANE_SNAPSHOT_RESOURCE_ADMITTED":
            from .native_plane_snapshot_admission import validate_caps
            lease = self._resource_admission(job_id, WorkerIdentity.from_dict(attempt["owner"]),
                                            self.jobs.resources, attempt["resource_lease_id"])
            require(lease["state"] == "BOUND", "Native plane snapshot lease no longer bound.",
                    code="JOB_ADMISSION_UNQUALIFIED", status=409)
            validate_caps(spec, lease["request"], attempt["owner"]["pid"], runtime_caps)
            require(WorkerIdentity.from_dict(attempt["owner"]).presence()[0] == "ALIVE",
                    "Native plane snapshot owner changed during cap verification.",
                    code="JOB_IDENTITY_UNCONFIRMED", status=409)
            attempt["runtime_caps"] = runtime_caps
        if attempt["admission_mode"] == "NATIVE_PLANE_COLLECTION_RESOURCE_ADMITTED":
            from .native_plane_collection_admission import validate_caps
            lease = self._resource_admission(job_id, WorkerIdentity.from_dict(attempt["owner"]),
                                            self.jobs.resources, attempt["resource_lease_id"])
            require(lease["state"] == "BOUND", "Native collection lease no longer bound.",
                    code="JOB_ADMISSION_UNQUALIFIED", status=409)
            validate_caps(spec, lease["request"], attempt["owner"]["pid"], runtime_caps)
            require(WorkerIdentity.from_dict(attempt["owner"]).presence()[0] == "ALIVE",
                    "Native collection owner changed during cap verification.",
                    code="JOB_IDENTITY_UNCONFIRMED", status=409)
            attempt["runtime_caps"] = runtime_caps
        if attempt["admission_mode"] == "INPUT_COPY_RESOURCE_ADMITTED":
            from .input_copy_admission import validate_caps
            lease = self._resource_admission(job_id, WorkerIdentity.from_dict(attempt["owner"]),
                self.jobs.resources, attempt["resource_lease_id"])
            require(lease["state"] == "BOUND", "Input-copy resource lease no longer bound.",
                code="JOB_ADMISSION_UNQUALIFIED", status=409)
            validate_caps(spec, lease["request"], attempt["owner"]["pid"], runtime_caps)
            require(WorkerIdentity.from_dict(attempt["owner"]).presence()[0] == "ALIVE",
                "Copy owner changed during limit verification.",
                code="JOB_IDENTITY_UNCONFIRMED", status=409)
            attempt["runtime_caps"] = runtime_caps
        attempt["started_confirmed"], attempt["state"] = True, "RUNNING"
        now = self.clock()
        attempt["last_heartbeat"], attempt["lease_expiry"] = now, now + spec["lease_policy"]["expiry_seconds"]
        record["observed_state"], record["reason_code"] = "RUNNING", None
        return self._save(spec, record, attempt, event_type="job.state_changed")

    def heartbeat(self, job_id, *, attempt_id, fencing_token, owner, progress=None, checkpointing=False):
        record, attempt = self._attempt(job_id, attempt_id, fencing_token)
        spec = self.jobs.spec(job_id)
        require(owner == attempt["owner"] and attempt["started_confirmed"] and
                WorkerIdentity.from_dict(owner).presence()[0] == "ALIVE" and record["observed_state"] in ACTIVE,
                "Heartbeat не подтверждает current active owner.", code="JOB_IDENTITY_UNCONFIRMED", status=409)
        if progress is not None:
            value = ProgressRecord.from_dict(progress).to_dict()
            old = record["progress"]
            if old is not None and old["stage_id"] == value["stage_id"]:
                require(old["unit"] == value["unit"] and value["completed"] >= old["completed"] and
                        value["elapsed_seconds"] >= old["elapsed_seconds"],
                        "Progress той же stage не может идти назад.", code="JOB_PROGRESS_REGRESSION", status=409)
            record["progress"] = value
        now = self.clock()
        attempt["last_heartbeat"], attempt["lease_expiry"] = now, now + spec["lease_policy"]["expiry_seconds"]
        attempt["state"] = "CHECKPOINTING" if checkpointing else "RUNNING"
        record["observed_state"] = attempt["state"]
        record["reason_code"] = None if record["desired_intent"] == "RUN" else record["desired_intent"] + "_SAFE_BOUNDARY_PENDING"
        self._save(spec, record, attempt, event_type="job.progress" if progress else "job.state_changed")
        return {"desired_intent": record["desired_intent"], "lease_expiry": attempt["lease_expiry"],
                "fencing_token": attempt["fencing_token"]}

    def admit_artifact(self, ticket):
        record, attempt = self._attempt(ticket["job_id"], ticket["attempt_id"])
        require(ticket in attempt["tickets"] and attempt["started_confirmed"] and
                ticket["spec"]["task_spec_sha256"] == attempt["task_spec_sha256"],
                "Artifact ticket не принадлежит confirmed current attempt.", code="JOB_ARTIFACT_TICKET_MISMATCH", status=409)
        require(record["desired_intent"] != "CANCEL" and record["observed_state"] in ACTIVE,
                "Job intent/state блокирует новый commit.", code="JOB_INTENT_BLOCKS_COMMIT", status=409)
        if attempt["admission_mode"] in {"DOCUMENT_RESOURCE_ADMITTED", "BYTE_IO_RESOURCE_ADMITTED", "NATIVE_METADATA_RESOURCE_ADMITTED", "NATIVE_PLANE_RESOURCE_ADMITTED", "NATIVE_PLANE_SNAPSHOT_RESOURCE_ADMITTED", "NATIVE_PLANE_COLLECTION_RESOURCE_ADMITTED", "INPUT_COPY_RESOURCE_ADMITTED"}:
            self._resource_admission(ticket["job_id"],WorkerIdentity.from_dict(attempt["owner"]),
                                     self.jobs.resources,attempt["resource_lease_id"])
        if attempt["admission_mode"] == "BYTE_IO_RESOURCE_ADMITTED":
            # This guard also runs inside ArtifactStore.accept's DB transaction.
            self.jobs._current_byte_plan(self.jobs.spec(ticket["job_id"]))
        if attempt["admission_mode"] == "NATIVE_METADATA_RESOURCE_ADMITTED":
            self.jobs._current_native_metadata_plan(self.jobs.spec(ticket["job_id"]))
        if attempt["admission_mode"] == "NATIVE_PLANE_RESOURCE_ADMITTED":
            self.jobs._current_native_plane_plan(self.jobs.spec(ticket["job_id"]))
        if attempt["admission_mode"] == "NATIVE_PLANE_SNAPSHOT_RESOURCE_ADMITTED":
            self.jobs._current_native_plane_snapshot_plan(self.jobs.spec(ticket["job_id"]))
        if attempt["admission_mode"] == "NATIVE_PLANE_COLLECTION_RESOURCE_ADMITTED":
            self.jobs._current_native_plane_collection_plan(self.jobs.spec(ticket["job_id"]))
        if attempt["admission_mode"] == "INPUT_COPY_RESOURCE_ADMITTED":
            self.jobs._current_input_copy_task(self.jobs.spec(ticket["job_id"]))
        presence, _ = WorkerIdentity.from_dict(attempt["owner"]).presence()
        require(presence == "ALIVE" or (presence == "ABSENT" and attempt["recovery_output_acceptance"]),
                "Worker identity/absence не подтверждает commit.", code="JOB_IDENTITY_UNCONFIRMED", status=409)

    def _outputs_accepted(self, spec):
        if not spec["expected_artifacts"]:
            return False
        for expected in spec["expected_artifacts"]:
            try:
                status = self.artifacts.get(expected["metadata"]["id"])
            except ContractError:
                return False
            if status["state"] != "COMMITTED" or status["spec"] != expected:
                return False
        return True

    def finish(self, job_id, *, attempt_id, fencing_token, child, outcome, error_code=None, checkpoint_artifact_id=None):
        """child is the caller-owned Popen handle; poll/wait provides real terminal status."""
        record, attempt = self._attempt(job_id, attempt_id, fencing_token)
        spec = self.jobs.spec(job_id)
        require(self._handles.get(attempt_id) is child and child.pid == attempt["owner"]["pid"] and child.poll() is not None and
                WorkerIdentity.from_dict(attempt["owner"]).presence()[0] == "ABSENT",
                "Terminal receipt требует exited own child handle.", code="JOB_TERMINAL_UNCONFIRMED", status=409)
        require(outcome in {"SUCCEEDED", "PAUSED", "CANCELLED", "FAILED"}, "Неизвестный worker outcome.")
        attempt["terminal_receipt"] = {"owner": attempt["owner"], "exit_code": child.returncode,
                                       "actual_process_exited": True, "reported_outcome": outcome,
                                       "evidence_kind": "OWNED_POPEN_TERMINAL"}
        attempt["state"], attempt["error_code"] = "EXITED", error_code
        if child.returncode == 0 and self._outputs_accepted(spec):
            record["observed_state"], record["reason_code"] = "SUCCEEDED", None
        elif child.returncode == 0 and outcome == "PAUSED" and record["desired_intent"] == "PAUSE":
            caps = record["capabilities"]
            require(caps["pause_mode"] == "SAFE_BOUNDARY", "Pause не поддержан.", code="JOB_PAUSE_UNSUPPORTED")
            if caps["resume_mode"] == "CHECKPOINT":
                status = self.artifacts.get(checkpoint_artifact_id)
                require(status["state"] == "COMMITTED" and status["spec"]["metadata"]["role"] == "CHECKPOINT" and
                        status["spec"]["task_spec_sha256"] == record["task_spec_sha256"], "Нет exact committed checkpoint.")
                record["checkpoint_artifact_id"] = checkpoint_artifact_id
            else:
                require(checkpoint_artifact_id is None, "Restart-only pause не имитирует checkpoint.")
            record["observed_state"], record["reason_code"] = "PAUSED", "SAFE_BOUNDARY_PAUSED"
        elif outcome == "CANCELLED" and record["desired_intent"] == "CANCEL":
            record["observed_state"], record["reason_code"] = "CANCELLED", "WORKER_CANCEL_CONFIRMED"
        else:
            record["observed_state"] = "FAILED"
            record["reason_code"] = error_code or ("OUTPUT_NOT_ACCEPTED" if child.returncode == 0 else "WORKER_EXIT_NONZERO")
        return self._save(spec, record, attempt, event_type="job.state_changed")

    def reconcile(self):
        """No start/replay/kill. Expired but live owner always blocks reclaim."""
        for row in self.db.execute("SELECT id FROM application_jobs").fetchall():
            job_id = row[0]
            record = self.jobs.get(job_id)
            if record["attempt_id"] is not None and record["observed_state"] == "FAILED":
                _, previous = self._attempt(job_id)
                spec = self.jobs.spec(job_id)
                if (record["desired_intent"] == "RUN" and previous["terminal_receipt"] is not None and
                        previous["error_code"] in spec["retry_policy"]["transient_error_codes"] and
                        self.failed_attempt_count(job_id) < spec["retry_policy"]["max_attempts"] and
                        WorkerIdentity.from_dict(previous["owner"]).presence()[0] == "ABSENT" and
                        not self._outputs_accepted(spec)):
                    self.prepare_retry(job_id)
                continue
            if record["attempt_id"] is None or record["observed_state"] not in ACTIVE:
                continue
            record, attempt = self._attempt(job_id)
            spec = self.jobs.spec(job_id)
            presence, reason = WorkerIdentity.from_dict(attempt["owner"]).presence()
            if presence == "ALIVE":
                if self.clock() > attempt["lease_expiry"]:
                    record["observed_state"], record["reason_code"] = "RECOVERING", "LEASE_EXPIRED_OWNER_STILL_ALIVE"
                    self._save(spec, record, attempt, event_type="job.state_changed")
                continue
            if presence == "UNKNOWN":
                record["observed_state"], record["reason_code"] = "RECOVERING", "WORKER_IDENTITY_UNCONFIRMED"
                self._save(spec, record, attempt, event_type="job.state_changed")
                continue
            if attempt["started_confirmed"] and record["desired_intent"] != "CANCEL":
                attempt["recovery_output_acceptance"] = True
                self._save(spec, record, attempt, event_type="job.recovering")
                refs = {t["ticket_id"] for t in attempt["tickets"]}
                self.artifacts.recover(absent_staging_ticket_ids=refs, ticket_ids=refs)
            attempt["state"], attempt["error_code"] = "LOST", "WORKER_EXIT_OUTCOME_UNCONFIRMED"
            if record["desired_intent"] == "CANCEL":
                record["observed_state"], record["reason_code"] = "CANCELLED", "OWNER_ABSENT_CANCEL_PRESERVED"
            elif record["desired_intent"] == "PAUSE" and record["capabilities"]["resume_mode"] == "RESTART_ONLY":
                record["observed_state"], record["reason_code"] = "PAUSED", "OWNER_ABSENT_RESTART_ONLY_PAUSE"
            else:
                record["observed_state"], record["reason_code"] = "FAILED", "WORKER_EXIT_OUTCOME_UNCONFIRMED"
            # Accepted output remains accepted; missing terminal result never becomes PASS.
            self._save(spec, record, attempt, event_type="job.state_changed")
        self.jobs.refresh()

    def retry_record(self, job_id):
        record = self.jobs.get(job_id)
        require(record["observed_state"] == "FAILED" and record["capabilities"]["retryable"],
                "Job не является retryable failed.", code="JOB_RETRY_BLOCKED", status=409)
        record, attempt = self._attempt(job_id)
        spec = self.jobs.spec(job_id)
        require(WorkerIdentity.from_dict(attempt["owner"]).presence()[0] == "ABSENT",
                "Retry требует retryable failed job и owner absence.", code="JOB_RETRY_BLOCKED", status=409)
        require(not self._outputs_accepted(spec), "Accepted output сохраняется; требуется original terminal reconciliation, не re-execution.",
                code="JOB_TERMINAL_RECONCILIATION_REQUIRED", status=409)
        require(self.failed_attempt_count(job_id) < spec["retry_policy"]["max_attempts"], "Retry budget исчерпан.",
                code="JOB_RETRY_EXHAUSTED", status=409)
        record["observed_state"], record["reason_code"] = "WAITING_RESOURCES", "EXACT_SPEC_RETRY_REQUESTED"
        record["desired_intent"], record["progress"] = "RUN", None
        return spec, record

    def prepare_retry(self, job_id):
        spec, record = self.retry_record(job_id)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("UPDATE application_job_control SET own_intent='RUN' WHERE job_id=?", (job_id,))
            self.jobs._write(spec, record, event_type="job.retry_requested")
            self.jobs._refresh_in_transaction()
            self.db.execute("COMMIT")
            return self.jobs.get(job_id)
        except Exception:
            self.db.execute("ROLLBACK")
            raise
