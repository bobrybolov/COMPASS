"""T04 P01 metadata DTOs. No XML extraction, image IO or unit conversion."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from .contracts import canonical, closed, identifier, number, require, text
from .records import environment, strings

KINDS = frozenset({"TEXT", "XML", "NUMBER", "INTEGER", "BOOLEAN", "DIMENSION_RANGES"})


@dataclass(frozen=True)
class MetadataDictionary:
    data_json: str

    @classmethod
    def from_profile(cls, profile, *, revision):
        source = profile.resolve("P01", revision=revision)
        document = json.loads(source.document_json)
        rows = document["selected_fields"]
        require(isinstance(rows, list) and len(rows) == 76 and len({r["key"] for r in rows}) == 76,
                "P01 metadata dictionary должен содержать76 уникальных fields.")
        keys = ("key", "source_path", "scope", "role", "unit_policy", "purpose", "notes")
        payload = {"schema_version": "metadata-dictionary/1", "protocol_id": source.protocol_id,
                   "protocol_revision": source.revision, "source_sha256": source.sha256,
                   "source_fingerprint": profile.source_fingerprint,
                   "reader_reference": document["reader_reference"],
                   "fields": [{key: row[key] for key in keys} for row in rows],
                   "evidence_kind": "DOCUMENT_ONLY", "actual_metadata_extraction": "NOT_RUN"}
        payload["dictionary_sha256"] = sha256(canonical(payload).encode()).hexdigest()
        return cls(canonical(payload))

    def to_dict(self):
        return json.loads(self.data_json)

    def definition(self, key):
        for item in self.to_dict()["fields"]:
            if item["key"] == key:
                return item
        require(False, "Неизвестное P01 metadata field.", code="UNKNOWN_METADATA_FIELD")


@dataclass(frozen=True)
class MetadataObservation:
    data_json: str

    @classmethod
    def from_dict(cls, value, *, dictionary):
        closed(value, {"schema_version", "id", "dictionary_sha256", "field_key", "source_path",
                       "context", "status", "value_kind", "value", "raw_value", "reason_code",
                       "unit", "unit_status", "unit_reference_id", "derivation_revision",
                       "dependency_ids", "inherited", "inherited_from_id", "environment_kind"})
        require(value["schema_version"] == "metadata-observation/1" and identifier(value["id"]) and
                environment(value["environment_kind"]), "Неверная metadata identity/schema/environment.")
        require(value["dictionary_sha256"] == dictionary.to_dict()["dictionary_sha256"],
                "Metadata dictionary revision не совпадает.", code="STALE_METADATA_DICTIONARY")
        definition = dictionary.definition(value["field_key"])
        require(value["source_path"] == definition["source_path"], "Source path не соответствует scoped P01 field.")
        status = value["status"]
        require(isinstance(status, str) and status in {"PRESENT", "ABSENT", "PRESENT_EMPTY", "UNREADABLE", "DERIVED"},
                "Неизвестный metadata status.")
        kind = value["value_kind"]
        require(isinstance(kind, str) and kind in KINDS, "Неизвестный metadata value kind.")
        require(value["raw_value"] is None or isinstance(value["raw_value"], str), "Raw metadata text должен сохраняться явно.")
        require(value["reason_code"] is None or identifier(value["reason_code"]), "Некорректный metadata reason.")
        if status in {"ABSENT", "PRESENT_EMPTY", "UNREADABLE"}:
            require(value["value"] is None and value["reason_code"] is not None,
                    "Missing/empty/unreadable metadata требует null+reason.")
            if status == "ABSENT":
                require(value["raw_value"] is None, "Absent element не имеет raw text.")
            if status == "PRESENT_EMPTY":
                require(isinstance(value["raw_value"], str), "Empty element должен быть отличим от absent.")
        else:
            parsed = value["value"]
            valid = ((kind in {"TEXT", "XML"} and text(parsed)) or
                     (kind == "NUMBER" and number(parsed)) or
                     (kind == "INTEGER" and type(parsed) is int) or
                     (kind == "BOOLEAN" and type(parsed) is bool))
            if kind == "DIMENSION_RANGES":
                valid = isinstance(parsed, dict) and bool(parsed) and all(
                    isinstance(axis, str) and re.fullmatch("[A-Z]", axis) and
                    isinstance(bounds, list) and len(bounds) == 2 and all(type(x) is int for x in bounds) and
                    bounds[0] < bounds[1] for axis, bounds in parsed.items())
            require(valid and value["reason_code"] is None, "Metadata value не соответствует explicit type.")
        require(strings(value["dependency_ids"]), "Некорректные metadata dependency refs.")
        require(value["derivation_revision"] is None or identifier(value["derivation_revision"]),
                "Некорректная derivation revision.")
        require((status == "DERIVED") == (value["derivation_revision"] is not None),
                "Derived status требует explicit derivation revision; native value не получает скрытое преобразование.")
        require(status != "DERIVED" or bool(value["dependency_ids"]), "Derived metadata требует lineage.")
        require(isinstance(value["unit_status"], str) and
                value["unit_status"] in {"VERIFIED", "NATIVE_AS_RECORDED", "UNRESOLVED", "NOT_APPLICABLE"},
                "Неизвестный unit status.")
        require(value["unit"] is None or text(value["unit"]), "Некорректная metadata unit.")
        require(value["unit_reference_id"] is None or identifier(value["unit_reference_id"]), "Некорректный unit reference.")
        if value["unit_status"] == "VERIFIED":
            require(value["unit"] is not None and value["unit_reference_id"] is not None,
                    "Verified unit требует unit+provenance.")
        if value["unit_status"] in {"UNRESOLVED", "NOT_APPLICABLE"}:
            require(value["unit"] is None and value["unit_reference_id"] is None,
                    "Unknown/not-applicable unit не получает выдуманное значение.")
        context = value["context"]
        closed(context, {"source_revision_id", "selector_id", "channel_index",
                         "subblock_coordinates", "instrument_object_id"})
        require(identifier(context["source_revision_id"]), "Нужен source revision metadata.")
        for key in ("selector_id", "instrument_object_id"):
            require(context[key] is None or identifier(context[key]), "Некорректный metadata context ref.")
        require(context["channel_index"] is None or (type(context["channel_index"]) is int and context["channel_index"] >= 0),
                "Некорректный actual channel index.")
        coords = context["subblock_coordinates"]
        require(coords is None or (isinstance(coords, dict) and bool(coords) and all(
            isinstance(axis, str) and re.fullmatch("[A-Z]", axis) and type(index) is int
            for axis, index in coords.items())), "Некорректные binary subblock coordinates.")
        scope = definition["scope"]
        if scope == "scene" or scope == "subblock / plane":
            require(context["selector_id"] is not None, "Scene/plane metadata требует selector identity.")
        if scope == "subblock / plane":
            require(coords is not None and {"C", "Z"} <= coords.keys(), "Plane metadata требует binary C/Z coordinates.")
        if scope == "channel" and status not in {"ABSENT", "UNREADABLE"}:
            require(context["channel_index"] is not None, "Channel metadata не получает default index.")
        if scope == "objective linked to image" and status in {"PRESENT", "DERIVED"}:
            require(context["instrument_object_id"] is not None, "Нужен linked objective ID.")
        require(type(value["inherited"]) is bool, "Inheritance должна быть явной.")
        require(value["inherited_from_id"] is None or identifier(value["inherited_from_id"]), "Некорректный inherited ref.")
        inherited = scope == "channel" and coords is not None
        require(value["inherited"] == inherited and
                (value["inherited_from_id"] is not None) == inherited,
                "Channel settings на plane — inherited context, не независимое plane observation.")
        require(coords is None or scope in {"channel", "subblock / plane"},
                "Global field не становится plane-specific measurement.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    def require_numeric(self, *, unit):
        value = self.to_dict()
        require(value["status"] in {"PRESENT", "DERIVED"} and value["value_kind"] in {"NUMBER", "INTEGER"},
                "Numeric metadata недоступны.", code="METADATA_NOT_NUMERIC")
        require(value["unit_status"] == "VERIFIED" and value["unit"] == unit,
                "Единица не квалифицирована для этого consumer; silent conversion запрещена.",
                code="METADATA_UNIT_MISMATCH")
        return value["value"]

    def validate_selector(self, selector):
        value, selected = self.to_dict(), selector.to_dict()
        context = value["context"]
        require(context["source_revision_id"] == selected["source_revision_id"] and
                value["environment_kind"] == selected["environment_kind"],
                "Metadata source/environment не совпадает с selector.")
        require(context["selector_id"] is None or context["selector_id"] == selected["id"],
                "Metadata относятся к другому selector.")
        ranges = selected["dimension_ranges"]
        index = context["channel_index"]
        require(index is None or ranges["C"][0] <= index < ranges["C"][1], "Channel index вне actual range.")
        coords = context["subblock_coordinates"]
        if coords is not None:
            require(ranges.keys() - {"X", "Y"} <= coords.keys() <= ranges.keys(),
                    "Сохраните все actual binary subblock selectors.")
            require(all(ranges[axis][0] <= item < ranges[axis][1] for axis, item in coords.items()) and
                    coords["Z"] in selected["source_z_indices"], "Metadata coordinate вне acquired support.")
            require(index is None or index == coords["C"], "Channel setting не совпадает с subblock C.")
            require(all(coords[axis] == item for axis, item in selected["selectors"].items()),
                    "Subblock metadata относятся к другой non-spatial location.")
        return True
