"""Server-only committed plane-report read; no source locator, decode or job mutation."""
from hashlib import sha256
from .contracts import canonical, require
from .sources import parse_json
from .artifact_staging import read_json_payload
from .native_plane_profile import FILENAME
from .native_plane_report_contract import (
    NativePlaneReportView, FORMAT, VIEW_PAYLOAD_LIMIT, FLAGS)


def read_native_plane_report(store, status):
    # Generic report reader already required verified COMMITTED ArtifactStore status.
    spec = status["spec"]
    path = store.root / "objects" / status["manifest_sha256"] / FILENAME
    require(path.stat(follow_symlinks=False).st_size <= VIEW_PAYLOAD_LIMIT,
            "Committed plane report exceeds full-view capacity; no truncation.",
            code="ARTIFACT_REPORT_TRANSPORT_LIMIT", status=413, category="RESOURCE",
            stage="artifact-report")
    raw = read_json_payload(path, limit=min(spec["byte_limit"], VIEW_PAYLOAD_LIMIT))
    payload = parse_json(raw, "accepted-native-plane-report")
    require(canonical(payload).encode() == raw, "Committed plane report is not canonical JSON.",
            code="ARTIFACT_REPORT_HASH_MISMATCH")
    view = NativePlaneReportView.from_dict(dict(
        schema_version="native-plane-report-view/1", artifact_id=spec["metadata"]["id"],
        format=FORMAT, environment_kind=spec["metadata"]["environment_kind"],
        manifest_sha256=status["manifest_sha256"],
        content_sha256=status["descriptor"]["artifact"]["content_sha256"],
        task_spec_sha256=spec["task_spec_sha256"], payload_sha256=sha256(raw).hexdigest(),
        payload_size_bytes=len(raw), payload=payload,
        producer={k:status[k] for k in ("job_id", "attempt_id", "fencing_token")}, **FLAGS))
    return view.require_artifact(status).to_dict()
