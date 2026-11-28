"""Bounded committed report reads; never open a source locator or image/mask."""
from hashlib import sha256

from .contracts import canonical, require
from .sources import parse_json
from .artifact_staging import read_regular
from .artifact_report_contract import ArtifactReportView, FORMAT, FILENAME
from .byte_io_profile import REPORT_LIMIT


def read_artifact_report(store, artifact_id):
    status = store.get(artifact_id)
    require(status["state"] == "COMMITTED", "Report is not a verified committed artifact.",
            code="ARTIFACT_REPORT_NOT_AVAILABLE", status=409, category="SUPPORT", stage="artifact-report",
            actual_dependencies={"artifact_state": status["state"], "reason": status["reason_code"]})
    spec = status["spec"]
    if spec["metadata"]["format"] == "declared-native-metadata-report+json/1":
        from .native_metadata_report import read_native_metadata_report
        return read_native_metadata_report(store, status)
    if spec["metadata"]["format"] == "declared-native-plane-report+json/1":
        from .native_plane_report import read_native_plane_report
        return read_native_plane_report(store, status)
    if spec["metadata"]["format"] == "input-cache-copy-report+json/1":
        from .input_copy_report import read_input_copy_report
        return read_input_copy_report(store, status)
    require(spec["metadata"]["format"] == FORMAT, "Typed report reader is not installed for this format.",
            code="ARTIFACT_REPORT_UNSUPPORTED", status=501, category="SUPPORT", stage="artifact-report")
    raw = read_regular(store.root / "objects" / status["manifest_sha256"] / FILENAME, limit=REPORT_LIMIT)
    payload = parse_json(raw, "accepted-byte-report")
    require(canonical(payload).encode("utf-8") == raw, "Committed report is not canonical JSON.",
            code="ARTIFACT_REPORT_HASH_MISMATCH")
    descriptor = status["descriptor"]["artifact"]
    view = ArtifactReportView.from_dict({
        "schema_version": "artifact-report-view/1", "artifact_id": artifact_id,
        "format": FORMAT, "environment_kind": spec["metadata"]["environment_kind"],
        "manifest_sha256": status["manifest_sha256"], "content_sha256": descriptor["content_sha256"],
        "task_spec_sha256": spec["task_spec_sha256"], "payload_sha256": sha256(raw).hexdigest(),
        "payload_size_bytes": len(raw), "payload": payload, "read_scope": "COMMITTED_REPORT_ONLY",
        "current_input_freshness": "NOT_REVALIDATED", "scientific_qualification": "NOT_RUN",
    })
    return view.to_dict()
