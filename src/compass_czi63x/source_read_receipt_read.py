"""SELECT-only published receipt view; never reconciles workers or opens source/artifacts."""
import sqlite3
from .contracts import ContractError, canonical, require, snapshot
from .sources import SourceError, parse_json
from .queue_contract import hash_value
from .registry_transition import registry_transition_revision
from .source_read_receipt_contract import PublishedSourceReadEntry
from .source_read_receipt_view import SourceReadReceiptRequest, SourceReadReceiptView, FLAGS, accepted_receipt
from .native_source_publication_contract import NativeSourcePublicationRequest

ERROR = "SOURCE_READ_RECEIPT_STORAGE_INVALID"


def _json(raw):
    require(type(raw) is str, "Recorded receipt rows require strict TEXT.", code=ERROR, status=409)
    value = parse_json(raw.encode(), "recorded source read receipt")
    require(canonical(value) == raw, "Recorded receipt rows must be canonical.", code=ERROR, status=409)
    return value


def _read(*, registry, profile, workspace_revision, project_id, request):
    v = SourceReadReceiptRequest.from_dict(request.to_dict()).to_dict()
    require(v["namespace_id"] == profile.project_id
        and v["source_fingerprint"] == profile.source_fingerprint
        and v["environment_kind"] == registry.environment_kind and v["project_id"] == project_id
        and v["expected_workspace_revision"] == workspace_revision,
        "Receipt recipient/workspace differs.", code="SOURCE_READ_RECEIPT_CONTEXT_MISMATCH", status=409)
    revision, state = registry._state()
    require(v["expected_registry_revision"] == revision,
        "Refresh the independent current registry before receipt lookup.", code="REVISION_CONFLICT", status=409)
    command = v["original_command"]
    pub_request = NativeSourcePublicationRequest.from_dict(command["payload"]["request"])
    p = pub_request.to_dict()
    raw_entry = state.get("source_read_receipts", {}).get(p["read_receipt_id"])
    require(raw_entry is not None, "Published read receipt unavailable.", code="NOT_FOUND", status=404)
    entry = PublishedSourceReadEntry.from_dict(raw_entry).require_request(
        pub_request, command_id=command["command_id"]).to_dict()
    row = registry.db.execute("SELECT fingerprint,receipt FROM commands WHERE id=?",
        (command["command_id"],)).fetchone()
    require(row is not None and type(row[0]) is str
        and row[0] == hash_value(dict(action="publish_native_source_read", command=command)),
        "Recorded command unavailable or independent original differs.", code=ERROR, status=409)
    receipt = accepted_receipt(_json(row[1]))
    require(receipt["command_id"] == command["command_id"]
        and receipt["environment_kind"] == registry.environment_kind,
        "Recorded command receipt identity differs.", code=ERROR, status=409)
    historical_row = registry.db.execute("SELECT body FROM revisions WHERE revision=?",
        (receipt["new_revision"],)).fetchone()
    require(historical_row is not None, "Publication registry history unavailable.", code=ERROR, status=409)
    historical = _json(historical_row[0])
    pub = entry["publication"]
    require(registry_transition_revision(pub["previous_registry_revision"], pub["command_id"],
            historical_row[0]) == receipt["new_revision"]
        and historical.get("source_read_receipts", {}).get(p["read_receipt_id"]) == entry,
        "Recorded causal revision/receipt binding differs.", code=ERROR, status=409)
    old_project = historical.get("projects", {}).get(project_id)
    require(old_project is not None
        and old_project["source_manifest_revision"] == pub["source_manifest_revision"],
        "Publication manifest history differs.", code=ERROR, status=409)
    old_manifest = historical["source_manifests"][pub["source_manifest_revision"]]
    new_source = entry["receipt"]["candidate_source_record"]
    require(new_source["id"] in old_manifest["source_revision_ids"]
        and historical["source_revisions"][new_source["id"]] == dict(project_id=project_id, record=new_source),
        "Exact published source is absent from its accepted revision.", code=ERROR, status=409)
    project = state.get("projects", {}).get(project_id)
    require(project is not None, "Project unavailable.", code="NOT_FOUND", status=404)
    manifest = state["source_manifests"][project["source_manifest_revision"]]
    active = new_source["id"] in manifest["source_revision_ids"]
    current = state["source_revisions"].get(new_source["id"]) if active else None
    require(not active or current == dict(project_id=project_id, record=new_source),
        "Active published source record differs.", code=ERROR, status=409)
    data = dict(FLAGS, schema_version="source-read-receipt-view/1",
        namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
        environment_kind=registry.environment_kind, workspace_revision=workspace_revision,
        registry_revision=revision, project_id=project_id, published_entry=entry,
        accepted_command_receipt=receipt, command_fingerprint=row[0],
        publication_registry_revision=receipt["new_revision"],
        current_source_manifest_revision=project["source_manifest_revision"],
        source_membership="ACTIVE_CURRENT_SOURCE" if active else "HISTORICAL_SUPERSEDED_SOURCE",
        current_source_record=new_source if active else None)
    view = SourceReadReceiptView.from_dict(data, request=request).to_dict()
    result = snapshot("source-read-receipt/" + p["read_receipt_id"], hash_value(view), registry.environment_kind, view)
    require(len(canonical(result).encode()) <= v["max_output_bytes"],
        "Full receipt snapshot exceeds explicit wire bound; no truncation.",
        code="SOURCE_READ_RECEIPT_CAPACITY", status=413)
    return result


def read_source_read_receipt(*, registry, profile, workspace_revision, project_id, request):
    request = SourceReadReceiptRequest.from_dict(request.to_dict())
    try:
        return _read(registry=registry, profile=profile, workspace_revision=workspace_revision,
            project_id=project_id, request=request)
    except ContractError as error:
        if error.status in (404, 409, 413):
            raise
        raise ContractError(ERROR, "Stored publication receipt is invalid.", status=409) from error
    except (SourceError, sqlite3.Error, KeyError, TypeError, ValueError, IndexError) as error:
        raise ContractError(ERROR, "Stored publication receipt is invalid or unavailable.", status=409) from error
