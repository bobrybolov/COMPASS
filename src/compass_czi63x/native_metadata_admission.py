"""Scoped native metadata runtime caps; no numerical/GPU capacity qualification."""
from pathlib import Path
import os
import resource
from .contracts import closed, require
from .native_metadata_contract import validate_reader_identity

SCOPE = "NATIVE_METADATA_IO"
WORKER_PROFILE = "declared-native-metadata-v1"
RUNTIME_PROFILE = "prep-reader-py312-candidate-v1"
EVIDENCE_KIND = "ENFORCED_NATIVE_METADATA_ADDRESS_BOUND"
ADMISSION_MODE = "NATIVE_METADATA_RESOURCE_ADMITTED"
CAP_SCOPE = "NATIVE_METADATA_INDEX_ADDRESS_BOUND_NO_PIXELS_OR_SCIENCE"
INTERPRETER_SHA256 = "eaaa308032c4aa063df5880c4c293cd458b4629d503fbc2c03ec163d71f7f790"
LOCK_PATH = "docs/implementation/environments/pylock.prep-reader-py312-candidate-v1.toml"
LOCK_SHA256 = "1fb6837837a1125539a0b706298ef746aa7f62c21652450ce8397ffffb593938"
MIN_ADDRESS_BYTES = 1073741824


def runtime_prefix():
    return Path.home()/".local/share/compass-czi63x/environments"/RUNTIME_PROFILE


def validate_caps(spec, demand, pid, caps):
    from .native_metadata_profile import plan_from_spec
    from types import SimpleNamespace
    plan = plan_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
                                                source_fingerprint=spec["source_fingerprint"]))
    closed(caps, {"python", "prefix", "cpu_ids", "address_space_limit_bytes", "peak_rss_bytes",
                  "thread_environment", "scope", "reader_identity", "environment_versions",
                  "interpreter_sha256"})
    closed(caps["thread_environment"], {"OMP_NUM_THREADS","OPENBLAS_NUM_THREADS",
                                       "MKL_NUM_THREADS","NUMEXPR_NUM_THREADS"})
    require(caps["scope"] == CAP_SCOPE and caps["python"] == "3.12.15"
            and caps["prefix"] == str(runtime_prefix())
            and caps["interpreter_sha256"] == INTERPRETER_SHA256
            and caps["environment_versions"] == {"aicspylibczi":"3.3.1","numpy":"2.5.3"}
            and validate_reader_identity(caps["reader_identity"]) == plan.to_dict()["reader_identity"],
            "Exact native metadata runtime binding required.", code="NATIVE_METADATA_RUNTIME_CAP_MISMATCH",
            status=409)
    cpus = caps["cpu_ids"]
    require(isinstance(cpus,list) and all(type(n) is int for n in cpus)
            and cpus == sorted(os.sched_getaffinity(pid)) and len(cpus) == demand["resources"]["cpu_tokens"] == 1
            and type(caps["address_space_limit_bytes"]) is int
            and caps["address_space_limit_bytes"] == demand["resources"]["ram_bytes"] >= MIN_ADDRESS_BYTES
            and resource.prlimit(pid,resource.RLIMIT_AS) == (demand["resources"]["ram_bytes"],)*2
            and type(caps["peak_rss_bytes"]) is int
            and 0 <= caps["peak_rss_bytes"] <= demand["resources"]["ram_bytes"]
            and demand["blas_threads"] == 1
            and all(v == "1" for v in caps["thread_environment"].values()),
            "Actual native metadata process limits differ from resource admission.",
            code="NATIVE_METADATA_RUNTIME_CAP_MISMATCH",status=409)
    return caps
