"""T03 immutable declared source inventories; no source or mask IO.

Declarations are not verified reads. Public commands cannot supply VERIFIED
read receipts. T09 must implement its own real reader/proof publication path.
"""
from copy import deepcopy
from hashlib import sha256
from .contracts import canonical, closed, identifier, require, text
from .source_contract import RawSourceRecord, SceneSelectorRecord

DECLARED = "DECLARED_NOT_READER_VERIFIED"
VERIFIED_READS = "DECLARED_WITH_VERIFIED_READ_RECEIPTS"


def _read_verification(state, source_ids):
    records = [state["source_revisions"][sid]["record"] for sid in source_ids]
    verified = [r for r in records if r["read_status"] == "VERIFIED"]
    for record in verified:
        proofs = state.get("source_read_receipts", {})
        proof = proofs.get(record["read_receipt_id"]) if isinstance(proofs, dict) else None
        require(isinstance(proof, dict) and isinstance(proof.get("receipt"), dict)
                and proof["receipt"].get("candidate_source_record") == record,
                "Verified source has no matching stored native read receipt.",
                code="SOURCE_READ_RECEIPT_BINDING_INVALID", status=409)
    if not verified:
        return "NOT_VERIFIED"
    return "ALL_VERIFIED_AT_CAPTURE" if len(verified) == len(records) else "PARTIALLY_VERIFIED_AT_CAPTURE"


def _project(state, payload):
    closed(payload, {"project_id", "record", "reason"})
    require(identifier(payload["project_id"]) and payload["project_id"] in state["projects"] and
            text(payload["reason"]), "Нужны зарегистрированный project и причина регистрации.")
    return state["projects"][payload["project_id"]]


def _current(state, project):
    revision = project["source_manifest_revision"]
    if revision is None:
        return {"source_revision_ids": [], "selector_ids": []}
    require(revision in state.get("source_manifests", {}), "Source manifest ref отсутствует.",
            code="SOURCE_MANIFEST_MISSING")
    return state["source_manifests"][revision]


def _commit_manifest(state, project, *, source_ids, selector_ids, reason):
    status = DECLARED if _read_verification(state, source_ids) == "NOT_VERIFIED" else VERIFIED_READS
    manifest = {
        "schema_version": "source-manifest/1", "project_id": project["id"],
        "previous_manifest_revision": project["source_manifest_revision"],
        "source_revision_ids": sorted(source_ids), "selector_ids": sorted(selector_ids),
        "registration_status": status, "reason": reason}
    revision = sha256(canonical(manifest).encode()).hexdigest()
    manifests = state.setdefault("source_manifests", {})
    # Historical immutable snapshots already retain former manifests. Keep only
    # current per-project manifests here; otherwise N selectors duplicate O(N^2)
    # ID lists inside every new registry snapshot.
    if project["source_manifest_revision"] is not None:
        manifests.pop(project["source_manifest_revision"])
    manifests[revision] = manifest
    project["source_manifest_revision"] = revision
    project["source_registration_status"] = status


def register_source_revision(state, payload):
    project = _project(state, payload)
    record = RawSourceRecord.from_dict(payload["record"]).to_dict()
    require(record["environment_kind"] == state["environment_kind"], "Source environment не совпадает.")
    require(record["read_status"] == "PROVISIONAL" and record["read_receipt_id"] is None,
            "Административная регистрация не принимает verified/failure read receipts.",
            code="READER_PROOF_REQUIRED")
    records = state.setdefault("source_revisions", {})
    require(record["id"] not in records, "Source revision ID неизменяем и уже зарегистрирован.",
            code="ID_CONFLICT", status=409)
    for item in records.values():
        require(item["project_id"] == project["id"] or item["record"]["registry_id"] != record["registry_id"],
                "Известный source registry ID уже относится к другому biological project.",
                code="SOURCE_ALIAS_CONFLICT", status=409)
    current = _current(state, project)
    active = {records[x]["record"]["registry_id"]: x for x in current["source_revision_ids"]}
    active[record["registry_id"]] = record["id"]
    records[record["id"]] = {"project_id": project["id"], "record": record}
    # A changed source revision cannot retain selectors from superseded bytes/metadata.
    selectors = [x for x in current["selector_ids"]
                 if state["scene_selectors"][x]["record"]["source_revision_id"] in set(active.values())]
    _commit_manifest(state, project, source_ids=list(active.values()), selector_ids=selectors,
                     reason=payload["reason"])


def register_scene_selector(state, payload):
    project = _project(state, payload)
    selector = SceneSelectorRecord.from_dict(payload["record"])
    record = selector.to_dict()
    current = _current(state, project)
    require(record["source_revision_id"] in current["source_revision_ids"],
            "Selector требует актуальную source revision этого project.",
            code="STALE_SOURCE_REVISION", status=409)
    raw = state["source_revisions"][record["source_revision_id"]]
    require(raw["project_id"] == project["id"], "Source не принадлежит project.")
    selector.validate_source(RawSourceRecord.from_dict(raw["record"]))
    records = state.setdefault("scene_selectors", {})
    require(record["id"] not in records, "Selector revision ID неизменяем и уже зарегистрирован.",
            code="ID_CONFLICT", status=409)
    records[record["id"]] = {"project_id": project["id"], "record": record}
    # Same named non-spatial location receives a new explicit metadata revision.
    active = [x for x in current["selector_ids"]
              if not (records[x]["record"]["source_revision_id"] == record["source_revision_id"] and
                      records[x]["record"]["selectors"] == record["selectors"])]
    active.append(record["id"])
    _commit_manifest(state, project, source_ids=current["source_revision_ids"], selector_ids=active,
                     reason=payload["reason"])


def inventory_view(state, project_id):
    require(project_id in state["projects"], "Project не зарегистрирован.", code="NOT_FOUND", status=404)
    project = state["projects"][project_id]
    manifest = _current(state, project)
    return deepcopy({
        "project_id": project_id, "source_manifest_revision": project["source_manifest_revision"],
        "registration_status": project.get("source_registration_status", "NOT_REGISTERED"),
        "expected_scope_known": project["expected_scope_known"],
        "source_revisions": [state["source_revisions"][x]["record"] for x in manifest["source_revision_ids"]],
        "scene_selectors": [state["scene_selectors"][x]["record"] for x in manifest["selector_ids"]],
        "read_verification": _read_verification(state, manifest["source_revision_ids"]),
        "scientific_execution": "NOT_RUN"})
