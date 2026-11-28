"""Headless product entry for the existing immutable document archive operation."""
from pathlib import Path
import uuid
from .contracts import ContractError, canonical, require
from .sources import load_profile, parse_json
from .registry import RegistryStore
from .artifact_store import ArtifactStore
from .artifact_profile import profile_validators, source_profile_spec
from .job_store import JobStore
from .queue_contract import JobSpec
from .resource_store import ResourceStore
from .resource_contract import ResourcePolicy
from .runtime_contract import resource_observation
from .document_dispatcher import DocumentDispatcher

def document_job_spec(profile, job_id):
    return dict(schema_version="job-spec/1",id=job_id,logical_key="source-profile-archive",
        namespace_id=profile.project_id,scope="DOCUMENT_ADMIN",environment_kind="DOCUMENT_ONLY",
        source_fingerprint=profile.source_fingerprint,
        task_spec=dict(operation="archive-source-profile/1",
            dependencies=[profile.source_fingerprint,profile.profile_sha256]),
        worker_profile_id="source-profile-archive-v1",runtime_profile_id="controller-py312-document-v1",
        dependencies=[],expected_artifacts=[source_profile_spec(profile)],
        lease_policy=dict(heartbeat_seconds=1,expiry_seconds=30),
        retry_policy=dict(max_attempts=2,transient_error_codes=[]),
        parent_id=None,expected_child_ids=[])

def run_document_archive(*, root, workspace, expected_fingerprint, policy_path, runtime_python,
                         job_id, request_id, cpu_tokens, ram_address_bound_bytes, io_slots, blas_threads,
                         timeout_seconds):
    profile=load_profile(Path(root),expected_fingerprint=expected_fingerprint)
    policy=ResourcePolicy.from_dict(parse_json(Path(policy_path).read_bytes(),"resource-policy"))
    require(policy.to_dict()["source_fingerprint"]==profile.source_fingerprint,"Document policy source mismatch.")
    with RegistryStore(workspace,environment_kind="DOCUMENT_ONLY") as registry:
        artifacts=ArtifactStore(registry,validators=profile_validators(profile))
        resources=ResourceStore(registry,source_fingerprint=profile.source_fingerprint)
        jobs=JobStore(registry,artifacts,profile=profile,resources=resources)
        # Reconcile original state; never infer terminal success from process absence.
        resources.reconcile();jobs.leases.reconcile()
        current=resources.read()
        if current["data"]["policy_revision"] is None:
            resources.execute("policy",dict(command_id=str(uuid.uuid4()),expected_revision=current["revision"],
                environment_kind="DOCUMENT_ONLY",payload=dict(policy=policy.to_dict())),
                observation=resource_observation(registry.directory,registry.filesystem))
        else:
            require(current["data"]["policy_revision"]==policy.revision,
                    "Installed resource policy differs; explicit policy command required.",
                    code="RESOURCE_POLICY_REVISION_MISMATCH",status=409)
        expected=source_profile_spec(profile)
        try:
            status=artifacts.get(expected["metadata"]["id"])
        except ContractError as error:
            if error.code != "ARTIFACT_NOT_FOUND":
                raise
        else:
            if status["state"]=="COMMITTED":
                require(status["spec"]==expected,"Accepted document spec differs.")
                return dict(decision="CACHED_ACCEPTED_DOCUMENT",artifact=status,
                            execution_receipt="NOT_INFERRED_FROM_CACHE",scientific_execution="NOT_RUN")
        spec=JobSpec.from_dict(document_job_spec(profile,job_id)).to_dict()
        try:
            existing=jobs.spec(job_id)
        except ContractError as error:
            if error.code != "JOB_NOT_FOUND":
                raise
            jobs.execute("create",dict(command_id=str(uuid.uuid4()),expected_revision=jobs.read()["revision"],
                environment_kind="DOCUMENT_ONLY",payload=dict(spec=spec,desired_intent="RUN")))
        else:
            require(existing==spec,"Existing document job has another immutable specification.",
                    code="JOB_SPEC_CONFLICT",status=409)
        demand=dict(schema_version="resource-demand/1",request_id=request_id,job_id=job_id,
            task_spec_sha256=JobSpec.from_dict(spec).task_spec_sha256,source_fingerprint=profile.source_fingerprint,
            environment_kind="DOCUMENT_ONLY",scope="DOCUMENT_ADMIN",worker_profile_id=spec["worker_profile_id"],
            runtime_profile_id=spec["runtime_profile_id"],priority="BATCH",
            resources=dict(cpu_tokens=cpu_tokens,ram_bytes=ram_address_bound_bytes,vram_bytes=0,io_slots=io_slots),
            blas_threads=blas_threads,estimate_evidence=dict(kind="ENFORCED_DOCUMENT_ADDRESS_BOUND",
                id="document-address-bound-"+profile.profile_sha256),lease_seconds=30)
        dispatcher=DocumentDispatcher(jobs,resources,runtime_python=runtime_python,source_root=root)
        result=dispatcher.run_one(job_id,demand,expected_policy_revision=policy.revision,timeout_seconds=timeout_seconds)
        return dict(schema_version="document-operation-result/1",source_fingerprint=profile.source_fingerprint,
                    profile_sha256=profile.profile_sha256,result=result,admission=resources.read()["data"],
                    source_archive_kind="DOCUMENT_ONLY_NOT_SCIENTIFIC_RESULT",
                    scientific_execution="NOT_RUN")
