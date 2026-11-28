"""T02 documentary runtime evidence and T04 diagnostic observations; no admission policy."""
from __future__ import annotations
from copy import deepcopy
from pathlib import Path
from hashlib import sha256
import os
import shutil
import time

from .contracts import closed, require, integer, text, canonical
from .sources import parse_json

def _sha(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)

def validate_catalog(value):
    require(isinstance(value, dict), "Runtime catalog должен быть object.")
    version = value.get("schema_version")
    require(isinstance(version, str) and version in {"runtime-catalog/1", "runtime-catalog/2"},
            "Неподдерживаемый runtime catalog.")
    keys = {"schema_version", "source_fingerprint", "profiles", "unqualified_roles",
            "scientific_runtime_qualification", "worker_dispatch"}
    if version == "runtime-catalog/2":
        keys.add("evidence_source_binding")
    closed(value, keys)
    require(_sha(value["source_fingerprint"]), "Неверная source identity.")
    if version == "runtime-catalog/2":
        binding = value["evidence_source_binding"]
        closed(binding, {"status", "catalog_source_fingerprint", "catalog_sha256", "adoption_revision"})
        require(binding["status"] == "SOURCE_CHANGED_NOT_REVALIDATED"
                and all(_sha(binding[k]) for k in
                        ("catalog_source_fingerprint", "catalog_sha256", "adoption_revision"))
                and binding["catalog_source_fingerprint"] != value["source_fingerprint"],
                "Documentary adoption не является повторной qualification.")
    require(value["scientific_runtime_qualification"] == "NOT_QUALIFIED" and
            value["worker_dispatch"] == "NOT_QUALIFIED", "Catalog не разрешает scientific dispatch.")
    require(isinstance(value["profiles"], list) and isinstance(value["unqualified_roles"], list) and
            all(text(role) for role in value["unqualified_roles"]), "Нужны profiles/roles.")
    ids = set()
    for row in value["profiles"]:
        closed(row, {"profile_id", "role", "python", "lock", "installation", "import_compatibility",
                     "evidence", "current_availability", "scientific_qualification", "scope"})
        require(text(row["profile_id"]) and row["profile_id"] not in ids and text(row["role"]) and
                text(row["python"]) and text(row["scope"]), "Неверная runtime identity.")
        ids.add(row["profile_id"])
        closed(row["lock"], {"path", "sha256"})
        path = Path(row["lock"]["path"])
        require(not path.is_absolute() and ".." not in path.parts and _sha(row["lock"]["sha256"]),
                "Нужна относительная hash-locked reference.")
        require(row["installation"] in {"VERIFIED_AT_RECEIPT", "NOT_INSTALLED"} and
                row["import_compatibility"] in {"PASS_AT_RECEIPT", "NOT_RUN"}, "Неверные runtime evidence axes.")
        require(row["current_availability"] == "NOT_REVALIDATED" and
                row["scientific_qualification"] == "NOT_QUALIFIED",
                "Historical receipt не является live/scientific qualification.")
        require(isinstance(row["evidence"], list), "Нужны evidence references.")
        for receipt in row["evidence"]:
            closed(receipt, {"job_id", "exit_code", "actual_process_exited", "scope"})
            require(text(receipt["job_id"]) and type(receipt["exit_code"]) is int and receipt["exit_code"] == 0 and
                    receipt["actual_process_exited"] is True and text(receipt["scope"]),
                    "Неподтверждённый terminal receipt.")
        require(row["installation"] != "VERIFIED_AT_RECEIPT" or
                (row["evidence"] and row["import_compatibility"] == "PASS_AT_RECEIPT"),
                "Installation evidence отсутствует.")
        require(row["installation"] != "NOT_INSTALLED" or
                (not row["evidence"] and row["import_compatibility"] == "NOT_RUN"),
                "Candidate не имеет installation receipt.")
    return deepcopy(value)

def _runtime_json(path, label):
    # Bound document allocation; this never probes or imports a target runtime.
    with path.open("rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536, "Runtime document byte limit exceeded.",
            code="RUNTIME_DOCUMENT_LIMIT")
    return parse_json(raw, label), raw


def runtime_catalog(root, expected_fingerprint):
    require(_sha(expected_fingerprint), "Требуется exact expected source fingerprint.")
    path = Path(root) / "docs/implementation/environments/runtime-catalog.json"
    original, raw = _runtime_json(path, "runtime-catalog")
    value = validate_catalog(original)
    # The persisted v1 catalog is immutable historical evidence. Version2 is a
    # derived current-source view, only after an explicit digest-bound adoption.
    require(value["schema_version"] == "runtime-catalog/1",
            "Persisted runtime catalog должен сохранять исходную v1 evidence.",
            code="RUNTIME_CATALOG_ORIGIN_REQUIRED")
    if value["source_fingerprint"] != expected_fingerprint:
        adoption_path = path.with_name("runtime-catalog-adoption.json")
        try:
            adoption, adoption_raw = _runtime_json(adoption_path, "runtime-catalog-adoption")
        except FileNotFoundError:
            require(False, "Runtime catalog не принят для этой source revision.",
                    code="SOURCE_PROFILE_MISMATCH")
        closed(adoption, {"schema_version", "target_source_fingerprint",
                          "catalog_source_fingerprint", "catalog_sha256", "policy", "reason"})
        require(adoption["schema_version"] == "runtime-catalog-adoption/1"
                and adoption["policy"] == "DOCUMENTARY_CARRY_FORWARD_ONLY"
                and text(adoption["reason"]), "Недопустимая runtime adoption policy.",
                code="RUNTIME_ADOPTION_INVALID")
        require(adoption["target_source_fingerprint"] == expected_fingerprint
                and adoption["catalog_source_fingerprint"] == value["source_fingerprint"]
                and adoption["catalog_sha256"] == sha256(raw).hexdigest(),
                "Runtime adoption не совпадает с exact target/original catalog.",
                code="SOURCE_PROFILE_MISMATCH")
        value["schema_version"] = "runtime-catalog/2"
        value["evidence_source_binding"] = {
            "status": "SOURCE_CHANGED_NOT_REVALIDATED",
            "catalog_source_fingerprint": value["source_fingerprint"],
            "catalog_sha256": sha256(raw).hexdigest(),
            "adoption_revision": sha256(adoption_raw).hexdigest(),
        }
        value["source_fingerprint"] = expected_fingerprint
        value = validate_catalog(value)
    for row in value["profiles"]:
        lock = Path(root) / row["lock"]["path"]
        require(sha256(lock.read_bytes()).hexdigest() == row["lock"]["sha256"],
                "Runtime lock bytes изменились.", code="RUNTIME_LOCK_MISMATCH")
    return value

def observation(value, unit, reason=None):
    require(value is None or integer(value), "Ресурс должен быть целым неотрицательным.")
    require(text(unit) and ((value is None and text(reason)) or (value is not None and reason is None)),
            "Missing и numeric имеют разные reasons.")
    return {"availability": "UNAVAILABLE" if value is None else "NUMERIC",
            "value": value, "unit": unit, "reason": reason}

def memory_observations(body):
    values = {}
    try:
        for line in body.splitlines():
            name, raw = line.split(":", 1)
            if name in {"MemTotal", "MemAvailable"}:
                fields = raw.split()
                require(len(fields) == 2 and fields[1] == "kB" and fields[0].isdigit(),
                        "Неверные memory units.")
                require(name not in values, "Повторное memory field.")
                values[name] = int(fields[0]) * 1024
        total, available = values.get("MemTotal"), values.get("MemAvailable")
        if total is not None and available is not None:
            require(available <= total, "Available превышает total.")
    except (ValueError, TypeError):
        values = {}
    except Exception as exc:
        from .contracts import ContractError
        if not isinstance(exc, ContractError):
            raise
        values = {}
    return {key: observation(values.get(source), "byte",
                            "OS_MEMORY_FIELD_UNAVAILABLE" if source not in values else None)
            for key, source in (("total", "MemTotal"), ("available", "MemAvailable"))}

def resource_observation(workspace, filesystem):
    """Bounded standard-library OS reads; no subprocess, scientific import or grant."""
    try:
        memory = memory_observations(Path("/proc/meminfo").read_text())
    except OSError:
        memory = memory_observations("")
    logical = os.cpu_count()
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = None
    try:
        disk = shutil.disk_usage(workspace)
        storage = {name: observation(getattr(disk, name), "byte")
                   for name in ("total", "used", "free")}
    except OSError:
        storage = {name: observation(None, "byte", "WORKSPACE_DISK_UNAVAILABLE")
                   for name in ("total", "used", "free")}
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip() or None
    except OSError:
        boot = None
    try:
        devices = {"nvidia_nodes": sorted(str(p) for p in Path("/dev").glob("nvidia*")),
                   "dri_nodes": sorted(str(p) for p in Path("/dev/dri").glob("*")),
                   "availability": "OBSERVED"}
    except OSError:
        devices = {"nvidia_nodes": None, "dri_nodes": None, "availability": "UNAVAILABLE"}
    return {"schema_version": "resource-observation/1", "observation_kind": "LOCAL_OS_ENGINEERING",
            "observed_monotonic_ns": time.monotonic_ns(), "boot_id": boot,
            "clock_scope": "PROCESS_BOOT_ONLY_NO_SCIENTIFIC_ETA",
            "cpu": {"logical": observation(logical, "logical_cpu",
                        "OS_CPU_COUNT_UNAVAILABLE" if logical is None else None),
                    "affinity": observation(affinity, "logical_cpu",
                        "CPU_AFFINITY_UNAVAILABLE" if affinity is None else None)},
            "memory": memory, "workspace": {"path": str(workspace), "filesystem": filesystem, **storage},
            "devices": devices,
            "cuda": {"availability": "UNAVAILABLE", "reason": "CUDA_RUNTIME_NOT_QUALIFIED",
                     "device_count": None, "vram_bytes": None},
            "admission": {"worker_dispatch": "NOT_QUALIFIED", "allowed_operations": [],
                          "policy_revision": None, "reason": "T07_RESOURCE_ADMISSION_NOT_IMPLEMENTED"},
            "capacity": {"status": "NOT_MEASURED", "policy_question": "O16", "scientific_eta_seconds": None}}
