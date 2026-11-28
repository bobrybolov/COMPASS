"""Owned RAW_NATIVE single-plane snapshot producer; no DB, masks or science."""
import hashlib
import importlib.metadata
import os
from pathlib import Path
import resource
import sys
from .document_worker import read_frame,send


def main():
    cap=int(os.environ["COMPASS_NATIVE_PLANE_SNAPSHOT_ADDRESS_BOUND_BYTES"])
    if cap<1073741824:raise RuntimeError("NATIVE_PLANE_ADDRESS_BOUND_REQUIRED")
    resource.setrlimit(resource.RLIMIT_AS,(cap,cap))
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    packet=read_frame()
    from .contracts import canonical,closed,require
    from .native_plane_snapshot_admission import (WORKER_PROFILE,RUNTIME_PROFILE,CAP_SCOPE,
        INTERPRETER_SHA256,MIN_ADDRESS_BYTES)
    from .native_plane_snapshot_profile import NativePlaneSnapshotPlan
    from .native_plane_snapshot_operation import capture_declared_native_plane
    from .native_plane_contract import validate_native_plane_success
    from .native_metadata import _reader_binding
    from .native_plane_snapshot_profile import snapshot_spec,preexport_proof,PROOF_FILENAME
    from .native_plane_snapshot import HEADER_FILENAME,PAYLOAD_FILENAME
    from .artifact_staging import StageWriter,validate_ticket
    from .worker_identity import boot_id,process_stat
    closed(packet,{"schema_version","job_id","attempt_id","fencing_token","task_spec_sha256",
        "owner","worker_profile_id","runtime_profile_id","admission_evidence_id","expected_prefix",
        "cpu_ids","blas_threads","ram_address_bound_bytes","cpu_seconds","ticket","stage_directory",
        "plan","plan_sha256"})
    require(packet["schema_version"]=="native-plane-snapshot-worker-packet/1"
        and sys.version_info[:3]==(3,12,15) and sys.prefix==packet["expected_prefix"]
        and packet["worker_profile_id"]==WORKER_PROFILE and packet["runtime_profile_id"]==RUNTIME_PROFILE
        and cap==packet["ram_address_bound_bytes"] and cap>=MIN_ADDRESS_BYTES
        and packet["blas_threads"]==1 and type(packet["cpu_seconds"]) is int
        and 1<=packet["cpu_seconds"]<=60,"Exact bounded native plane runtime required.")
    resource.setrlimit(resource.RLIMIT_CPU,(packet["cpu_seconds"],)*2)
    cpus=packet["cpu_ids"]
    require(isinstance(cpus,list) and len(cpus)==1 and type(cpus[0]) is int
            and set(cpus)<=os.sched_getaffinity(0),"Explicit native CPU allocation required.")
    os.sched_setaffinity(0,set(cpus))
    plan=NativePlaneSnapshotPlan.from_dict(packet["plan"])
    require(plan.plan_sha256==packet["plan_sha256"],"Native plane plan hash mismatch.")
    require(plan.observation_plan.to_dict()["plane_limits"]["decoder_cores"]==1,"Explicit single-core native plane route required.")
    ticket=validate_ticket(packet["ticket"])
    require(ticket["spec"]==snapshot_spec(plan) and ticket["job_id"]==packet["job_id"]
            and ticket["attempt_id"]==packet["attempt_id"]
            and ticket["spec"]["task_spec_sha256"]==packet["task_spec_sha256"],
            "Native plane ticket/task binding mismatch.")
    resource.setrlimit(resource.RLIMIT_FSIZE,(ticket["spec"]["byte_limit"]+1048576,)*2)
    actual=process_stat(os.getpid())
    require(packet["owner"]==dict(worker_id=packet["owner"]["worker_id"],pid=os.getpid(),
            start_ticks=actual["start_ticks"],boot_id=boot_id(),uid=os.getuid()),
            "Native plane owned process identity mismatch.")
    stage=Path(packet["stage_directory"])
    require(stage.name==ticket["ticket_id"] and stage.is_dir() and not stage.is_symlink()
            and stage.stat().st_uid==os.getuid() and stage.stat().st_mode&0o077==0,
            "Private allocated native plane stage required.")
    versions={k:importlib.metadata.version(k) for k in ("aicspylibczi","numpy")}
    require(versions=={"aicspylibczi":"3.3.1","numpy":"2.5.3"},"Exact native plane dependency versions required.")
    _,identity=_reader_binding()
    require(identity==plan.observation_plan.to_dict()["reader_identity"],"Native plane reader identity differs from plan.")
    executable_sha=hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()
    require(executable_sha==INTERPRETER_SHA256,"Native plane interpreter digest mismatch.")
    caps=dict(python="3.12.15",prefix=sys.prefix,cpu_ids=sorted(os.sched_getaffinity(0)),
        address_space_limit_bytes=resource.getrlimit(resource.RLIMIT_AS)[0],
        peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024,
        thread_environment={k:os.environ.get(k) for k in
            ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS")},
        scope=CAP_SCOPE,reader_identity=identity,environment_versions=versions,
        interpreter_sha256=executable_sha,decoder_cores=1,
        max_array_bytes=plan.observation_plan.to_dict()["plane_limits"]["max_array_bytes"],
        cpu_time_limit_seconds=packet["cpu_seconds"])
    ack={k:packet[k] for k in ("attempt_id","fencing_token","task_spec_sha256","owner",
        "worker_profile_id","runtime_profile_id","admission_evidence_id")}
    send(dict(kind="STARTED",ack=ack,caps=caps))
    command=read_frame();stopped=[None]
    if command in (dict(command="PAUSE"),dict(command="CANCEL")):
        stopped[0]=command["command"]
    else:require(command==dict(command="RUN"),"Explicit native plane RUN required.")

    def progress(value):
        phase=value["operation_stage"]
        if phase=="NATIVE_PLANE_DECODE":
            # One explicit decode call not completed yet; not a plane/biological success count.
            event=dict(stage_id="native-plane-decode",unit="call",completed=0,total=1)
        else:
            require(phase in {"SOURCE_SHA_BEFORE_NATIVE_PLANE","SOURCE_SHA_AFTER_NATIVE_PLANE"},"Unknown native IO phase.")
            event=dict(stage_id=("source-full-sha256-before-native-plane" if phase=="SOURCE_SHA_BEFORE_NATIVE_PLANE"
                                else "source-full-sha256-after-native-plane"),
                       unit="byte",completed=value["bytes_read"],total=value["total_bytes"])
        send(dict(kind="PROGRESS",**event))
        control=read_frame()
        require(control in (dict(command="CONTINUE"),dict(command="PAUSE"),dict(command="CANCEL")),
                "Explicit native plane boundary control required.")
        if control["command"]!="CONTINUE":stopped[0]=control["command"]

    capture=capture_declared_native_plane(plan,cancel=lambda:stopped[0] is not None,progress=progress)
    if stopped[0] is not None:
        send(dict(kind="FINISHED",outcome="PAUSED" if stopped[0]=="PAUSE" else "CANCELLED"))
        return 0
    if capture.status!="OBSERVED_NATIVE_PLANE_SNAPSHOT":
        send(dict(kind="SOURCE_REJECTED",plan_sha256=plan.plan_sha256,
                  status=capture.status,reason=capture.reason))
        require(read_frame()==dict(command="DISCARD"),"Controller must discard failed native capture.")
        send(dict(kind="FINISHED",outcome="FAILED"));return 2
    result=capture.observation()
    validate_native_plane_success(plan.observation_plan,result)
    snapshot=capture.snapshot
    writer=StageWriter(stage,ticket)
    writer.write(HEADER_FILENAME,[snapshot.header_json.encode()])
    writer.write(PAYLOAD_FILENAME,[snapshot.payload])
    writer.write(PROOF_FILENAME,[preexport_proof(result)])
    manifest=writer.seal()
    send(dict(kind="STAGED",manifest_sha256=manifest,
              peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024))
    require(read_frame()==dict(command="ACCEPTED"),"Controller acceptance required for native plane.")
    send(dict(kind="FINISHED",outcome="SUCCEEDED"));return 0


def run():
    from .contracts import ContractError
    try:return main()
    except MemoryError:
        send(dict(kind="OPERATION_ERROR",error=dict(code="NATIVE_PLANE_SNAPSHOT_MEMORY_BOUND_EXCEEDED",
            category="RUNTIME",message_ru="Native plane превысил memory bound; fallback не выполнялся.",
            retryable=False,affected_unit_ids=[],stage="NATIVE_PLANE_SNAPSHOT_WORKER")));return 70
    except ContractError as error:
        send(dict(kind="OPERATION_ERROR",error=error.to_dict()));return 71
    except OSError:
        send(dict(kind="OPERATION_ERROR",error=dict(code="NATIVE_PLANE_SNAPSHOT_WORKER_IO_ERROR",
            category="RUNTIME",message_ru="Не удалось прочитать native plane или сохранить отчёт.",
            retryable=False,affected_unit_ids=[],stage="NATIVE_PLANE_SNAPSHOT_WORKER")));return 72
