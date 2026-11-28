"""Prepare an exact queue command from declared metadata; never read raw bytes."""
from dataclasses import dataclass
from pathlib import Path

from .contracts import canonical, closed, identifier, require, validate_command
from .queue_contract import hash_value, JobSpec
from .records import sha
from .sources import load_profile
from .registry import RegistryStore
from .source_registry import inventory_view
from .source_byte_binding import make_byte_plan, DeclaredBytePlan, _absolute_root
from .byte_io_profile import current_plan
from .byte_io_operation import byte_job_spec



@dataclass(frozen=True)
class PrepareByteJobRequest:
    """Closed metadata request shared by the server and UI."""
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "source_fingerprint",
            "environment_kind", "expected_registry_revision", "expected_manifest_revision",
            "source_revision_id", "source_directory", "chunk_bytes", "max_file_bytes",
            "job_id", "command_id", "expected_queue_revision"})
        require(value["schema_version"] == "prepare-byte-job-request/1",
                "Exact byte preparation request schema required.")
        require(value["environment_kind"] in {"REAL", "SYNTHETIC"},
                "Explicit REAL/SYNTHETIC namespace required.")
        require(all(identifier(value[k]) for k in
                    ("namespace_id", "source_revision_id", "job_id", "command_id")),
                "Explicit preparation identifiers required.")
        require(all(sha(value[k]) for k in ("source_fingerprint", "expected_registry_revision",
                    "expected_manifest_revision", "expected_queue_revision")),
                "Full preparation revisions required.")
        _absolute_root(value["source_directory"])
        require(type(value["chunk_bytes"]) is int and 1 <= value["chunk_bytes"] <= 8388608,
                "Explicit chunk_bytes 1..8MiB required.")
        require(type(value["max_file_bytes"]) is int and 0 <= value["max_file_bytes"] < 2**63,
                "Explicit nonnegative max_file_bytes required.")
        require(len(canonical(value).encode()) <= 65536, "Preparation request too large.",
                code="COMMAND_TOO_LARGE", status=413)
        return cls(canonical(value))

    def to_dict(self):
        import json
        return json.loads(self.data_json)


@dataclass(frozen=True)
class _PreparedNamespace:
    # Identity fields only; no runtime or scientific qualification.
    project_id: str
    source_fingerprint: str


@dataclass(frozen=True)
class PreparedByteJob:
    """Immutable local draft, not a server receipt or an admission grant."""
    data_json: str

    def to_dict(self):
        import json
        return json.loads(self.data_json)

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "source_fingerprint",
            "environment_kind", "method", "path", "command", "command_sha256", "plan_sha256",
            "submission", "queue_revision_freshness", "source_io", "native_czi_decoder",
            "scientific_execution"})
        constants = dict(schema_version="prepared-byte-job/1", method="POST", path="/v1/jobs",
            submission="NOT_SUBMITTED", queue_revision_freshness="NOT_REVALIDATED",
            source_io="NOT_RUN", native_czi_decoder="NOT_RUN", scientific_execution="NOT_RUN")
        require(all(value[k] == v for k, v in constants.items()),
                "Prepared byte job cannot claim submission or execution.")
        require(identifier(value["namespace_id"]) and sha(value["source_fingerprint"])
                and value["environment_kind"] in {"REAL", "SYNTHETIC"},
                "Exact prepared byte namespace required.")
        command = value["command"]
        validate_command(command)
        closed(command["payload"], {"spec", "desired_intent"})
        spec = JobSpec.from_dict(command["payload"]["spec"]).to_dict()
        closed(spec["task_spec"], {"operation", "plan"})
        plan = DeclaredBytePlan.from_dict(spec["task_spec"]["plan"])
        identity = _PreparedNamespace(value["namespace_id"], value["source_fingerprint"])
        require(command["payload"] == dict(spec=byte_job_spec(identity, plan, spec["id"]),
                                           desired_intent="RUN")
                and command["environment_kind"] == value["environment_kind"]
                == plan.to_dict()["source_record"]["environment_kind"]
                and value["namespace_id"] == plan.to_dict()["namespace_id"]
                and value["source_fingerprint"] == plan.to_dict()["source_fingerprint"]
                and value["command_sha256"] == hash_value(command)
                and value["plan_sha256"] == plan.plan_sha256,
                "Prepared byte command/hash/namespace differs from its exact plan.")
        require(len(canonical(value).encode()) <= 131072, "Prepared byte response too large.")
        return cls(canonical(value))

    def require_request(self, request, *, project_id, expected_plan_sha256):
        request = PrepareByteJobRequest.from_dict(request.to_dict()).to_dict()
        value = self.to_dict()
        command = value["command"]
        plan = command["payload"]["spec"]["task_spec"]["plan"]
        bindings = {
            "namespace_id": "namespace_id", "source_fingerprint": "source_fingerprint",
            "registry_revision": "expected_registry_revision",
            "source_manifest_revision": "expected_manifest_revision",
            "root": "source_directory", "chunk_bytes": "chunk_bytes",
            "max_file_bytes": "max_file_bytes"}
        require(sha(expected_plan_sha256) and value["plan_sha256"] == expected_plan_sha256
                and plan["project_id"] == project_id
                and all(plan[k] == request[v] for k, v in bindings.items())
                and plan["source_record"]["id"] == request["source_revision_id"]
                and value["environment_kind"] == request["environment_kind"]
                and command["command_id"] == request["command_id"]
                and command["expected_revision"] == request["expected_queue_revision"]
                and command["payload"]["spec"]["id"] == request["job_id"],
                "Prepared response differs from the original request/local plan.",
                code="PREPARED_BYTE_REQUEST_MISMATCH", status=409)
        return self


def prepare_registered_byte_job(*, profile, registry, environment_kind,
                                project_id, expected_registry_revision, expected_manifest_revision,
                                source_revision_id, source_directory, chunk_bytes, max_file_bytes,
                                job_id, command_id, expected_queue_revision):
    """Prepare using the existing sole writer; no source IO or queue mutation."""
    require(environment_kind in {"REAL", "SYNTHETIC"},
            "Byte command requires explicit REAL/SYNTHETIC namespace.")
    require(isinstance(expected_queue_revision, str) and len(expected_queue_revision) == 64
            and all(c in "0123456789abcdef" for c in expected_queue_revision),
            "Explicit current queue revision required.")
    require(registry.environment_kind == environment_kind,
            "Preparation namespace differs from the active writer.",
            code="PREPARE_CONTEXT_MISMATCH", status=409)
    revision, state = registry._state()
    require(revision == expected_registry_revision, "Registry input changed.",
            code="STALE_BYTE_PLAN", status=409)
    inventory = inventory_view(state, project_id)
    require(inventory["source_manifest_revision"] == expected_manifest_revision,
            "Source manifest changed.", code="STALE_BYTE_PLAN", status=409)
    plan = make_byte_plan(inventory, source_revision_id=source_revision_id,
        namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
        registry_revision=revision, root=str(source_directory),
        chunk_bytes=chunk_bytes, max_file_bytes=max_file_bytes)
    # This checks only registered metadata, including full declared SHA and size.
    plan = current_plan(registry, profile, plan)
    command = dict(command_id=command_id, expected_revision=expected_queue_revision,
                   environment_kind=environment_kind,
                   payload=dict(spec=byte_job_spec(profile, plan, job_id), desired_intent="RUN"))
    validate_command(command)
    require(len(canonical(command).encode()) <= 65536,
            "Prepared command exceeds the existing HTTP command byte limit.",
            code="COMMAND_TOO_LARGE", status=413)
    value = dict(schema_version="prepared-byte-job/1", namespace_id=profile.project_id,
        source_fingerprint=profile.source_fingerprint, environment_kind=environment_kind,
        method="POST", path="/v1/jobs", command=command, command_sha256=hash_value(command),
        plan_sha256=plan.plan_sha256, submission="NOT_SUBMITTED",
        queue_revision_freshness="NOT_REVALIDATED",
        source_io="NOT_RUN", native_czi_decoder="NOT_RUN", scientific_execution="NOT_RUN")
    return PreparedByteJob.from_dict(value)


def prepare_byte_job(*, root, workspace, expected_fingerprint, environment_kind,
                     project_id, expected_registry_revision, expected_manifest_revision,
                     source_revision_id, source_directory, chunk_bytes, max_file_bytes,
                     job_id, command_id, expected_queue_revision):
    require(environment_kind in {"REAL", "SYNTHETIC"},
            "Byte command requires explicit REAL/SYNTHETIC namespace.")
    workspace = Path(workspace)
    require(workspace.is_dir() and (workspace / "registry.sqlite3").is_file(),
            "Existing registered workspace required; no discovery or implicit registration.",
            code="REGISTERED_SOURCE_WORKSPACE_REQUIRED")
    profile = load_profile(Path(root), expected_fingerprint=expected_fingerprint)
    with RegistryStore(workspace, environment_kind=environment_kind) as registry:
        return prepare_registered_byte_job(profile=profile, registry=registry,
            environment_kind=environment_kind, project_id=project_id,
            expected_registry_revision=expected_registry_revision,
            expected_manifest_revision=expected_manifest_revision,
            source_revision_id=source_revision_id, source_directory=source_directory,
            chunk_bytes=chunk_bytes, max_file_bytes=max_file_bytes, job_id=job_id,
            command_id=command_id, expected_queue_revision=expected_queue_revision)
