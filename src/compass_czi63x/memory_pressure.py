"""Boot-bound Linux memory PSI observations. No thresholds, admission or monitoring."""
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import json
import re
import time
from uuid import UUID

from .contracts import canonical, closed, require, ContractError
from .records import sha

PRESSURE_PATH = "/proc/pressure/memory"
BOOT_PATH = "/proc/sys/kernel/random/boot_id"
MAX_PRESSURE_BYTES = 4096
SCHEMA = "memory-pressure-observation/1"
REASONS = frozenset({
    "MEMORY_PRESSURE_UNSUPPORTED", "MEMORY_PRESSURE_PERMISSION_DENIED",
    "MEMORY_PRESSURE_READ_FAILED", "MEMORY_PRESSURE_READ_LIMIT",
    "MEMORY_PRESSURE_FORMAT_INVALID", "BOOT_ID_UNAVAILABLE", "BOOT_CHANGED",
})
AVERAGES = ("avg10", "avg60", "avg300")


def _boot(value):
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _sample(value):
    require(isinstance(value, dict), "Memory pressure sample must be an object.")
    closed(value, {"some", "full"})
    result = {}
    for mode in ("some", "full"):
        row = value[mode]
        require(isinstance(row, dict), "Memory pressure row must be an object.")
        closed(row, {k + "_percent" for k in AVERAGES} | {"total_stall_us"})
        require(all(type(row[k + "_percent"]) in (int, float)
                    and 0 <= row[k + "_percent"] <= 100 for k in AVERAGES)
                and type(row["total_stall_us"]) is int
                and 0 <= row["total_stall_us"] <= 2**64 - 1,
                "Finite percentages and unsigned microsecond counters required.")
        result[mode] = dict(row)
    return result


def parse_memory_pressure(raw):
    """Parse one complete memory PSI file. Missing full/some never becomes zero."""
    require(type(raw) is bytes, "Complete PSI bytes required.",
            code="MEMORY_PRESSURE_FORMAT_INVALID")
    require(0 < len(raw) <= MAX_PRESSURE_BYTES, "PSI read exceeds its byte bound.",
            code="MEMORY_PRESSURE_READ_LIMIT")
    try:
        lines = raw.decode("ascii").splitlines()
    except UnicodeDecodeError as exc:
        raise ContractError("MEMORY_PRESSURE_FORMAT_INVALID", "PSI must be ASCII.") from exc
    require(len(lines) == 2, "Both complete memory PSI rows required.",
            code="MEMORY_PRESSURE_FORMAT_INVALID")
    sample = {}
    for line in lines:
        fields = line.split()
        require(len(fields) == 5 and fields[0] in {"some", "full"}
                and fields[0] not in sample, "Unique memory PSI rows required.",
                code="MEMORY_PRESSURE_FORMAT_INVALID")
        values = {}
        for field in fields[1:]:
            pair = field.split("=")
            require(len(pair) == 2 and pair[0] in {*AVERAGES, "total"}
                    and pair[0] not in values, "Unique complete PSI fields required.",
                    code="MEMORY_PRESSURE_FORMAT_INVALID")
            values[pair[0]] = pair[1]
        require(set(values) == {*AVERAGES, "total"}, "PSI field missing.",
                code="MEMORY_PRESSURE_FORMAT_INVALID")
        row = {}
        for key in AVERAGES:
            token = values[key]
            require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", token) is not None,
                    "PSI average must be a decimal percentage.",
                    code="MEMORY_PRESSURE_FORMAT_INVALID")
            percent = Decimal(token)
            require(0 <= percent <= 100, "PSI percentage outside its range.",
                    code="MEMORY_PRESSURE_FORMAT_INVALID")
            row[key + "_percent"] = float(percent)
        require(re.fullmatch(r"[0-9]+", values["total"]) is not None,
                "PSI total must be unsigned microseconds.",
                code="MEMORY_PRESSURE_FORMAT_INVALID")
        row["total_stall_us"] = int(values["total"])
        require(row["total_stall_us"] <= 2**64 - 1, "PSI counter outside uint64.",
                code="MEMORY_PRESSURE_FORMAT_INVALID")
        sample[fields[0]] = row
    return _sample(sample)


@dataclass(frozen=True)
class MemoryPressureObservation:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        require(isinstance(value, dict), "PSI observation must be an object.")
        closed(value, {"schema_version", "observation_kind", "source_path", "scope",
            "clock_scope", "boot_id", "read_started_monotonic_ns",
            "read_completed_monotonic_ns", "availability", "reason", "sample",
            "raw_sha256", "raw_bytes", "admission_effect", "scientific_qualification"})
        require(value["schema_version"] == SCHEMA
                and value["observation_kind"] == "LOCAL_OS_ENGINEERING"
                and value["source_path"] == PRESSURE_PATH
                and value["scope"] == "SYSTEM_WIDE_NOT_WORKER_OR_CGROUP"
                and value["clock_scope"] == "BOOT_MONOTONIC_NO_DEADLINE_OR_ETA"
                and value["admission_effect"] == "NONE_OBSERVATION_ONLY"
                and value["scientific_qualification"] == "NOT_RUN",
                "Exact memory PSI observation scope required.")
        start, end = (value[k] for k in
            ("read_started_monotonic_ns", "read_completed_monotonic_ns"))
        require(type(start) is int and type(end) is int and 0 <= start <= end,
                "Ordered explicit monotonic nanoseconds required.",
                code="MEMORY_PRESSURE_CLOCK_INVALID")
        require(value["boot_id"] is None or _boot(value["boot_id"]), "Invalid boot identity.")
        require(value["availability"] in ("NUMERIC", "UNAVAILABLE"),
                "Explicit PSI availability required.")
        if value["availability"] == "NUMERIC":
            require(_boot(value["boot_id"]) and value["reason"] is None
                    and sha(value["raw_sha256"]) and type(value["raw_bytes"]) is int
                    and 0 < value["raw_bytes"] <= MAX_PRESSURE_BYTES,
                    "Numeric PSI requires complete bytes and boot provenance.")
            _sample(value["sample"])
        else:
            require(isinstance(value["reason"], str) and value["reason"] in REASONS
                    and all(value[k] is None for k in ("sample", "raw_sha256", "raw_bytes")),
                    "Unavailable PSI retains a reason and no invented numeric sample.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


def _read_bounded(path, limit):
    with Path(path).open("rb", buffering=0) as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, "OS observation read exceeded its bound.",
            code="MEMORY_PRESSURE_READ_LIMIT")
    return raw


def _read_boot():
    try:
        value = _read_bounded(BOOT_PATH, 64).decode("ascii").strip()
        return value if _boot(value) else None
    except (OSError, UnicodeDecodeError, ContractError):
        return None


def observe_memory_pressure(*, monotonic_ns):
    """One bounded read, no poller/trigger/writes/load/worker or admission action."""
    require(callable(monotonic_ns), "Explicit monotonic clock required.",
            code="MEMORY_PRESSURE_CLOCK_INVALID")
    start = monotonic_ns()
    before = _read_boot()
    sample = raw = None
    reason = None
    if before is None:
        reason = "BOOT_ID_UNAVAILABLE"
    else:
        try:
            raw = _read_bounded(PRESSURE_PATH, MAX_PRESSURE_BYTES)
            sample = parse_memory_pressure(raw)
        except FileNotFoundError:
            reason = "MEMORY_PRESSURE_UNSUPPORTED"
        except PermissionError:
            reason = "MEMORY_PRESSURE_PERMISSION_DENIED"
        except OSError:
            reason = "MEMORY_PRESSURE_READ_FAILED"
        except ContractError as exc:
            reason = (exc.code if exc.code in REASONS else
                      "MEMORY_PRESSURE_FORMAT_INVALID")
        after = _read_boot()
        if after is None:
            reason = "BOOT_ID_UNAVAILABLE"
        elif after != before:
            reason = "BOOT_CHANGED"
    end = monotonic_ns()
    numeric = reason is None
    return MemoryPressureObservation.from_dict(dict(
        schema_version=SCHEMA, observation_kind="LOCAL_OS_ENGINEERING",
        source_path=PRESSURE_PATH, scope="SYSTEM_WIDE_NOT_WORKER_OR_CGROUP",
        clock_scope="BOOT_MONOTONIC_NO_DEADLINE_OR_ETA", boot_id=before,
        read_started_monotonic_ns=start, read_completed_monotonic_ns=end,
        availability="NUMERIC" if numeric else "UNAVAILABLE", reason=reason,
        sample=sample if numeric else None,
        raw_sha256=sha256(raw).hexdigest() if numeric else None,
        raw_bytes=len(raw) if numeric else None,
        admission_effect="NONE_OBSERVATION_ONLY", scientific_qualification="NOT_RUN"))


if __name__ == "__main__":
    print(canonical(observe_memory_pressure(monotonic_ns=time.monotonic_ns).to_dict()))
