"""One bounded owned document operation; no general/scientific auto dispatcher."""
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import time
import uuid
from .contracts import canonical, closed, integer, require
from .sources import load_profile
from .artifact_profile import source_profile_spec
from .queue_contract import JobSpec
from .resource_contract import ResourceDemand
from .runtime_contract import resource_observation
from .worker_identity import WorkerIdentity

INTERPRETER_SHA256 = "eaaa308032c4aa063df5880c4c293cd458b4629d503fbc2c03ec163d71f7f790"

class DocumentDispatcher:
    def __init__(self, jobs, resources, *, runtime_python, source_root):
        require(jobs.resources is resources and resources.registry is jobs.registry and resources.source_fingerprint == jobs.profile.source_fingerprint,
                "Document queue/resources require the same controller writer and source.")
        self.jobs,self.resources = jobs,resources
        self.root = Path(source_root).resolve()
        self.python = Path(runtime_python)
        self._response_buffers = {}
        self.prefix = Path.home()/".local/share/compass-czi63x/environments/controller-py312-document-v1"
        require(self.python == self.prefix/"bin/python" and self.python.is_file() and
                hashlib.sha256(self.python.read_bytes()).hexdigest() == INTERPRETER_SHA256,
                "Exact qualified controller interpreter required.",code="DOCUMENT_RUNTIME_UNQUALIFIED")
        require((self.root/"src/compass_czi63x/document_worker.py").is_file(), "Document worker source unavailable.")
        require(load_profile(self.root,expected_fingerprint=jobs.profile.source_fingerprint).profile_sha256 == jobs.profile.profile_sha256,
                "Document worker source root does not match pinned queue profile.")

    def _send(self, child, value):
        raw = canonical(value).encode()+b"\n"
        require(len(raw) <= 4*1024*1024, "Document packet byte limit.")
        pending=memoryview(raw)
        while pending:
            written=child.stdin.write(pending)
            require(written is not None and written > 0,"Document input pipe closed.")
            pending=pending[written:]
        child.stdin.flush()

    def _receive(self, child, deadline):
        selector = selectors.DefaultSelector()
        selector.register(child.stdout,selectors.EVENT_READ)
        buffer=self._response_buffers.get(child.pid,b"")
        try:
            while b"\n" not in buffer:
                require(len(buffer)<=16384,"Document response byte limit.",code="DOCUMENT_WORKER_PROTOCOL_ERROR")
                remaining=deadline-time.monotonic()
                require(remaining>0 and selector.select(remaining),"Document worker timeout.",code="DOCUMENT_WORKER_TIMEOUT")
                chunk=os.read(child.stdout.fileno(),4096)
                require(chunk,"Document worker response missing.",code="DOCUMENT_WORKER_PROTOCOL_ERROR")
                buffer+=chunk
            line,rest=buffer.split(b"\n",1)
            require(len(line)<=16384,"Document response byte limit.",code="DOCUMENT_WORKER_PROTOCOL_ERROR")
            self._response_buffers[child.pid]=rest
            value=json.loads(line)
            require(value.get("kind")!="FAILED","Worker memory allocation failed under explicit address bound.",
                    code="DOCUMENT_MEMORY_ALLOCATION_FAILED")
            return value
        finally:
            selector.close()

    def run_one(self, job_id, demand, *, expected_policy_revision, timeout_seconds):
        require(type(timeout_seconds) is int and 0 < timeout_seconds <= 60, "Explicit bounded document timeout required.")
        require(self.jobs.registry.environment_kind=="DOCUMENT_ONLY", "Document operation requires DOCUMENT_ONLY workspace.")
        spec = self.jobs.spec(job_id)
        self.jobs._document_profile(spec)
        expected = source_profile_spec(self.jobs.profile)
        require(spec["task_spec"]["operation"]=="archive-source-profile/1" and
                spec["expected_artifacts"]==[expected] and spec["scope"]=="DOCUMENT_ADMIN" and
                spec["worker_profile_id"]=="source-profile-archive-v1" and
                spec["runtime_profile_id"]=="controller-py312-document-v1",
                "Only the exact pinned source-profile producer is installed.",code="DOCUMENT_OPERATION_UNSUPPORTED")
        request = ResourceDemand.from_dict(demand).to_dict()
        require(all(request[k]==spec[k] for k in ("source_fingerprint","environment_kind","scope","worker_profile_id","runtime_profile_id"))
                and request["job_id"]==job_id and request["task_spec_sha256"]==JobSpec.from_dict(spec).task_spec_sha256
                and request["priority"]=="BATCH" and request["estimate_evidence"]["kind"]=="ENFORCED_DOCUMENT_ADDRESS_BOUND",
                "Document demand must bind this exact task and enforced address ceiling.")
        record=self.jobs.get(job_id)
        require(record["desired_intent"]=="RUN" and record["observed_state"]=="WAITING_RESOURCES",
                "Document job is not claimable; accepted/terminal outputs are not replayed.",
                code="JOB_NOT_CLAIMABLE",status=409)
        if request["resources"]["ram_bytes"] < 128*1024*1024:
            return dict(decision="WAIT",reason="DOCUMENT_ADDRESS_BOUND_BELOW_QUALIFIED_PROFILE",lease=None)
        obs=resource_observation(self.jobs.registry.directory,self.jobs.registry.filesystem)
        decision=self.resources.reserve(request,expected_policy_revision=expected_policy_revision,observation=obs)
        if decision["decision"]!="GRANTED":
            return decision
        lease=decision["lease"]
        child=attempt=None
        deadline=time.monotonic()+timeout_seconds
        try:
            policy=self.resources.read()["data"]["policy"]
            cpus=sorted(os.sched_getaffinity(0))[:policy["limits"]["cpu_tokens"]-policy["interactive_reserve"]["cpu_tokens"]]
            cpus=cpus[:request["resources"]["cpu_tokens"]]
            require(len(cpus)==request["resources"]["cpu_tokens"],"Batch affinity cannot consume UI CPU reserve.")
            env=dict(os.environ)
            env.update({k:str(request["blas_threads"]) for k in
                ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS",
                 "BLIS_NUM_THREADS","VECLIB_MAXIMUM_THREADS")})
            env.update(PYTHONNOUSERSITE="1",PYTHONDONTWRITEBYTECODE="1",OMP_DYNAMIC="FALSE",
                       COMPASS_DOCUMENT_ADDRESS_BOUND_BYTES=str(request["resources"]["ram_bytes"]))
            entry="import sys;sys.path.insert(0,"+repr(str(self.root/"src"))+");from compass_czi63x.document_worker import run;raise SystemExit(run())"
            self.resources.mark_launching(lease["lease_id"])
            child=subprocess.Popen([str(self.python),"-I","-B","-c",entry],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE,cwd=self.root,env=env,close_fds=True,bufsize=0)
            identity=WorkerIdentity.capture_child(child.pid,worker_id="document-"+str(uuid.uuid4()))
            self.resources.bind(lease["lease_id"],identity,child=child)
            attempt=self.jobs.leases.claim(job_id,identity,resource_store=self.resources,
                                          lease_id=lease["lease_id"],child=child)
            payload=canonical(self.jobs.profile.to_dict())
            packet=dict(schema_version="document-worker-packet/1",job_id=job_id,
                attempt_id=attempt["attempt_id"],fencing_token=attempt["fencing_token"],
                task_spec_sha256=attempt["task_spec_sha256"],owner=identity.to_dict(),
                worker_profile_id=spec["worker_profile_id"],runtime_profile_id=spec["runtime_profile_id"],
                admission_evidence_id=attempt["admission_evidence_id"],expected_prefix=str(self.prefix),
                cpu_ids=cpus,blas_threads=request["blas_threads"],ram_address_bound_bytes=request["resources"]["ram_bytes"],
                ticket=attempt["tickets"][0],stage_directory=str(self.jobs.artifacts.root/"staging"/attempt["tickets"][0]["ticket_id"]),
                payload=payload,payload_sha256=hashlib.sha256(payload.encode()).hexdigest())
            self._send(child,packet)
            response=self._receive(child,deadline)
            require(response.get("kind")=="STARTED" and set(response)=={"kind","ack","caps"},"Document START_ACK required.")
            caps=response["caps"]
            closed(caps,{"python","prefix","cpu_ids","address_space_limit_bytes","peak_rss_bytes","thread_environment","scope"})
            closed(caps["thread_environment"],{"OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS"})
            require(caps["scope"]=="DOCUMENT_ONLY_ADDRESS_SPACE_BOUND_NOT_MODEL_CAPACITY" and integer(caps["peak_rss_bytes"]) and caps["prefix"]==str(self.prefix) and caps["python"]=="3.12.15" and caps["cpu_ids"]==cpus
                    and caps["address_space_limit_bytes"]==request["resources"]["ram_bytes"]
                    and caps["peak_rss_bytes"]<=request["resources"]["ram_bytes"]
                    and all(v==str(request["blas_threads"]) for v in caps["thread_environment"].values()),
                    "Actual document runtime/caps do not match admitted bound.",code="DOCUMENT_RUNTIME_CAP_MISMATCH")
            self.jobs.leases.confirm_started(job_id,response["ack"],runtime_caps=caps)
            intent=self.jobs.get(job_id)["desired_intent"]
            self._send(child,dict(command="RUN" if intent=="RUN" else intent))
            response=self._receive(child,deadline)
            manifest=None
            if response.get("kind")=="STAGED":
                require(set(response)=={"kind","manifest_sha256","peak_rss_bytes"}
                        and response["peak_rss_bytes"]<=request["resources"]["ram_bytes"],
                        "Document staged output exceeds enforced memory grant.")
                ticket=attempt["tickets"][0]
                manifest=self.jobs.artifacts.finalize(ticket)
                require(manifest==response["manifest_sha256"],"Staged document manifest mismatch.")
                self.jobs.artifacts.accept(ticket,manifest)
                self._send(child,dict(command="ACCEPTED"))
                response=self._receive(child,deadline)
            require(response.get("kind")=="FINISHED" and set(response)=={"kind","outcome"},
                    "Document terminal outcome missing.")
            child.stdin.close()
            child.wait(timeout=max(.01,deadline-time.monotonic()))
            record=self.jobs.leases.finish(job_id,attempt_id=attempt["attempt_id"],fencing_token=attempt["fencing_token"],
                                          child=child,outcome=response["outcome"])
            return dict(decision="FINISHED",record=record,manifest_sha256=manifest,runtime_caps=caps,
                        terminal=dict(exit_code=child.returncode,actual_process_exited=True),
                        scientific_execution="NOT_RUN")
        except Exception as error:
            if child is not None:
                if child.poll() is None:
                    child.terminate()
                    try:child.wait(timeout=3)
                    except subprocess.TimeoutExpired:child.kill();child.wait(timeout=3)
                if attempt is not None:
                    self.jobs.leases.finish(job_id,attempt_id=attempt["attempt_id"],fencing_token=attempt["fencing_token"],
                        child=child,outcome="FAILED",error_code=getattr(error,"code","DOCUMENT_WORKER_FAILURE"))
            raise
        finally:
            row=self.resources._get(lease["lease_id"])
            if row["state"]=="RESERVED":
                self.resources.cancel_unlaunched(lease["lease_id"])
            elif row["state"]=="BOUND" and child is not None and child.poll() is not None:
                self.resources.release_absent(lease["lease_id"])
            # Unknown launch without captured identity retains its budget, no replay.
            if child is not None:
                self._response_buffers.pop(child.pid,None)
                for stream in (child.stdin,child.stdout,child.stderr):
                    if stream is not None and not stream.closed:stream.close()
