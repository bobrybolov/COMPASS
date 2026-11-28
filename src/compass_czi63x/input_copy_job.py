"""Explicit immutable copy job; constructing it grants no copy or resources."""
from .queue_contract import JobSpec
from .input_copy_profile import (InputCopyTask, OPERATION, SCOPE, WORKER_PROFILE,
    RUNTIME_PROFILE, RESTART_POLICY, report_spec, task_from_spec)


def input_copy_job_spec(profile, plan, job_id, *, expected_registry_revision, resume,
                        request_generation, cpu_time_limit_seconds, heartbeat_seconds,
                        lease_expiry_seconds, max_attempts):
    task = InputCopyTask.from_dict(dict(operation=OPERATION, plan=plan.to_dict(), resume=resume,
        registry_revision=expected_registry_revision, request_generation=request_generation,
        restart_policy=RESTART_POLICY, cpu_time_limit_seconds=cpu_time_limit_seconds))
    value = JobSpec.from_dict(dict(schema_version="job-spec/1", id=job_id,
        logical_key="input-copy-" + task.sha256, namespace_id=profile.project_id, scope=SCOPE,
        environment_kind=plan.to_dict()["environment_kind"],
        source_fingerprint=profile.source_fingerprint, task_spec=task.to_dict(),
        worker_profile_id=WORKER_PROFILE, runtime_profile_id=RUNTIME_PROFILE,
        dependencies=[], expected_artifacts=[report_spec(task)],
        lease_policy=dict(heartbeat_seconds=heartbeat_seconds, expiry_seconds=lease_expiry_seconds),
        retry_policy=dict(max_attempts=max_attempts, transient_error_codes=[]),
        parent_id=None, expected_child_ids=[])).to_dict()
    task_from_spec(value, profile)
    return value
