"""Typed CREATE-only collection observation; no dispatch/resource/scientific grant."""
from dataclasses import dataclass
from compass_czi63x.contracts import require
from compass_czi63x.native_plane_collection_queue_status import NativeCollectionQueueStatus
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import Snapshot
from .native_collection_client import _Session, checked_snapshot, failure


@dataclass(frozen=True)
class CollectionCreateCapability:
    snapshot: Snapshot
    status: NativeCollectionQueueStatus
    original_key: tuple
    endpoint: tuple
    cache_generation: int
    workspace: WorkspaceIdentityView

    @classmethod
    def parse(cls, snapshot, original, *, endpoint, cache_generation, workspace):
        original = original.validated()
        c = original.context
        workspace = WorkspaceIdentityView.from_dict(workspace.to_dict())
        require(workspace.to_dict() == c.workspace.to_dict(), "Authenticated full workspace differs.",
            code="UI_COLLECTION_WORKSPACE_CHANGED",status=409)
        checked_snapshot(snapshot, "platform/native-plane-collection-queue", c.environment_kind)
        status = NativeCollectionQueueStatus.from_dict(snapshot.data).require_context(
            namespace_id=c.profile.project_id, source_fingerprint=c.profile.source_fingerprint,
            environment_kind=c.environment_kind, workspace_revision=c.workspace.revision)
        return cls(snapshot, status, original.key, endpoint, cache_generation, workspace)


def read_create_capability(client, root, original, *, guard=None, previous=None):
    try:
        s = _Session(client, root, original, guard)
        s.profile()
        if previous is not None:
            require(isinstance(previous, CollectionCreateCapability)
                and previous.original_key == original.key and previous.endpoint == s.fence.endpoint
                and previous.cache_generation == s.fence.generation,
                "Previous CREATE capability belongs to another original context.",
                code="UI_COLLECTION_CAPABILITY_STALE", status=409)
            CollectionCreateCapability.parse(previous.snapshot, original,
                endpoint=s.fence.endpoint, cache_generation=s.fence.generation,workspace=previous.workspace)
        status, body = s.call(lambda:client._request("GET",
            "/v1/platform/native-plane-collection-queue", require_snapshot_etag=True,
            etag=None if previous is None else previous.snapshot.revision))
        if status == 304 and body is None and previous is not None:
            snapshot = previous.snapshot
        elif status == 200 and body is not None:
            snapshot = Snapshot.parse(body)
        else:
            raise ValueError("Exact complete CREATE observation required")
        s.profile()
        workspace = s.workspace()
        return CollectionCreateCapability.parse(snapshot, original,
            endpoint=s.fence.endpoint, cache_generation=s.fence.generation,workspace=workspace)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        raise failure(error) from error
