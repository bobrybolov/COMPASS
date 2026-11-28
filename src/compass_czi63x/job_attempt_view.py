"""Closed recorded attempt read contract; no live process queries, reconcile or dispatch."""
from dataclasses import dataclass
import json
from pathlib import PurePosixPath
from .contracts import canonical,closed,identifier,integer,number,require,snapshot
from .records import environment,sha
from .queue_contract import JobSpec,hash_value,SCOPES
from .job_contract import JobRecord
from .worker_identity import WorkerIdentity

MAX_PAGE=100
MAX_VIEW_BYTES=1024*1024
MODES={
    "SYNTHETIC_FIXTURE_ONLY":None,
    "DOCUMENT_RESOURCE_ADMITTED":"DOCUMENT_ONLY_ADDRESS_SPACE_BOUND_NOT_MODEL_CAPACITY",
    "BYTE_IO_RESOURCE_ADMITTED":"RAW_BYTE_IO_ADDRESS_SPACE_BOUND_NO_CZI_OR_SCIENCE",
    "NATIVE_METADATA_RESOURCE_ADMITTED":"NATIVE_METADATA_INDEX_ADDRESS_BOUND_NO_PIXELS_OR_SCIENCE",
    "NATIVE_PLANE_RESOURCE_ADMITTED":"NATIVE_NONMOSAIC_GRAY16_ONE_PLANE_ADDRESS_BOUND_NO_SCIENCE",
    "NATIVE_PLANE_SNAPSHOT_RESOURCE_ADMITTED":"NATIVE_NONMOSAIC_GRAY16_ONE_PLANE_SNAPSHOT_ADDRESS_BOUND_NO_SCIENCE",
    "NATIVE_PLANE_COLLECTION_RESOURCE_ADMITTED":"NATIVE_NONMOSAIC_GRAY16_EXPLICIT_COLLECTION_ADDRESS_BOUND_NO_SCIENCE",
    "INPUT_COPY_RESOURCE_ADMITTED":"INPUT_CACHE_COPY_ADDRESS_BOUND_NO_CZI_OR_SCIENCE",
}
FLAGS=dict(read_scope="RECORDED_DATABASE_ROWS_ONLY",current_process_presence="NOT_REVALIDATED",
    current_resource_enforcement="NOT_REVALIDATED",source_freshness="NOT_REVALIDATED",
    scientific_qualification="NOT_ESTABLISHED_BY_THIS_VIEW",
    time_basis="RECORDED_CONTROLLER_MONOTONIC_SECONDS_NOT_WALL_CLOCK")
THREAD_KEYS={"OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS"}

def _caps(value,mode,runtime_profile_id):
    common={"python","prefix","cpu_ids","address_space_limit_bytes","peak_rss_bytes","thread_environment","scope"}
    plane=mode in {"NATIVE_PLANE_RESOURCE_ADMITTED","NATIVE_PLANE_SNAPSHOT_RESOURCE_ADMITTED"}
    copy=mode=="INPUT_COPY_RESOURCE_ADMITTED"
    collection=mode=="NATIVE_PLANE_COLLECTION_RESOURCE_ADMITTED"
    native=mode in {"NATIVE_METADATA_RESOURCE_ADMITTED","NATIVE_PLANE_RESOURCE_ADMITTED","NATIVE_PLANE_SNAPSHOT_RESOURCE_ADMITTED","NATIVE_PLANE_COLLECTION_RESOURCE_ADMITTED"}
    closed(value,common|({"reader_identity","environment_versions","interpreter_sha256"} if native else set())
           |({"decoder_cores","max_array_bytes","cpu_time_limit_seconds"} if plane else set())
           |({"decoder_cores","max_plane_array_bytes","declared_plane_count","max_staged_bytes",
               "cpu_time_limit_seconds"} if collection else set())
           |({"cpu_time_limit_seconds","interpreter_sha256"} if copy else set()))
    require(mode in MODES and MODES[mode] is not None and value["scope"]==MODES[mode],
            "Recorded runtime scope does not match admission mode.")
    prefix=value["prefix"]
    require(value["python"]=="3.12.15" and isinstance(prefix,str) and prefix.startswith("/")
            and ".." not in PurePosixPath(prefix).parts and PurePosixPath(prefix).name==runtime_profile_id,
            "Recorded qualified runtime/profile binding required.")
    cpus=value["cpu_ids"];memory=value["address_space_limit_bytes"];rss=value["peak_rss_bytes"]
    require(isinstance(cpus,list) and cpus and all(integer(x) for x in cpus)
            and cpus==sorted(set(cpus)) and integer(memory) and memory>0
            and integer(rss) and rss<=memory,"Recorded limits/RSS are invalid.")
    closed(value["thread_environment"],THREAD_KEYS)
    threads=list(value["thread_environment"].values())
    require(all(isinstance(v,str) and v.isascii() and v.isdecimal() and len(v)<=4 and 1<=int(v)<=1024 for v in threads)
            and len(set(threads))==1,"Recorded thread bounds required.")
    if native:
        from .native_metadata_contract import validate_reader_identity
        from .native_metadata_admission import INTERPRETER_SHA256,MIN_ADDRESS_BYTES,RUNTIME_PROFILE
        validate_reader_identity(value["reader_identity"])
        require(value["environment_versions"]=={"aicspylibczi":"3.3.1","numpy":"2.5.3"}
                and value["interpreter_sha256"]==INTERPRETER_SHA256 and runtime_profile_id==RUNTIME_PROFILE
                and len(cpus)==1 and memory>=MIN_ADDRESS_BYTES and threads==["1"]*4,
                "Recorded native runtime identity/caps invalid.")
    if plane:
        require(type(value["decoder_cores"]) is int and value["decoder_cores"] == 1
                and type(value["max_array_bytes"]) is int and 1 <= value["max_array_bytes"] <= 67108864
                and type(value["cpu_time_limit_seconds"]) is int and 1 <= value["cpu_time_limit_seconds"] <= 60,
                "Recorded native plane decoder/output/CPU bounds invalid.")
    if collection:
        require(type(value["decoder_cores"]) is int and value["decoder_cores"] == 1
                and type(value["max_plane_array_bytes"]) is int and 1 <= value["max_plane_array_bytes"] <= 67108864
                and type(value["declared_plane_count"]) is int and 1 <= value["declared_plane_count"] <= 256
                and type(value["max_staged_bytes"]) is int and 1 <= value["max_staged_bytes"] < 2**63
                and type(value["cpu_time_limit_seconds"]) is int and 1 <= value["cpu_time_limit_seconds"] <= 60,
                "Recorded native collection member/output/CPU bounds invalid.")
    if copy:
        from .document_dispatcher import INTERPRETER_SHA256
        from .input_copy_profile import RUNTIME_PROFILE
        require(runtime_profile_id==RUNTIME_PROFILE
            and value["interpreter_sha256"]==INTERPRETER_SHA256
            and len(cpus)==1 and memory>=128*1024*1024 and threads==["1"]*4
            and type(value["cpu_time_limit_seconds"]) is int
            and 1<=value["cpu_time_limit_seconds"]<=60,
            "Recorded input-copy runtime/CPU bounds invalid.")
    return value

def _row(value,context):
    keys={"schema_version","attempt_id","fencing_token","owner","state","started_confirmed",
          "controller_boot_id","last_heartbeat","lease_expiry","admission_mode","admission_evidence_id",
          "resource_lease_id","runtime_caps_status","runtime_caps","terminal_receipt","error_code",
          "recovery_output_acceptance"}
    closed(value,keys)
    require(value["schema_version"]=="recorded-job-attempt/1" and identifier(value["attempt_id"])
            and integer(value["fencing_token"]) and value["fencing_token"]>0,"Recorded attempt identity required.")
    owner=WorkerIdentity.from_dict(value["owner"]).to_dict()
    require(value["controller_boot_id"]==owner["boot_id"]
            and isinstance(value["state"],str) and value["state"] in
            {"STARTING","RUNNING","CHECKPOINTING","RECOVERING","EXITED","START_FAILED","LOST"}
            and type(value["started_confirmed"]) is bool and type(value["recovery_output_acceptance"]) is bool,
            "Recorded attempt state/boot invalid.")
    require(all(number(value[k]) and value[k]>=0 for k in ("last_heartbeat","lease_expiry"))
            and value["lease_expiry"]>=value["last_heartbeat"],"Recorded monotonic lease values required.")
    mode=value["admission_mode"]
    require(isinstance(mode,str) and mode in MODES and identifier(value["admission_evidence_id"])
            and (value["error_code"] is None or identifier(value["error_code"])),"Recorded admission binding required.")
    if mode=="SYNTHETIC_FIXTURE_ONLY":
        require(context["environment_kind"]=="SYNTHETIC" and value["resource_lease_id"] is None
                and value["admission_evidence_id"].startswith("SYNTHETIC-") and value["runtime_caps"] is None,
                "Synthetic fixture does not confer actual runtime caps.")
    else:
        expected={"DOCUMENT_RESOURCE_ADMITTED":"DOCUMENT_ADMIN","BYTE_IO_RESOURCE_ADMITTED":"SOURCE_BYTE_IO",
                  "NATIVE_METADATA_RESOURCE_ADMITTED":"NATIVE_METADATA_IO",
                  "NATIVE_PLANE_RESOURCE_ADMITTED":"NATIVE_PLANE_IO",
                  "NATIVE_PLANE_SNAPSHOT_RESOURCE_ADMITTED":"NATIVE_PLANE_IO",
                  "NATIVE_PLANE_COLLECTION_RESOURCE_ADMITTED":"NATIVE_PLANE_COLLECTION_IO",
                  "INPUT_COPY_RESOURCE_ADMITTED":"INPUT_CACHE_COPY_IO"}[mode]
        require(context["scope"]==expected and identifier(value["resource_lease_id"])
                and value["admission_evidence_id"]=="resource-"+value["resource_lease_id"],
                "Recorded resource lease/scope differs from job.")
    caps=value["runtime_caps"]
    require(value["runtime_caps_status"]==("NOT_PROVIDED" if caps is None else "RECORDED_AT_START_CONFIRMATION"),
            "Runtime cap observation stage must stay explicit.")
    if caps is not None:
        require(value["started_confirmed"],"Unconfirmed start cannot claim confirmed runtime caps.")
        _caps(caps,mode,context["runtime_profile_id"])
    elif mode!="SYNTHETIC_FIXTURE_ONLY":
        require(not value["started_confirmed"],"Confirmed resource-admitted attempt must preserve its recorded caps.")
    terminal=value["terminal_receipt"]
    if terminal is None:
        require(value["state"]!="EXITED","EXITED attempt needs original owned terminal receipt.")
    else:
        closed(terminal,{"owner","exit_code","actual_process_exited","reported_outcome","evidence_kind"})
        require(value["state"]=="EXITED" and terminal["owner"]==owner and type(terminal["exit_code"]) is int
                and terminal["actual_process_exited"] is True and terminal["evidence_kind"]=="OWNED_POPEN_TERMINAL"
                and isinstance(terminal["reported_outcome"],str)
                and terminal["reported_outcome"] in {"SUCCEEDED","FAILED","PAUSED","CANCELLED"},
                "Original owned terminal identity required; missing exit is never PASS.")

@dataclass(frozen=True)
class RecordedAttemptPage:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        context={"namespace_id","source_fingerprint","environment_kind","job_id","task_spec_sha256",
                 "scope","worker_profile_id","runtime_profile_id"}
        closed(value,context|set(FLAGS)|{"schema_version","current_attempt_id","after_fence","limit",
                                      "attempts","has_more","next_after_fence"})
        require(value["schema_version"]=="recorded-job-attempt-page/1" and all(value[k]==v for k,v in FLAGS.items())
                and all(identifier(value[k]) for k in ("namespace_id","job_id","worker_profile_id","runtime_profile_id"))
                and sha(value["source_fingerprint"]) and sha(value["task_spec_sha256"])
                and environment(value["environment_kind"]) and isinstance(value["scope"],str)
                and value["scope"] in SCOPES,
                "Closed recorded attempt context required.")
        require(value["current_attempt_id"] is None or identifier(value["current_attempt_id"]),
                "Recorded current attempt ID required.")
        validate_cursor(value["after_fence"],value["limit"])
        rows=value["attempts"]
        require(isinstance(rows,list) and len(rows)<=value["limit"] and type(value["has_more"]) is bool,
                "Bounded recorded attempt page required.")
        last=value["after_fence"];seen=set()
        for row in rows:
            _row(row,value)
            require(row["fencing_token"]>last and row["attempt_id"] not in seen,"Attempt order/identity is ambiguous.")
            last=row["fencing_token"];seen.add(row["attempt_id"])
        require((value["next_after_fence"] is None or type(value["next_after_fence"]) is int)
                and value["next_after_fence"]==(last if value["has_more"] else None)
                and (not value["has_more"] or len(rows)==value["limit"]),
                "Next page cursor must refer only to the exact returned page.")
        body=canonical(value)
        require(len(body.encode())<=MAX_VIEW_BYTES,"Recorded attempt response capacity exceeded; no truncation.",
                code="JOB_ATTEMPT_VIEW_LIMIT",status=413)
        return cls(body)

    def to_dict(self):return json.loads(self.data_json)

    def require_spec(self,spec):
        spec=JobSpec.from_dict(spec).to_dict();data=self.to_dict()
        expected={k:spec[k] for k in ("namespace_id","source_fingerprint","environment_kind","scope","worker_profile_id","runtime_profile_id")}
        expected.update(job_id=spec["id"],task_spec_sha256=hash_value(spec["task_spec"]))
        require(all(data[k]==v for k,v in expected.items()),"Recorded attempts differ from original immutable job spec.",
                code="JOB_ATTEMPT_CONTEXT_MISMATCH")
        if spec["scope"]=="NATIVE_METADATA_IO":
            from .native_metadata_profile import plan_from_spec
            from types import SimpleNamespace
            plan=plan_from_spec(spec,SimpleNamespace(project_id=spec["namespace_id"],source_fingerprint=spec["source_fingerprint"]))
            for row in data["attempts"]:
                if row["runtime_caps"] is not None:
                    require(row["runtime_caps"]["reader_identity"]==plan.to_dict()["reader_identity"],
                            "Recorded reader differs from immutable native plan.",code="JOB_ATTEMPT_CONTEXT_MISMATCH")
        if spec["scope"]=="NATIVE_PLANE_IO":
            from types import SimpleNamespace
            profile=SimpleNamespace(project_id=spec["namespace_id"],
                                    source_fingerprint=spec["source_fingerprint"])
            if spec["task_spec"]["operation"]=="capture-declared-source-native-plane/1":
                from .native_plane_snapshot_profile import plan_from_spec
                plan=plan_from_spec(spec,profile).observation_plan
                expected_mode="NATIVE_PLANE_SNAPSHOT_RESOURCE_ADMITTED"
            else:
                from .native_plane_profile import plan_from_spec
                plan=plan_from_spec(spec,profile)
                expected_mode="NATIVE_PLANE_RESOURCE_ADMITTED"
            for row in data["attempts"]:
                require(row["admission_mode"] in {expected_mode,"SYNTHETIC_FIXTURE_ONLY"},
                        "Recorded native-plane admission differs from immutable operation.",
                        code="JOB_ATTEMPT_CONTEXT_MISMATCH")
                caps=row["runtime_caps"]
                if caps is not None:
                    require(caps["reader_identity"]==plan.to_dict()["reader_identity"]
                            and caps["max_array_bytes"]==plan.to_dict()["plane_limits"]["max_array_bytes"]
                            and caps["cpu_time_limit_seconds"]<=spec["lease_policy"]["expiry_seconds"],
                            "Recorded plane caps differ from immutable job/plan.",
                            code="JOB_ATTEMPT_CONTEXT_MISMATCH")
        if spec["scope"]=="NATIVE_PLANE_COLLECTION_IO":
            from .native_plane_collection_profile import plan_from_spec
            from types import SimpleNamespace
            plan=plan_from_spec(spec,SimpleNamespace(project_id=spec["namespace_id"],
                source_fingerprint=spec["source_fingerprint"]))
            originals=plan.sequence.plans()
            for row in data["attempts"]:
                require(row["admission_mode"] in {"NATIVE_PLANE_COLLECTION_RESOURCE_ADMITTED","SYNTHETIC_FIXTURE_ONLY"},
                        "Recorded collection admission differs from immutable operation.",
                        code="JOB_ATTEMPT_CONTEXT_MISMATCH")
                caps=row["runtime_caps"]
                if caps is not None:
                    require(caps["reader_identity"]==originals[0].to_dict()["reader_identity"]
                            and caps["declared_plane_count"]==len(originals)
                            and caps["max_plane_array_bytes"]==max(p.to_dict()["plane_limits"]["max_array_bytes"] for p in originals)
                            and caps["max_staged_bytes"]==plan.to_dict()["max_staged_bytes"]
                            and caps["cpu_time_limit_seconds"]<=spec["lease_policy"]["expiry_seconds"],
                            "Recorded collection caps differ from immutable job/plan.",
                            code="JOB_ATTEMPT_CONTEXT_MISMATCH")
        copy_operation=spec["task_spec"]["operation"]=="copy-declared-source-to-input-cache/1"
        if copy_operation or any(r["admission_mode"]=="INPUT_COPY_RESOURCE_ADMITTED" for r in data["attempts"]):
            from .input_copy_profile import task_from_spec
            from types import SimpleNamespace
            task=task_from_spec(spec,SimpleNamespace(project_id=spec["namespace_id"],
                source_fingerprint=spec["source_fingerprint"]))
            for row in data["attempts"]:
                require(row["admission_mode"] in {"INPUT_COPY_RESOURCE_ADMITTED","SYNTHETIC_FIXTURE_ONLY"},
                    "Recorded copy admission differs from immutable task.",code="JOB_ATTEMPT_CONTEXT_MISMATCH")
                if row["runtime_caps"] is not None:
                    require(row["runtime_caps"]["cpu_time_limit_seconds"]==task.to_dict()["cpu_time_limit_seconds"],
                        "Recorded copy CPU limit differs from immutable task.",code="JOB_ATTEMPT_CONTEXT_MISMATCH")
        return self

    def require_context(self,*,namespace_id,source_fingerprint,environment_kind,job_id,task_spec_sha256):
        data=self.to_dict()
        expected=dict(namespace_id=namespace_id,source_fingerprint=source_fingerprint,environment_kind=environment_kind,
                      job_id=job_id,task_spec_sha256=task_spec_sha256)
        require(all(data[k]==v for k,v in expected.items()),
                "Recorded attempt response context changed.",code="JOB_ATTEMPT_CONTEXT_MISMATCH")
        return self

def validate_cursor(after_fence,limit):
    require(integer(after_fence) and after_fence<=2**63-1 and type(limit) is int and 1<=limit<=MAX_PAGE,
            "Explicit bounded after_fence and limit required.",code="JOB_ATTEMPT_CURSOR_INVALID")

def read_recorded_attempt_page(jobs,job_id,*,after_fence,limit):
    validate_cursor(after_fence,limit)
    spec=JobSpec.from_dict(jobs.spec(job_id)).to_dict()
    record=JobRecord.from_dict(jobs.get(job_id)).to_dict()
    require(spec["id"]==record["id"]==job_id and hash_value(spec["task_spec"])==record["task_spec_sha256"],
            "Job/spec binding mismatch.")
    query=jobs.db.execute("SELECT fencing_token,body FROM application_attempts WHERE job_id=? AND fencing_token>? ORDER BY fencing_token LIMIT ?",
                          (job_id,after_fence,limit+1)).fetchall()
    rows=[]
    for fence,body in query[:limit]:
        raw=json.loads(body)
        require(raw["schema_version"]=="job-attempt/1" and raw["job_id"]==job_id
                and raw["task_spec_sha256"]==record["task_spec_sha256"] and raw["fencing_token"]==fence,
                "Recorded attempt row does not bind its job/task/fence.")
        row={k:raw[k] for k in ("attempt_id","fencing_token","owner","state","started_confirmed",
               "last_heartbeat","lease_expiry","admission_mode","admission_evidence_id","resource_lease_id",
               "terminal_receipt","error_code","recovery_output_acceptance")}
        caps=raw.get("runtime_caps")
        if caps is not None and raw["admission_mode"]=="NATIVE_METADATA_RESOURCE_ADMITTED":
            from .native_metadata_profile import plan_from_spec
            from types import SimpleNamespace
            plan=plan_from_spec(spec,SimpleNamespace(project_id=spec["namespace_id"],source_fingerprint=spec["source_fingerprint"]))
            require(caps["reader_identity"]==plan.to_dict()["reader_identity"],"Recorded reader differs from frozen native plan.")
        row.update(schema_version="recorded-job-attempt/1",controller_boot_id=raw["boot_id"],runtime_caps=caps,
                   runtime_caps_status="NOT_PROVIDED" if caps is None else "RECORDED_AT_START_CONFIRMATION")
        rows.append(row)
    data={k:spec[k] for k in ("namespace_id","source_fingerprint","environment_kind","scope","worker_profile_id","runtime_profile_id")}
    data.update(FLAGS,schema_version="recorded-job-attempt-page/1",job_id=job_id,
        task_spec_sha256=record["task_spec_sha256"],current_attempt_id=record["attempt_id"],
        after_fence=after_fence,limit=limit,attempts=rows,has_more=len(query)>limit,
        next_after_fence=rows[-1]["fencing_token"] if len(query)>limit else None)
    page=RecordedAttemptPage.from_dict(data).require_spec(spec).to_dict()
    return snapshot("job-attempts/"+job_id,hash_value(page),record["environment_kind"],page)
