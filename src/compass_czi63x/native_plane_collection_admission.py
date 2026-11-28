"""Distinct collection runtime cap contract; parsing is not process admission."""
from pathlib import Path
from hashlib import sha256
from types import SimpleNamespace
import os
import resource

from .contracts import closed, require
from .queue_contract import JobSpec
from .resource_contract import ResourceDemand
from .native_metadata_admission import (
    INTERPRETER_SHA256, LOCK_PATH, LOCK_SHA256, MIN_ADDRESS_BYTES,
    RUNTIME_PROFILE, runtime_prefix)
from .native_metadata_contract import validate_reader_identity

SCOPE = "NATIVE_PLANE_COLLECTION_IO"
WORKER_PROFILE = "declared-native-plane-collection-v1"
EVIDENCE_KIND = "ENFORCED_NATIVE_PLANE_COLLECTION_ADDRESS_BOUND"
ADMISSION_MODE = "NATIVE_PLANE_COLLECTION_RESOURCE_ADMITTED"
CAP_SCOPE = "NATIVE_NONMOSAIC_GRAY16_EXPLICIT_COLLECTION_ADDRESS_BOUND_NO_SCIENCE"
MAX_WORKER_PLAN_BYTES = 32768


def observed_executable_sha256(pid):
    return sha256(Path("/proc/" + str(pid) + "/exe").read_bytes()).hexdigest()


def validate_caps(spec, demand, pid, caps):
    from .native_plane_collection_profile import plan_from_spec
    spec = JobSpec.from_dict(spec).to_dict()
    demand = ResourceDemand.from_dict(demand).to_dict()
    plan = plan_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
        source_fingerprint=spec["source_fingerprint"]))
    originals = plan.sequence.plans()
    require(type(pid) is int and pid > 0
            and demand["job_id"] == spec["id"]
            and demand["task_spec_sha256"] == JobSpec.from_dict(spec).task_spec_sha256
            and all(demand[k] == spec[k] for k in (
                "scope", "worker_profile_id", "runtime_profile_id",
                "environment_kind", "source_fingerprint")),
            "Collection demand differs from exact job/plan.",
            code="NATIVE_COLLECTION_RUNTIME_CAP_MISMATCH")
    closed(caps, {"python", "prefix", "cpu_ids", "address_space_limit_bytes",
        "peak_rss_bytes", "thread_environment", "scope", "reader_identity",
        "environment_versions", "interpreter_sha256", "decoder_cores",
        "max_plane_array_bytes", "declared_plane_count", "max_staged_bytes",
        "cpu_time_limit_seconds"})
    closed(caps["thread_environment"], {"OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"})
    require(caps["scope"] == CAP_SCOPE and caps["python"] == "3.12.15"
            and caps["prefix"] == str(runtime_prefix())
            and caps["interpreter_sha256"] == INTERPRETER_SHA256
            and caps["environment_versions"] == {"aicspylibczi":"3.3.1", "numpy":"2.5.3"}
            and validate_reader_identity(caps["reader_identity"]) == originals[0].to_dict()["reader_identity"]
            and type(caps["decoder_cores"]) is int and caps["decoder_cores"] == 1
            and all(p.to_dict()["plane_limits"]["decoder_cores"] == 1 for p in originals)
            and type(caps["max_plane_array_bytes"]) is int
            and caps["max_plane_array_bytes"] == max(p.to_dict()["plane_limits"]["max_array_bytes"] for p in originals)
            and type(caps["declared_plane_count"]) is int and caps["declared_plane_count"] == len(originals)
            and type(caps["max_staged_bytes"]) is int
            and caps["max_staged_bytes"] == plan.to_dict()["max_staged_bytes"],
            "Exact collection runtime and explicit per-plane/container bounds required.",
            code="NATIVE_COLLECTION_RUNTIME_CAP_MISMATCH", status=409)
    cpus, ram = caps["cpu_ids"], demand["resources"]["ram_bytes"]
    cpu_seconds = caps["cpu_time_limit_seconds"]
    require(isinstance(cpus, list) and all(type(n) is int for n in cpus)
            and cpus == sorted(os.sched_getaffinity(pid))
            and len(cpus) == demand["resources"]["cpu_tokens"] == 1
            and type(caps["address_space_limit_bytes"]) is int
            and caps["address_space_limit_bytes"] == ram >= MIN_ADDRESS_BYTES
            and resource.prlimit(pid, resource.RLIMIT_AS) == (ram, ram)
            and type(cpu_seconds) is int and 1 <= cpu_seconds <= 60
            and cpu_seconds <= demand["lease_seconds"]
            and resource.prlimit(pid, resource.RLIMIT_CPU) == (cpu_seconds, cpu_seconds)
            and type(caps["peak_rss_bytes"]) is int and 0 <= caps["peak_rss_bytes"] <= ram
            and all(v == "1" for v in caps["thread_environment"].values())
            and observed_executable_sha256(pid) == INTERPRETER_SHA256,
            "Actual owned collection process limits/executable differ from caps.",
            code="NATIVE_COLLECTION_RUNTIME_CAP_MISMATCH", status=409)
    return caps
