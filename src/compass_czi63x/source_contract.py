"""T03/T04 source identity and selector DTOs. No filesystem or pixel access.

P01 registry identity is not a content checksum; recorded reader metadata does
not execute or qualify T09. Missing/unsupported inputs stay separate expected
rows and must not be converted into fabricated resolved selectors.
"""
from dataclasses import dataclass
import json
from pathlib import PurePosixPath
import re
from .contracts import canonical, closed, identifier, integer, require, text
from .records import environment, sha

TARGETS = frozenset({"AF488", "AF647", "DAPI"})


@dataclass(frozen=True)
class RawSourceRecord:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "id", "registry_id", "relative_path", "locator",
                       "size_bytes", "mtime_ns", "content_sha256", "read_status",
                       "read_receipt_id", "reason_code", "reader", "environment_kind"})
        require(value["schema_version"] == "raw-source/1", "Неизвестная raw-source schema.")
        require(identifier(value["id"]) and identifier(value["registry_id"]) and text(value["locator"]),
                "Нужны source revision, исходный registry ID и locator.")
        relative = value["relative_path"]
        require(text(relative), "Нужен полный relative source path.")
        path = PurePosixPath(relative)
        require(not path.is_absolute() and ".." not in path.parts and str(path) == relative and
                str(path) != "." and chr(92) not in relative and not any(ord(c) < 32 for c in relative),
                "Relative source path должен быть однозначным, без traversal.")
        require(integer(value["size_bytes"]) and type(value["mtime_ns"]) is int,
                "Некорректные recorded size/mtime.")
        require(value["content_sha256"] is None or sha(value["content_sha256"]), "Некорректный полный source hash.")
        require(isinstance(value["read_status"], str) and
                value["read_status"] in {"PROVISIONAL", "VERIFIED", "CHANGED", "UNREADABLE"},
                "Неизвестный source read status.")
        for key in ("read_receipt_id", "reason_code"):
            require(value[key] is None or identifier(value[key]), "Некорректный read receipt/reason.")
        closed(value["reader"], {"name", "version"})
        require(text(value["reader"]["name"]) and text(value["reader"]["version"]), "Нужен явный reader/version.")
        require(environment(value["environment_kind"]), "Нужен явный source environment.")
        if value["read_status"] == "VERIFIED":
            require(sha(value["content_sha256"]) and value["read_receipt_id"] is not None and value["reason_code"] is None,
                    "VERIFIED требует полный hash и read receipt без failure reason.")
        if value["read_status"] in {"CHANGED", "UNREADABLE"}:
            require(value["reason_code"] is not None, "Source failure требует причину.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


@dataclass(frozen=True)
class SceneSelectorRecord:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "id", "source_revision_id", "dimension_ranges",
                       "selectors", "source_z_indices", "channel_mapping", "environment_kind"})
        require(value["schema_version"] == "scene-selector/1", "Неизвестная selector schema.")
        require(identifier(value["id"]) and identifier(value["source_revision_id"]) and
                environment(value["environment_kind"]), "Некорректная selector identity/environment.")
        ranges = value["dimension_ranges"]
        require(isinstance(ranges, dict) and {"X", "Y", "Z", "C"} <= ranges.keys(),
                "Resolved selector требует actual X/Y/Z/C binary ranges.")
        for axis, bounds in ranges.items():
            require(isinstance(axis, str) and re.fullmatch("[A-Z]", axis) is not None,
                    "Нужно сохранить именованные binary axes.")
            require(isinstance(bounds, list) and len(bounds) == 2 and
                    all(type(x) is int for x in bounds) and bounds[0] < bounds[1],
                    "Binary ranges должны быть целыми half-open [start,end).")
        selectors = value["selectors"]
        require(isinstance(selectors, dict) and selectors.keys() == ranges.keys() - {"X", "Y", "Z", "C"},
                "Сохраните все non-spatial selectors, включая singleton axes.",
                code="INCOMPLETE_SELECTOR")
        require(all(type(index) is int and ranges[axis][0] <= index < ranges[axis][1]
                    for axis, index in selectors.items()), "Selector вне actual binary range.")
        indices = value["source_z_indices"]
        require(isinstance(indices, list) and bool(indices) and all(type(i) is int for i in indices),
                "Нужны actual acquired source-Z indices.")
        require(indices == sorted(set(indices)) and
                all(ranges["Z"][0] <= i < ranges["Z"][1] for i in indices),
                "Source-Z не может включать duplicates, padding или индексы вне acquired range.")
        mapping = value["channel_mapping"]
        require(isinstance(mapping, dict) and mapping.keys() == TARGETS, "Нужен явный статус каждого target.")
        resolved = []
        for target, channel in mapping.items():
            closed(channel, {"status", "channel_index", "reason_code", "metadata_ref"})
            require(isinstance(channel["status"], str) and
                    channel["status"] in {"RESOLVED", "AMBIGUOUS", "ABSENT", "UNREADABLE"},
                    "Неизвестный channel mapping status.")
            require(channel["metadata_ref"] is None or identifier(channel["metadata_ref"]), "Некорректный metadata ref.")
            if channel["status"] == "RESOLVED":
                index = channel["channel_index"]
                require(type(index) is int and ranges["C"][0] <= index < ranges["C"][1] and
                        channel["reason_code"] is None and channel["metadata_ref"] is not None,
                        "Resolved channel требует actual index и metadata evidence.")
                resolved.append(index)
            else:
                require(channel["channel_index"] is None and identifier(channel["reason_code"]),
                        "Неразрешённый канал требует null index и причину; C0/C1/C2 default запрещён.")
        require(len(resolved) == len(set(resolved)), "Target mapping должен быть one-to-one.",
                code="AMBIGUOUS_CHANNEL_MAPPING")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    def validate_source(self, source: RawSourceRecord):
        value, raw = self.to_dict(), source.to_dict()
        require(value["source_revision_id"] == raw["id"] and
                value["environment_kind"] == raw["environment_kind"],
                "Selector ссылается на другую source revision/environment.", code="SOURCE_REVISION_MISMATCH")
        return True
