"""Server-only full native metadata report read; no raw locator or worker access."""
from hashlib import sha256
from .contracts import canonical, require
from .sources import parse_json
from .artifact_staging import read_json_payload
from .native_metadata_profile import FILENAME
from .native_metadata_report_contract import NativeMetadataReportView, FORMAT, VIEW_PAYLOAD_LIMIT


def read_native_metadata_report(store, status):
    # Caller has already verified COMMITTED state/manifest/content via ArtifactStore.get.
    spec = status["spec"]
    path = store.root / "objects" / status["manifest_sha256"] / FILENAME
    require(path.stat(follow_symlinks=False).st_size <= VIEW_PAYLOAD_LIMIT,
            "Committed metadata report exceeds full-view transport capacity; no truncation.",
            code="ARTIFACT_REPORT_TRANSPORT_LIMIT", status=413, category="RESOURCE",
            stage="artifact-report")
    raw = read_json_payload(path, limit=min(spec["byte_limit"], VIEW_PAYLOAD_LIMIT))
    payload = parse_json(raw, "accepted-native-metadata-report")
    require(canonical(payload).encode("utf-8") == raw,
            "Committed native report is not canonical JSON.", code="ARTIFACT_REPORT_HASH_MISMATCH")
    return NativeMetadataReportView.from_dict(dict(
        schema_version="native-metadata-report-view/1", artifact_id=spec["metadata"]["id"],
        format=FORMAT, environment_kind=spec["metadata"]["environment_kind"],
        manifest_sha256=status["manifest_sha256"],
        content_sha256=status["descriptor"]["artifact"]["content_sha256"],
        task_spec_sha256=spec["task_spec_sha256"], payload_sha256=sha256(raw).hexdigest(),
        payload_size_bytes=len(raw), payload=payload, read_scope="COMMITTED_REPORT_ONLY",
        current_input_freshness="NOT_REVALIDATED", scientific_qualification="NOT_RUN")).to_dict()
