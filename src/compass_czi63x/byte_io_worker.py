"""Owned stdlib byte-verification producer. No controller DB, decoder or masks."""
import importlib.metadata
import hashlib
import json
import os
from pathlib import Path
import resource
import sys

from .document_worker import read_frame, send


def main():
    cap = int(os.environ["COMPASS_BYTE_IO_ADDRESS_BOUND_BYTES"])
    if cap <= 0:
        raise RuntimeError("BYTE_IO_ADDRESS_BOUND_REQUIRED")
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    packet = read_frame()
    expected = {"schema_version", "job_id", "attempt_id", "fencing_token", "task_spec_sha256",
                "owner", "worker_profile_id", "runtime_profile_id", "admission_evidence_id",
                "expected_prefix", "cpu_ids", "blas_threads", "ram_address_bound_bytes",
                "ticket", "stage_directory", "plan", "plan_sha256"}
    from .contracts import canonical, closed, require
    from .source_byte_binding import DeclaredBytePlan, verify_declared_bytes
    from .byte_io_profile import WORKER_PROFILE, RUNTIME_PROFILE, CAP_SCOPE, report_spec
    from .artifact_staging import StageWriter, validate_ticket
    from .worker_identity import boot_id, process_stat
    closed(packet, expected)
    require(packet["schema_version"] == "byte-io-worker-packet/1"
            and sys.version_info[:3] == (3, 12, 15) and sys.prefix == packet["expected_prefix"]
            and packet["worker_profile_id"] == WORKER_PROFILE
            and packet["runtime_profile_id"] == RUNTIME_PROFILE
            and not list(importlib.metadata.distributions()),
            "Exact stdlib byte worker runtime required.")
    require(type(cap) is int and cap == packet["ram_address_bound_bytes"]
            and resource.getrlimit(resource.RLIMIT_AS) == (cap, cap),
            "Byte worker address bound mismatch.")
    cpus = packet["cpu_ids"]
    require(isinstance(cpus, list) and cpus and all(type(v) is int and v >= 0 for v in cpus)
            and len(set(cpus)) == len(cpus) and set(cpus) <= os.sched_getaffinity(0),
            "Byte worker CPU binding mismatch.")
    os.sched_setaffinity(0, set(cpus))
    plan = DeclaredBytePlan.from_dict(packet["plan"])
    require(plan.plan_sha256 == packet["plan_sha256"], "Byte plan hash mismatch.")
    ticket = validate_ticket(packet["ticket"])
    require(ticket["spec"] == report_spec(plan)
            and ticket["job_id"] == packet["job_id"] and ticket["attempt_id"] == packet["attempt_id"]
            and ticket["spec"]["task_spec_sha256"] == packet["task_spec_sha256"],
            "Byte ticket/task binding mismatch.")
    actual = process_stat(os.getpid())
    require(packet["owner"] == dict(worker_id=packet["owner"]["worker_id"], pid=os.getpid(),
            start_ticks=actual["start_ticks"], boot_id=boot_id(), uid=os.getuid()),
            "Byte worker owner identity mismatch.")
    stage = Path(packet["stage_directory"])
    require(stage.name == ticket["ticket_id"] and stage.is_dir() and not stage.is_symlink()
            and stage.stat().st_uid == os.getuid() and stage.stat().st_mode & 0o077 == 0,
            "Private allocated byte stage required.")
    caps = dict(python="3.12.15", prefix=sys.prefix, cpu_ids=sorted(os.sched_getaffinity(0)),
                address_space_limit_bytes=resource.getrlimit(resource.RLIMIT_AS)[0],
                peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
                thread_environment={k: os.environ.get(k) for k in
                    ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")},
                scope=CAP_SCOPE)
    ack = {k: packet[k] for k in ("attempt_id", "fencing_token", "task_spec_sha256", "owner",
                                "worker_profile_id", "runtime_profile_id", "admission_evidence_id")}
    send(dict(kind="STARTED", ack=ack, caps=caps))
    command = read_frame()
    stopped = [None]
    if command in (dict(command="PAUSE"), dict(command="CANCEL")):
        stopped[0] = command["command"]
    else:
        require(command == dict(command="RUN"), "Explicit byte RUN gate required.")

    def progress(value):
        send(dict(kind="PROGRESS", completed=value["bytes_read"], total=value["total_bytes"]))
        control = read_frame()
        require(control in (dict(command="CONTINUE"), dict(command="PAUSE"), dict(command="CANCEL")),
                "Explicit byte progress control required.")
        if control["command"] != "CONTINUE":
            stopped[0] = control["command"]

    result = verify_declared_bytes(plan, cancel=lambda: stopped[0] is not None, progress=progress)
    if stopped[0] is not None:
        send(dict(kind="FINISHED", outcome="PAUSED" if stopped[0] == "PAUSE" else "CANCELLED"))
        return 0
    if result["status"] != "VERIFIED_DECLARED_BYTES":
        # Diagnostic IPC only; no success artifact or source registration.
        send(dict(kind="SOURCE_REJECTED", result=result))
        require(read_frame() == dict(command="DISCARD"), "Parent must discard failed source output.")
        send(dict(kind="FINISHED", outcome="FAILED"))
        return 2
    payload = canonical(dict(schema_version="declared-source-byte-report/1",
                             plan=plan.to_dict(), result=result)).encode()
    writer = StageWriter(stage, ticket)
    writer.write("source-byte-verification.json", [payload])
    manifest = writer.seal()
    send(dict(kind="STAGED", manifest_sha256=manifest,
              peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024))
    require(read_frame() == dict(command="ACCEPTED"), "Explicit controller acceptance required.")
    send(dict(kind="FINISHED", outcome="SUCCEEDED"))
    return 0


def run():
    try:
        return main()
    except MemoryError:
        send(dict(kind="FAILED"))
        return 70
