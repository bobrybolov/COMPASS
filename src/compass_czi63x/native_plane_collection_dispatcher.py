"""Separate bounded RAW_NATIVE collection adapter; no numerical/remote dispatcher."""
import hashlib
import os
from pathlib import Path
import subprocess
import time
import uuid
from .contracts import ContractError,canonical,closed,integer,require
from .sources import load_profile
from .document_dispatcher import DocumentDispatcher
from .worker_identity import WorkerIdentity
from .resource_contract import ResourceDemand
from .runtime_contract import resource_observation
from .queue_contract import JobSpec
from .error_contract import ErrorRecord
from .native_plane_collection_profile import plan_from_spec,current_collection_plan
from .native_plane_collection_admission import (runtime_prefix,INTERPRETER_SHA256,LOCK_PATH,
    LOCK_SHA256,MIN_ADDRESS_BYTES,EVIDENCE_KIND,validate_caps)


class NativePlaneCollectionDispatcher(DocumentDispatcher):
    def __init__(self,jobs,resources,*,runtime_python,source_root):
        require(jobs.resources is resources and resources.registry is jobs.registry
                and resources.source_fingerprint==jobs.profile.source_fingerprint,
                "Native queue/resources require one source-bound controller writer.")
        self.jobs,self.resources=jobs,resources
        self.root=Path(source_root).resolve();self.python=Path(runtime_python)
        self.prefix=runtime_prefix();self._response_buffers={}
        require(self.python==self.prefix/"bin/python" and self.python.is_file()
                and hashlib.sha256(self.python.read_bytes()).hexdigest()==INTERPRETER_SHA256
                and hashlib.sha256((self.root/LOCK_PATH).read_bytes()).hexdigest()==LOCK_SHA256,
                "Exact native collection interpreter/lock required.",code="NATIVE_COLLECTION_RUNTIME_UNQUALIFIED")
        require((self.root/"src/compass_czi63x/native_plane_collection_worker.py").is_file(),
                "Native collection worker source unavailable.")
        require(load_profile(self.root,expected_fingerprint=jobs.profile.source_fingerprint).profile_sha256
                ==jobs.profile.profile_sha256,"Native worker source root differs from queue profile.")

    def _receive(self,child,deadline):
        try:
            value=super()._receive(child,deadline)
        except ContractError as error:
            if not error.code.startswith("DOCUMENT_"):raise
            raise ContractError("NATIVE_COLLECTION_"+error.code.removeprefix("DOCUMENT_"),
                                error.message_ru,status=error.status) from error
        if value.get("kind")=="OPERATION_ERROR":
            closed(value,{"kind","error"})
            error=ErrorRecord.from_dict(value["error"]).to_dict()
            raise ContractError(error["code"],error["message_ru"],category=error["category"],
                                stage=error.get("stage"),retryable=False,status=502)
        return value

    def run_one(self,job_id,demand,*,expected_policy_revision,timeout_seconds,on_progress=None):
        require(type(timeout_seconds) is int and 0<timeout_seconds<=60,
                "Explicit bounded native collection timeout required.")
        spec=self.jobs.spec(job_id);plan=plan_from_spec(spec,self.jobs.profile)
        current_collection_plan(self.jobs.registry,self.jobs.profile,plan)
        request=ResourceDemand.from_dict(demand).to_dict()
        require(all(request[k]==spec[k] for k in ("source_fingerprint","environment_kind","scope",
                    "worker_profile_id","runtime_profile_id")) and request["job_id"]==job_id
                and request["task_spec_sha256"]==JobSpec.from_dict(spec).task_spec_sha256
                and request["priority"]=="BATCH" and request["estimate_evidence"]["kind"]==EVIDENCE_KIND
                and request["lease_seconds"]>=timeout_seconds
                and spec["lease_policy"]["expiry_seconds"]>=timeout_seconds,
                "Exact native collection demand and non-expiring operation lease required.")
        record=self.jobs.get(job_id)
        require(record["desired_intent"]=="RUN" and record["observed_state"]=="WAITING_RESOURCES",
                "Native collection job is not claimable; accepted/unknown work is never replayed.",
                code="JOB_NOT_CLAIMABLE",status=409)
        if request["resources"]["ram_bytes"]<MIN_ADDRESS_BYTES:
            return dict(decision="WAIT",reason="NATIVE_COLLECTION_ADDRESS_BOUND_BELOW_PROFILE",lease=None)
        decision=self.resources.reserve(request,expected_policy_revision=expected_policy_revision,
            observation=resource_observation(self.jobs.registry.directory,self.jobs.registry.filesystem))
        if decision["decision"]!="GRANTED":return decision
        lease=decision["lease"];child=attempt=None
        deadline=time.monotonic()+timeout_seconds;started=time.monotonic()
        try:
            policy=self.resources.read()["data"]["policy"]
            cpus=sorted(os.sched_getaffinity(0))[:policy["limits"]["cpu_tokens"]-policy["interactive_reserve"]["cpu_tokens"]]
            cpus=cpus[:request["resources"]["cpu_tokens"]]
            require(len(cpus)==1,"Native collection must preserve the UI CPU reserve.")
            env=dict(os.environ)
            env.update({k:"1" for k in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS",
                        "NUMEXPR_NUM_THREADS","BLIS_NUM_THREADS","VECLIB_MAXIMUM_THREADS")})
            env.update(PYTHONNOUSERSITE="1",PYTHONDONTWRITEBYTECODE="1",OMP_DYNAMIC="FALSE",
                       COMPASS_NATIVE_COLLECTION_ADDRESS_BOUND_BYTES=str(request["resources"]["ram_bytes"]))
            entry="import sys;sys.path.insert(0,"+repr(str(self.root/"src"))+");from compass_czi63x.native_plane_collection_worker import run;raise SystemExit(run())"
            self.resources.mark_launching(lease["lease_id"])
            child=subprocess.Popen([str(self.python),"-I","-B","-c",entry],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                cwd=self.root,env=env,close_fds=True,bufsize=0)
            identity=WorkerIdentity.capture_child(child.pid,worker_id="native-collection-"+str(uuid.uuid4()))
            self.resources.bind(lease["lease_id"],identity,child=child)
            attempt=self.jobs.leases.claim_native_plane_collection(job_id,identity,resource_store=self.resources,
                                                           lease_id=lease["lease_id"],child=child)
            packet=dict(schema_version="native-plane-collection-worker-packet/1",job_id=job_id,
                attempt_id=attempt["attempt_id"],fencing_token=attempt["fencing_token"],
                task_spec_sha256=attempt["task_spec_sha256"],owner=identity.to_dict(),
                worker_profile_id=spec["worker_profile_id"],runtime_profile_id=spec["runtime_profile_id"],
                admission_evidence_id=attempt["admission_evidence_id"],expected_prefix=str(self.prefix),
                cpu_ids=cpus,blas_threads=request["blas_threads"],
                ram_address_bound_bytes=request["resources"]["ram_bytes"],cpu_seconds=timeout_seconds,
                ticket=attempt["tickets"][0],
                stage_directory=str(self.jobs.artifacts.root/"staging"/attempt["tickets"][0]["ticket_id"]),
                plan=plan.to_dict(),plan_sha256=plan.plan_sha256)
            require(len(canonical(packet).encode())<=65536,"Bounded native worker packet required.")
            self._send(child,packet);response=self._receive(child,deadline)
            require(set(response)=={"kind","ack","caps"} and response["kind"]=="STARTED",
                    "Native collection START_ACK required.")
            caps=validate_caps(spec,request,identity.pid,response["caps"])
            self.jobs.leases.confirm_started(job_id,response["ack"],runtime_caps=caps)
            self._send(child,dict(command=self.jobs.get(job_id)["desired_intent"]))
            manifest=diagnostic=None
            staged_peak_rss_bytes=None
            size=plan.source_plan.to_dict()["source_record"]["size_bytes"]
            while True:
                response=self._receive(child,deadline)
                if response.get("kind")!="PROGRESS":break
                closed(response,{"kind","stage_id","unit","completed","total"})
                stage=response["stage_id"]
                if stage=="native-collection-plane-decode":
                    require(response["unit"]=="call" and type(response["completed"]) is int
                            and type(response["total"]) is int
                            and response["total"]==len(plan.sequence.plans())
                            and 0<=response["completed"]<response["total"],
                            "Explicit collection pre-call count required.")
                elif stage=="native-collection-persistence":
                    require(response["unit"]=="byte" and integer(response["completed"])
                            and type(response["total"]) is int
                            and 0<response["total"]<=spec["expected_artifacts"][0]["byte_limit"]
                            and response["completed"]<=response["total"],
                            "Explicit bounded collection persistence progress required.")
                else:
                    require(stage in {"source-full-sha256-before-native-collection","source-full-sha256-after-native-collection"}
                            and response["unit"]=="byte" and integer(response["completed"])
                            and integer(response["total"]) and response["total"]==size
                            and response["completed"]<=size,"Native source hash-stage progress mismatch.")
                if on_progress is not None:on_progress(dict(response))
                progress={k:response[k] for k in ("stage_id","unit","completed","total")}
                control=self.jobs.leases.heartbeat(job_id,attempt_id=attempt["attempt_id"],
                    fencing_token=attempt["fencing_token"],owner=identity.to_dict(),progress=dict(
                    schema_version="job-progress/1",**progress,elapsed_seconds=time.monotonic()-started,
                    eta_seconds=None,cost_model_evidence_id=None))
                self._send(child,dict(command="CONTINUE" if control["desired_intent"]=="RUN" else control["desired_intent"]))
            if response.get("kind")=="SOURCE_REJECTED":
                closed(response,{"kind","plan_sha256","status","reason"})
                require(response["plan_sha256"]==plan.plan_sha256 and response["status"] in
                        {"BLOCKED","STALE","ERROR"},"Invalid native source diagnostic.")
                diagnostic=response
                self._send(child,dict(command="DISCARD"));response=self._receive(child,deadline)
            if response.get("kind")=="STAGED":
                closed(response,{"kind","manifest_sha256","peak_rss_bytes"})
                require(integer(response["peak_rss_bytes"]) and response["peak_rss_bytes"]<=request["resources"]["ram_bytes"],
                        "Native collection staged output exceeded its RAM bound.")
                staged_peak_rss_bytes=response["peak_rss_bytes"]
                ticket=attempt["tickets"][0]
                manifest=self.jobs.artifacts.finalize(ticket)
                require(manifest==response["manifest_sha256"],"Native collection report manifest mismatch.")
                self.jobs.artifacts.accept(ticket,manifest)
                self._send(child,dict(command="ACCEPTED"));response=self._receive(child,deadline)
            require(set(response)=={"kind","outcome"} and response["kind"]=="FINISHED",
                    "Native collection terminal outcome required.")
            child.stdin.close();child.wait(timeout=max(.01,deadline-time.monotonic()))
            record=self.jobs.leases.finish(job_id,attempt_id=attempt["attempt_id"],
                fencing_token=attempt["fencing_token"],child=child,outcome=response["outcome"],
                error_code=diagnostic["reason"] if diagnostic else None)
            return dict(decision="FINISHED",record=record,manifest_sha256=manifest,
                source_diagnostic=diagnostic,runtime_caps=caps,
                staged_peak_rss_bytes=staged_peak_rss_bytes,
                terminal=dict(exit_code=child.returncode,actual_process_exited=True),
                source_registration="NOT_PERFORMED",
                pixel_read=("PERFORMED_RAW_NATIVE_COLLECTION" if record["observed_state"]=="SUCCEEDED"
                            else "NOT_ESTABLISHED_BY_TERMINAL"),scientific_execution="NOT_RUN")
        except BaseException as error:
            if child is not None:
                if child.poll() is None:
                    child.terminate()
                    try:child.wait(timeout=3)
                    except subprocess.TimeoutExpired:child.kill();child.wait(timeout=3)
                if attempt is not None:
                    self.jobs.leases.finish(job_id,attempt_id=attempt["attempt_id"],
                        fencing_token=attempt["fencing_token"],child=child,outcome="FAILED",
                        error_code=getattr(error,"code","NATIVE_COLLECTION_WORKER_FAILURE"))
            raise
        finally:
            row=self.resources._get(lease["lease_id"])
            if row["state"]=="RESERVED":self.resources.cancel_unlaunched(lease["lease_id"])
            elif row["state"]=="BOUND" and child is not None and child.poll() is not None:
                self.resources.release_absent(lease["lease_id"])
            if child is not None:
                self._response_buffers.pop(child.pid,None)
                for stream in (child.stdin,child.stdout,child.stderr):
                    if stream is not None and not stream.closed:stream.close()
