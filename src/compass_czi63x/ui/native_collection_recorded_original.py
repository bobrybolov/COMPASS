"""Local sealed journal original handoff; current authenticated context is supplied independently."""
from dataclasses import dataclass
from compass_czi63x.contracts import require
from compass_czi63x.sources import load_profile
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .pending_collection_create_command import PendingCollectionCreateCommand
from .native_collection_create_capability import CollectionCreateCapability


@dataclass(frozen=True)
class CollectionRecordedOriginal:
    original: object
    record_sha256: str


def handoff_recorded_collection_original(client, profile_root, profile, record, context):
    """No HTTP/commands; original/header producer and COMMITTED selection remain separate."""
    require(isinstance(record,PendingCollectionCreateCommand)
        and isinstance(context,CollectionCreateCapability),
        "Independent sealed original and current authenticated context required.",
        code="UI_COLLECTION_ORIGINAL_CONTEXT_REQUIRED",status=409)
    record = PendingCollectionCreateCommand.parse(record.data)
    recipient = {k:record.data["recipient"][k] for k in ("host","port")}
    require(client.connection_endpoint() == recipient
        and context.endpoint == tuple(sorted(recipient.items()))
        and context.cache_generation == client.snapshot_cache_info()["generation"],
        "Original recipient/cache changed; no rebinding.",
        code="UI_COLLECTION_CREATE_RECIPIENT_CHANGED",status=409)
    original = record.original(profile)
    local = load_profile(profile_root,expected_fingerprint=profile.source_fingerprint)
    require(local.to_dict() == profile.to_dict(),
        "Current full accepted profile differs.",code="UI_COLLECTION_PROFILE_CHANGED",status=409)
    workspace = WorkspaceIdentityView.from_dict(context.workspace.to_dict())
    require(workspace.to_dict() == record.workspace.to_dict()
        == original.context.workspace.to_dict()
        and context.original_key == original.key,
        "Independent full authenticated workspace/original source context differs.",
        code="UI_COLLECTION_WORKSPACE_CHANGED",status=409)
    CollectionCreateCapability.parse(context.snapshot,original,endpoint=context.endpoint,
        cache_generation=context.cache_generation,workspace=workspace)
    return CollectionRecordedOriginal(original,record.sha256)
