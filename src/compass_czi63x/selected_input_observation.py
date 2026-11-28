"""Explicit saved-FILES stat observation, never source-byte or scientific execution.

Configuration is inert until an exactly bound request. No directory enumeration,
root creation, image reader, hash of source bytes or worker admission is performed.
"""
from dataclasses import dataclass
from hashlib import sha256
import errno
import json
import os
from pathlib import Path, PurePosixPath
import stat

from .contracts import ContractError, canonical, closed, identifier, integer, require, snapshot
from .input_copy_contract import InputCacheCopyPlan
from .input_copy_preflight import _observe_destination
from .queue_contract import hash_value
from .records import sha
from .source_scan import DIRECTORY_FLAGS, IDENTITY_KEYS, _identity, _root_identity, eligible_filename

FLAGS = dict(source_byte_read="NOT_RUN", native_reader="NOT_RUN", format_validation="NOT_RUN",
             source_registration="NOT_PERFORMED", copy_execution="NOT_RUN",
             admission="NOT_GRANTED", scientific_execution="NOT_RUN")
CONFIG_KEYS = {"schema_version", "id", "namespace_id", "source_fingerprint", "environment_kind",
               "source_root", "allowed_relative_paths", "destination_root", "max_selected_files",
               "max_file_bytes", "chunk_bytes", "max_step_bytes", "destination_reserve_bytes"}
REQUEST_KEYS = {"schema_version", "request_id", "workspace_revision", "expected_registry_revision",
                "expected_selection_revision", "selection_id"}
MANIFEST_KEYS = ("request", "configuration_revision", "namespace_id", "project_id", "source_fingerprint",
                 "environment_kind", "selection_sha256", "source_root", "source_root_identity",
                 "source_root_error", "destination_root", "destination_root_identity",
                 "destination_error", "rows")
ROW_REASONS = {"CANDIDATE_STAT_ONLY", "DUPLICATE_LITERAL_PATH", "OUTSIDE_CONFIGURED_ROOT",
               "PATH_NOT_ALLOWED", "FILENAME_FILTER", "SYMLINK_NOT_FOLLOWED", "NON_REGULAR_FILE",
               "FILE_SIZE_LIMIT", "SOURCE_ROOT_UNAVAILABLE", "SOURCE_ROOT_CHANGED"}


def _absolute(value):
    return (isinstance(value, str) and value.startswith("/") and value != "/"
            and os.path.normpath(value) == value and len(os.fsencode(value)) <= 4096
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def _relative(value):
    return (isinstance(value, str) and 0 < len(value) <= 4096
            and all(p not in {"", ".", ".."} for p in value.split("/"))
            and not value.startswith("/") and all(ord(c) >= 32 and ord(c) != 127 for c in value))


@dataclass(frozen=True)
class SelectedInputObservationConfiguration:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, CONFIG_KEYS)
        require(value["schema_version"] == "selected-input-observation-configuration/1"
                and all(identifier(value[k]) and len(value[k]) <= 128 for k in ("id", "namespace_id"))
                and sha(value["source_fingerprint"]) and isinstance(value["environment_kind"], str)
                and value["environment_kind"] in {"REAL", "SYNTHETIC"},
                "Explicit observation configuration identity required.")
        require(_absolute(value["source_root"]) and _absolute(value["destination_root"]),
                "Explicit normalized absolute roots required; no automatic path remapping.")
        source, destination = Path(value["source_root"]), Path(value["destination_root"])
        require(source != destination and source not in destination.parents and destination not in source.parents,
                "Original source and private cache trees must be separate.")
        allowed = value["allowed_relative_paths"]
        require(isinstance(allowed, list) and 1 <= len(allowed) <= 512
                and all(_relative(p) for p in allowed) and len(allowed) == len(set(allowed)),
                "Explicit bounded unique allowed relative paths required.")
        require(type(value["max_selected_files"]) is int and 1 <= value["max_selected_files"] <= 128
                and type(value["max_file_bytes"]) is int and 0 <= value["max_file_bytes"] < 2**63
                and type(value["chunk_bytes"]) is int and 1 <= value["chunk_bytes"] <= 8388608
                and type(value["max_step_bytes"]) is int
                and value["chunk_bytes"] <= value["max_step_bytes"] <= 268435456
                and integer(value["destination_reserve_bytes"]),
                "Explicit finite engineering file/copy budgets required.")
        body = canonical(value)
        require(len(body.encode()) <= 65536, "Observation configuration byte bound.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return sha256(self.data_json.encode()).hexdigest()


@dataclass(frozen=True)
class SelectedInputObservationRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, REQUEST_KEYS)
        require(value["schema_version"] == "selected-input-observation-request/1"
                and all(identifier(value[k]) and len(value[k]) <= 128 for k in ("request_id", "selection_id"))
                and all(sha(value[k]) for k in
                        ("workspace_revision", "expected_registry_revision", "expected_selection_revision")),
                "Exact saved selection, request and workspace/registry/selection revisions required.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return sha256(self.data_json.encode()).hexdigest()


def capability(configuration, *, namespace_id, source_fingerprint, environment_kind, error=None):
    config = None if configuration is None else SelectedInputObservationConfiguration.from_dict(configuration.to_dict())
    return dict(schema_version="selected-input-observation-status/1",
                configuration_state="BLOCKED" if error else "AVAILABLE" if config else "NOT_CONFIGURED",
                configuration_revision=None if config is None else config.sha256,
                configuration=None if config is None else config.to_dict(),
                namespace_id=namespace_id, source_fingerprint=source_fingerprint, environment_kind=environment_kind,
                operation="STAT_ONLY", reason_code=error or ("SELECTED_INPUT_OBSERVATION_CONFIGURED" if config
                    else "SELECTED_INPUT_OBSERVATION_CONFIGURATION_REQUIRED"), **FLAGS)


def _manifest(value):
    return hash_value({k: value[k] for k in MANIFEST_KEYS})


def _plans(value):
    if value["source_root_error"] is not None or value["destination_error"] is not None:
        return []
    config = value["configuration"]
    result = []
    for row in value["rows"]:
        if row["state"] != "OBSERVED":
            continue
        plan = dict(schema_version="input-cache-copy-plan/1", namespace_id=value["namespace_id"],
                    source_fingerprint=value["source_fingerprint"], biological_project_id=value["project_id"],
                    environment_kind=value["environment_kind"], input_manifest_revision=value["input_manifest_revision"],
                    source_root=value["source_root"], source_root_identity=value["source_root_identity"],
                    source_record=dict(relative_path=row["relative_path"], kind="FILE", eligibility="ELIGIBLE",
                                       reason="FILENAME_AND_STAT_ONLY_NOT_FORMAT_VERIFIED", identity=row["identity"]),
                    expected_sha256=None, destination_root=value["destination_root"],
                    destination_root_identity=value["destination_root_identity"],
                    execution_generation=value["request"]["request_id"],
                    **{k: config[k] for k in ("max_file_bytes", "chunk_bytes", "max_step_bytes", "destination_reserve_bytes")})
        result.append(InputCacheCopyPlan.from_dict(plan).to_dict())
    return result


@dataclass(frozen=True)
class SelectedInputObservation:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        keys = {"schema_version", "request", "request_sha256", "configuration", "configuration_revision",
                "namespace_id", "project_id", "source_fingerprint", "environment_kind", "selection_sha256",
                "source_root", "source_root_identity", "source_root_error", "destination_root",
                "destination_root_identity", "destination_error", "destination_available_bytes", "rows",
                "input_manifest_revision", "copy_plans", "source_stat", "expected_file_count",
                "expected_acquisition_scope"} | set(FLAGS)
        closed(value, keys)
        config = SelectedInputObservationConfiguration.from_dict(value["configuration"])
        request = SelectedInputObservationRequest.from_dict(value["request"])
        c = config.to_dict()
        require(value["schema_version"] == "selected-input-observation/1"
                and all(value[k] == v for k, v in FLAGS.items())
                and value["request_sha256"] == request.sha256 and value["configuration_revision"] == config.sha256
                and all(value[k] == c[k] for k in
                        ("namespace_id", "source_fingerprint", "environment_kind", "source_root", "destination_root"))
                and identifier(value["project_id"]) and sha(value["selection_sha256"])
                and value["expected_file_count"] is None and value["expected_acquisition_scope"] == "UNKNOWN",
                "Observation context differs or promotes stat to source/scientific acceptance.")
        for identity, error in (("source_root_identity", "source_root_error"),
                                ("destination_root_identity", "destination_error")):
            item = value[identity]
            require(value[error] is None or isinstance(value[error], str), "Explicit root failure reason required.")
            if item is None:
                require(value[error] is not None, "Unknown root identity needs a reason.")
            else:
                closed(item, {"device", "inode"})
                require(all(integer(v) for v in item.values()), "Observed root identity required.")
        require(value["destination_available_bytes"] is None or integer(value["destination_available_bytes"]),
                "Unknown available capacity must remain null.")
        require((value["destination_error"] is None) ==
                    (value["destination_available_bytes"] is not None),
                "Destination capacity needs a numeric observation or an explicit unavailable reason.")
        require(isinstance(value["rows"], list) and 1 <= len(value["rows"]) <= c["max_selected_files"],
                "Complete bounded selected-row denominator required.")
        seen = set()
        for row in value["rows"]:
            closed(row, {"literal_path", "relative_path", "state", "reason_code", "identity"})
            require(isinstance(row["literal_path"], str) and row["literal_path"].startswith("/")
                    and (row["relative_path"] is None or _relative(row["relative_path"]))
                    and isinstance(row["state"], str) and row["state"] in {"OBSERVED", "EXCLUDED", "ERROR"}
                    and isinstance(row["reason_code"], str)
                    and (row["reason_code"] in ROW_REASONS
                         or row["reason_code"] in {"SOURCE_STAT_" + n for n in errno.errorcode.values()}),
                    "Unknown or malformed selected source row.")
            identity = row["identity"]
            if identity is not None:
                closed(identity, IDENTITY_KEYS)
                require(all(integer(identity[k]) for k in ("device", "inode", "size_bytes"))
                        and all(type(identity[k]) is int for k in ("mtime_ns", "ctime_ns")),
                        "Complete observed source stat identity required.")
            if row["state"] == "OBSERVED":
                require(identity is not None and row["reason_code"] == "CANDIDATE_STAT_ONLY"
                        and row["relative_path"] in c["allowed_relative_paths"]
                        and row["literal_path"] == c["source_root"] + "/" + row["relative_path"]
                        and eligible_filename(PurePosixPath(row["relative_path"]).name)
                        and identity["size_bytes"] <= c["max_file_bytes"]
                        and row["literal_path"] not in seen,
                        "Eligible source observation is not supported by its exact path/stat.")
            seen.add(row["literal_path"])
        expected_stat = "ERROR" if value["source_root_error"] else (
            "PARTIAL" if any(r["state"] == "ERROR" for r in value["rows"]) else "OBSERVED")
        require(value["source_stat"] == expected_stat
                and value["input_manifest_revision"] == _manifest(value)
                and value["copy_plans"] == _plans(value),
                "Observation manifest/copy plans must reproduce actual retained rows and configured budgets.")
        body = canonical(value)
        require(len(body.encode()) <= 1048576, "Complete observation response exceeds finite transport bound.",
                code="SELECTED_INPUT_OBSERVATION_LIMIT", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return sha256(self.data_json.encode()).hexdigest()


def _stat_selected(fd, relative):
    parts = relative.split("/")
    current = os.dup(fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=current)
            os.close(current)
            current = child
        info = os.stat(parts[-1], dir_fd=current, follow_symlinks=False)
        return info
    finally:
        os.close(current)


def observe_selected_inputs(*, configuration, request, profile, registry, selections, project_id, workspace_revision):
    config = SelectedInputObservationConfiguration.from_dict(configuration.to_dict())
    request = SelectedInputObservationRequest.from_dict(request.to_dict())
    c, r = config.to_dict(), request.to_dict()
    require(c["namespace_id"] == profile.project_id and c["source_fingerprint"] == profile.source_fingerprint
            and c["environment_kind"] == registry.environment_kind and r["workspace_revision"] == workspace_revision,
            "Observation configuration/request belongs to another recipient.",
            code="SELECTED_INPUT_OBSERVATION_CONTEXT_MISMATCH", status=409)
    current = registry.read()
    require(current["revision"] == r["expected_registry_revision"], "Registry changed before source stat.",
            code="STALE_REVISION", status=409)
    require(project_id in current["data"]["projects"], "Project not found.", code="NOT_FOUND", status=404)
    inventory = selections.read(project_id)
    require(inventory["revision"] == r["expected_selection_revision"], "Saved selections changed before stat.",
            code="SELECTED_INPUT_SELECTION_CHANGED", status=409)
    items = [i for i in inventory["data"]["items"] if i["intent"]["id"] == r["selection_id"]]
    require(len(items) == 1 and items[0]["source_binding"] == "CURRENT",
            "Exactly one current saved selection is required.", code="SELECTED_INPUT_SELECTION_CHANGED", status=409)
    intent = items[0]["intent"]
    require(intent["selection"]["mode"] == "FILES", "Only explicit FILES are supported; no recursive scan.",
            code="SELECTED_INPUT_MODE_UNSUPPORTED", status=501, category="SUPPORT")
    paths = intent["selection"]["paths"]
    require(len(paths) <= c["max_selected_files"], "Selected file count exceeds configured bound.",
            code="SELECTED_INPUT_OBSERVATION_LIMIT", status=413)
    rows, seen = [], set()
    for path in paths:
        try:
            relative = str(PurePosixPath(path).relative_to(c["source_root"]))
        except ValueError:
            relative = None
        row = dict(literal_path=path, relative_path=relative if _relative(relative) else None,
                   state="EXCLUDED", reason_code="OUTSIDE_CONFIGURED_ROOT", identity=None)
        if path in seen:
            row["reason_code"] = "DUPLICATE_LITERAL_PATH"
        elif row["relative_path"] is not None and path == c["source_root"] + "/" + relative:
            row["reason_code"] = "PATH_NOT_ALLOWED" if relative not in c["allowed_relative_paths"] else (
                "FILENAME_FILTER" if not eligible_filename(PurePosixPath(relative).name) else "CANDIDATE_STAT_ONLY")
        seen.add(path)
        rows.append(row)
    value = dict(schema_version="selected-input-observation/1", request=r, request_sha256=request.sha256,
                 configuration=c, configuration_revision=config.sha256, namespace_id=profile.project_id,
                 project_id=project_id, source_fingerprint=profile.source_fingerprint,
                 environment_kind=registry.environment_kind, selection_sha256=hash_value(intent),
                 source_root=c["source_root"], source_root_identity=None, source_root_error=None,
                 destination_root=c["destination_root"], destination_root_identity=None,
                 destination_error=None, destination_available_bytes=None, rows=rows,
                 expected_file_count=None, expected_acquisition_scope="UNKNOWN", **FLAGS)
    fd = None
    try:
        # Observe only the explicit root and explicitly eligible selected leaves.
        require(Path(c["source_root"]).resolve() == Path(c["source_root"]), "Source root alias unsupported.",
                code="SOURCE_ROOT_UNAVAILABLE", status=409)
        fd = os.open(c["source_root"], DIRECTORY_FLAGS)
        value["source_root_identity"] = _root_identity(os.fstat(fd))
        for row in rows:
            if row["reason_code"] != "CANDIDATE_STAT_ONLY":
                continue
            try:
                info = _stat_selected(fd, row["relative_path"])
                row["identity"] = _identity(info)
                if stat.S_ISLNK(info.st_mode):
                    row["reason_code"] = "SYMLINK_NOT_FOLLOWED"
                elif not stat.S_ISREG(info.st_mode):
                    row["reason_code"] = "NON_REGULAR_FILE"
                elif info.st_size > c["max_file_bytes"]:
                    row["reason_code"] = "FILE_SIZE_LIMIT"
                else:
                    row["state"] = "OBSERVED"
            except OSError as error:
                row.update(state="ERROR", reason_code="SOURCE_STAT_" + errno.errorcode.get(error.errno, "EIO"))
        end = os.stat(c["source_root"], follow_symlinks=False)
        if _root_identity(end) != value["source_root_identity"] or not stat.S_ISDIR(end.st_mode):
            value["source_root_error"] = "SOURCE_ROOT_CHANGED"
    except (OSError, ContractError):
        value["source_root_error"] = "SOURCE_ROOT_UNAVAILABLE"
    finally:
        if fd is not None:
            os.close(fd)
    if value["source_root_error"] is not None:
        for row in rows:
            if row["reason_code"] == "CANDIDATE_STAT_ONLY":
                row.update(state="ERROR", identity=None, reason_code=value["source_root_error"])
    try:
        root_info = os.stat(c["destination_root"], follow_symlinks=False)
        physical, available = _observe_destination(dict(destination_root=c["destination_root"],
                                                       destination_root_identity=_root_identity(root_info)))
        value["destination_root_identity"] = physical["root_identity"]
        value["destination_available_bytes"] = available
    except (OSError, ContractError) as error:
        value["destination_error"] = getattr(error, "code", "INPUT_COPY_DESTINATION_UNAVAILABLE")
    value["source_stat"] = "ERROR" if value["source_root_error"] else (
        "PARTIAL" if any(row["state"] == "ERROR" for row in rows) else "OBSERVED")
    value["input_manifest_revision"] = _manifest(value)
    value["copy_plans"] = _plans(value)
    return SelectedInputObservation.from_dict(value)
