"""Immutable administrative import intent; parsing never scans or admits a job."""
from dataclasses import dataclass
import json
from pathlib import PurePosixPath
from .contracts import canonical, closed, identifier, require
from .records import environment, sha
from .source_scan import eligible_filename

MAX_SELECTION_BYTES = 16384
MAX_SAVED_SELECTIONS = 32


@dataclass(frozen=True)
class ImportSelection:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "id", "project_id", "namespace_id", "environment_kind",
                       "source_fingerprint", "source_manifest_revision", "selection"})
        require(value["schema_version"] == "import-selection/1", "Неизвестная import selection schema.")
        require(all(identifier(value[k]) and len(value[k]) <= 256 for k in
                    ("id", "project_id", "namespace_id")), "Нужны bounded selection/project/namespace IDs.")
        require(environment(value["environment_kind"]) and value["environment_kind"] != "DOCUMENT_ONLY"
                and sha(value["source_fingerprint"])
                and (value["source_manifest_revision"] is None or sha(value["source_manifest_revision"])),
                "Нужны namespace/source/manifest pins; DOCUMENT_ONLY не содержит raw import.")
        selection = value["selection"]
        closed(selection, {"mode", "paths", "source_revision_ids"})
        require(isinstance(selection["mode"], str) and selection["mode"] in {"FILES", "FOLDER", "REGISTERED"},
                "Неизвестный selection mode.")
        require(isinstance(selection["paths"], list) and len(selection["paths"]) <= 512,
                "Нужен bounded literal path inventory.")
        for path in selection["paths"]:
            require(isinstance(path, str) and path.startswith("/") and len(path) <= 4096
                    and all(ord(c) >= 32 and ord(c) != 127 for c in path),
                    "Нужен absolute POSIX literal path без control characters.")
            require(not any(part == ".." for part in path.split("/")),
                    "Parent traversal в import intent запрещён.")
        ids = selection["source_revision_ids"]
        require(isinstance(ids, list) and len(ids) <= 512
                and all(identifier(v) and len(v) <= 256 for v in ids) and len(ids) == len(set(ids)),
                "Нужны unique bounded source revision IDs.")
        mode = selection["mode"]
        require((mode == "FILES" and bool(selection["paths"]) and not ids)
                or (mode == "FOLDER" and len(selection["paths"]) == 1 and not ids)
                or (mode == "REGISTERED" and not selection["paths"] and bool(ids)),
                "Selection mode/inventory не совпадают.")
        raw = canonical(value)
        try:
            size = len(raw.encode("utf-8"))
        except UnicodeError:
            require(False, "Пути должны сериализоваться в UTF-8.")
        require(size <= MAX_SELECTION_BYTES, "Import selection превышает 16384 bytes.",
                code="IMPORT_SELECTION_TOO_LARGE", status=413)
        return cls(raw)

    def to_dict(self):
        return json.loads(self.data_json)


def selection_preview(value):
    selection = ImportSelection.from_dict(value).to_dict()["selection"]
    rows, seen = [], set()
    for path in selection["paths"]:
        name = PurePosixPath(path).name
        if selection["mode"] == "FOLDER":
            eligibility, reason = "UNKNOWN", "FOLDER_CONTENT_NOT_SCANNED"
        elif path in seen:
            eligibility, reason = "EXCLUDED", "DUPLICATE_LITERAL_PATH"
        elif name.startswith("._"):
            eligibility, reason = "EXCLUDED", "APPLEDOUBLE"
        elif eligible_filename(name):
            eligibility, reason = "CANDIDATE", "FILENAME_ONLY_NOT_VERIFIED"
        else:
            eligibility, reason = "EXCLUDED", "FILENAME_FILTER"
        rows.append({"literal_path": path, "eligibility": eligibility, "reason": reason})
        seen.add(path)
    return {"rows": rows,
            "candidate_count": sum(row["eligibility"] == "CANDIDATE" for row in rows)
                if selection["mode"] == "FILES" else None,
            "expected_file_count": None, "expected_acquisition_scope": "UNKNOWN",
            "filesystem_observation": "NOT_RUN", "format_validation": "NOT_RUN",
            "registered_source_status": "DECLARED_NOT_VERIFIED"
                if selection["mode"] == "REGISTERED" else "NOT_APPLICABLE"}


@dataclass(frozen=True)
class ImportSelectionsView:
    data_json: str

    @classmethod
    def from_dict(cls, value, *, project_id, namespace_id, source_fingerprint, environment_kind):
        from .queue_contract import hash_value
        closed(value, {"schema_version", "project_id", "namespace_id", "source_fingerprint",
                       "registry_revision", "source_manifest_revision", "items", "max_saved_selections",
                       "execution", "byte_diagnostic", "app_import_worker",
                       "czi_decoder_qualification", "scientific_execution"})
        require(value["schema_version"] == "import-selections/1"
                and value["project_id"] == project_id and value["namespace_id"] == namespace_id
                and value["source_fingerprint"] == source_fingerprint and sha(value["source_fingerprint"])
                and sha(value["registry_revision"])
                and (value["source_manifest_revision"] is None or sha(value["source_manifest_revision"])),
                "Import selections context/source mismatch.")
        require(value["max_saved_selections"] == MAX_SAVED_SELECTIONS
                and type(value["max_saved_selections"]) is int
                and value["execution"] == "NOT_REQUESTED"
                and value["byte_diagnostic"] == "FOREGROUND_CLI_ONLY"
                and value["app_import_worker"] == "NOT_IMPLEMENTED"
                and value["czi_decoder_qualification"] == "NOT_QUALIFIED"
                and value["scientific_execution"] == "NOT_RUN",
                "Selection intent не является worker/reader/scientific grant.")
        require(isinstance(value["items"], list) and len(value["items"]) <= MAX_SAVED_SELECTIONS,
                "Нужен bounded actual selection inventory.")
        ids = set()
        for item in value["items"]:
            closed(item, {"intent", "intent_sha256", "preview", "source_binding", "execution", "source_registration"})
            intent = ImportSelection.from_dict(item["intent"]).to_dict()
            require(intent["id"] not in ids and intent["project_id"] == project_id
                    and intent["namespace_id"] == namespace_id and intent["environment_kind"] == environment_kind
                    and item["intent_sha256"] == hash_value(intent) and canonical(item["preview"]) == canonical(selection_preview(intent))
                    and item["execution"] == "NOT_REQUESTED" and item["source_registration"] == "NOT_PERFORMED",
                    "Import selection item identity/preview/grant mismatch.")
            current = intent["source_fingerprint"] == source_fingerprint and intent["source_manifest_revision"] == value["source_manifest_revision"]
            require(item["source_binding"] == ("CURRENT" if current else "STALE"),
                    "Source binding/stale marker mismatch.")
            ids.add(intent["id"])
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)
