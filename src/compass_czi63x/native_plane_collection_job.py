"""Exact collection scheduling intent; no enqueue, admission or dispatch."""
from .queue_contract import JobSpec
from .native_plane_collection_profile import task_spec, collection_spec, plan_from_spec
from .native_plane_collection_admission import SCOPE, WORKER_PROFILE, RUNTIME_PROFILE


def native_plane_collection_job_spec(profile, plan, job_id, *, heartbeat_seconds,
                                     lease_expiry_seconds, max_attempts):
    value = JobSpec.from_dict(dict(schema_version="job-spec/1", id=job_id,
        logical_key="native-plane-collection-" + plan.plan_sha256,
        namespace_id=profile.project_id, scope=SCOPE,
        environment_kind=plan.source_plan.to_dict()["source_record"]["environment_kind"],
        source_fingerprint=profile.source_fingerprint, task_spec=task_spec(plan),
        worker_profile_id=WORKER_PROFILE, runtime_profile_id=RUNTIME_PROFILE,
        dependencies=[], expected_artifacts=[collection_spec(plan)],
        lease_policy=dict(heartbeat_seconds=heartbeat_seconds, expiry_seconds=lease_expiry_seconds),
        retry_policy=dict(max_attempts=max_attempts, transient_error_codes=[]),
        parent_id=None, expected_child_ids=[])).to_dict()
    plan_from_spec(value, profile)
    return value
