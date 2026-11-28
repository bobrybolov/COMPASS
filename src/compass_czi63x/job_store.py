"""T06 persistent application queue metadata, one controller DB writer.

This queue is unrelated to tools/dev_session/.session transport state.
No process dispatch or scientific operation is implicitly admitted here.
"""
from copy import deepcopy
from datetime import datetime, timezone
import json
import sqlite3
import uuid
from pathlib import Path
from .contracts import ContractError, canonical, closed, identifier, require, snapshot, validate_command
from .records import EventRecord
from .job_contract import INTENTS, JobRecord
from .queue_contract import JobSpec, JobsView, hash_value
from .artifact_profile import source_profile_spec
from .artifact_staging import sync_directory

TERMINAL = frozenset({"SUCCEEDED", "FAILED", "CANCELLED", "UNSUPPORTED"})
ACTIVE = frozenset({"RUNNING", "CHECKPOINTING", "RECOVERING"})
UNSUPPORTED_CAPS = {"pause_mode": "UNSUPPORTED", "resume_mode": "UNSUPPORTED",
                    "retryable": False, "reason_code": "OPERATION_NOT_IMPLEMENTED"}
DOCUMENT_CAPS = {"pause_mode": "SAFE_BOUNDARY", "resume_mode": "RESTART_ONLY",
                 "retryable": True, "reason_code": None}


class JobStore:
    def __init__(self, registry, artifacts, *, profile, operation_profiles=None, resources=None):
        require(artifacts.registry is registry, "Queue/artifacts должны иметь одного writer.")
        self.registry, self.db, self.artifacts, self.profile = registry, registry.db, artifacts, profile
        require(resources is None or (resources.registry is registry and resources.source_fingerprint == profile.source_fingerprint),
                "Queue/resources need the same controller/source.")
        self.resources = resources
        self.operations = {"archive-source-profile/1": self._document_profile,
                           "verify-declared-source-bytes/1": self._byte_profile,
                           "capture-declared-source-native-metadata/1": self._native_metadata_profile,
                           "observe-declared-source-native-plane/1": self._native_plane_profile,
                           "capture-declared-source-native-plane/1": self._native_plane_snapshot_profile,
                           "capture-declared-source-native-plane-collection/1": self._native_plane_collection_profile,
                           "copy-declared-source-to-input-cache/1": self._input_copy_profile,
                           "job-group/1": self._group_profile}
        if operation_profiles:
            require(registry.environment_kind == "SYNTHETIC",
                    "Additional unqualified operation profiles доступны только SYNTHETIC fixtures.")
            self.operations.update(operation_profiles)
        self._initialize()
        from .job_control import initialize_control_versions
        initialize_control_versions(self)
        from .job_leases import LeaseEngine
        self.leases = LeaseEngine(self)

    def _initialize(self):
        exists = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='job_queue_schema'").fetchone()
        if not exists:
            backups = self.registry.directory / "schema_backups"
            backups.mkdir(mode=0o700, exist_ok=True)
            require(not backups.is_symlink(), "Queue backup symlink запрещён.")
            path = backups / ("before-job-queue-v1-" + str(uuid.uuid4()) + ".sqlite3")
            with sqlite3.connect(path) as backup:
                self.db.backup(backup)
            with path.open("rb") as file:
                import os
                os.fsync(file.fileno())
            sync_directory(backups)
            self.db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE job_queue_schema(version INTEGER NOT NULL CHECK(version=1));
                INSERT INTO job_queue_schema VALUES(1);
                CREATE TABLE application_jobs(id TEXT PRIMARY KEY, logical_id TEXT NOT NULL UNIQUE,
                    spec TEXT NOT NULL, record TEXT NOT NULL);
                CREATE TABLE application_job_control(job_id TEXT PRIMARY KEY, own_intent TEXT NOT NULL);
                CREATE TABLE application_job_revisions(job_id TEXT NOT NULL, revision TEXT PRIMARY KEY, record TEXT NOT NULL);
                CREATE TABLE application_attempts(attempt_id TEXT PRIMARY KEY,job_id TEXT NOT NULL,
                    fencing_token INTEGER NOT NULL, body TEXT NOT NULL, UNIQUE(job_id,fencing_token));
                COMMIT;
            """)
            sync_directory(self.registry.directory)
        require(self.db.execute("SELECT version FROM job_queue_schema").fetchall() == [(1,)], "Неподдерживаемая queue schema.")

    def _document_profile(self, spec):
        require(spec["scope"] == "DOCUMENT_ADMIN" and spec["namespace_id"] == self.profile.project_id and
                spec["worker_profile_id"] == "source-profile-archive-v1" and
                spec["runtime_profile_id"] == "controller-py312-document-v1" and
                spec["expected_artifacts"] == [source_profile_spec(self.profile)],
                "Document archive profile/spec mismatch.", code="JOB_PROFILE_MISMATCH")
        expected_task = {"operation": "archive-source-profile/1",
                         "dependencies": [self.profile.source_fingerprint, self.profile.profile_sha256]}
        require(spec["task_spec"] == expected_task and not spec["expected_child_ids"],
                "Document task spec не совпадает с actual profile.", code="JOB_PROFILE_MISMATCH")
        return deepcopy(DOCUMENT_CAPS)

    def _byte_profile(self, spec):
        from .byte_io_profile import plan_from_spec
        plan_from_spec(spec, self.profile)
        return deepcopy(DOCUMENT_CAPS)

    def _current_byte_plan(self, spec):
        from .byte_io_profile import plan_from_spec, current_plan
        return current_plan(self.registry, self.profile, plan_from_spec(spec, self.profile))

    def _native_metadata_profile(self, spec):
        from .native_metadata_profile import plan_from_spec
        plan_from_spec(spec,self.profile)
        return deepcopy(DOCUMENT_CAPS)

    def _current_native_metadata_plan(self,spec):
        from .native_metadata_profile import plan_from_spec,current_plan
        return current_plan(self.registry,self.profile,plan_from_spec(spec,self.profile))

    def _native_plane_profile(self, spec):
        from .native_plane_profile import plan_from_spec
        plan_from_spec(spec, self.profile)
        return deepcopy(DOCUMENT_CAPS)

    def _current_native_plane_plan(self, spec):
        from .native_plane_profile import plan_from_spec, current_plan
        return current_plan(self.registry, self.profile, plan_from_spec(spec, self.profile))

    def _native_plane_snapshot_profile(self, spec):
        from .native_plane_snapshot_profile import plan_from_spec
        plan_from_spec(spec, self.profile)
        return deepcopy(DOCUMENT_CAPS)

    def _current_native_plane_snapshot_plan(self, spec):
        from .native_plane_snapshot_profile import plan_from_spec, current_snapshot_plan
        return current_snapshot_plan(self.registry, self.profile, plan_from_spec(spec, self.profile))

    def _native_plane_collection_profile(self, spec):
        from .native_plane_collection_profile import plan_from_spec
        plan_from_spec(spec, self.profile)
        return deepcopy(DOCUMENT_CAPS)

    def _current_native_plane_collection_plan(self, spec):
        from .native_plane_collection_profile import plan_from_spec, current_collection_plan
        return current_collection_plan(self.registry, self.profile, plan_from_spec(spec, self.profile))

    def _input_copy_profile(self, spec):
        from .input_copy_profile import task_from_spec
        task_from_spec(spec, self.profile)
        return deepcopy(DOCUMENT_CAPS)

    def _current_input_copy_task(self, spec):
        from .input_copy_profile import task_from_spec, current_task
        return current_task(self.registry, self.profile, task_from_spec(spec, self.profile))

    @staticmethod
    def _group_profile(spec):
        closed(spec["task_spec"], {"operation"})
        require(spec["expected_child_ids"] and not spec["expected_artifacts"],
                "Group требует immutable known child inventory.", code="EMPTY_GROUP_UNSUPPORTED")
        return {"pause_mode": "SAFE_BOUNDARY", "resume_mode": "RESTART_ONLY", "retryable": False, "reason_code": None}

    def spec(self, job_id):
        row = self.db.execute("SELECT spec FROM application_jobs WHERE id=?", (job_id,)).fetchone()
        require(row is not None, "Job не найден.", code="JOB_NOT_FOUND", status=404)
        return JobSpec.from_dict(json.loads(row[0])).to_dict()

    def get(self, job_id):
        row = self.db.execute("SELECT record FROM application_jobs WHERE id=?", (job_id,)).fetchone()
        require(row is not None, "Job не найден.", code="JOB_NOT_FOUND", status=404)
        return JobRecord.from_dict(json.loads(row[0])).to_dict()

    def view(self):
        records = [JobRecord.from_dict(json.loads(row[0])).to_dict()
                   for row in self.db.execute("SELECT record FROM application_jobs ORDER BY id")]
        return JobsView.from_dict({"jobs": records, "worker_dispatch": "NOT_QUALIFIED",
            "scientific_qualification": "NOT_RUN"}, environment_kind=self.registry.environment_kind).to_dict()

    def control_read(self, job_id):
        from .job_control import control_snapshot
        return control_snapshot(self, job_id)

    def read(self, job_id=None):
        data = self.view() if job_id is None else self.get(job_id)
        return snapshot("jobs" if job_id is None else "job/" + job_id,
                        hash_value(data) if job_id is None else data["revision"],
                        self.registry.environment_kind, data)

    def _caps(self, spec):
        handler = self.operations.get(spec["task_spec"]["operation"])
        return deepcopy(UNSUPPORTED_CAPS) if handler is None else handler(deepcopy(spec))

    def _dependency_state(self, spec):
        for dependency in spec["dependencies"]:
            row = self.db.execute("SELECT spec,record FROM application_jobs WHERE id=?", (dependency["job_id"],)).fetchone()
            if not row:
                return "WAITING_DEPENDENCIES", "DEPENDENCY_NOT_FOUND"
            parent = JobSpec.from_dict(json.loads(row[0]))
            parent_spec, parent_record = parent.to_dict(), json.loads(row[1])
            require(parent_spec["environment_kind"] == spec["environment_kind"], "Dependency environment mismatch.")
            if spec["scope"] == "RESEARCH" or parent_spec["scope"] == "RESEARCH":
                require(parent_spec["scope"] == spec["scope"] and parent_spec["namespace_id"] == spec["namespace_id"],
                        "Research/product namespaces не смешиваются.", code="JOB_SCOPE_MISMATCH")
            if parent.task_spec_sha256 != dependency["task_spec_sha256"]:
                return "BLOCKED_INPUT", "DEPENDENCY_SPEC_MISMATCH"
            if parent_record["observed_state"] != "SUCCEEDED":
                return "WAITING_DEPENDENCIES", "DEPENDENCY_NOT_SUCCEEDED"
            for artifact_id in dependency["artifact_ids"]:
                try:
                    status = self.artifacts.get(artifact_id)
                except ContractError:
                    return "BLOCKED_INPUT", "DEPENDENCY_ARTIFACT_MISSING"
                if status["state"] != "COMMITTED" or status["spec"]["task_spec_sha256"] != dependency["task_spec_sha256"]:
                    return "BLOCKED_INPUT", "DEPENDENCY_ARTIFACT_NOT_ACCEPTED"
        return None

    def _evaluate(self, spec, record):
        state = record["observed_state"]
        if state == "SUCCEEDED" or (state in {"FAILED", "CANCELLED"}):
            return state, record["reason_code"]
        if state in ACTIVE:
            return state, record["reason_code"]
        if record["desired_intent"] == "CANCEL":
            return "CANCELLED", "CANCEL_REQUESTED"
        if record["desired_intent"] == "PAUSE":
            return "PAUSED", "PAUSE_REQUESTED_BEFORE_DISPATCH"
        if spec["parent_id"] is not None:
            row = self.db.execute("SELECT spec,record FROM application_jobs WHERE id=?", (spec["parent_id"],)).fetchone()
            if not row:
                return "WAITING_DEPENDENCIES", "PARENT_NOT_FOUND"
            parent_spec, parent_record = json.loads(row[0]), json.loads(row[1])
            require(spec["id"] in parent_spec["expected_child_ids"] and
                    parent_spec["namespace_id"] == spec["namespace_id"] and parent_spec["scope"] == spec["scope"],
                    "Parent/child immutable membership mismatch.", code="JOB_SCOPE_MISMATCH")
            if parent_record["desired_intent"] != "RUN":
                return "WAITING_DEPENDENCIES", "PARENT_INTENT_BLOCKS_DISPATCH"
        blocked = self._dependency_state(spec)
        if blocked:
            return blocked
        if spec["task_spec"]["operation"] not in self.operations:
            return "UNSUPPORTED", "OPERATION_NOT_IMPLEMENTED"
        self._caps(spec)
        if spec["task_spec"]["operation"] == "verify-declared-source-bytes/1":
            try:
                self._current_byte_plan(spec)
            except ContractError as error:
                return "BLOCKED_INPUT", error.code
            return "WAITING_RESOURCES", "BYTE_IO_DISPATCH_PENDING"
        if spec["task_spec"]["operation"] == "capture-declared-source-native-metadata/1":
            try:
                self._current_native_metadata_plan(spec)
            except ContractError as error:
                return "BLOCKED_INPUT",error.code
            return "WAITING_RESOURCES","NATIVE_METADATA_DISPATCH_PENDING"
        if spec["task_spec"]["operation"] == "observe-declared-source-native-plane/1":
            try:
                self._current_native_plane_plan(spec)
            except ContractError as error:
                return "BLOCKED_INPUT", error.code
            return "WAITING_RESOURCES", "NATIVE_PLANE_DISPATCH_PENDING"
        if spec["task_spec"]["operation"] == "capture-declared-source-native-plane/1":
            try:
                self._current_native_plane_snapshot_plan(spec)
            except ContractError as error:
                return "BLOCKED_INPUT", error.code
            return "WAITING_RESOURCES", "NATIVE_PLANE_SNAPSHOT_DISPATCH_PENDING"
        if spec["task_spec"]["operation"] == "capture-declared-source-native-plane-collection/1":
            try:
                self._current_native_plane_collection_plan(spec)
            except ContractError as error:
                return "BLOCKED_INPUT", error.code
            return "WAITING_RESOURCES", "NATIVE_COLLECTION_DISPATCH_PENDING"
        if spec["task_spec"]["operation"] == "copy-declared-source-to-input-cache/1":
            try:
                self._current_input_copy_task(spec)
            except ContractError as error:
                return "BLOCKED_INPUT", error.code
            return "WAITING_RESOURCES", "INPUT_COPY_DISPATCH_PENDING"
        if spec["expected_child_ids"]:
            children = []
            for child_id in spec["expected_child_ids"]:
                row = self.db.execute("SELECT spec,record FROM application_jobs WHERE id=?", (child_id,)).fetchone()
                if not row:
                    return "WAITING_DEPENDENCIES", "EXPECTED_CHILD_NOT_CREATED"
                child_spec, child = json.loads(row[0]), json.loads(row[1])
                require(child_spec["parent_id"] == spec["id"] and child_spec["namespace_id"] == spec["namespace_id"] and
                        child_spec["scope"] == spec["scope"], "Group child membership mismatch.", code="JOB_SCOPE_MISMATCH")
                children.append(child["observed_state"])
            if all(s in TERMINAL for s in children):
                for target in ("FAILED", "CANCELLED", "UNSUPPORTED"):
                    if target in children:
                        return target, "CHILD_" + target
                return "SUCCEEDED", None
            return "WAITING_DEPENDENCIES", "EXPECTED_CHILDREN_NOT_TERMINAL"
        return "WAITING_RESOURCES", "WORKER_DISPATCH_NOT_QUALIFIED"

    def _check_cycles(self, new_spec):
        specs = {row[0]: json.loads(row[1]) for row in self.db.execute("SELECT id,spec FROM application_jobs")}
        specs[new_spec["id"]] = new_spec
        # DAG dependency edges and grouping edges are separate acyclic relations.
        for relation in ("dependency", "parent"):
            active, done = set(), set()
            def visit(job_id):
                require(job_id not in active, "Циклическая job relation.", code="JOB_DAG_CYCLE", status=409)
                if job_id in done or job_id not in specs:
                    return
                active.add(job_id)
                spec = specs[job_id]
                targets = ([d["job_id"] for d in spec["dependencies"]] + spec["expected_child_ids"]) if relation == "dependency" else ([spec["parent_id"]] if spec["parent_id"] else [])
                for target in targets:
                    visit(target)
                active.remove(job_id)
                done.add(job_id)
            for job_id in specs:
                visit(job_id)

    def _write(self, spec, record, *, event_type, causal_command_id=None):
        old_row = self.db.execute("SELECT record FROM application_jobs WHERE id=?", (spec["id"],)).fetchone()
        old = None if old_row is None else json.loads(old_row[0])
        body = {k: v for k, v in record.items() if k != "revision"}
        if old is not None and body == {k: v for k, v in old.items() if k != "revision"}:
            return old
        previous = None if old is None else old["revision"]
        revision = hash_value({"previous_revision": previous, "record": body,
                               "event_type": event_type, "causal_command_id": causal_command_id})
        record = JobRecord.from_dict(body | {"revision": revision}).to_dict()
        self.db.execute("INSERT INTO application_jobs VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET record=excluded.record",
                        (spec["id"], JobSpec.from_dict(spec).logical_id, canonical(spec), canonical(record)))
        self.db.execute("INSERT INTO application_job_revisions VALUES(?,?,?)", (spec["id"], revision, canonical(record)))
        event = {"schema_version": "event/1", "seq": 0, "event_id": "job:" + spec["id"] + ":" + revision,
                 "occurred_at_utc": datetime.now(timezone.utc).isoformat(), "aggregate_type": "job", "aggregate_id": spec["id"],
                 "previous_revision": previous, "revision": revision, "job_id": spec["id"], "attempt_id": record["attempt_id"],
                 "event_type": event_type, "environment_kind": self.registry.environment_kind,
                 "payload": {"desired_intent": record["desired_intent"], "observed_state": record["observed_state"],
                             "reason_code": record["reason_code"]}, "causal_command_id": causal_command_id}
        event = EventRecord.from_dict(event).to_dict()
        event.pop("seq")
        self.db.execute("INSERT INTO outbox(event) VALUES(?)", (canonical(event),))
        return record

    def _effective_intent(self, spec, own):
        inherited = "RUN"
        if spec["parent_id"]:
            row = self.db.execute("SELECT record FROM application_jobs WHERE id=?", (spec["parent_id"],)).fetchone()
            if row:
                inherited = json.loads(row[0])["desired_intent"]
        if "CANCEL" in {own, inherited}:
            return "CANCEL"
        if "PAUSE" in {own, inherited}:
            return "PAUSE"
        return "RUN"

    def _cascade_intent(self, parent_id, *, command_id):
        for job_id, spec_json, record_json in self.db.execute("SELECT id,spec,record FROM application_jobs").fetchall():
            spec, record = json.loads(spec_json), json.loads(record_json)
            if spec["parent_id"] != parent_id:
                continue
            own = self.db.execute("SELECT own_intent FROM application_job_control WHERE job_id=?", (job_id,)).fetchone()[0]
            if record["observed_state"] != "SUCCEEDED":
                record["desired_intent"] = self._effective_intent(spec, own)
                record["observed_state"], record["reason_code"] = self._evaluate(spec, record)
                self._write(spec, record, event_type="job.intent_changed", causal_command_id=command_id)
            self._cascade_intent(job_id, command_id=command_id)

    def refresh(self):
        """Deterministic queued/group state reconciliation; never dispatches work."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self._refresh_in_transaction()
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def _refresh_in_transaction(self):
        count = self.db.execute("SELECT COUNT(*) FROM application_jobs").fetchone()[0]
        for _ in range(count + 1):
            changed = False
            for spec_json, record_json in self.db.execute("SELECT spec,record FROM application_jobs ORDER BY id").fetchall():
                spec, record = json.loads(spec_json), json.loads(record_json)
                old = canonical(record)
                own = self.db.execute("SELECT own_intent FROM application_job_control WHERE job_id=?", (spec["id"],)).fetchone()[0]
                if record["observed_state"] != "SUCCEEDED":
                    record["desired_intent"] = self._effective_intent(spec, own)
                    record["observed_state"], record["reason_code"] = self._evaluate(spec, record)
                result = self._write(spec, record, event_type="job.state_changed")
                changed |= canonical(result) != old
            if not changed:
                return
        raise ContractError("QUEUE_DAG_UNSTABLE", "Queue не достигла устойчивого состояния.")

    def execute(self, action, command, *, job_id=None):
        validate_command(command)
        require(command["environment_kind"] == self.registry.environment_kind, "Queue environment mismatch.")
        fingerprint = hash_value({"action": "queue." + action, "job_id": job_id, "command": command})
        self.db.execute("BEGIN IMMEDIATE")
        try:
            prior = self.db.execute("SELECT fingerprint,receipt FROM commands WHERE id=?", (command["command_id"],)).fetchone()
            if prior:
                require(prior[0] == fingerprint, "Command ID reused с другим содержимым.", code="COMMAND_ID_CONFLICT", status=409)
                self.db.execute("ROLLBACK")
                return json.loads(prior[1])
            p = command["payload"]
            if action == "create":
                closed(p, {"spec", "desired_intent"})
                spec = JobSpec.from_dict(p["spec"]).to_dict()
                require(spec["environment_kind"] == self.registry.environment_kind and
                        spec["source_fingerprint"] == self.profile.source_fingerprint, "Job source/environment mismatch.", code="JOB_SOURCE_MISMATCH")
                actual_revision = self.read()["revision"]
                require(command["expected_revision"] == actual_revision, "Queue snapshot изменён.", code="REVISION_CONFLICT",
                        status=409, stage="queue", expected_dependencies={"queue_revision": command["expected_revision"]},
                        actual_dependencies={"queue_revision": actual_revision})
                require(not self.db.execute("SELECT 1 FROM application_jobs WHERE id=? OR logical_id=?",
                        (spec["id"], JobSpec.from_dict(spec).logical_id)).fetchone(), "Job ID/logical key уже существует.", code="JOB_LOGICAL_CONFLICT", status=409)
                self._check_cycles(spec)
                require(isinstance(p["desired_intent"], str) and p["desired_intent"] in INTENTS, "Нужен explicit intent.")
                record = {"schema_version": "job/1", "id": spec["id"], "task_spec_sha256": JobSpec.from_dict(spec).task_spec_sha256,
                          "desired_intent": p["desired_intent"], "observed_state": "CREATED", "attempt_id": None,
                          "reason_code": None, "capabilities": self._caps(spec), "progress": None,
                          "checkpoint_artifact_id": None, "environment_kind": self.registry.environment_kind}
                if spec["parent_id"]:
                    try:
                        parent = self.get(spec["parent_id"])
                        if parent["desired_intent"] != "RUN":
                            record["desired_intent"] = parent["desired_intent"]
                    except ContractError as exc:
                        if exc.code != "JOB_NOT_FOUND":
                            raise
            elif action == "retry":
                closed(p, set())
                spec, record = self.spec(job_id), self.get(job_id)
                require(command["expected_revision"] == record["revision"], "Job snapshot изменён.", code="REVISION_CONFLICT",
                        status=409, stage="queue", expected_dependencies={"job_revision": command["expected_revision"]},
                        actual_dependencies={"job_revision": record["revision"]})
                spec, record = self.leases.retry_record(job_id)
            elif action == "intent":
                closed(p, {"desired_intent"})
                spec, record = self.spec(job_id), self.get(job_id)
                control_revision = self.control_read(job_id)["revision"]
                require(command["expected_revision"] in {record["revision"], control_revision},
                        "Job control изменён.", code="REVISION_CONFLICT",
                        status=409, stage="queue", expected_dependencies={("job_revision" if self.db.execute("SELECT 1 FROM application_job_revisions WHERE job_id=? AND revision=?", (job_id, command["expected_revision"])).fetchone() else "control_revision"): command["expected_revision"]},
                        actual_dependencies={"job_revision": record["revision"], "control_revision": control_revision})
                require(isinstance(p["desired_intent"], str) and p["desired_intent"] in INTENTS, "Нужен explicit intent.")
                if record["observed_state"] in {"CANCELLED", "FAILED"} and p["desired_intent"] == "RUN":
                    raise ContractError("JOB_RETRY_REQUIRED", "Terminal job требует отдельного exact-spec retry либо нового run.", status=409)
                if spec["parent_id"]:
                    parent = self.get(spec["parent_id"])
                    require(parent["desired_intent"] == "RUN" or p["desired_intent"] != "RUN", "Parent intent блокирует RUN.", code="PARENT_INTENT_BLOCKED", status=409)
                record["desired_intent"] = p["desired_intent"]
            else:
                raise ContractError("UNSUPPORTED_COMMAND", "Queue command не реализована.", status=501)
            from .job_control import advance_control_version
            advance_control_version(self, spec["id"], creating=action == "create")
            own_intent = "RUN" if action == "retry" else p["desired_intent"]
            self.db.execute("INSERT INTO application_job_control VALUES(?,?) ON CONFLICT(job_id) DO UPDATE SET own_intent=excluded.own_intent",
                            (spec["id"], own_intent))
            record["desired_intent"] = self._effective_intent(spec, own_intent)
            record["observed_state"], record["reason_code"] = self._evaluate(spec, record)
            record = self._write(spec, record, event_type={"create": "job.created", "intent": "job.intent_changed", "retry": "job.retry_requested"}[action],
                                 causal_command_id=command["command_id"])
            if spec["expected_child_ids"]:
                self._cascade_intent(spec["id"], command_id=command["command_id"])
            receipt = {"command_id": command["command_id"], "accepted": True, "job_id": spec["id"], "plan_id": None,
                       "new_revision": record["revision"], "environment_kind": self.registry.environment_kind, "blockers": []}
            self._refresh_in_transaction()
            receipt["new_revision"] = self.get(spec["id"])["revision"]
            self.db.execute("INSERT INTO commands VALUES(?,?,?)", (command["command_id"], fingerprint, canonical(receipt)))
            self.db.execute("COMMIT")
            return receipt
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise
