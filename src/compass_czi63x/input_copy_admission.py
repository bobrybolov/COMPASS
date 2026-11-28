"""Live owned copy-process limits, byte IO only; not model/native qualification."""
import os
from pathlib import Path
import resource
from .contracts import closed, integer, require
from .document_dispatcher import INTERPRETER_SHA256
from .input_copy_profile import (ADMISSION_MODE, CAP_SCOPE, EVIDENCE_KIND, RUNTIME_PROFILE,
                                 SCOPE, WORKER_PROFILE, task_from_spec)

MIN_ADDRESS_BYTES = 128 * 1024 * 1024
THREAD_KEYS = {"OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"}


def validate_caps(spec, demand, pid, value):
    from types import SimpleNamespace
    task = task_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
        source_fingerprint=spec["source_fingerprint"]))
    keys = {"python", "prefix", "cpu_ids", "address_space_limit_bytes", "peak_rss_bytes",
            "thread_environment", "scope", "cpu_time_limit_seconds", "interpreter_sha256"}
    closed(value, keys)
    closed(value["thread_environment"], THREAD_KEYS)
    memory = demand["resources"]["ram_bytes"]
    cpus = value["cpu_ids"]
    cpu_limit = task.to_dict()["cpu_time_limit_seconds"]
    require(value["scope"] == CAP_SCOPE and value["python"] == "3.12.15"
        and value["prefix"] == str(Path.home()/".local/share/compass-czi63x/environments"/RUNTIME_PROFILE)
        and value["interpreter_sha256"] == INTERPRETER_SHA256
        and demand["worker_profile_id"] == WORKER_PROFILE and demand["runtime_profile_id"] == RUNTIME_PROFILE
        and demand["scope"] == SCOPE and demand["resources"]["cpu_tokens"] == 1
        and demand["resources"]["io_slots"] == 1 and demand["resources"]["vram_bytes"] == 0
        and demand["blas_threads"] == 1 and memory >= MIN_ADDRESS_BYTES
        and isinstance(cpus, list) and cpus == sorted(os.sched_getaffinity(pid)) and len(cpus) == 1
        and all(integer(c) for c in cpus)
        and value["address_space_limit_bytes"] == memory
        and resource.prlimit(pid, resource.RLIMIT_AS) == (memory, memory)
        and value["cpu_time_limit_seconds"] == cpu_limit
        and resource.prlimit(pid, resource.RLIMIT_CPU) == (cpu_limit, cpu_limit)
        and integer(value["peak_rss_bytes"]) and value["peak_rss_bytes"] <= memory
        and all(v == "1" for v in value["thread_environment"].values()),
        "Actual input-copy CPU/address/thread/runtime limits differ from admission.",
        code="INPUT_COPY_RUNTIME_CAP_MISMATCH", status=409)
    return value
