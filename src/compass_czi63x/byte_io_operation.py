"""Headless exact declared-byte job entry; existing registered workspace only."""
from pathlib import Path
import uuid

from .contracts import ContractError, require
from .sources import load_profile, parse_json
from .registry import RegistryStore
from .source_registry import inventory_view
from .source_byte_binding import make_byte_plan
from .artifact_store import ArtifactStore
from .artifact_profile import profile_validators
from .byte_io_profile import (
    OPERATION, SCOPE, WORKER_PROFILE, RUNTIME_PROFILE, EVIDENCE_KIND,
    report_spec, task_spec, byte_report_validators,
)
from .queue_contract import JobSpec
from .job_store import JobStore
from .resource_store import ResourceStore
from .resource_contract import ResourcePolicy
from .runtime_contract import resource_observation
from .byte_io_dispatcher import ByteIODispatcher


def byte_job_spec(profile, plan, job_id):
    return JobSpec.from_dict(dict(
        schema_version="job-spec/1", id=job_id, logical_key="declared-source-bytes-" + plan.plan_sha256,
        namespace_id=profile.project_id, scope=SCOPE,
        environment_kind=plan.to_dict()["source_record"]["environment_kind"],
        source_fingerprint=profile.source_fingerprint, task_spec=task_spec(plan),
        worker_profile_id=WORKER_PROFILE, runtime_profile_id=RUNTIME_PROFILE,
        dependencies=[], expected_artifacts=[report_spec(plan)],
        lease_policy=dict(heartbeat_seconds=1, expiry_seconds=30),
        retry_policy=dict(max_attempts=1, transient_error_codes=[]),
        parent_id=None, expected_child_ids=[])).to_dict()


def run_byte_verification(*, root, workspace, expected_fingerprint, environment_kind, project_id,
                          expected_registry_revision, expected_manifest_revision, source_revision_id,
                          source_directory, chunk_bytes, max_file_bytes, policy_path, runtime_python,
                          job_id, request_id, cpu_tokens, ram_address_bound_bytes, io_slots, blas_threads,
                          timeout_seconds, on_progress=None):
    require(environment_kind in {"REAL", "SYNTHETIC"}, "Raw byte operation requires explicit data namespace.")
    workspace = Path(workspace)
    require(workspace.is_dir() and (workspace / "registry.sqlite3").is_file(),
            "Existing registered workspace required; no implicit input discovery.",
            code="REGISTERED_SOURCE_WORKSPACE_REQUIRED")
    profile = load_profile(Path(root), expected_fingerprint=expected_fingerprint)
    policy = ResourcePolicy.from_dict(parse_json(Path(policy_path).read_bytes(), "resource-policy"))
    require(policy.to_dict()["source_fingerprint"] == profile.source_fingerprint
            and SCOPE in policy.to_dict()["allowed_scopes"], "Explicit byte IO resource policy required.")
    with RegistryStore(workspace, environment_kind=environment_kind) as registry:
        revision, state = registry._state()
        require(revision == expected_registry_revision, "Registry input changed.",
                code="STALE_BYTE_PLAN", status=409)
        inventory = inventory_view(state, project_id)
        require(inventory["source_manifest_revision"] == expected_manifest_revision,
                "Source manifest input changed.", code="STALE_BYTE_PLAN", status=409)
        plan = make_byte_plan(inventory, source_revision_id=source_revision_id,
            namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
            registry_revision=revision, root=str(source_directory), chunk_bytes=chunk_bytes,
            max_file_bytes=max_file_bytes)
        artifacts = ArtifactStore(registry, validators=profile_validators(profile) |
                                  byte_report_validators(registry, profile))
        resources = ResourceStore(registry, source_fingerprint=profile.source_fingerprint)
        jobs = JobStore(registry, artifacts, profile=profile, resources=resources)
        resources.reconcile()
        jobs.leases.reconcile()
        current = resources.read()
        if current["data"]["policy_revision"] is None:
            resources.execute("policy", dict(
                command_id=str(uuid.uuid4()), expected_revision=current["revision"],
                environment_kind=environment_kind, payload=dict(policy=policy.to_dict())),
                observation=resource_observation(registry.directory, registry.filesystem))
        else:
            require(current["data"]["policy_revision"] == policy.revision,
                    "Installed policy differs; explicit policy command required.",
                    code="RESOURCE_POLICY_REVISION_MISMATCH", status=409)
        spec = byte_job_spec(profile, plan, job_id)
        try:
            existing = jobs.spec(job_id)
        except ContractError as error:
            if error.code != "JOB_NOT_FOUND":
                raise
            jobs.execute("create", dict(
                command_id=str(uuid.uuid4()), expected_revision=jobs.read()["revision"],
                environment_kind=environment_kind, payload=dict(spec=spec, desired_intent="RUN")))
        else:
            require(existing == spec, "Existing job has another immutable byte specification.",
                    code="JOB_SPEC_CONFLICT", status=409)
            record = jobs.get(job_id)
            if record["observed_state"] == "SUCCEEDED":
                accepted = artifacts.get(spec["expected_artifacts"][0]["metadata"]["id"])
                require(accepted["state"] == "COMMITTED" and accepted["spec"] == spec["expected_artifacts"][0],
                        "Original accepted byte report is unavailable/corrupt; no automatic replay.",
                        code="BYTE_ACCEPTED_REPORT_UNAVAILABLE", status=409)
                return dict(decision="CACHED_ACCEPTED_BYTE_REPORT", record=record, artifact=accepted,
                            execution_receipt="NOT_INFERRED_FROM_CACHE",
                            current_file_freshness="NOT_REVALIDATED", scientific_execution="NOT_RUN")
            # Existing IDs never implicitly replay an interrupted/terminal attempt.
            require(record["attempt_id"] is None, "Existing byte attempt requires explicit reconciliation.",
                    code="BYTE_ATTEMPT_RECONCILIATION_REQUIRED", status=409)
        demand = dict(
            schema_version="resource-demand/1", request_id=request_id, job_id=job_id,
            task_spec_sha256=JobSpec.from_dict(spec).task_spec_sha256,
            source_fingerprint=profile.source_fingerprint, environment_kind=environment_kind, scope=SCOPE,
            worker_profile_id=WORKER_PROFILE, runtime_profile_id=RUNTIME_PROFILE, priority="BATCH",
            resources=dict(cpu_tokens=cpu_tokens, ram_bytes=ram_address_bound_bytes, vram_bytes=0, io_slots=io_slots),
            blas_threads=blas_threads, estimate_evidence=dict(kind=EVIDENCE_KIND, id="byte-io-address-bound-" + plan.plan_sha256),
            lease_seconds=30)
        result = ByteIODispatcher(jobs, resources, runtime_python=runtime_python, source_root=root).run_one(
            job_id, demand, expected_policy_revision=resources.read()["data"]["policy_revision"],
            timeout_seconds=timeout_seconds, on_progress=on_progress)
        return dict(decision=result["decision"], plan_sha256=plan.plan_sha256, job_id=job_id,
                    result=result, current_file_freshness=("OBSERVED_AT_VERIFICATION_ONLY"
                        if result.get("record", {}).get("observed_state") == "SUCCEEDED" else "NOT_VERIFIED"),
                    source_registration="NOT_PERFORMED", czi_decoder="NOT_RUN", scientific_execution="NOT_RUN")
