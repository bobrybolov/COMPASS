"""Bounded local cache capacity observation over explicit immutable copy plans.

No source stat/read, cache creation, copy, queue mutation or worker admission.
Declared manifest identity is not verified raw identity or cohort completeness.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import stat

from .contracts import ContractError, canonical, closed, require
from .input_copy_contract import InputCacheCopyPlan, assess_input_copy_capacity, MANIFEST_BYTES
from .records import sha
from .registry import assert_local_filesystem

MAX_PLANS = 128
REQUEST_BYTES = 65536
FLAGS = dict(copy_execution="NOT_RUN", source_io="NOT_RUN",
    source_registration="NOT_PERFORMED", worker_admission="NOT_GRANTED",
    current_original_source_freshness="NOT_REVALIDATED",
    input_manifest_validation="DECLARATION_ONLY", unselected_scope="NOT_EVALUATED",
    biological_assignment="NOT_VERIFIED_BY_PREFLIGHT",
    native_reader="NOT_RUN", scientific_execution="NOT_RUN",
    quota_and_future_space="NOT_ESTABLISHED")


@dataclass(frozen=True)
class InputCopyPreflightRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "workspace_revision", "expected_registry_revision", "plans"})
        require(value["schema_version"] == "input-copy-preflight-request/1"
            and sha(value["workspace_revision"]) and sha(value["expected_registry_revision"]),
            "Original workspace and registry revisions required.")
        require(isinstance(value["plans"], list) and 1 <= len(value["plans"]) <= MAX_PLANS,
            "Select an explicit bounded nonempty copy plan set.")
        plans = [InputCacheCopyPlan.from_dict(p) for p in value["plans"]]
        rows = [p.to_dict() for p in plans]
        shared = ("namespace_id", "source_fingerprint", "biological_project_id", "environment_kind",
                  "input_manifest_revision", "destination_root", "destination_root_identity",
                  "destination_reserve_bytes")
        require(all(all(row[k] == rows[0][k] for k in shared) for row in rows),
            "All selected copies must share original context, input manifest and destination reserve.")
        locators = [(r["source_root"], r["source_record"]["relative_path"]) for r in rows]
        require(len(set(locators)) == len(locators),
            "One selected source path cannot be counted twice.")
        body = canonical(value)
        require(len(body.encode()) <= REQUEST_BYTES, "Copy preflight request byte limit.",
                code="INPUT_COPY_PREFLIGHT_LIMIT", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

    @property
    def plans(self):
        return tuple(InputCacheCopyPlan.from_dict(p) for p in self.to_dict()["plans"])


def _capacity(request, available_bytes):
    rows = [p.to_dict() for p in request.plans]
    # The one-copy primitive reserves two bounded metadata records. For a set,
    # account for that bound per copy, with the caller's explicit reserve once.
    requested = rows[0]["destination_reserve_bytes"]
    extra = (len(rows) - 1) * 2 * MANIFEST_BYTES
    observed = assess_input_copy_capacity(
        [p["source_record"]["identity"]["size_bytes"] for p in rows],
        reusable_bytes=0, available_bytes=available_bytes, reserve_bytes=requested + extra)
    return dict(state=observed["state"], selected_file_count=len(rows),
        declared_source_bytes=observed["known_source_bytes"],
        reusable_bytes=0, reuse_evaluation="NOT_PERFORMED",
        requested_destination_reserve_bytes=requested,
        copy_metadata_reserve_bytes=2 * MANIFEST_BYTES * len(rows),
        required_free_bytes=observed["required_free_bytes"],
        observed_available_bytes=observed["observed_available_bytes"],
        qualification="OBSERVATION_ONLY_NO_RESERVATION")


@dataclass(frozen=True)
class InputCopyPreflight:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "request", "request_sha256", "plan_sha256s",
                       "physical_destination", "capacity"} | set(FLAGS))
        require(value["schema_version"] == "input-copy-preflight/1"
            and all(value[k] == v for k, v in FLAGS.items()),
            "Preflight cannot grant execution, source identity or science.")
        request = InputCopyPreflightRequest.from_dict(value["request"])
        require(value["request_sha256"] == request.sha256
            and value["plan_sha256s"] == [p.sha256 for p in request.plans],
            "Preflight must retain every exact original copy plan in order.")
        physical = value["physical_destination"]
        closed(physical, {"filesystem", "root_identity", "root_binding", "mount_read_only"})
        require(isinstance(physical["filesystem"], str) and physical["filesystem"] in {"ext4", "xfs", "btrfs"}
            and physical["root_binding"] == "PATH_DEVICE_INODE_NOT_ATOMIC_RESERVATION"
            and physical["mount_read_only"] is False
            and physical["root_identity"] == request.plans[0].to_dict()["destination_root_identity"],
            "Preflight destination support is not established.")
        capacity = value["capacity"]
        require(isinstance(capacity, dict)
            and type(capacity.get("observed_available_bytes")) is int
            and capacity["observed_available_bytes"] >= 0
            and capacity == _capacity(request, capacity["observed_available_bytes"]),
            "Preflight capacity must reproduce the complete selected set and per-copy metadata bound.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

    def require_request(self, request):
        original = InputCopyPreflightRequest.from_dict(request.to_dict())
        require(self.to_dict()["request"] == original.to_dict()
            and self.to_dict()["request_sha256"] == original.sha256,
            "Preflight belongs to a different original selection/context.",
            code="INPUT_COPY_PREFLIGHT_MISMATCH", status=409)
        return self


def _observe_destination(plan):
    root = Path(plan["destination_root"])
    expected = plan["destination_root_identity"]
    fd = None
    try:
        require(root.resolve() == root and not root.is_symlink(),
            "Copy cache path alias is not supported.",
            code="INPUT_COPY_DESTINATION_CHANGED", status=409)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        info = os.fstat(fd)
        identity = dict(device=info.st_dev, inode=info.st_ino)
        require(identity == expected and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) & 0o077 == 0,
            "Private owned cache destination identity differs.",
            code="INPUT_COPY_DESTINATION_CHANGED", status=409)
        try:
            filesystem = assert_local_filesystem(root)
        except ContractError as error:
            raise ContractError("INPUT_COPY_DESTINATION_UNSUPPORTED",
                "Input cache requires an established local persistent filesystem.",
                status=501, category="SUPPORT") from error
        require(filesystem in {"ext4", "xfs", "btrfs"},
            "Input cache requires local ext4/xfs/btrfs, not shared or volatile storage.",
            code="INPUT_COPY_DESTINATION_UNSUPPORTED", status=501, category="SUPPORT")
        space = os.fstatvfs(fd)
        require(not space.f_flag & os.ST_RDONLY, "Input cache mount is read-only.",
                code="INPUT_COPY_DESTINATION_READ_ONLY", status=409)
        available = space.f_bavail * space.f_frsize
        require(type(available) is int and available >= 0 and space.f_frsize > 0,
            "Available filesystem bytes could not be established.",
            code="INPUT_COPY_CAPACITY_UNKNOWN", status=409)
        current = root.lstat()
        require(root.resolve() == root
            and dict(device=current.st_dev, inode=current.st_ino) == identity
            and current.st_uid == info.st_uid and current.st_mode == info.st_mode,
            "Input cache binding changed during observation.",
            code="INPUT_COPY_DESTINATION_CHANGED", status=409)
        return dict(filesystem=filesystem, root_identity=identity,
            root_binding="PATH_DEVICE_INODE_NOT_ATOMIC_RESERVATION", mount_read_only=False), available
    except OSError as error:
        raise ContractError("INPUT_COPY_DESTINATION_UNAVAILABLE",
            "Input cache directory could not be observed; source files were not read.",
            status=409, category="RUNTIME") from error
    finally:
        if fd is not None:
            os.close(fd)


def preflight_input_copy(*, profile, registry, project_id, workspace_revision, request):
    request = InputCopyPreflightRequest.from_dict(request.to_dict())
    body = request.to_dict()
    row = request.plans[0].to_dict()
    require(row["namespace_id"] == profile.project_id
        and row["source_fingerprint"] == profile.source_fingerprint
        and row["environment_kind"] == registry.environment_kind
        and row["biological_project_id"] == project_id
        and body["workspace_revision"] == workspace_revision,
        "Copy preflight original recipient differs.",
        code="INPUT_COPY_PREFLIGHT_MISMATCH", status=409)
    current = registry.read()
    require(current["revision"] == body["expected_registry_revision"],
        "Registry changed before copy preflight.",
        code="STALE_REVISION", status=409)
    require(project_id in current["data"]["projects"], "Biological project not registered.",
            code="NOT_FOUND", status=404)
    physical, available = _observe_destination(row)
    return InputCopyPreflight.from_dict(dict(schema_version="input-copy-preflight/1",
        request=body, request_sha256=request.sha256,
        plan_sha256s=[p.sha256 for p in request.plans],
        physical_destination=physical, capacity=_capacity(request, available), **FLAGS))
