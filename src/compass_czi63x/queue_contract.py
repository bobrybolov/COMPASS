"""T06 immutable scheduling specification; scientific task parameters are opaque.

Only installed operation profiles may execute; parsing is never admission.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from .contracts import canonical, closed, identifier, integer, require, text
from .records import environment, sha
from .artifact_storage_contract import ArtifactSpec
from .job_contract import JobRecord

SCOPES = frozenset({"DOCUMENT_ADMIN", "SYNTHETIC_ENGINEERING", "SOURCE_BYTE_IO", "NATIVE_METADATA_IO", "NATIVE_PLANE_IO", "NATIVE_PLANE_COLLECTION_IO", "INPUT_CACHE_COPY_IO", "LOCAL_PRODUCT", "COMMON_PRODUCT", "RESEARCH"})
TRANSIENT_ERRORS = frozenset({"IO_TEMPORARY", "CHANNEL_DISCONNECTED"})


def hash_value(value):
    return sha256(canonical(value).encode()).hexdigest()


def ids(value):
    return isinstance(value, list) and all(identifier(x) for x in value) and len(value) == len(set(value))


@dataclass(frozen=True)
class JobSpec:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "id", "logical_key", "namespace_id", "scope",
                       "environment_kind", "source_fingerprint", "task_spec",
                       "worker_profile_id", "runtime_profile_id", "dependencies",
                       "expected_artifacts", "lease_policy", "retry_policy", "parent_id",
                       "expected_child_ids"})
        require(value["schema_version"] == "job-spec/1", "Неизвестная job spec.")
        require(all(identifier(value[k]) and len(value[k]) <= 256 for k in
                    ("id", "logical_key", "namespace_id", "worker_profile_id", "runtime_profile_id")),
                "Нужны exact bounded job/profile/namespace IDs.")
        require(environment(value["environment_kind"]) and sha(value["source_fingerprint"]), "Нужны environment/source pin.")
        require(isinstance(value["scope"], str) and value["scope"] in SCOPES, "Неизвестный model/job scope.")
        if value["scope"] == "DOCUMENT_ADMIN":
            require(value["environment_kind"] == "DOCUMENT_ONLY", "Document admin не является scientific execution.")
        if value["scope"] == "SYNTHETIC_ENGINEERING":
            require(value["environment_kind"] == "SYNTHETIC", "Fixture явно SYNTHETIC.")
        if value["scope"] in {"SOURCE_BYTE_IO", "NATIVE_METADATA_IO", "NATIVE_PLANE_IO", "NATIVE_PLANE_COLLECTION_IO", "INPUT_CACHE_COPY_IO"}:
            require(value["environment_kind"] in {"REAL", "SYNTHETIC"}, "Byte IO requires explicit raw-data namespace.")
        if value["environment_kind"] == "REAL":
            require(value["scope"] in {"SOURCE_BYTE_IO", "NATIVE_METADATA_IO", "NATIVE_PLANE_IO", "NATIVE_PLANE_COLLECTION_IO", "INPUT_CACHE_COPY_IO", "LOCAL_PRODUCT", "COMMON_PRODUCT", "RESEARCH"}, "REAL namespace mismatch.")
        require(isinstance(value["task_spec"], dict) and text(value["task_spec"].get("operation")),
                "Нужна immutable versioned operation spec.")
        require(value["parent_id"] is None or identifier(value["parent_id"]), "Некорректный parent ID.")
        require(ids(value["expected_child_ids"]) and value["id"] not in value["expected_child_ids"],
                "Нужен exact frozen child inventory.")
        if value["expected_child_ids"]:
            require(value["task_spec"]["operation"] == "job-group/1" and not value["expected_artifacts"],
                    "Только group имеет child inventory и не выдумывает scientific outputs.")
        require(isinstance(value["dependencies"], list), "Dependencies должны быть explicit list.")
        seen = set()
        for dependency in value["dependencies"]:
            closed(dependency, {"job_id", "task_spec_sha256", "artifact_ids"})
            require(identifier(dependency["job_id"]) and dependency["job_id"] != value["id"] and
                    dependency["job_id"] not in seen and sha(dependency["task_spec_sha256"]) and ids(dependency["artifact_ids"]),
                    "Некорректная/повторная/self dependency.")
            seen.add(dependency["job_id"])
        lease = value["lease_policy"]
        closed(lease, {"heartbeat_seconds", "expiry_seconds"})
        require(type(lease["heartbeat_seconds"]) is int and type(lease["expiry_seconds"]) is int and
                0 < lease["heartbeat_seconds"] < lease["expiry_seconds"] <= 86400,
                "Нужны explicit bounded heartbeat/lease intervals.")
        retry = value["retry_policy"]
        closed(retry, {"max_attempts", "transient_error_codes"})
        require(type(retry["max_attempts"]) is int and 1 <= retry["max_attempts"] <= 100 and
                ids(retry["transient_error_codes"]) and set(retry["transient_error_codes"]) <= TRANSIENT_ERRORS,
                "Retry разрешён лишь для classified transient ошибок; OOM/input/policy не меняют науку.")
        require(isinstance(value["expected_artifacts"], list), "Нужен exact artifact inventory.")
        artifact_ids = set()
        for raw in value["expected_artifacts"]:
            artifact = ArtifactSpec.from_dict(raw).to_dict()
            aid = artifact["metadata"]["id"]
            require(aid not in artifact_ids and artifact["metadata"]["environment_kind"] == value["environment_kind"] and
                    artifact["task_spec_sha256"] == hash_value(value["task_spec"]),
                    "Expected artifact должен совпадать с exact task/environment; IDs уникальны.")
            artifact_ids.add(aid)
        # Canonicalization rejects NaN/unsupported task values without coercion.
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def task_spec_sha256(self):
        return hash_value(self.to_dict()["task_spec"])

    @property
    def logical_id(self):
        value = self.to_dict()
        return hash_value({k: value[k] for k in ("logical_key", "namespace_id", "scope", "environment_kind")} |
                          {"task_spec_sha256": self.task_spec_sha256})


@dataclass(frozen=True)
class JobsView:
    data_json: str

    @classmethod
    def from_dict(cls, value, *, environment_kind):
        closed(value, {"jobs", "worker_dispatch", "scientific_qualification"})
        require(value["worker_dispatch"] == "NOT_QUALIFIED" and value["scientific_qualification"] == "NOT_RUN",
                "Queue metadata не является worker/scientific admission.")
        require(isinstance(value["jobs"], list), "Нужен actual jobs list.")
        identities = set()
        for raw in value["jobs"]:
            record = JobRecord.from_dict(raw).to_dict()
            require(record["environment_kind"] == environment_kind and record["id"] not in identities,
                    "Job list namespace/ID mismatch.")
            identities.add(record["id"])
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)
