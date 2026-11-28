"""Owned explicit native collection producer; no DB, masks, models or science."""
import hashlib
import importlib.metadata
import os
from pathlib import Path
import resource
import shutil
import stat
import sys

from .document_worker import read_frame, send


def main():
    cap = int(os.environ["COMPASS_NATIVE_COLLECTION_ADDRESS_BOUND_BYTES"])
    if cap < 1073741824:
        raise RuntimeError("NATIVE_COLLECTION_ADDRESS_BOUND_REQUIRED")
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    packet = read_frame()
    from .contracts import canonical, closed, require
    from .native_plane_collection_admission import (
        WORKER_PROFILE, RUNTIME_PROFILE, CAP_SCOPE, INTERPRETER_SHA256, MIN_ADDRESS_BYTES,
        MAX_WORKER_PLAN_BYTES)
    from .native_plane_collection_plan import NativePlaneCollectionPlan
    from .native_plane_collection_operation import stage_native_plane_collection
    from .native_plane_collection_contract import validate_collection_success, REPORT_FILENAME
    from .native_plane_collection_profile import collection_spec, PLAN_FILENAME
    from .native_metadata import _reader_binding
    from .artifact_staging import StageWriter, validate_ticket
    from .worker_identity import boot_id, process_stat

    closed(packet, {"schema_version", "job_id", "attempt_id", "fencing_token", "task_spec_sha256",
        "owner", "worker_profile_id", "runtime_profile_id", "admission_evidence_id", "expected_prefix",
        "cpu_ids", "blas_threads", "ram_address_bound_bytes", "cpu_seconds", "ticket", "stage_directory",
        "plan", "plan_sha256"})
    require(packet["schema_version"] == "native-plane-collection-worker-packet/1"
        and sys.version_info[:3] == (3, 12, 15) and sys.prefix == packet["expected_prefix"]
        and packet["worker_profile_id"] == WORKER_PROFILE and packet["runtime_profile_id"] == RUNTIME_PROFILE
        and cap == packet["ram_address_bound_bytes"] and cap >= MIN_ADDRESS_BYTES
        and packet["blas_threads"] == 1 and type(packet["cpu_seconds"]) is int
        and 1 <= packet["cpu_seconds"] <= 60, "Exact bounded collection runtime required.")
    resource.setrlimit(resource.RLIMIT_CPU, (packet["cpu_seconds"],) * 2)
    cpus = packet["cpu_ids"]
    require(isinstance(cpus, list) and len(cpus) == 1 and type(cpus[0]) is int
            and set(cpus) <= os.sched_getaffinity(0), "Explicit collection CPU allocation required.")
    os.sched_setaffinity(0, set(cpus))
    plan = NativePlaneCollectionPlan.from_dict(packet["plan"])
    require(plan.plan_sha256 == packet["plan_sha256"]
            and len(plan.data_json.encode()) <= MAX_WORKER_PLAN_BYTES,
            "Collection plan identity/packet capacity mismatch.")
    originals = plan.sequence.plans()
    require(all(p.to_dict()["plane_limits"]["decoder_cores"] == 1 for p in originals),
            "Every collection plane requires the explicit single-core route.")
    ticket = validate_ticket(packet["ticket"])
    require(ticket["spec"] == collection_spec(plan) and ticket["job_id"] == packet["job_id"]
            and ticket["attempt_id"] == packet["attempt_id"]
            and ticket["spec"]["task_spec_sha256"] == packet["task_spec_sha256"],
            "Collection ticket/task binding mismatch.")
    file_limit = ticket["spec"]["byte_limit"] + 1048576
    require(file_limit < 2**63, "Collection file capacity exceeds supported kernel limit.",
            code="NATIVE_COLLECTION_WORKER_FILE_LIMIT_UNSUPPORTED")
    resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit,) * 2)
    actual = process_stat(os.getpid())
    require(packet["owner"] == dict(worker_id=packet["owner"]["worker_id"], pid=os.getpid(),
            start_ticks=actual["start_ticks"], boot_id=boot_id(), uid=os.getuid()),
            "Collection owned process identity mismatch.")
    stage = Path(packet["stage_directory"])
    require(stage.name == ticket["ticket_id"] and stage.is_dir() and not stage.is_symlink()
            and stage.stat().st_uid == os.getuid() and stage.stat().st_mode & 0o077 == 0,
            "Private allocated collection stage required.")
    versions = {k:importlib.metadata.version(k) for k in ("aicspylibczi", "numpy")}
    require(versions == {"aicspylibczi":"3.3.1", "numpy":"2.5.3"},
            "Exact collection dependency versions required.")
    _, identity = _reader_binding()
    require(identity == originals[0].to_dict()["reader_identity"],
            "Collection reader identity differs from plan.")
    executable_sha = hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()
    require(executable_sha == INTERPRETER_SHA256, "Collection interpreter digest mismatch.")
    caps = dict(python="3.12.15", prefix=sys.prefix, cpu_ids=sorted(os.sched_getaffinity(0)),
        address_space_limit_bytes=resource.getrlimit(resource.RLIMIT_AS)[0],
        peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        thread_environment={k:os.environ.get(k) for k in
            ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")},
        scope=CAP_SCOPE, reader_identity=identity, environment_versions=versions,
        interpreter_sha256=executable_sha, decoder_cores=1,
        max_plane_array_bytes=max(p.to_dict()["plane_limits"]["max_array_bytes"] for p in originals),
        declared_plane_count=len(originals), max_staged_bytes=plan.to_dict()["max_staged_bytes"],
        cpu_time_limit_seconds=packet["cpu_seconds"])
    ack = {k:packet[k] for k in ("attempt_id", "fencing_token", "task_spec_sha256", "owner",
        "worker_profile_id", "runtime_profile_id", "admission_evidence_id")}
    send(dict(kind="STARTED", ack=ack, caps=caps))
    command = read_frame()
    stopped = [None]
    if command in (dict(command="PAUSE"), dict(command="CANCEL")):
        stopped[0] = command["command"]
    else:
        require(command == dict(command="RUN"), "Explicit collection RUN required.")

    def controlled(event):
        send(dict(kind="PROGRESS", **event))
        control = read_frame()
        require(control in (dict(command="CONTINUE"), dict(command="PAUSE"), dict(command="CANCEL")),
                "Explicit collection boundary control required.")
        if control["command"] != "CONTINUE":
            stopped[0] = control["command"]

    def progress(value):
        phase = value["operation_stage"]
        if phase == "NATIVE_COLLECTION_PLANE_DECODE":
            # The current call has not run yet; only preceding calls returned.
            controlled(dict(stage_id="native-collection-plane-decode", unit="call",
                completed=value["index"], total=value["total_planes"]))
        else:
            require(phase in {"SOURCE_SHA_BEFORE_NATIVE_COLLECTION", "SOURCE_SHA_AFTER_NATIVE_COLLECTION"},
                    "Unknown collection source IO phase.")
            controlled(dict(stage_id=("source-full-sha256-before-native-collection"
                if phase == "SOURCE_SHA_BEFORE_NATIVE_COLLECTION" else "source-full-sha256-after-native-collection"),
                unit="byte", completed=value["bytes_read"], total=value["total_bytes"]))

    def stopped_finish():
        send(dict(kind="FINISHED", outcome="PAUSED" if stopped[0] == "PAUSE" else "CANCELLED"))
        return 0

    if stopped[0] is not None:
        return stopped_finish()
    # A bounded observation, not a disk reservation: private capture and the
    # final StageWriter copy coexist until the context's private cleanup.
    disk_required = 2 * plan.to_dict()["max_staged_bytes"] + len(plan.data_json.encode()) + 1048576
    require(shutil.disk_usage(stage).free >= disk_required,
            "Insufficient available disk for private and final collection staging.",
            code="NATIVE_COLLECTION_STAGING_SPACE_REQUIRED", status=507)

    class CopyStopped(Exception):
        pass

    with stage_native_plane_collection(plan, staging_parent=stage,
            cancel=lambda:stopped[0] is not None, progress=progress) as capture:
        if stopped[0] is not None:
            return stopped_finish()
        if capture.status != "OBSERVED_NATIVE_PLANE_COLLECTION":
            send(dict(kind="SOURCE_REJECTED", plan_sha256=plan.plan_sha256,
                      status=capture.status, reason=capture.reason))
            require(read_frame() == dict(command="DISCARD"), "Controller must discard rejected collection.")
            send(dict(kind="FINISHED", outcome="FAILED"))
            return 2
        report = validate_collection_success(plan, capture.report())
        plan_bytes, report_bytes = plan.data_json.encode(), canonical(report).encode()
        total = len(plan_bytes) + len(report_bytes) + sum(m["storage"]["size_bytes"] for m in report["members"])
        copied = [0]
        writer = StageWriter(stage, ticket)

        def checkpoint():
            controlled(dict(stage_id="native-collection-persistence", unit="byte",
                            completed=copied[0], total=total))
            if stopped[0] is not None:
                raise CopyStopped()

        def memory_chunks(payload):
            checkpoint()
            yield payload
            copied[0] += len(payload)

        def member_chunks(member):
            path = capture.directory / member["storage"]["filename"]
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                before = os.fstat(fd)
                require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                        and before.st_size == member["storage"]["size_bytes"],
                        "Private collection member is not the exact regular file.")
                count = 0
                while True:
                    checkpoint()
                    chunk = os.read(fd, min(1048576, before.st_size - count + 1))
                    if not chunk:
                        break
                    count += len(chunk)
                    require(count <= before.st_size, "Private collection member grew during copy.")
                    yield chunk
                    copied[0] += len(chunk)
                after = os.fstat(fd)
                key = lambda s:(s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_nlink)
                require(count == before.st_size and key(before) == key(after)
                        == key(os.stat(path, follow_symlinks=False)),
                        "Private collection member changed during copy.")
            finally:
                os.close(fd)

        try:
            writer.write(PLAN_FILENAME, memory_chunks(plan_bytes))
            writer.write(REPORT_FILENAME, memory_chunks(report_bytes))
            for member in report["members"]:
                writer.write(member["storage"]["filename"], member_chunks(member))
            checkpoint()
            require(copied[0] == total, "Collection persistence byte accounting mismatch.")
        except CopyStopped:
            return stopped_finish()
    # The allocated private capture directory is gone before the flat manifest
    # is sealed; partial/cancelled copies never get a manifest or acceptance.
    manifest = writer.seal()
    send(dict(kind="STAGED", manifest_sha256=manifest,
              peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024))
    require(read_frame() == dict(command="ACCEPTED"), "Controller acceptance required for collection.")
    send(dict(kind="FINISHED", outcome="SUCCEEDED"))
    return 0


def run():
    from .contracts import ContractError
    try:
        return main()
    except MemoryError:
        send(dict(kind="OPERATION_ERROR", error=dict(code="NATIVE_COLLECTION_MEMORY_BOUND_EXCEEDED",
            category="RUNTIME", message_ru="Коллекция превысила memory bound; fallback не выполнялся.",
            retryable=False, affected_unit_ids=[], stage="NATIVE_COLLECTION_WORKER")))
        return 70
    except ContractError as error:
        send(dict(kind="OPERATION_ERROR", error=error.to_dict()))
        return 71
    except OSError:
        send(dict(kind="OPERATION_ERROR", error=dict(code="NATIVE_COLLECTION_WORKER_IO_ERROR",
            category="RUNTIME", message_ru="Не удалось прочитать или сохранить native collection.",
            retryable=False, affected_unit_ids=[], stage="NATIVE_COLLECTION_WORKER")))
        return 72
