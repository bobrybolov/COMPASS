"""Headless exact cache-copy entry, existing project + explicit resource policy only."""
from pathlib import Path
import uuid

from .contracts import ContractError, require
from .sources import load_profile, parse_json
from .registry import RegistryStore
from .artifact_store import ArtifactStore
from .artifact_staging import read_regular
from .artifact_profile import profile_validators
from .resource_store import ResourceStore
from .resource_contract import ResourcePolicy, ResourceDemand
from .runtime_contract import resource_observation
from .job_store import JobStore
from .queue_contract import JobSpec
from .input_copy_contract import InputCacheCopyPlan
from .input_copy_profile import (
    SCOPE, WORKER_PROFILE, RUNTIME_PROFILE, EVIDENCE_KIND, input_copy_report_validators,
    InputCopyTask, current_task)
from .input_copy_job import input_copy_job_spec
from .input_copy_dispatcher import InputCopyDispatcher


def run_registered_input_copy(*, root, workspace, expected_fingerprint, environment_kind, plan,
        expected_registry_revision, resume, request_generation, cpu_time_limit_seconds,
        heartbeat_seconds, lease_expiry_seconds, max_attempts, policy_path, runtime_python,
        job_id, request_id, ram_address_bound_bytes, timeout_seconds, on_progress=None):
    """Caller must own registered foreground admission; this is not a detached scheduler."""
    require(environment_kind in {"REAL","SYNTHETIC"}, "Explicit copy data environment required.")
    workspace=Path(workspace)
    require(workspace.is_dir() and (workspace/"registry.sqlite3").is_file(),
        "Existing registered project workspace required; no implicit registration.",
        code="REGISTERED_SOURCE_WORKSPACE_REQUIRED")
    plan=InputCacheCopyPlan.from_dict(plan.to_dict())
    require(plan.to_dict()["environment_kind"]==environment_kind,
        "Copy plan and controller environments differ.",code="INPUT_COPY_CONTEXT_MISMATCH",status=409)
    profile=load_profile(Path(root),expected_fingerprint=expected_fingerprint)
    policy=ResourcePolicy.from_dict(parse_json(read_regular(Path(policy_path),limit=65536),"resource-policy"))
    require(policy.to_dict()["source_fingerprint"]==profile.source_fingerprint
        and SCOPE in policy.to_dict()["allowed_scopes"], "Explicit input-copy policy required.")
    with RegistryStore(workspace,environment_kind=environment_kind) as registry:
        require(registry.read()["revision"]==expected_registry_revision,
            "Copy registry revision changed.",code="STALE_INPUT_COPY_TASK",status=409)
        spec=input_copy_job_spec(profile,plan,job_id,
            expected_registry_revision=expected_registry_revision,resume=resume,
            request_generation=request_generation,cpu_time_limit_seconds=cpu_time_limit_seconds,
            heartbeat_seconds=heartbeat_seconds,lease_expiry_seconds=lease_expiry_seconds,
            max_attempts=max_attempts)
        current_task(registry,profile,InputCopyTask.from_dict(spec["task_spec"]))
        require(type(timeout_seconds) is int and 0<timeout_seconds<=90,
            "Explicit bounded copy timeout required.")
        demand=dict(schema_version="resource-demand/1",request_id=request_id,job_id=job_id,
            task_spec_sha256=JobSpec.from_dict(spec).task_spec_sha256,
            source_fingerprint=profile.source_fingerprint,environment_kind=environment_kind,scope=SCOPE,
            worker_profile_id=WORKER_PROFILE,runtime_profile_id=RUNTIME_PROFILE,priority="BATCH",
            resources=dict(cpu_tokens=1,ram_bytes=ram_address_bound_bytes,vram_bytes=0,io_slots=1),
            blas_threads=1,estimate_evidence=dict(kind=EVIDENCE_KIND,id="input-copy-caps-"+plan.sha256),
            lease_seconds=lease_expiry_seconds)
        ResourceDemand.from_dict(demand)
        artifacts=ArtifactStore(registry,validators=profile_validators(profile)|
            input_copy_report_validators(registry,profile))
        resources=ResourceStore(registry,source_fingerprint=profile.source_fingerprint)
        jobs=JobStore(registry,artifacts,profile=profile,resources=resources)
        resources.reconcile()
        jobs.leases.reconcile()
        current=resources.read()
        if current["data"]["policy_revision"] is None:
            resources.execute("policy",dict(command_id=str(uuid.uuid4()),
                expected_revision=current["revision"],environment_kind=environment_kind,
                payload=dict(policy=policy.to_dict())),
                observation=resource_observation(registry.directory,registry.filesystem))
        else:
            require(current["data"]["policy_revision"]==policy.revision,
                "Installed policy differs; explicit policy command required.",
                code="RESOURCE_POLICY_REVISION_MISMATCH",status=409)
        try:
            existing=jobs.spec(job_id)
        except ContractError as error:
            if error.code!="JOB_NOT_FOUND":raise
            jobs.execute("create",dict(command_id=str(uuid.uuid4()),
                expected_revision=jobs.read()["revision"],environment_kind=environment_kind,
                payload=dict(spec=spec,desired_intent="RUN")))
        else:
            require(existing==spec,"Existing copy job has a different immutable specification.",
                code="JOB_SPEC_CONFLICT",status=409)
            record=jobs.get(job_id)
            if record["observed_state"]=="SUCCEEDED":
                accepted=artifacts.get(spec["expected_artifacts"][0]["metadata"]["id"])
                require(accepted["state"]=="COMMITTED" and accepted["spec"]==spec["expected_artifacts"][0],
                    "Original accepted copy report unavailable; no automatic replay.",
                    code="INPUT_COPY_ACCEPTED_REPORT_UNAVAILABLE",status=409)
                return dict(decision="CACHED_ACCEPTED_INPUT_COPY_REPORT",record=record,artifact=accepted,
                    execution_receipt="NOT_INFERRED_FROM_CACHE",
                    current_original_source_freshness="NOT_REVALIDATED",
                    current_cache_freshness="NOT_REVALIDATED",source_registration="NOT_PERFORMED",
                    native_reader="NOT_RUN",scientific_execution="NOT_RUN")
            require(record["desired_intent"]=="RUN" and record["observed_state"]=="WAITING_RESOURCES",
                "Existing copy attempt needs explicit control/reconciliation; no automatic replay.",
                code="INPUT_COPY_ATTEMPT_RECONCILIATION_REQUIRED",status=409)
        result=InputCopyDispatcher(jobs,resources,runtime_python=runtime_python,source_root=root).run_one(
            job_id,demand,expected_policy_revision=resources.read()["data"]["policy_revision"],
            timeout_seconds=timeout_seconds,on_progress=on_progress)
        return dict(decision=result["decision"],job_id=job_id,plan_sha256=plan.sha256,result=result,
            source_registration="NOT_PERFORMED",native_reader="NOT_RUN",scientific_execution="NOT_RUN",
            current_original_source_freshness="NOT_INFERRED_FROM_JOB_STATE")
