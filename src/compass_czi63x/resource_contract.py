"""T07 engineering resource contracts. No scientific defaults or operation grant."""
from dataclasses import dataclass
import json
import time
from .contracts import canonical, closed, identifier, integer, require
from .records import sha, environment
from .queue_contract import hash_value, SCOPES
from .worker_identity import boot_id

DIMENSIONS = ("cpu_tokens", "ram_bytes", "vram_bytes", "io_slots")
ENGINEERING_SCOPES = frozenset({"DOCUMENT_ADMIN", "SYNTHETIC_ENGINEERING", "SOURCE_BYTE_IO", "NATIVE_METADATA_IO", "NATIVE_PLANE_IO", "NATIVE_PLANE_COLLECTION_IO", "INPUT_CACHE_COPY_IO"})

def vector(value, *, positive=False):
    closed(value, set(DIMENSIONS))
    require(all(integer(value[k]) for k in DIMENSIONS), "Resource quantities require explicit nonnegative integers.")
    if positive:
        require(value["cpu_tokens"] > 0 and value["ram_bytes"] > 0, "CPU/RAM demand must be positive.")
    return dict(value)

def add(vectors):
    return {k: sum(v[k] for v in vectors) for k in DIMENSIONS}

@dataclass(frozen=True)
class ResourcePolicy:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "profile_id", "source_fingerprint", "qualification",
                       "limits", "interactive_reserve", "system_ram_floor_bytes",
                       "max_blas_threads", "observation_max_age_seconds", "allowed_scopes"})
        require(value["schema_version"] == "resource-policy/1" and identifier(value["profile_id"])
                and sha(value["source_fingerprint"]), "Invalid policy identity.")
        require(value["qualification"] == "ENGINEERING_ONLY", "Scientific capacity is not qualified.")
        limits = vector(value["limits"], positive=True)
        reserve = vector(value["interactive_reserve"])
        require(all(reserve[k] <= limits[k] for k in DIMENSIONS), "Interactive reserve exceeds total.")
        require(reserve["cpu_tokens"] > 0 and reserve["ram_bytes"] > 0,
                "Explicit protected UI CPU/RAM reserve required.")
        require(limits["vram_bytes"] == 0, "GPU policy requires separately qualified CUDA capacity.",
                code="GPU_CAPACITY_NOT_QUALIFIED")
        require(integer(value["system_ram_floor_bytes"]) and value["system_ram_floor_bytes"] > 0,
                "Explicit OS memory floor required.")
        require(type(value["max_blas_threads"]) is int and
                0 < value["max_blas_threads"] <= limits["cpu_tokens"], "Invalid BLAS thread ceiling.")
        require(type(value["observation_max_age_seconds"]) is int and
                0 < value["observation_max_age_seconds"] <= 60, "Bounded observation age required.")
        scopes = value["allowed_scopes"]
        require(isinstance(scopes, list) and scopes and all(isinstance(s, str) and s in ENGINEERING_SCOPES for s in scopes)
                and len(scopes) == len(set(scopes)),
                "Only explicit engineering scopes may be enabled.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def revision(self):
        return hash_value(self.to_dict())

@dataclass(frozen=True)
class ResourceDemand:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "request_id", "job_id", "task_spec_sha256",
                       "source_fingerprint", "environment_kind", "scope", "worker_profile_id",
                       "runtime_profile_id", "priority", "resources", "blas_threads",
                       "estimate_evidence", "lease_seconds"})
        require(value["schema_version"] == "resource-demand/1" and
                all(identifier(value[k]) for k in
                    ("request_id", "job_id", "worker_profile_id", "runtime_profile_id")) and
                sha(value["task_spec_sha256"]) and sha(value["source_fingerprint"]),
                "Exact resource request/job/spec/runtime identities required.")
        require(environment(value["environment_kind"]) and isinstance(value["scope"], str) and value["scope"] in SCOPES,
                "Explicit namespace/scope required.")
        require(isinstance(value["priority"], str) and value["priority"] in {"INTERACTIVE", "BATCH"}, "Explicit priority required.")
        if value["scope"] in {"SOURCE_BYTE_IO", "NATIVE_METADATA_IO", "NATIVE_PLANE_IO", "NATIVE_PLANE_COLLECTION_IO", "INPUT_CACHE_COPY_IO"}:
            require(value["environment_kind"] in {"REAL", "SYNTHETIC"}, "Byte IO namespace required.")
        elif value["scope"] in ENGINEERING_SCOPES:
            require(value["environment_kind"] == ("DOCUMENT_ONLY" if value["scope"] == "DOCUMENT_ADMIN" else "SYNTHETIC"),
                    "Resource scope/environment mismatch.")
        resources = vector(value["resources"], positive=True)
        require(type(value["blas_threads"]) is int and 0 < value["blas_threads"] <= resources["cpu_tokens"],
                "BLAS cap cannot exceed allocated CPU tokens.")
        require(type(value["lease_seconds"]) is int and 0 < value["lease_seconds"] <= 86400,
                "Explicit bounded lease interval required.")
        evidence = value["estimate_evidence"]
        closed(evidence, {"kind", "id"})
        require(isinstance(evidence["kind"], str) and evidence["kind"] in {"MEASURED_ENGINEERING_BOUND", "SYNTHETIC_ENGINEERING", "ENFORCED_DOCUMENT_ADDRESS_BOUND", "ENFORCED_BYTE_IO_ADDRESS_BOUND", "ENFORCED_NATIVE_METADATA_ADDRESS_BOUND", "ENFORCED_NATIVE_PLANE_ADDRESS_BOUND", "ENFORCED_NATIVE_PLANE_SNAPSHOT_ADDRESS_BOUND", "ENFORCED_NATIVE_PLANE_COLLECTION_ADDRESS_BOUND", "ENFORCED_INPUT_COPY_ADDRESS_BOUND"}
                and identifier(evidence["id"]), "Measured or explicit synthetic estimate required.")
        if evidence["kind"] == "ENFORCED_DOCUMENT_ADDRESS_BOUND":
            require(value["scope"] == "DOCUMENT_ADMIN" and value["environment_kind"] == "DOCUMENT_ONLY"
                    and value["worker_profile_id"] == "source-profile-archive-v1"
                    and value["runtime_profile_id"] == "controller-py312-document-v1",
                    "Address-space enforcement is only qualified for the stdlib document producer.")
        if value["scope"] == "SOURCE_BYTE_IO" or evidence["kind"] == "ENFORCED_BYTE_IO_ADDRESS_BOUND":
            require(value["scope"] == "SOURCE_BYTE_IO"
                    and evidence["kind"] == "ENFORCED_BYTE_IO_ADDRESS_BOUND"
                    and value["worker_profile_id"] == "declared-source-byte-io-v1"
                    and value["runtime_profile_id"] == "controller-py312-document-v1",
                    "Enforced byte IO bound cannot admit a reader/model/numerical operation.")
        if value["scope"] == "NATIVE_METADATA_IO" or evidence["kind"] == "ENFORCED_NATIVE_METADATA_ADDRESS_BOUND":
            require(value["scope"] == "NATIVE_METADATA_IO"
                    and evidence["kind"] == "ENFORCED_NATIVE_METADATA_ADDRESS_BOUND"
                    and value["worker_profile_id"] == "declared-native-metadata-v1"
                    and value["runtime_profile_id"] == "prep-reader-py312-candidate-v1"
                    and resources["cpu_tokens"] == 1 and resources["io_slots"] == 1
                    and resources["vram_bytes"] == 0 and value["blas_threads"] == 1,
                    "Native metadata bound cannot admit pixels, models or numerical science.")
        if value["scope"] == "NATIVE_PLANE_IO" or evidence["kind"] in {"ENFORCED_NATIVE_PLANE_ADDRESS_BOUND", "ENFORCED_NATIVE_PLANE_SNAPSHOT_ADDRESS_BOUND"}:
            require(value["scope"] == "NATIVE_PLANE_IO"
                    and (value["worker_profile_id"], evidence["kind"]) in {
                        ("declared-native-plane-v1", "ENFORCED_NATIVE_PLANE_ADDRESS_BOUND"),
                        ("declared-native-plane-snapshot-v1", "ENFORCED_NATIVE_PLANE_SNAPSHOT_ADDRESS_BOUND")}
                    and value["runtime_profile_id"] == "prep-reader-py312-candidate-v1"
                    and resources["cpu_tokens"] == 1 and resources["io_slots"] == 1
                    and resources["vram_bytes"] == 0 and value["blas_threads"] == 1,
                    "Native plane address bound cannot admit metadata, models or numerical science.")
        if value["scope"] == "NATIVE_PLANE_COLLECTION_IO" or evidence["kind"] == "ENFORCED_NATIVE_PLANE_COLLECTION_ADDRESS_BOUND":
            require(value["scope"] == "NATIVE_PLANE_COLLECTION_IO"
                    and evidence["kind"] == "ENFORCED_NATIVE_PLANE_COLLECTION_ADDRESS_BOUND"
                    and value["worker_profile_id"] == "declared-native-plane-collection-v1"
                    and value["runtime_profile_id"] == "prep-reader-py312-candidate-v1"
                    and resources["cpu_tokens"] == 1 and resources["io_slots"] == 1
                    and resources["vram_bytes"] == 0 and value["blas_threads"] == 1,
                    "Collection address bound cannot reuse a single-plane, metadata or scientific grant.")
        if value["scope"] == "INPUT_CACHE_COPY_IO" or evidence["kind"] == "ENFORCED_INPUT_COPY_ADDRESS_BOUND":
            require(value["scope"] == "INPUT_CACHE_COPY_IO"
                and evidence["kind"] == "ENFORCED_INPUT_COPY_ADDRESS_BOUND"
                and value["worker_profile_id"] == "input-cache-copy-v1"
                and value["runtime_profile_id"] == "controller-py312-document-v1"
                and resources["cpu_tokens"] == 1 and resources["io_slots"] == 1
                and resources["vram_bytes"] == 0 and value["blas_threads"] == 1,
                "Cache-copy bound cannot admit byte verification, native readers, models or science.")
        if evidence["kind"] == "SYNTHETIC_ENGINEERING":
            require(value["scope"] == "SYNTHETIC_ENGINEERING" and value["environment_kind"] == "SYNTHETIC"
                    and evidence["id"].startswith("SYNTHETIC-"), "Synthetic estimate cannot admit real work.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

def observation_reason(policy, observation):
    """Actual boot-local observation, independent of guest wall/deadline."""
    try:
        if not integer(observation["observed_monotonic_ns"]):
            return "RESOURCE_CAPACITY_UNCONFIRMED"
        age = time.monotonic_ns() - observation["observed_monotonic_ns"]
        if (observation["schema_version"] != "resource-observation/1" or
                observation["boot_id"] != boot_id() or
                not 0 <= age <= policy["observation_max_age_seconds"] * 1_000_000_000):
            return "RESOURCE_OBSERVATION_STALE_OR_WRONG_BOOT"
        for sample,unit in ((observation["cpu"]["affinity"],"logical_cpu"), (observation["memory"]["total"],"byte"),
                       (observation["memory"]["available"],"byte")):
            if sample["availability"] != "NUMERIC" or not integer(sample["value"]) or sample["unit"] != unit:
                return "RESOURCE_CAPACITY_UNCONFIRMED"
        if observation["cpu"]["affinity"]["value"] < policy["limits"]["cpu_tokens"]:
            return "CPU_AFFINITY_BELOW_POLICY"
        if observation["memory"]["total"]["value"] < policy["limits"]["ram_bytes"] + policy["system_ram_floor_bytes"]:
            return "RAM_TOTAL_BELOW_POLICY"
    except (KeyError, TypeError, OSError):
        return "RESOURCE_CAPACITY_UNCONFIRMED"
    return None

def placement(policy, demand, held, observation, *, annotation_priority):
    """Pure fit decision. Reservations do not authorize an operation."""
    p, d = policy, demand
    reason = observation_reason(p, observation)
    if reason:
        return reason
    if d["scope"] not in p["allowed_scopes"]:
        return "RESOURCE_SCOPE_NOT_QUALIFIED"
    if d["resources"]["vram_bytes"] > 0:
        return "GPU_CAPACITY_NOT_QUALIFIED"
    if d["blas_threads"] > p["max_blas_threads"]:
        return "BLAS_THREAD_LIMIT_EXCEEDED"
    if annotation_priority and d["priority"] == "BATCH":
        return "ANNOTATION_PRIORITY_WAIT"
    used = add([r["request"]["resources"] for r in held])
    if any(used[k] + d["resources"][k] > p["limits"][k] for k in DIMENSIONS):
        return "TOTAL_RESOURCE_BUDGET_WAIT"
    if d["priority"] == "BATCH":
        batch = add([r["request"]["resources"] for r in held if r["request"]["priority"] == "BATCH"])
        if any(batch[k] + d["resources"][k] > p["limits"][k] - p["interactive_reserve"][k] for k in DIMENSIONS):
            return "INTERACTIVE_RESERVE_PROTECTED"
    interactive = add([r["request"]["resources"] for r in held if r["request"]["priority"] == "INTERACTIVE"])
    unconsumed_ui = max(0, p["interactive_reserve"]["ram_bytes"] - interactive["ram_bytes"])
    extra_ui = unconsumed_ui if d["priority"] == "BATCH" else max(0, unconsumed_ui - d["resources"]["ram_bytes"])
    # Conservative: held reservations may not yet be reflected in MemAvailable.
    required = used["ram_bytes"] + d["resources"]["ram_bytes"] + extra_ui + p["system_ram_floor_bytes"]
    if required > observation["memory"]["available"]["value"]:
        return "MEMORY_PRESSURE_WAIT"
    return None
