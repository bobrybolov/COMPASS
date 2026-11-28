"""Read only accepted copy REPORT bytes; no original source or cached-CZI inspection."""
from hashlib import sha256
from .contracts import canonical, require
from .sources import parse_json
from .artifact_staging import read_json_payload
from .input_copy_profile import FILENAME, REPORT_LIMIT
from .input_copy_report_contract import InputCopyReportView, FORMAT


def read_input_copy_report(store, status):
    # ArtifactStore.get has already validated the immutable stored payload.
    spec = status["spec"]
    require(status["state"] == "COMMITTED" and spec["metadata"]["format"] == FORMAT,
        "Committed copy REPORT required.", code="ARTIFACT_REPORT_NOT_AVAILABLE", status=409)
    raw = read_json_payload(store.root / "objects" / status["manifest_sha256"] / FILENAME,
        limit=min(spec["byte_limit"], REPORT_LIMIT))
    payload = parse_json(raw, "accepted-input-copy-report")
    require(canonical(payload).encode() == raw, "Copy report is not canonical.",
        code="ARTIFACT_REPORT_HASH_MISMATCH")
    return InputCopyReportView.from_dict(dict(schema_version="input-copy-report-view/1",
        artifact_id=spec["metadata"]["id"], format=FORMAT,
        environment_kind=spec["metadata"]["environment_kind"],
        manifest_sha256=status["manifest_sha256"],
        content_sha256=status["descriptor"]["artifact"]["content_sha256"],
        task_spec_sha256=spec["task_spec_sha256"], payload_sha256=sha256(raw).hexdigest(),
        payload_size_bytes=len(raw), payload=payload,
        producer={k:status[k] for k in ("job_id","attempt_id","fencing_token")},
        artifact_state="COMMITTED", read_scope="COMMITTED_REPORT_ONLY",
        current_input_freshness="NOT_REVALIDATED", current_cache_freshness="NOT_REVALIDATED",
        current_process_presence="NOT_REVALIDATED", current_resource_enforcement="NOT_REVALIDATED",
        producer_evidence="RECORDED_COMMITTED_ARTIFACT_PRODUCER",
        scientific_qualification="NOT_RUN")).require_artifact(status).to_dict()
