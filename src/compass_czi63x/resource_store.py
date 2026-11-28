"""T07 persistent engineering reservations in the controller-owned application DB.

Unbound/launching leases survive crashes and retain their budget. Time expiry is
never process absence. This store does not launch workers or qualify operations.
"""
from datetime import datetime, timezone
import json
import sqlite3
import time
import uuid
from .contracts import canonical, closed, identifier, require, snapshot, validate_command
from .records import EventRecord
from .queue_contract import hash_value
from .resource_contract import ResourcePolicy, ResourceDemand, placement, observation_reason, add
from .worker_identity import WorkerIdentity, boot_id
from .artifact_staging import sync_directory

class ResourceStore:
    def __init__(self, registry, *, source_fingerprint):
        self.registry, self.db = registry, registry.db
        self.source_fingerprint = source_fingerprint
        self._unlaunched = set()
        self._launching = set()
        self._initialize()

    def _initialize(self):
        exists = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='resource_admission_schema'").fetchone()
        if exists:
            require(self.db.execute("SELECT version FROM resource_admission_schema").fetchall() == [(1,)],
                    "Unknown resource ledger schema.")
        if not exists:
            directory = self.registry.directory / "schema_backups"
            directory.mkdir(exist_ok=True, mode=0o700)
            path = directory / ("before-resource-admission-v1-" + str(uuid.uuid4()) + ".sqlite3")
            target = sqlite3.connect(path)
            try:
                self.db.backup(target)
            finally:
                target.close()
            with path.open("rb") as f:
                import os
                os.fsync(f.fileno())
            sync_directory(directory)
        self.db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS resource_admission_schema(version INTEGER PRIMARY KEY CHECK(version=1));
            INSERT OR IGNORE INTO resource_admission_schema VALUES(1);
            CREATE TABLE IF NOT EXISTS resource_policy_revisions(revision TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS resource_admission_state(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), policy_revision TEXT, annotation_priority INTEGER NOT NULL);
            INSERT OR IGNORE INTO resource_admission_state VALUES(1,NULL,0);
            CREATE TABLE IF NOT EXISTS resource_reservations(
                lease_id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, job_id TEXT NOT NULL,
                state TEXT NOT NULL, body TEXT NOT NULL);
            CREATE UNIQUE INDEX IF NOT EXISTS resource_held_job ON resource_reservations(job_id) WHERE state!='RELEASED';
            COMMIT;
        """)
        require(self.db.execute("SELECT version FROM resource_admission_schema").fetchall() == [(1,)],
                "Unknown resource ledger schema.")

    def _policy(self, revision):
        row = self.db.execute("SELECT body FROM resource_policy_revisions WHERE revision=?", (revision,)).fetchone()
        require(row is not None, "Resource policy revision missing.", code="RESOURCE_LEDGER_INVALID")
        policy = ResourcePolicy.from_dict(json.loads(row[0]))
        require(policy.revision == revision and policy.to_dict()["source_fingerprint"] == self.source_fingerprint,
                "Persisted resource policy identity mismatch.", code="RESOURCE_LEDGER_INVALID")
        return policy.to_dict()

    def _leases(self):
        result = []
        for lease_id,request_id,job_id,state,body in self.db.execute("SELECT lease_id,request_id,job_id,state,body FROM resource_reservations ORDER BY lease_id"):
            row = json.loads(body)
            closed(row, {"lease_id", "policy_revision", "request", "state", "owner", "boot_id",
                         "created_monotonic_ns", "expiry_monotonic_ns", "release_reason"})
            demand = ResourceDemand.from_dict(row["request"]).to_dict()
            require((row["lease_id"], demand["request_id"], demand["job_id"], row["state"]) ==
                    (lease_id, request_id, job_id, state) and
                    row["state"] in {"RESERVED", "LAUNCHING", "BOUND", "RELEASED"} and
                    demand["source_fingerprint"] == self.source_fingerprint and
                    demand["environment_kind"] == self.registry.environment_kind,
                    "Persisted resource lease binding mismatch.", code="RESOURCE_LEDGER_INVALID")
            require(type(row["created_monotonic_ns"]) is int and row["created_monotonic_ns"] >= 0 and
                    type(row["expiry_monotonic_ns"]) is int and row["expiry_monotonic_ns"] ==
                    row["created_monotonic_ns"] + demand["lease_seconds"] * 1_000_000_000,
                    "Persisted lease interval mismatch.", code="RESOURCE_LEDGER_INVALID")
            require(identifier(row["boot_id"]) and
                    (row["release_reason"] is None or identifier(row["release_reason"])) and
                    ((row["state"] == "RELEASED") == (row["release_reason"] is not None)),
                    "Persisted lease lifecycle metadata invalid.", code="RESOURCE_LEDGER_INVALID")
            self._policy(row["policy_revision"])
            if row["owner"] is not None:
                owner = WorkerIdentity.from_dict(row["owner"])
                require(owner.boot_id == row["boot_id"] and row["state"] in {"BOUND","RELEASED"},
                        "Persisted resource owner mismatch.", code="RESOURCE_LEDGER_INVALID")
            else:
                require(row["state"] != "BOUND", "Bound resource owner missing.", code="RESOURCE_LEDGER_INVALID")
            result.append(row)
        return result

    def read(self):
        revision, priority = self.db.execute("SELECT policy_revision,annotation_priority FROM resource_admission_state").fetchone()
        policy = None if revision is None else self._policy(revision)
        require(type(priority) is int and priority in {0,1}, "Persisted priority invalid.", code="RESOURCE_LEDGER_INVALID")
        leases = self._leases()
        require(all(r["state"] == "RELEASED" or r["policy_revision"] == revision for r in leases),
                "Held resource policy changed.", code="RESOURCE_LEDGER_INVALID")
        data = dict(schema_version="resource-admission/1", source_fingerprint=self.source_fingerprint,
                    policy_revision=revision, policy=policy, annotation_priority=bool(priority), leases=leases,
                    reserved=add([r["request"]["resources"] for r in leases if r["state"] != "RELEASED"]),
                    worker_dispatch="NOT_QUALIFIED", scientific_qualification="NOT_QUALIFIED")
        return snapshot("platform/admission", hash_value(data), self.registry.environment_kind, data)

    def _event(self, before, kind, *, job_id=None, payload=None, causal_command_id=None):
        after = self.read()
        value = EventRecord.from_dict(dict(schema_version="event/1", event_id="resource:" + str(uuid.uuid4()),
            seq=0, occurred_at_utc=datetime.now(timezone.utc).isoformat(), aggregate_type="resource-admission",
            aggregate_id="platform/admission", previous_revision=before, revision=after["revision"],
            job_id=job_id, attempt_id=None, event_type=kind, environment_kind=self.registry.environment_kind,
            payload=payload or {}, causal_command_id=causal_command_id)).to_dict()
        value.pop("seq")
        self.db.execute("INSERT INTO outbox(event) VALUES(?)", (canonical(value),))
        return after

    def _write_lease(self, row):
        self.db.execute("INSERT INTO resource_reservations VALUES(?,?,?,?,?) ON CONFLICT(lease_id) DO UPDATE SET state=excluded.state,body=excluded.body",
                        (row["lease_id"], row["request"]["request_id"], row["request"]["job_id"],
                         row["state"], canonical(row)))

    def execute(self, action, command, *, observation):
        validate_command(command)
        require(command["environment_kind"] == self.registry.environment_kind, "Resource command namespace mismatch.")
        fingerprint = hash_value(dict(action="resources." + action, command=command))
        self.db.execute("BEGIN IMMEDIATE")
        try:
            prior = self.db.execute("SELECT fingerprint,receipt FROM commands WHERE id=?", (command["command_id"],)).fetchone()
            if prior:
                require(prior[0] == fingerprint, "Command ID reused.", code="COMMAND_ID_CONFLICT", status=409)
                self.db.execute("ROLLBACK")
                return json.loads(prior[1])
            before = self.read()
            require(command["expected_revision"] == before["revision"], "Resource revision changed.",
                    code="REVISION_CONFLICT", status=409)
            if action == "policy":
                closed(command["payload"], {"policy"})
                policy = ResourcePolicy.from_dict(command["payload"]["policy"])
                value = policy.to_dict()
                require(value["source_fingerprint"] == self.source_fingerprint, "Policy source mismatch.")
                require(not any(r["state"] != "RELEASED" for r in before["data"]["leases"]),
                        "Policy cannot change while reservations are held.", code="RESOURCE_POLICY_IN_USE", status=409)
                reason = observation_reason(value, observation)
                require(reason is None, reason or "", code=reason or "RESOURCE_CAPACITY_UNCONFIRMED", status=409)
                self.db.execute("INSERT OR IGNORE INTO resource_policy_revisions VALUES(?,?)", (policy.revision, policy.data_json))
                self.db.execute("UPDATE resource_admission_state SET policy_revision=? WHERE singleton=1", (policy.revision,))
            elif action == "priority":
                closed(command["payload"], {"annotation_priority"})
                require(type(command["payload"]["annotation_priority"]) is bool, "Explicit annotation priority required.")
                self.db.execute("UPDATE resource_admission_state SET annotation_priority=? WHERE singleton=1",
                                (int(command["payload"]["annotation_priority"]),))
            else:
                require(False, "Unknown resource command.", status=501)
            after = self._event(before["revision"], "resource." + action + "_changed", causal_command_id=command["command_id"])
            receipt = dict(command_id=command["command_id"], accepted=True, job_id=None, plan_id=None,
                           new_revision=after["revision"], environment_kind=self.registry.environment_kind, blockers=[])
            self.db.execute("INSERT INTO commands VALUES(?,?,?)", (command["command_id"], fingerprint, canonical(receipt)))
            self.db.execute("COMMIT")
            return receipt
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def reserve(self, demand, *, expected_policy_revision, observation):
        request = ResourceDemand.from_dict(demand).to_dict()
        require(request["environment_kind"] == self.registry.environment_kind and
                request["source_fingerprint"] == self.source_fingerprint, "Demand source/namespace mismatch.")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            before = self.read()
            data = before["data"]
            old = next((r for r in data["leases"] if r["request"]["request_id"] == request["request_id"]), None)
            if old is not None:
                require(old["request"] == request and old["policy_revision"] == expected_policy_revision,
                        "Resource request ID reused.", code="RESOURCE_REQUEST_CONFLICT", status=409)
                self.db.execute("ROLLBACK")
                return dict(decision="EXISTING", reason=None, lease=old)
            reason = None
            if data["policy"] is None:
                reason = "RESOURCE_POLICY_NOT_CONFIGURED"
            elif expected_policy_revision != data["policy_revision"]:
                reason = "RESOURCE_POLICY_REVISION_MISMATCH"
            elif any(r["request"]["job_id"] == request["job_id"] and r["state"] != "RELEASED" for r in data["leases"]):
                reason = "JOB_ALREADY_HAS_RESOURCE_LEASE"
            else:
                held = [r for r in data["leases"] if r["state"] != "RELEASED"]
                reason = placement(data["policy"], request, held, observation,
                                   annotation_priority=data["annotation_priority"])
            if reason:
                self.db.execute("ROLLBACK")
                return dict(decision="WAIT", reason=reason, lease=None)
            now = time.monotonic_ns()
            row = dict(lease_id=str(uuid.uuid4()), policy_revision=data["policy_revision"], request=request,
                       state="RESERVED", owner=None, boot_id=boot_id(), created_monotonic_ns=now,
                       expiry_monotonic_ns=now + request["lease_seconds"] * 1_000_000_000,
                       release_reason=None)
            self._write_lease(row)
            self._event(before["revision"], "resource.reserved", job_id=request["job_id"],
                        payload=dict(lease_id=row["lease_id"], policy_revision=row["policy_revision"]))
            self.db.execute("COMMIT")
            self._unlaunched.add(row["lease_id"])
            return dict(decision="GRANTED", reason=None, lease=row)
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def _get(self, lease_id):
        row = self.db.execute("SELECT body FROM resource_reservations WHERE lease_id=?", (lease_id,)).fetchone()
        require(row is not None, "Resource lease not found.", code="RESOURCE_LEASE_NOT_FOUND", status=404)
        return json.loads(row[0])

    def _transition(self, row, kind):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            before = self.read()["revision"]
            self._write_lease(row)
            result = self._event(before, kind, job_id=row["request"]["job_id"], payload=dict(lease_id=row["lease_id"]))
            self.db.execute("COMMIT")
            return result
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def mark_launching(self, lease_id):
        row = self._get(lease_id)
        require(row["state"] == "RESERVED" and lease_id in self._unlaunched,
                "Launch requires a reservation owned by this live controller.", code="RESOURCE_LAUNCH_UNCONFIRMED", status=409)
        row["state"] = "LAUNCHING"
        result = self._transition(row, "resource.launching")
        self._unlaunched.remove(lease_id)
        self._launching.add(lease_id)
        return result

    def bind(self, lease_id, identity, *, child):
        row = self._get(lease_id)
        require(row["state"] == "LAUNCHING" and lease_id in self._launching and row["owner"] is None and isinstance(identity, WorkerIdentity)
                and child.pid == identity.pid and child.poll() is None
                and WorkerIdentity.capture_child(child.pid, worker_id=identity.worker_id) == identity,
                "Resource owner must be this actual live child.", code="RESOURCE_OWNER_UNCONFIRMED", status=409)
        row["state"], row["owner"] = "BOUND", identity.to_dict()
        result = self._transition(row, "resource.bound")
        self._launching.remove(lease_id)
        return result

    def cancel_unlaunched(self, lease_id):
        row = self._get(lease_id)
        require(row["state"] == "RESERVED" and lease_id in self._unlaunched,
                "Unknown/attempted launch cannot be released as unlaunched.", code="RESOURCE_OWNER_UNCONFIRMED", status=409)
        row["state"], row["release_reason"] = "RELEASED", "LOCAL_UNLAUNCHED_RESERVATION_CANCELLED"
        result = self._transition(row, "resource.released")
        self._unlaunched.remove(lease_id)
        return result

    def release_absent(self, lease_id):
        row = self._get(lease_id)
        require(row["state"] == "BOUND" and row["owner"] is not None,
                "Unbound or unknown launch retains its budget.", code="RESOURCE_OWNER_UNCONFIRMED", status=409)
        presence, reason = WorkerIdentity.from_dict(row["owner"]).presence()
        require(presence == "ABSENT", "Alive/unknown owner retains its resource budget.",
                code="RESOURCE_OWNER_NOT_ABSENT", status=409)
        row["state"], row["release_reason"] = "RELEASED", reason
        return self._transition(row, "resource.released")

    def reconcile(self):
        for row in self._leases():
            if row["state"] == "BOUND" and WorkerIdentity.from_dict(row["owner"]).presence()[0] == "ABSENT":
                self.release_absent(row["lease_id"])
        return self.read()
