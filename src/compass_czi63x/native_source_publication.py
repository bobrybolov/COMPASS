"""Trusted source-read publication transaction; public declarations stay provisional."""
from copy import deepcopy
import sqlite3

from .contracts import canonical, closed, identifier, require, validate_command, ContractError
from .queue_contract import hash_value
from .source_registry import _current, _commit_manifest, inventory_view
from .native_metadata_operation import NativeMetadataPlan
from .byte_io_profile import require_observation_current
from .native_source_publication_contract import NativeSourcePublicationRequest
from .native_source_publication_read import read_source_publication_candidate
from .source_read_receipt_contract import PublishedSourceReadEntry
from .source_read_receipt_view import accepted_receipt
from .sources import SourceError, parse_json
from .registry_transition import registry_transition_revision


def _validate_cached_receipt(registry, command):
    """Validate immutable ledger history without consulting current CAS or files."""
    row = registry.db.execute("SELECT fingerprint,receipt FROM commands WHERE id=?",
        (command["command_id"],)).fetchone()
    if row is None:
        return
    # Preserve the command-ID conflict even if the old receipt is unreadable.
    require(row[0] == hash_value(dict(action="publish_native_source_read", command=command)),
        "Command ID already used with different contents.", code="COMMAND_ID_CONFLICT", status=409)
    try:
        require(type(row[1]) is str, "Publication receipt requires canonical TEXT.")
        receipt = accepted_receipt(parse_json(row[1].encode(), "cached publication receipt"))
        require(canonical(receipt) == row[1]
            and receipt["command_id"] == command["command_id"]
            and receipt["environment_kind"] == command["environment_kind"],
            "Cached publication receipt identity or encoding differs.")
        historical = registry.db.execute("SELECT body FROM revisions WHERE revision=?",
            (receipt["new_revision"],)).fetchone()
        require(historical is not None and type(historical[0]) is str,
            "Publication history requires canonical TEXT.")
        body = parse_json(historical[0].encode(), "cached publication history")
        require(type(body) is dict and canonical(body) == historical[0]
            and registry_transition_revision(command["expected_revision"], command["command_id"],
                historical[0]) == receipt["new_revision"],
            "Cached publication receipt causal history differs.")
    except (ContractError, SourceError, sqlite3.Error, KeyError, TypeError, ValueError, IndexError) as error:
        raise ContractError("SOURCE_PUBLICATION_RECEIPT_INVALID",
            "Stored publication receipt is invalid. The original command may already have committed; "
            "preserve its exact identity and unknown outcome.", status=409) from error


def publish_native_source_read(*, registry, profile, workspace_revision, project_id, command,
                               artifacts=None, artifacts_factory=None):
    validate_command(command)
    closed(command["payload"], {"request"})
    request = NativeSourcePublicationRequest.from_dict(command["payload"]["request"])
    v = request.to_dict()
    require(v["namespace_id"] == profile.project_id and v["source_fingerprint"] == profile.source_fingerprint
        and v["environment_kind"] == registry.environment_kind == command["environment_kind"]
        and v["project_id"] == project_id and v["expected_workspace_revision"] == workspace_revision
        and v["expected_registry_revision"] == command["expected_revision"],
        "Source publication recipient/workspace/project/command CAS differs.",
        code="SOURCE_PUBLICATION_CONTEXT_MISMATCH", status=409)
    require((artifacts is None) != (artifacts_factory is None)
        and (artifacts_factory is None or callable(artifacts_factory)),
        "Exactly one explicit artifact store or lazy controller factory required.")
    plan = NativeMetadataPlan.from_dict(v["original_native_plan"])
    source = plan.source_plan.to_dict()
    original = source["source_record"]

    def apply(state, payload):
        require(payload == command["payload"], "Publication original command changed.")
        require(project_id in state["projects"], "Biological project unavailable.",
            code="NOT_FOUND", status=404)
        project = state["projects"][project_id]
        current = _current(state, project)
        require(project["source_manifest_revision"] == v["expected_source_manifest_revision"]
            and original["id"] in current["source_revision_ids"]
            and state["source_revisions"][original["id"]] == dict(project_id=project_id, record=original),
            "Publication requires the exact currently active original source.",
            code="SOURCE_PUBLICATION_SOURCE_CHANGED", status=409)
        # Capture revision is historical; publication CAS is independently current.
        # A different administrative edit is not permission to substitute source identity.
        captured = registry.read(source["registry_revision"])["data"]
        old_inventory = inventory_view(captured, project_id)
        require(old_inventory["source_manifest_revision"] == source["source_manifest_revision"]
            and any(row == original for row in old_inventory["source_revisions"]),
            "Original native capture has no matching immutable registry history.",
            code="SOURCE_PUBLICATION_CAPTURE_HISTORY_MISMATCH", status=409)
        require(v["new_source_revision_id"] not in state["source_revisions"]
            and v["read_receipt_id"] not in state.get("source_read_receipts", {}),
            "Source revision/read receipt IDs are immutable and already used.",
            code="ID_CONFLICT", status=409)
        store = artifacts if artifacts is not None else artifacts_factory()
        require(store.registry is registry, "Publication requires the same controller writer.")
        candidate, report = read_source_publication_candidate(
            registry=registry, artifacts=store, profile=profile, request=request)
        try:
            require_observation_current(plan.source_plan, report.to_dict()["payload"]["result"]["byte_after"])
        except OSError as error:
            raise ContractError("SOURCE_PUBLICATION_SOURCE_STAT_UNAVAILABLE",
                "Captured source stat identity cannot be rechecked; no publication.", status=409) from error
        data = candidate.to_dict()
        new = data["candidate_source_record"]
        state.setdefault("source_read_receipts", {})[v["read_receipt_id"]] = dict(
            receipt=deepcopy(data["read_receipt"]),
            publication=dict(schema_version="native-source-read-publication/2", command_id=command["command_id"],
                request_sha256=data["request_sha256"], previous_registry_revision=v["expected_registry_revision"],
                previous_source_manifest_revision=v["expected_source_manifest_revision"],
                source_stat="MATCHED_CAPTURE_IDENTITY_NOT_REHASHED", reason=v["reason"],
                source_manifest_revision=v["expected_source_manifest_revision"],
                max_receipt_bytes=v["max_receipt_bytes"]))
        state["source_revisions"][new["id"]] = dict(project_id=project_id, record=deepcopy(new))
        active = [sid for sid in current["source_revision_ids"] if sid != original["id"]] + [new["id"]]
        selectors = [sid for sid in current["selector_ids"]
            if state["scene_selectors"][sid]["record"]["source_revision_id"] != original["id"]]
        _commit_manifest(state, project, source_ids=active, selector_ids=selectors,
            reason=canonical(dict(schema_version="native-source-read-publication-provenance/1",
                read_receipt_id=v["read_receipt_id"], original_source_revision_id=original["id"],
                new_source_revision_id=new["id"], request_sha256=data["request_sha256"], reason=v["reason"])))
        entry = state["source_read_receipts"][v["read_receipt_id"]]
        entry["publication"]["source_manifest_revision"] = project["source_manifest_revision"]
        PublishedSourceReadEntry.from_dict(entry).require_request(request, command_id=command["command_id"])
        return dict(project_id=project_id, previous_source_revision_id=original["id"],
            source_revision_id=new["id"], read_receipt_id=v["read_receipt_id"],
            source_manifest_revision=project["source_manifest_revision"],
            native_artifact_id=v["expected_parent"]["spec"]["metadata"]["id"], reason_sha256=hash_value(v["reason"]))

    # Public execute() never exposes this handler; replay is matched before any
    # file/stat/producer access, so an exact old receipt stays historical.
    _validate_cached_receipt(registry, command)
    return registry._execute("publish_native_source_read", command, _trusted_handler=apply)
