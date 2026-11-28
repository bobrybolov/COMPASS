"""Owned stdlib cache-copy producer; no controller DB, decoder or mask arrays."""
import hashlib
import importlib.metadata
import os
from pathlib import Path
import resource
import sys

from .document_worker import read_frame, send


def _reject(plan, *, reason, status, capacity=None, source_io="NOT_ESTABLISHED"):
    send(dict(kind="COPY_REJECTED", diagnostic=dict(
        plan_sha256=plan.sha256, reason_code=reason, primitive_status=status,
        capacity=capacity, source_io=source_io)))
    from .contracts import require
    require(read_frame() == dict(command="DISCARD"), "Failed copy output must be discarded.")
    send(dict(kind="FINISHED", outcome="FAILED"))
    return 2


def main():
    cap = int(os.environ["COMPASS_INPUT_COPY_ADDRESS_BOUND_BYTES"])
    if cap <= 0:
        raise RuntimeError("INPUT_COPY_ADDRESS_BOUND_REQUIRED")
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    packet = read_frame()
    from .contracts import canonical, closed, require
    from .input_copy_profile import (InputCopyTask, WORKER_PROFILE, RUNTIME_PROFILE, CAP_SCOPE,
        report_spec, validate_success, FILENAME)
    from .document_dispatcher import INTERPRETER_SHA256
    from .artifact_staging import StageWriter, validate_ticket
    from .worker_identity import WorkerIdentity, boot_id, process_stat
    from .input_copy import copy_input_step

    closed(packet, {"schema_version", "job_id", "attempt_id", "fencing_token", "task_spec_sha256",
        "owner", "worker_profile_id", "runtime_profile_id", "admission_evidence_id",
        "expected_prefix", "cpu_ids", "blas_threads", "ram_address_bound_bytes",
        "ticket", "stage_directory", "task"})
    require(packet["schema_version"] == "input-copy-worker-packet/1"
        and sys.version_info[:3] == (3,12,15) and sys.prefix == packet["expected_prefix"]
        and packet["worker_profile_id"] == WORKER_PROFILE
        and packet["runtime_profile_id"] == RUNTIME_PROFILE
        and not list(importlib.metadata.distributions()),
        "Exact pinned stdlib input-copy runtime required.")
    task = InputCopyTask.from_dict(packet["task"])
    require(task.sha256 == packet["task_spec_sha256"], "Copy task hash differs.")
    require(cap == packet["ram_address_bound_bytes"]
        and resource.getrlimit(resource.RLIMIT_AS) == (cap,cap)
        and packet["blas_threads"] == 1, "Copy address/thread limit differs.")
    cpu_limit = task.to_dict()["cpu_time_limit_seconds"]
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit,cpu_limit))
    cpus = packet["cpu_ids"]
    require(isinstance(cpus,list) and len(cpus)==1 and type(cpus[0]) is int
        and set(cpus) <= os.sched_getaffinity(0), "Explicit single copy CPU binding required.")
    os.sched_setaffinity(0,set(cpus))
    binary = hashlib.sha256()
    with Path(sys.executable).open("rb") as source:
        for chunk in iter(lambda:source.read(65536),b""):
            binary.update(chunk)
    require(binary.hexdigest() == INTERPRETER_SHA256, "Copy interpreter bytes differ.")
    plan = task.plan
    ticket = validate_ticket(packet["ticket"])
    require(ticket["spec"] == report_spec(task) and ticket["job_id"] == packet["job_id"]
        and ticket["attempt_id"] == packet["attempt_id"]
        and ticket["spec"]["task_spec_sha256"] == packet["task_spec_sha256"],
        "Copy staging ticket/task differs.")
    owner = WorkerIdentity.from_dict(packet["owner"]).to_dict()
    actual = process_stat(os.getpid())
    require(owner == dict(worker_id=owner["worker_id"],pid=os.getpid(),
        start_ticks=actual["start_ticks"],boot_id=boot_id(),uid=os.getuid()),
        "Actual copy process differs from captured owner.")
    stage = Path(packet["stage_directory"])
    require(stage.name == ticket["ticket_id"] and stage.is_dir() and not stage.is_symlink()
        and stage.stat().st_uid == os.getuid() and stage.stat().st_mode & 0o077 == 0,
        "Private allocated copy-report staging directory required.")
    caps = dict(python="3.12.15",prefix=sys.prefix,cpu_ids=sorted(os.sched_getaffinity(0)),
        address_space_limit_bytes=cap,peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024,
        thread_environment={k:os.environ.get(k) for k in
            ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS")},
        scope=CAP_SCOPE,cpu_time_limit_seconds=cpu_limit,interpreter_sha256=binary.hexdigest())
    ack = {k:packet[k] for k in ("attempt_id","fencing_token","task_spec_sha256","owner",
        "worker_profile_id","runtime_profile_id","admission_evidence_id")}
    send(dict(kind="STARTED",ack=ack,caps=caps))
    command = read_frame()
    require(command in (dict(command="RUN"),dict(command="PAUSE"),dict(command="CANCEL")),
        "Explicit controller copy RUN/control gate required.")
    stopped = [None if command["command"]=="RUN" else command["command"]]

    def progress(value):
        send(dict(kind="PROGRESS",completed=value["observed_copied_bytes"],
            durable=value["durable_verified_bytes"],total=value["total_bytes"]))
        control = read_frame()
        require(control in (dict(command="CONTINUE"),dict(command="PAUSE"),dict(command="CANCEL")),
            "Explicit copy progress control required.")
        if control["command"] != "CONTINUE":
            stopped[0] = control["command"]

    if stopped[0] is not None:
        send(dict(kind="FINISHED",outcome="PAUSED" if stopped[0]=="PAUSE" else "CANCELLED"))
        return 0
    resume = task.to_dict()["resume"]
    require(type(packet["fencing_token"]) is int and packet["fencing_token"] > 0,
        "Actual positive copy attempt fence required.")
    if packet["fencing_token"] > 1:
        # The controller has already proved every prior owner ABSENT. This exact
        # restart policy was frozen in the task; missing cache restarts the same
        # source identity, never different data or silent corruption recovery.
        partial = Path(plan.to_dict()["destination_root"])/"staging"/plan.sha256
        resume = partial.exists() or partial.is_symlink()
    steps = 0
    try:
        while True:
            result = copy_input_step(plan,resume=resume,
                cancel=lambda:stopped[0] is not None,progress=progress)
            steps += 1
            if stopped[0] is not None:
                send(dict(kind="FINISHED",outcome="PAUSED" if stopped[0]=="PAUSE" else "CANCELLED"))
                return 0
            if result["status"] == "PARTIAL_VERIFIED":
                resume = True
                continue
            if result["status"] not in {
                "COPIED_BYTES_VERIFIED","CACHED_VERIFIED_COPY","RECOVERED_VERIFIED_COPY"}:
                return _reject(plan,reason=result["reason"] or result["status"],
                    status=result["status"],capacity=result["capacity"],
                    source_io="NOT_RUN" if result["status"]=="BLOCKED_LOCAL_STORAGE_CAPACITY" else "NOT_ESTABLISHED")
            validate_success(task,result)
            break
    except MemoryError:
        raise
    except Exception as error:
        reason = getattr(error,"code",None)
        return _reject(plan,reason=reason if isinstance(reason,str) else "INPUT_COPY_IO_FAILED",
            status="ERROR")
    payload = canonical(dict(schema_version="input-cache-copy-report/1",task=task.to_dict(),
        result=result,completed_copy_steps=steps)).encode()
    writer = StageWriter(stage,ticket)
    writer.write(FILENAME,[payload])
    manifest = writer.seal()
    send(dict(kind="STAGED",manifest_sha256=manifest,
        peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024))
    require(read_frame() == dict(command="ACCEPTED"), "Explicit copy report controller acceptance required.")
    send(dict(kind="FINISHED",outcome="SUCCEEDED"))
    return 0


def run():
    try:
        return main()
    except MemoryError:
        send(dict(kind="FAILED"))
        return 70
