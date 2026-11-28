"""Explicit offline-controller RAW_NATIVE collection entry; no scientific defaults."""
from pathlib import Path
from .contracts import ContractError,require
from .sources import load_profile,parse_json
from .registry import RegistryStore
from .artifact_store import ArtifactStore
from .artifact_profile import profile_validators
from .artifact_staging import read_regular
from .byte_io_profile import byte_report_validators
from .native_plane_collection_profile import NativePlaneCollectionPlan
from .native_plane_collection_admission import MAX_WORKER_PLAN_BYTES
PLAN_BYTE_LIMIT=MAX_WORKER_PLAN_BYTES
from .native_plane_profile import native_plane_report_validators
from .native_plane_snapshot_profile import snapshot_validators
from .native_plane_collection_profile import collection_validators,current_collection_plan
from .native_plane_collection_job import native_plane_collection_job_spec
from .native_plane_collection_dispatcher import NativePlaneCollectionDispatcher
from .native_plane_collection_admission import SCOPE,EVIDENCE_KIND,WORKER_PROFILE,RUNTIME_PROFILE
from .job_store import JobStore
from .queue_contract import JobSpec
from .resource_store import ResourceStore
from .resource_contract import ResourcePolicy
from .runtime_contract import resource_observation


def run_native_plane_collection_job(*,root,workspace,expected_fingerprint,environment_kind,plan_path,
    policy_path,runtime_python,job_id,request_id,cpu_tokens,ram_address_bound_bytes,io_slots,
    blas_threads,timeout_seconds,heartbeat_seconds,lease_expiry_seconds,max_attempts,on_progress=None):
    require(environment_kind in {"REAL","SYNTHETIC"},"Explicit native collection namespace required.")
    workspace=Path(workspace)
    require(workspace.is_dir() and (workspace/"registry.sqlite3").is_file(),
            "Existing registered native source workspace required.",code="REGISTERED_SOURCE_WORKSPACE_REQUIRED")
    profile=load_profile(Path(root),expected_fingerprint=expected_fingerprint)
    plan=NativePlaneCollectionPlan.from_dict(parse_json(read_regular(Path(plan_path),limit=PLAN_BYTE_LIMIT),
                                               "native-plane-plan"))
    require(plan.source_plan.to_dict()["source_record"]["environment_kind"]==environment_kind,
            "Native plan namespace differs from controller.")
    policy=ResourcePolicy.from_dict(parse_json(read_regular(Path(policy_path),limit=65536),"resource-policy"))
    require(policy.to_dict()["source_fingerprint"]==profile.source_fingerprint
            and SCOPE in policy.to_dict()["allowed_scopes"],"Explicit native collection resource policy required.")
    with RegistryStore(workspace,environment_kind=environment_kind) as registry:
        current_collection_plan(registry,profile,plan)
        artifacts=ArtifactStore(registry,validators=profile_validators(profile) |
            byte_report_validators(registry,profile) | native_plane_report_validators(registry,profile) | snapshot_validators(registry,profile) | collection_validators(registry,profile))
        resources=ResourceStore(registry,source_fingerprint=profile.source_fingerprint)
        jobs=JobStore(registry,artifacts,profile=profile,resources=resources)
        resources.reconcile();jobs.leases.reconcile()
        current=resources.read()
        if current["data"]["policy_revision"] is None:
            resources.execute("policy",dict(command_id="native-collection-policy-"+request_id,
                expected_revision=current["revision"],environment_kind=environment_kind,
                payload=dict(policy=policy.to_dict())),
                observation=resource_observation(registry.directory,registry.filesystem))
        else:
            require(current["data"]["policy_revision"]==policy.revision,
                    "Installed resource policy differs; explicit policy command required.",
                    code="RESOURCE_POLICY_REVISION_MISMATCH",status=409)
        spec=native_plane_collection_job_spec(profile,plan,job_id,heartbeat_seconds=heartbeat_seconds,
            lease_expiry_seconds=lease_expiry_seconds,max_attempts=max_attempts)
        try:existing=jobs.spec(job_id)
        except ContractError as error:
            if error.code!="JOB_NOT_FOUND":raise
            jobs.execute("create",dict(command_id="native-collection-create-"+request_id,
                expected_revision=jobs.read()["revision"],environment_kind=environment_kind,
                payload=dict(spec=spec,desired_intent="RUN")))
        else:
            require(existing==spec,"Existing native job has another immutable specification.",
                    code="JOB_SPEC_CONFLICT",status=409)
            record=jobs.get(job_id)
            if record["observed_state"]=="SUCCEEDED":
                accepted=artifacts.get(spec["expected_artifacts"][0]["metadata"]["id"])
                require(accepted["state"]=="COMMITTED" and accepted["spec"]==spec["expected_artifacts"][0],
                        "Original native collection report unavailable; no replay.",
                        code="NATIVE_COLLECTION_ACCEPTED_ARTIFACT_UNAVAILABLE",status=409)
                return dict(decision="CACHED_ACCEPTED_RAW_NATIVE_COLLECTION",record=record,
                    artifact=accepted,execution_receipt="NOT_INFERRED_FROM_CACHE",
                    current_file_freshness="NOT_REVALIDATED",scientific_execution="NOT_RUN")
            require(record["attempt_id"] is None,"Native attempt requires explicit reconciliation/resume.",
                    code="NATIVE_COLLECTION_ATTEMPT_RECONCILIATION_REQUIRED",status=409)
        demand=dict(schema_version="resource-demand/1",request_id=request_id,job_id=job_id,
            task_spec_sha256=JobSpec.from_dict(spec).task_spec_sha256,
            source_fingerprint=profile.source_fingerprint,environment_kind=environment_kind,scope=SCOPE,
            worker_profile_id=WORKER_PROFILE,runtime_profile_id=RUNTIME_PROFILE,priority="BATCH",
            resources=dict(cpu_tokens=cpu_tokens,ram_bytes=ram_address_bound_bytes,vram_bytes=0,io_slots=io_slots),
            blas_threads=blas_threads,estimate_evidence=dict(kind=EVIDENCE_KIND,
                id="native-collection-address-bound-"+plan.plan_sha256),lease_seconds=lease_expiry_seconds)
        result=NativePlaneCollectionDispatcher(jobs,resources,runtime_python=runtime_python,source_root=root).run_one(
            job_id,demand,expected_policy_revision=resources.read()["data"]["policy_revision"],
            timeout_seconds=timeout_seconds,on_progress=on_progress)
        return dict(decision=result["decision"],plan_sha256=plan.plan_sha256,job_id=job_id,result=result,
            current_file_freshness="OBSERVED_AT_CAPTURE_ONLY" if result.get("record",{}).get("observed_state")=="SUCCEEDED"
                                  else "NOT_VERIFIED",source_registration="NOT_PERFORMED",
            pixel_read=result.get("pixel_read","NOT_ESTABLISHED_BY_TERMINAL"),scientific_execution="NOT_RUN")
