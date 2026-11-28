"""Durable job intent CAS independent from progress; one existing DB writer."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import uuid

from .contracts import canonical, closed, identifier, integer, require, snapshot
from .job_contract import validate_capabilities, INTENTS, STATES
from .records import sha, environment
from .artifact_staging import sync_directory


def initialize_control_versions(jobs):
    db = jobs.db
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='job_control_version_schema'").fetchone()
    if not exists:
        directory = jobs.registry.directory / "schema_backups"
        directory.mkdir(mode=0o700, exist_ok=True)
        require(not directory.is_symlink(), "Control schema backup must be local/private.")
        path = directory / ("before-job-control-v1-" + str(uuid.uuid4()) + ".sqlite3")
        with sqlite3.connect(path) as backup:
            db.backup(backup)
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
        sync_directory(directory)
        db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE job_control_version_schema(version INTEGER NOT NULL CHECK(version=1));
            INSERT INTO job_control_version_schema VALUES(1);
            CREATE TABLE application_job_control_versions(
                job_id TEXT PRIMARY KEY, generation INTEGER NOT NULL CHECK(generation>=0));
            INSERT INTO application_job_control_versions SELECT id,0 FROM application_jobs;
            COMMIT;
        """)
        sync_directory(jobs.registry.directory)
    require(db.execute("SELECT version FROM job_control_version_schema").fetchall() == [(1,)],
            "Unsupported job control schema.", code="JOB_CONTROL_SCHEMA_UNSUPPORTED")
    generations = db.execute("SELECT job_id,generation FROM application_job_control_versions").fetchall()
    ids = {row[0] for row in db.execute("SELECT id FROM application_jobs")}
    require({row[0] for row in generations} == ids
            and all(type(row[1]) is int and row[1] >= 0 for row in generations),
            "Control generation ledger inconsistent.", code="JOB_CONTROL_LEDGER_INVALID")


def advance_control_version(jobs, job_id, *, creating):
    if creating:
        jobs.db.execute("INSERT INTO application_job_control_versions VALUES(?,0)", (job_id,))
    else:
        changed = jobs.db.execute(
            "UPDATE application_job_control_versions SET generation=generation+1 "
            "WHERE job_id=? AND generation<9223372036854775807", (job_id,))
        require(changed.rowcount == 1, "Control generation missing/exhausted.",
                code="JOB_CONTROL_LEDGER_INVALID")


@dataclass(frozen=True)
class JobControlView:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "job_id", "task_spec_sha256", "own_intent", "desired_intent",
                       "observed_state", "attempt_id", "control_generation", "parent_control_lineage",
                       "capabilities", "environment_kind", "control_revision"})
        require(value["schema_version"] == "job-control/1" and identifier(value["job_id"])
                and sha(value["task_spec_sha256"]) and sha(value["control_revision"]),
                "Exact job control identity required.")
        require(isinstance(value["own_intent"], str) and value["own_intent"] in INTENTS
                and isinstance(value["desired_intent"], str) and value["desired_intent"] in INTENTS
                and isinstance(value["observed_state"], str) and value["observed_state"] in STATES,
                "Unknown job control intent/state.")
        require(integer(value["control_generation"])
                and (value["attempt_id"] is None or identifier(value["attempt_id"])),
                "Invalid control generation/attempt.")
        lineage = value["parent_control_lineage"]
        require(isinstance(lineage, list), "Explicit parent control lineage required.")
        seen = {value["job_id"]}
        for parent in lineage:
            closed(parent, {"job_id", "generation"})
            require(identifier(parent["job_id"]) and parent["job_id"] not in seen
                    and (parent["generation"] is None or integer(parent["generation"])),
                    "Invalid/duplicate parent control generation.")
            seen.add(parent["job_id"])
        validate_capabilities(value["capabilities"])
        require(environment(value["environment_kind"]), "Explicit job control environment required.")
        body = {k: v for k, v in value.items() if k != "control_revision"}
        require(sha256(canonical(body).encode()).hexdigest() == value["control_revision"],
                "Job control revision mismatch.", code="JOB_CONTROL_REVISION_MISMATCH")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


def control_snapshot(jobs, job_id):
    record, spec = jobs.get(job_id), jobs.spec(job_id)
    generation = jobs.db.execute(
        "SELECT generation FROM application_job_control_versions WHERE job_id=?", (job_id,)).fetchone()
    own = jobs.db.execute("SELECT own_intent FROM application_job_control WHERE job_id=?", (job_id,)).fetchone()
    require(generation is not None and own is not None, "Control ledger row missing.",
            code="JOB_CONTROL_LEDGER_INVALID")
    parents, seen = [], {job_id}
    parent_id = spec["parent_id"]
    while parent_id is not None:
        require(parent_id not in seen, "Control parent cycle.", code="JOB_DAG_CYCLE", status=409)
        seen.add(parent_id)
        row = jobs.db.execute(
            "SELECT generation FROM application_job_control_versions WHERE job_id=?", (parent_id,)).fetchone()
        parents.append(dict(job_id=parent_id, generation=None if row is None else row[0]))
        if row is None:
            break
        parent_id = jobs.spec(parent_id)["parent_id"]
    data = dict(
        schema_version="job-control/1", job_id=job_id, task_spec_sha256=record["task_spec_sha256"],
        own_intent=own[0], desired_intent=record["desired_intent"], observed_state=record["observed_state"],
        attempt_id=record["attempt_id"], control_generation=generation[0], parent_control_lineage=parents,
        capabilities=record["capabilities"], environment_kind=record["environment_kind"])
    data["control_revision"] = sha256(canonical(data).encode()).hexdigest()
    data = JobControlView.from_dict(data).to_dict()
    return snapshot("job-control/" + job_id, data["control_revision"], record["environment_kind"], data)
