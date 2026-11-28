"""CPU-only DOCUMENT_ONLY source-profile producer; no DB or scientific imports."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import resource
import sys

FRAME_LIMIT = 4 * 1024 * 1024

def read_frame():
    raw = sys.stdin.buffer.readline(FRAME_LIMIT + 1)
    if not raw or len(raw) > FRAME_LIMIT or not raw.endswith(b"\n"):
        raise RuntimeError("BOUNDED_WORKER_FRAME_REQUIRED")
    return json.loads(raw)

def send(value):
    sys.stdout.write(json.dumps(value,sort_keys=True,separators=(",",":"))+"\n")
    sys.stdout.flush()

def main():
    # The explicit address-space bound is applied before any packet allocation.
    cap = int(os.environ["COMPASS_DOCUMENT_ADDRESS_BOUND_BYTES"])
    if cap <= 0:
        raise RuntimeError("DOCUMENT_ADDRESS_BOUND_REQUIRED")
    resource.setrlimit(resource.RLIMIT_AS,(cap,cap))
    packet = read_frame()
    expected = {"schema_version","job_id","attempt_id","fencing_token","task_spec_sha256",
                "owner","worker_profile_id","runtime_profile_id","admission_evidence_id",
                "expected_prefix","cpu_ids","blas_threads","ram_address_bound_bytes",
                "ticket","stage_directory","payload","payload_sha256"}
    if set(packet) != expected or packet["schema_version"] != "document-worker-packet/1":
        raise RuntimeError("UNSUPPORTED_DOCUMENT_PACKET")
    if (sys.version_info[:3] != (3,12,15) or sys.prefix != packet["expected_prefix"]
            or packet["worker_profile_id"] != "source-profile-archive-v1"
            or packet["runtime_profile_id"] != "controller-py312-document-v1"):
        raise RuntimeError("DOCUMENT_RUNTIME_BINDING_MISMATCH")
    if list(importlib.metadata.distributions()):
        raise RuntimeError("DOCUMENT_STDLIB_RUNTIME_REQUIRED")
    cpus = packet["cpu_ids"]
    if (not isinstance(cpus,list) or not cpus or
            any(type(v) is not int or v < 0 for v in cpus) or len(set(cpus)) != len(cpus)
            or not set(cpus) <= os.sched_getaffinity(0)):
        raise RuntimeError("DOCUMENT_CPU_BINDING_MISMATCH")
    cap = packet["ram_address_bound_bytes"]
    if type(cap) is not int or cap <= 0:
        raise RuntimeError("DOCUMENT_ADDRESS_BOUND_REQUIRED")
    if resource.getrlimit(resource.RLIMIT_AS) != (cap,cap):
        raise RuntimeError("DOCUMENT_ADDRESS_BOUND_MISMATCH")
    os.sched_setaffinity(0,set(cpus))
    from .contracts import canonical, closed, require
    from .artifact_staging import StageWriter, MANIFEST_LIMIT, validate_ticket
    from .worker_identity import boot_id, process_stat
    ticket = validate_ticket(packet["ticket"])
    payload = packet["payload"].encode("utf-8")
    require(len(payload) <= MANIFEST_LIMIT and hashlib.sha256(payload).hexdigest() == packet["payload_sha256"],
            "Document payload identity mismatch.")
    require(ticket["spec"]["metadata"]["environment_kind"] == "DOCUMENT_ONLY" and
            ticket["spec"]["validator_id"] == "source-profile-json-v1" and
            ticket["job_id"] == packet["job_id"] and ticket["attempt_id"] == packet["attempt_id"]
            and ticket["spec"]["task_spec_sha256"] == packet["task_spec_sha256"],
            "Document artifact/task binding mismatch.")
    actual = process_stat(os.getpid())
    require(packet["owner"] == dict(worker_id=packet["owner"]["worker_id"],pid=os.getpid(),
            start_ticks=actual["start_ticks"],boot_id=boot_id(),uid=os.getuid()),
            "Document owner identity mismatch.")
    stage = Path(packet["stage_directory"])
    require(stage.name == ticket["ticket_id"] and stage.is_dir() and not stage.is_symlink()
            and stage.stat().st_uid == os.getuid() and stage.stat().st_mode & 0o077 == 0,
            "Private allocated document stage required.")
    caps = dict(python="3.12.15",prefix=sys.prefix,cpu_ids=sorted(os.sched_getaffinity(0)),
                address_space_limit_bytes=resource.getrlimit(resource.RLIMIT_AS)[0],
                peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024,
                thread_environment={k:os.environ.get(k) for k in
                    ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS")},
                scope="DOCUMENT_ONLY_ADDRESS_SPACE_BOUND_NOT_MODEL_CAPACITY")
    ack = {k:packet[k] for k in ("attempt_id","fencing_token","task_spec_sha256","owner",
           "worker_profile_id","runtime_profile_id","admission_evidence_id")}
    send(dict(kind="STARTED",ack=ack,caps=caps))
    command = read_frame()
    if command in (dict(command="PAUSE"),dict(command="CANCEL")):
        send(dict(kind="FINISHED",outcome="PAUSED" if command["command"]=="PAUSE" else "CANCELLED"))
        return 0
    require(command == dict(command="RUN"), "Explicit RUN gate required.")
    writer = StageWriter(stage,ticket)
    writer.write("source-profile.json",[payload])
    manifest = writer.seal()
    send(dict(kind="STAGED",manifest_sha256=manifest,
              peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024))
    command = read_frame()
    require(command in (dict(command="ACCEPTED"),dict(command="CANCEL")), "Controller acceptance gate required.")
    send(dict(kind="FINISHED",outcome="SUCCEEDED" if command["command"]=="ACCEPTED" else "CANCELLED"))
    return 0

def run():
    try:
        return main()
    except MemoryError:
        os.write(1,b'{"kind":"FAILED","reason":"MEMORY_ALLOCATION_FAILED_UNDER_ADDRESS_LIMIT"}\n')
        return 3

if __name__ == "__main__":
    raise SystemExit(run())
