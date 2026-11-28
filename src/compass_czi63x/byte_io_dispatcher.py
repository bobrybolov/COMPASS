"""One bounded foreground T09 byte IO operation under the existing T06/T07 ledger."""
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
from .byte_io_profile import plan_from_spec, current_plan, CAP_SCOPE, EVIDENCE_KIND


class ByteIODispatcher(DocumentDispatcher):
    """Reuses the qualified stdlib interpreter binding and bounded IPC transport.

    This is not a general dispatcher. Exact byte profile and current registered
    input binding are checked before spawn, claim and artifact acceptance.
    """
    def __init__(self, jobs, resources, *, runtime_python, source_root):
        super().__init__(jobs, resources, runtime_python=runtime_python, source_root=source_root)
        require((self.root / "src/compass_czi63x/byte_io_worker.py").is_file(),
                "Byte worker implementation unavailable.")

    def _receive(self, child, deadline):
        try:
            return super()._receive(child, deadline)
        except ContractError as error:
            if not error.code.startswith("DOCUMENT_"):
                raise
            raise ContractError("BYTE_IO_" + error.code.removeprefix("DOCUMENT_"),
                                error.message_ru, status=error.status) from error

    def run_one(self, job_id, demand, *, expected_policy_revision, timeout_seconds, on_progress=None):
        require(type(timeout_seconds) is int and 0 < timeout_seconds <= 60,
                "Explicit bounded byte IO timeout required.")
        spec = self.jobs.spec(job_id)
        plan = plan_from_spec(spec, self.jobs.profile)
        current_plan(self.jobs.registry, self.jobs.profile, plan)
        request = ResourceDemand.from_dict(demand).to_dict()
        require(all(request[k] == spec[k] for k in
                    ("source_fingerprint", "environment_kind", "scope", "worker_profile_id", "runtime_profile_id"))
                and request["job_id"] == job_id
                and request["task_spec_sha256"] == JobSpec.from_dict(spec).task_spec_sha256
                and request["priority"] == "BATCH" and request["estimate_evidence"]["kind"] == EVIDENCE_KIND
                and request["resources"]["io_slots"] > 0,
                "Exact byte IO demand/bounded profile required.")
        record = self.jobs.get(job_id)
        require(record["desired_intent"] == "RUN" and record["observed_state"] == "WAITING_RESOURCES",
                "Byte job is not claimable; accepted/unknown work is not replayed.",
                code="JOB_NOT_CLAIMABLE", status=409)
        if request["resources"]["ram_bytes"] < 128 * 1024 * 1024:
            return dict(decision="WAIT", reason="BYTE_IO_ADDRESS_BOUND_BELOW_PROFILE", lease=None)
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
            require(len(cpus) == request["resources"]["cpu_tokens"], "Byte batch must preserve UI CPU reserve.")
            env = dict(os.environ)
            env.update({k: str(request["blas_threads"]) for k in
                        ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
                         "BLIS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")})
            env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", OMP_DYNAMIC="FALSE",
                       COMPASS_BYTE_IO_ADDRESS_BOUND_BYTES=str(request["resources"]["ram_bytes"]))
            entry = "import sys;sys.path.insert(0," + repr(str(self.root / "src")) + ");from compass_czi63x.byte_io_worker import run;raise SystemExit(run())"
            self.resources.mark_launching(lease["lease_id"])
            child = subprocess.Popen([str(self.python), "-I", "-B", "-c", entry],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        cwd=self.root, env=env, close_fds=True, bufsize=0)
            identity = WorkerIdentity.capture_child(child.pid, worker_id="byte-io-" + str(uuid.uuid4()))
            self.resources.bind(lease["lease_id"], identity, child=child)
            attempt = self.jobs.leases.claim_byte_io(job_id, identity, resource_store=self.resources,
                                                     lease_id=lease["lease_id"], child=child)
            packet = dict(schema_version="byte-io-worker-packet/1", job_id=job_id,
                attempt_id=attempt["attempt_id"], fencing_token=attempt["fencing_token"],
                task_spec_sha256=attempt["task_spec_sha256"], owner=identity.to_dict(),
                worker_profile_id=spec["worker_profile_id"], runtime_profile_id=spec["runtime_profile_id"],
                admission_evidence_id=attempt["admission_evidence_id"], expected_prefix=str(self.prefix),
                cpu_ids=cpus, blas_threads=request["blas_threads"],
                ram_address_bound_bytes=request["resources"]["ram_bytes"],
                ticket=attempt["tickets"][0],
                stage_directory=str(self.jobs.artifacts.root / "staging" / attempt["tickets"][0]["ticket_id"]),
                plan=plan.to_dict(), plan_sha256=plan.plan_sha256)
            require(len(canonical(packet).encode()) <= 65536, "Bounded byte worker packet required.")
            self._send(child, packet)
            response = self._receive(child, deadline)
            require(set(response) == {"kind", "ack", "caps"} and response["kind"] == "STARTED",
                    "Byte START_ACK required.")
            caps = response["caps"]
            closed(caps, {"python", "prefix", "cpu_ids", "address_space_limit_bytes", "peak_rss_bytes", "thread_environment", "scope"})
            require(caps["scope"] == CAP_SCOPE and caps["cpu_ids"] == cpus
                    and integer(caps["peak_rss_bytes"]) and caps["peak_rss_bytes"] <= request["resources"]["ram_bytes"],
                    "Byte runtime scope/caps mismatch.")
            self.jobs.leases.confirm_started(job_id, response["ack"], runtime_caps=caps)
            self._send(child, dict(command=self.jobs.get(job_id)["desired_intent"]))
            manifest = diagnostic = None
            while True:
                response = self._receive(child, deadline)
                if response.get("kind") != "PROGRESS":
                    break
                closed(response, {"kind", "completed", "total"})
                require(integer(response["completed"]) and integer(response["total"])
                        and response["total"] == plan.to_dict()["source_record"]["size_bytes"]
                        and response["completed"] <= response["total"],
                        "Byte progress identity/size mismatch.")
                if on_progress is not None:
                    on_progress(dict(response))
                control = self.jobs.leases.heartbeat(
                    job_id, attempt_id=attempt["attempt_id"], fencing_token=attempt["fencing_token"],
                    owner=identity.to_dict(), progress=dict(
                        schema_version="job-progress/1", stage_id="source-full-sha256", unit="byte",
                        completed=response["completed"], total=response["total"],
                        elapsed_seconds=time.monotonic() - started, eta_seconds=None,
                        cost_model_evidence_id=None))
                self._send(child, dict(command="CONTINUE" if control["desired_intent"] == "RUN"
                                       else control["desired_intent"]))
            if response.get("kind") == "SOURCE_REJECTED":
                closed(response, {"kind", "result"})
                diagnostic = response["result"]
                require(isinstance(diagnostic, dict) and diagnostic.get("plan_sha256") == plan.plan_sha256
                        and diagnostic.get("status") in {"BLOCKED", "STALE", "ERROR"},
                        "Invalid failed source diagnostic.")
                self._send(child, dict(command="DISCARD"))
                response = self._receive(child, deadline)
            if response.get("kind") == "STAGED":
                closed(response, {"kind", "manifest_sha256", "peak_rss_bytes"})
                require(integer(response["peak_rss_bytes"]) and response["peak_rss_bytes"] <= request["resources"]["ram_bytes"],
                        "Byte staged output exceeded RAM bound.")
                ticket = attempt["tickets"][0]
                manifest = self.jobs.artifacts.finalize(ticket)
                require(manifest == response["manifest_sha256"], "Byte report manifest mismatch.")
                self.jobs.artifacts.accept(ticket, manifest)
                self._send(child, dict(command="ACCEPTED"))
                response = self._receive(child, deadline)
            require(set(response) == {"kind", "outcome"} and response["kind"] == "FINISHED",
                    "Byte terminal outcome required.")
            child.stdin.close()
            child.wait(timeout=max(.01, deadline - time.monotonic()))
            error_code = "BYTE_SOURCE_NOT_VERIFIED" if diagnostic is not None else None
            record = self.jobs.leases.finish(
                job_id, attempt_id=attempt["attempt_id"], fencing_token=attempt["fencing_token"],
                child=child, outcome=response["outcome"], error_code=error_code)
            return dict(decision="FINISHED", record=record, manifest_sha256=manifest,
                        source_diagnostic=diagnostic, runtime_caps=caps,
                        terminal=dict(exit_code=child.returncode, actual_process_exited=True),
                        czi_decoder="NOT_RUN", source_registration="NOT_PERFORMED", scientific_execution="NOT_RUN")
        except BaseException as error:
            if child is not None:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=3)
                if attempt is not None:
                    self.jobs.leases.finish(
                        job_id, attempt_id=attempt["attempt_id"], fencing_token=attempt["fencing_token"],
                        child=child, outcome="FAILED", error_code=getattr(error, "code", "BYTE_IO_INTERRUPTED" if isinstance(error, KeyboardInterrupt) else "BYTE_IO_WORKER_FAILURE"))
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
