"""One owned bounded cache-copy operation under the T06/T07 controller ledger."""
import os
import subprocess
import time
import uuid

from .contracts import ContractError, canonical, closed, integer, require
from .document_dispatcher import DocumentDispatcher
from .worker_identity import WorkerIdentity
from .resource_contract import ResourceDemand
from .runtime_contract import resource_observation
from .queue_contract import JobSpec
from .input_copy_profile import task_from_spec, current_task, CAP_SCOPE, EVIDENCE_KIND
from .input_copy_admission import MIN_ADDRESS_BYTES


class InputCopyDispatcher(DocumentDispatcher):
    """Exact stdlib copy profile only; no source registration/decoder/science.
    Restart requires explicit queue control and confirmed previous-owner absence.
    """
    def __init__(self, jobs, resources, *, runtime_python, source_root):
        super().__init__(jobs, resources, runtime_python=runtime_python, source_root=source_root)
        require((self.root / "src/compass_czi63x/input_copy_worker.py").is_file(),
                "Input-copy worker implementation unavailable.")

    def _receive(self, child, deadline):
        try:
            return super()._receive(child, deadline)
        except ContractError as error:
            if not error.code.startswith("DOCUMENT_"):
                raise
            raise ContractError("INPUT_COPY_" + error.code.removeprefix("DOCUMENT_"),
                                error.message_ru, status=error.status) from error

    def run_one(self, job_id, demand, *, expected_policy_revision, timeout_seconds, on_progress=None):
        require(type(timeout_seconds) is int and 0 < timeout_seconds <= 90,
                "Explicit bounded input-copy IO timeout required.")
        spec = self.jobs.spec(job_id)
        task = task_from_spec(spec, self.jobs.profile)
        plan = task.plan
        current_task(self.jobs.registry, self.jobs.profile, task)
        request = ResourceDemand.from_dict(demand).to_dict()
        require(all(request[k] == spec[k] for k in
                    ("source_fingerprint", "environment_kind", "scope", "worker_profile_id", "runtime_profile_id"))
                and request["job_id"] == job_id
                and request["task_spec_sha256"] == JobSpec.from_dict(spec).task_spec_sha256
                and request["priority"] == "BATCH" and request["estimate_evidence"]["kind"] == EVIDENCE_KIND
                and request["resources"]["io_slots"] == 1
                and request["resources"]["cpu_tokens"] == 1
                and request["resources"]["vram_bytes"] == 0 and request["blas_threads"] == 1,
                "Exact input-copy IO demand/bounded profile required.")
        record = self.jobs.get(job_id)
        require(record["desired_intent"] == "RUN" and record["observed_state"] == "WAITING_RESOURCES",
                "Input-copy job is not claimable; accepted/unknown work is not replayed.",
                code="JOB_NOT_CLAIMABLE", status=409)
        if request["resources"]["ram_bytes"] < MIN_ADDRESS_BYTES:
            return dict(decision="WAIT", reason="INPUT_COPY_ADDRESS_BOUND_BELOW_PROFILE", lease=None)
        decision = self.resources.reserve(request, expected_policy_revision=expected_policy_revision,
                        observation=resource_observation(self.jobs.registry.directory, self.jobs.registry.filesystem))
        if decision["decision"] != "GRANTED":
            return decision
        lease = decision["lease"]
        child = attempt = None
        deadline = time.monotonic() + timeout_seconds
        started = time.monotonic()
        try:
            policy = self.resources.read()["data"]["policy"]
            cpus = sorted(os.sched_getaffinity(0))[:policy["limits"]["cpu_tokens"] - policy["interactive_reserve"]["cpu_tokens"]]
            cpus = cpus[:request["resources"]["cpu_tokens"]]
            require(len(cpus) == request["resources"]["cpu_tokens"], "Input-copy batch must preserve UI CPU reserve.")
            env = dict(os.environ)
            env.update({k: str(request["blas_threads"]) for k in
                        ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
                         "BLIS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")})
            env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", OMP_DYNAMIC="FALSE",
                       COMPASS_INPUT_COPY_ADDRESS_BOUND_BYTES=str(request["resources"]["ram_bytes"]))
            entry = "import sys;sys.path.insert(0," + repr(str(self.root / "src")) + ");from compass_czi63x.input_copy_worker import run;raise SystemExit(run())"
            self.resources.mark_launching(lease["lease_id"])
            child = subprocess.Popen([str(self.python), "-I", "-B", "-c", entry],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        cwd=self.root, env=env, close_fds=True, bufsize=0)
            identity = WorkerIdentity.capture_child(child.pid, worker_id="input-copy-" + str(uuid.uuid4()))
            self.resources.bind(lease["lease_id"], identity, child=child)
            attempt = self.jobs.leases.claim_input_copy(job_id, identity, resource_store=self.resources,
                                                     lease_id=lease["lease_id"], child=child)
            packet = dict(schema_version="input-copy-worker-packet/1", job_id=job_id,
                attempt_id=attempt["attempt_id"], fencing_token=attempt["fencing_token"],
                task_spec_sha256=attempt["task_spec_sha256"], owner=identity.to_dict(),
                worker_profile_id=spec["worker_profile_id"], runtime_profile_id=spec["runtime_profile_id"],
                admission_evidence_id=attempt["admission_evidence_id"], expected_prefix=str(self.prefix),
                cpu_ids=cpus, blas_threads=request["blas_threads"],
                ram_address_bound_bytes=request["resources"]["ram_bytes"],
                ticket=attempt["tickets"][0],
                stage_directory=str(self.jobs.artifacts.root / "staging" / attempt["tickets"][0]["ticket_id"]),
                task=task.to_dict())
            require(len(canonical(packet).encode()) <= 65536, "Bounded copy worker packet required.")
            self._send(child, packet)
            response = self._receive(child, deadline)
            require(set(response) == {"kind", "ack", "caps"} and response["kind"] == "STARTED",
                    "Input-copy START_ACK required.")
            caps = response["caps"]
            closed(caps, {"python", "prefix", "cpu_ids", "address_space_limit_bytes", "peak_rss_bytes",
                          "thread_environment", "scope", "cpu_time_limit_seconds", "interpreter_sha256"})
            require(caps["scope"] == CAP_SCOPE and caps["cpu_ids"] == cpus
                    and integer(caps["peak_rss_bytes"]) and caps["peak_rss_bytes"] <= request["resources"]["ram_bytes"],
                    "Input-copy runtime scope/caps mismatch.")
            self.jobs.leases.confirm_started(job_id, response["ack"], runtime_caps=caps)
            self._send(child, dict(command=self.jobs.get(job_id)["desired_intent"]))
            manifest = diagnostic = None
            while True:
                response = self._receive(child, deadline)
                if response.get("kind") != "PROGRESS":
                    break
                closed(response, {"kind", "completed", "durable", "total"})
                require(integer(response["completed"]) and integer(response["total"])
                        and response["total"] == plan.to_dict()["source_record"]["identity"]["size_bytes"]
                        and integer(response["durable"]) and response["durable"] <= response["completed"]
                        and response["completed"] <= response["total"],
                        "Input-copy progress identity/size mismatch.")
                if on_progress is not None:
                    on_progress(dict(response))
                control = self.jobs.leases.heartbeat(
                    job_id, attempt_id=attempt["attempt_id"], fencing_token=attempt["fencing_token"],
                    owner=identity.to_dict(), progress=dict(
                        schema_version="job-progress/1", stage_id="input-copy-bytes-step-not-yet-durable", unit="byte",
                        completed=response["completed"], total=response["total"],
                        elapsed_seconds=time.monotonic() - started, eta_seconds=None,
                        cost_model_evidence_id=None))
                self._send(child, dict(command="CONTINUE" if control["desired_intent"] == "RUN"
                                       else control["desired_intent"]))
            if response.get("kind") == "COPY_REJECTED":
                from .contracts import identifier
                closed(response, {"kind", "diagnostic"})
                diagnostic = response["diagnostic"]
                closed(diagnostic, {"plan_sha256", "reason_code", "primitive_status", "capacity", "source_io"})
                require(diagnostic["plan_sha256"] == plan.sha256
                    and identifier(diagnostic["reason_code"]) and len(diagnostic["reason_code"]) <= 128
                    and diagnostic["primitive_status"] in {"ERROR", "BLOCKED_LOCAL_STORAGE_CAPACITY",
                                                         "CANCELLED_PARTIAL"}
                    and diagnostic["source_io"] in {"NOT_RUN", "NOT_ESTABLISHED"}
                    and (diagnostic["capacity"] is None or isinstance(diagnostic["capacity"], dict)),
                    "Invalid failed copy diagnostic.")
                self._send(child, dict(command="DISCARD"))
                response = self._receive(child, deadline)
            if response.get("kind") == "STAGED":
                closed(response, {"kind", "manifest_sha256", "peak_rss_bytes"})
                require(integer(response["peak_rss_bytes"]) and response["peak_rss_bytes"] <= request["resources"]["ram_bytes"],
                        "Input-copy staged output exceeded RAM bound.")
                ticket = attempt["tickets"][0]
                manifest = self.jobs.artifacts.finalize(ticket)
                require(manifest == response["manifest_sha256"], "Input-copy report manifest mismatch.")
                self.jobs.artifacts.accept(ticket, manifest)
                self._send(child, dict(command="ACCEPTED"))
                response = self._receive(child, deadline)
            require(set(response) == {"kind", "outcome"} and response["kind"] == "FINISHED",
                    "Input-copy terminal outcome required.")
            child.stdin.close()
            child.wait(timeout=max(.01, deadline - time.monotonic()))
            error_code = diagnostic["reason_code"] if diagnostic is not None else None
            record = self.jobs.leases.finish(
                job_id, attempt_id=attempt["attempt_id"], fencing_token=attempt["fencing_token"],
                child=child, outcome=response["outcome"], error_code=error_code)
            return dict(decision="FINISHED", record=record, manifest_sha256=manifest,
                        copy_diagnostic=diagnostic, runtime_caps=caps,
                        terminal=dict(exit_code=child.returncode, actual_process_exited=True),
                        czi_decoder="NOT_RUN", source_registration="NOT_PERFORMED", scientific_execution="NOT_RUN",
                        current_original_source_freshness="NOT_INFERRED_FROM_JOB_STATE")
        except BaseException as error:
            if child is not None:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=3)
                if attempt is not None and self.jobs.leases._attempt(job_id,attempt["attempt_id"])[1]["terminal_receipt"] is None:
                    self.jobs.leases.finish(
                        job_id, attempt_id=attempt["attempt_id"], fencing_token=attempt["fencing_token"],
                        child=child, outcome="FAILED", error_code=getattr(error, "code", "INPUT_COPY_INTERRUPTED" if isinstance(error, KeyboardInterrupt) else "INPUT_COPY_WORKER_FAILURE"))
            raise
        finally:
            row = self.resources._get(lease["lease_id"])
            if row["state"] == "RESERVED":
                self.resources.cancel_unlaunched(lease["lease_id"])
            elif row["state"] == "BOUND" and child is not None and child.poll() is not None:
                self.resources.release_absent(lease["lease_id"])
            # Unknown launch keeps its resource reservation, never an automatic replay.
            if child is not None:
                self._response_buffers.pop(child.pid, None)
                for stream in (child.stdin, child.stdout, child.stderr):
                    if stream is not None and not stream.closed:
                        stream.close()
