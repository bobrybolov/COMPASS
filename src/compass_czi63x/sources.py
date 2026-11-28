"""Read-only, explicitly pinned project source profiles.

Protocol JSON is data: never imported, evaluated or executed. Published status,
historical references and proposed amendments are retained without promotion.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import io
import zipfile
import json
from pathlib import Path
import re
from typing import Any

BUNDLE = "docs/design/sources/CZI63x_protocols_2026-10-18_v4"
SOURCE_IDS = tuple(f"P{i:02}" for i in range(1, 20))
SCHEMA = "compass.source-profile/1"
_HEX = re.compile(r"[0-9a-f]{64}\Z")


class SourceError(ValueError):
    def __init__(self, code: str, detail: str):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SourceError("INVALID_JSON", f"duplicate key: {key}")
        result[key] = value
    return result


def parse_json(data: bytes, label: str) -> Any:
    def invalid_constant(value):
        raise SourceError("INVALID_JSON", f"{label}: {value}")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_pairs,
                          parse_constant=invalid_constant)
    except (UnicodeError, ValueError) as exc:
        if isinstance(exc, SourceError):
            raise
        raise SourceError("INVALID_JSON", label) from exc


def _path(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise SourceError("INVALID_PATH", str(relative))
    result = (root / relative).resolve()
    if not result.is_relative_to(root):
        raise SourceError("PATH_OUTSIDE_PROJECT", relative)
    return result


def _read(root: Path, relative: str) -> bytes:
    try:
        return _path(root, relative).read_bytes()
    except OSError as exc:
        raise SourceError("SOURCE_UNAVAILABLE", relative) from exc


def _sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        raise SourceError("INVALID_SHA256", label)
    return value


@dataclass(frozen=True)
class ProtocolSource:
    source_id: str
    protocol_id: str
    revision: str
    path: str
    html_path: str
    sha256: str
    status: str
    scientific_status: str | None
    title_ru: str
    requirement_ids: tuple[str, ...]
    authority_note: str
    document_json: str
    registry_json: str

    def to_dict(self) -> dict:
        return {
            "source_id": self.source_id, "protocol_id": self.protocol_id,
            "revision": self.revision, "path": self.path, "html_path": self.html_path,
            "sha256": self.sha256, "status": self.status,
            "scientific_status": self.scientific_status, "title_ru": self.title_ru,
            "requirement_ids": list(self.requirement_ids),
            "authority_note": self.authority_note,
            "execution_status": "NOT_RUN",
        }


@dataclass(frozen=True)
class SourceProfile:
    project_id: str
    source_fingerprint: str
    profile_sha256: str
    protocols: tuple[ProtocolSource, ...]
    inputs: tuple[tuple[str, str], ...]
    reconciliation_json: str
    integration_json: str
    decisions_json: str

    def resolve(self, source_id: str, *, revision: str) -> ProtocolSource:
        """Require the caller's explicit revision; never silently upgrade a pin."""
        for protocol in self.protocols:
            if protocol.source_id == source_id:
                if protocol.revision != revision:
                    raise SourceError("STALE_PROTOCOL_REFERENCE",
                                      f"{source_id}: requested {revision}, current {protocol.revision}")
                return protocol
        raise SourceError("UNKNOWN_PROTOCOL", source_id)

    def scoped_decisions(self, *, task_id: str, source_id: str) -> tuple[dict, ...]:
        self._known(source_id)
        return tuple(row for row in json.loads(self.reconciliation_json)
                     if task_id in row["task_ids"] and source_id in row["protocol_ids"])

    def _known(self, source_id: str) -> None:
        if source_id not in SOURCE_IDS:
            raise SourceError("UNKNOWN_PROTOCOL", source_id)

    def to_dict(self) -> dict:
        return {
            "schema_version": SCHEMA,
            "project_id": self.project_id,
            "source_fingerprint": self.source_fingerprint,
            "profile_sha256": self.profile_sha256,
            "evidence_kind": "SOURCE_PROFILE",
            "scientific_execution": "NOT_RUN",
            "protocols": [p.to_dict() for p in self.protocols],
            "input_hashes": dict(self.inputs),
            "scoped_decisions": json.loads(self.reconciliation_json),
            "integration_rules": json.loads(self.integration_json),
            "decisions_and_open_questions": json.loads(self.decisions_json),
        }


def load_profile(root: Path | str, *, expected_fingerprint: str) -> SourceProfile:
    """Validate current family selections, full source bytes and policy lineage.

    The caller supplies the accepted source fingerprint. A changed registry or
    policy set produces a distinct profile_sha256 for downstream manifests.
    Sources remain read-only; historical package claims are never runtime truth.
    """
    root = Path(root).resolve()
    _sha(expected_fingerprint, "expected_fingerprint")
    inputs: dict[str, str] = {}

    def read(relative: str):
        data = _read(root, relative)
        inputs[relative] = sha256(data).hexdigest()
        return parse_json(data, relative)

    identity = read("setup/project_identity.json")
    if not isinstance(identity, dict) or not all(isinstance(identity.get(k), str) and identity[k]
            for k in ["project_id", "source_fingerprint"]):
        raise SourceError("INVALID_IDENTITY", "project identity fields")
    if identity["source_fingerprint"] != expected_fingerprint:
        raise SourceError("SOURCE_FINGERPRINT_MISMATCH", "explicit project source revision")
    registry = read("docs/design/registers/protocols.json")
    if not isinstance(registry, list) or len(registry) != 19:
        raise SourceError("INVALID_REGISTRY", "exactly 19 current protocol families required")
    required = {"source_id", "protocol_id", "revision", "path", "html_entry", "sha256", "role", "status", "title_ru", "authority_note"}
    if any(not isinstance(row, dict) or not required <= row.keys()
           or not all(isinstance(row[k], str) and row[k] for k in required) for row in registry):
        raise SourceError("INVALID_REGISTRY", "missing or invalid publication metadata")
    if sorted(r["source_id"] for r in registry) != list(SOURCE_IDS):
        raise SourceError("INVALID_REGISTRY", "missing or duplicate family")
    if len({r["protocol_id"] for r in registry}) != 19:
        raise SourceError("INVALID_REGISTRY", "duplicate protocol identity")

    # The live registry cannot redefine an unamended family and its hash together.
    # Read only the immutable source archive registry; never import/extract its code.
    archive_name = "CZI63x_protocols_2026-10-18_v4.zip"
    archive_path = "docs/source-archives/" + archive_name
    archive = _read(root, archive_path)
    actual_archive_sha = sha256(archive).hexdigest()
    archive_pin = identity.get("source_archives", {}).get(archive_name, {}).get("sha256")
    if actual_archive_sha != _sha(archive_pin, "baseline archive"):
        raise SourceError("SOURCE_HASH_MISMATCH", archive_path)
    inputs[archive_path] = actual_archive_sha
    member = "CZI63x_protocols_2026-10-18_v4/protocol_registry.json"
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            if bundle.getinfo(member).file_size > 1024 * 1024:
                raise SourceError("INVALID_BASELINE_REGISTRY", "registry byte limit")
            baseline = parse_json(bundle.read(member), member)["protocols"]
    except (zipfile.BadZipFile, KeyError, TypeError) as exc:
        raise SourceError("INVALID_BASELINE_REGISTRY", archive_path) from exc
    if not isinstance(baseline, list) or len(baseline) != 19:
        raise SourceError("INVALID_BASELINE_REGISTRY", "19 immutable baseline families required")
    amendments = identity.get("source_amendments", [])
    if not isinstance(amendments, list) or any(not isinstance(a, dict) or
            not all(isinstance(a.get(k), str) and a[k] for k in
                    ["source_id", "revision", "protocol_sha256", "protocol_path", "archive_sha256", "receipt"])
            for a in amendments):
        raise SourceError("SOURCE_AMENDMENT_MISMATCH", "invalid identity amendments")
    by_source = {a["source_id"]: a for a in amendments}
    if len(by_source) != len(amendments) or not set(by_source) <= set(SOURCE_IDS):
        raise SourceError("SOURCE_AMENDMENT_MISMATCH", "unknown or duplicate amendment")
    originals = dict(zip(SOURCE_IDS, baseline))
    for row in registry:
        original = originals[row["source_id"]]
        if row["protocol_id"] != original["protocol_id"] or row["role"] != original["role"]:
            raise SourceError("SOURCE_SELECTION_UNAUTHORIZED", row["source_id"])
        if row["source_id"] not in by_source:
            if any(row[k] != original[k] for k in ["revision", "sha256", "status"]):
                raise SourceError("SOURCE_SELECTION_UNAUTHORIZED", row["source_id"])
            selected = _path(root, row.get("project_path", f"{BUNDLE}/{row['path']}"))
            if selected != _path(root, f"{BUNDLE}/{original['path']}"):
                raise SourceError("SOURCE_SELECTION_UNAUTHORIZED", row["source_id"])

    requirements = read("docs/design/registers/requirements.json")["requirements"]
    req_ids = [r["id"] for r in requirements]
    if len(set(req_ids)) != len(req_ids):
        raise SourceError("INVALID_REQUIREMENTS", "duplicate requirement")
    for row in requirements:
        if not set(row["sources"]) <= {*SOURCE_IDS, "USER"}:
            raise SourceError("INVALID_REQUIREMENTS", row["id"])
    matrix = read("docs/design/registers/reconciliation.json")["rows"]
    integration = read(f"{BUNDLE}/integration_notes.json")
    # Scope-specific rules are explicitly pinned by the current source release;
    # historical v4 rules retain their names and do not override P05 3.0.
    preparation = next(row for row in registry if row["source_id"] == "P05")
    if preparation["revision"] == "3.0":
        source_path = Path(preparation["project_path"])
        amendment_path = source_path.parent.parent / "integration_notes.json"
        amendment = read(amendment_path.as_posix())
        integration = dict(integration, adaptive_preparation_amendment=amendment)
        integration["rules"] = list(integration["rules"]) + [{
            "id": "ADAPTIVE_PREPARATION_3_0", "title_ru": "Адаптивная подготовка P05 3.0",
            "rule": "Поканальные R/D/G/W/N/M/V и физические параметры по P05 3.0; "
                    "W после Gaussian/softZ — модельный вход до отдельной нормировки. "
                    "N/M/V — только presentation; O06 и научная квалификация не закрываются.",
        }]

    decisions = read("docs/design/registers/decisions_and_open_questions.json")
    for row in matrix:
        if not set(row["protocol_ids"]) <= {*SOURCE_IDS, "USER"}:
            raise SourceError("INVALID_SCOPE", row["id"])
        if not row.get("task_ids") or not row.get("decision_status"):
            raise SourceError("INVALID_SCOPE", row["id"])

    protocols = []
    for row in registry:
        relative = row.get("project_path", f"{BUNDLE}/{row['path']}")
        path = _path(root, relative)
        relative = path.relative_to(root).as_posix()
        data = _read(root, relative)
        actual = sha256(data).hexdigest()
        if actual != _sha(row["sha256"], row["source_id"]):
            raise SourceError("SOURCE_HASH_MISMATCH", relative)
        inputs[relative] = actual
        document = parse_json(data, relative)
        if not isinstance(document, dict):
            raise SourceError("INVALID_PROTOCOL", relative)
        protocol_id = document.get("protocol_id", document.get("contract_id"))
        if protocol_id is None and row["source_id"] != "P03":
            raise SourceError("PROTOCOL_ID_MISSING", relative)
        if protocol_id is not None and protocol_id != row["protocol_id"]:
            raise SourceError("PROTOCOL_ID_MISMATCH", relative)
        if document.get("revision") != row["revision"]:
            raise SourceError("PROTOCOL_REVISION_MISMATCH", relative)
        status = document.get("status", document.get("document_status"))
        if status != row["status"]:
            raise SourceError("PROTOCOL_STATUS_MISMATCH", relative)
        scientific = document.get("scientific_status")
        if row.get("scientific_status") != scientific:
            raise SourceError("SCIENTIFIC_STATUS_MISMATCH", relative)
        html = _path(root, f"{BUNDLE}/{row['html_entry']}")
        if not html.is_file():
            raise SourceError("SOURCE_LINK_UNAVAILABLE", row["html_entry"])
        linked_requirements = tuple(r["id"] for r in requirements
                                    if row["source_id"] in r["sources"])
        if not linked_requirements:
            raise SourceError("UNMAPPED_PROTOCOL", row["source_id"])
        protocols.append(ProtocolSource(
            row["source_id"], row["protocol_id"], row["revision"], relative,
            html.relative_to(root).as_posix(), actual, status, scientific,
            row["title_ru"], linked_requirements, row["authority_note"],
            canonical(document), canonical(row)))

    by_id = {p.source_id: p for p in protocols}
    replacements = []
    for amendment in identity.get("source_amendments", []):
        selected = by_id.get(amendment["source_id"])
        if selected is None or (selected.revision, selected.sha256, selected.path) != (
                amendment["revision"], amendment["protocol_sha256"], amendment["protocol_path"]):
            raise SourceError("SOURCE_AMENDMENT_MISMATCH", amendment["source_id"])
        archive = _sha(amendment["archive_sha256"], "amendment archive")
        receipt = read(amendment["receipt"])
        if receipt["source_fingerprint"] != expected_fingerprint:
            raise SourceError("SOURCE_AMENDMENT_MISMATCH", "receipt fingerprint")
        replacements.append({
            "source_id": selected.source_id, "revision": selected.revision,
            "protocol_sha256": selected.sha256, "archive_sha256": archive,
        })
    if replacements:
        recipe = {
            "schema_version": identity["source_revision_schema"],
            "baseline_source_fingerprint": identity["baseline_source_fingerprint"],
            "protocol_replacements": replacements,
        }
        if sha256(canonical(recipe).encode()).hexdigest() != expected_fingerprint:
            raise SourceError("SOURCE_FINGERPRINT_MISMATCH", "replacement recipe")

    manifest = {"project_id": identity["project_id"],
                "source_fingerprint": expected_fingerprint, "inputs": inputs}
    profile_hash = sha256(canonical(manifest).encode()).hexdigest()
    return SourceProfile(identity["project_id"], expected_fingerprint, profile_hash,
                         tuple(protocols), tuple(sorted(inputs.items())),
                         canonical(matrix), canonical(integration), canonical(decisions))
