"""Bounded committed report byte export; no source locator, arrays or computation."""
from hashlib import sha256
import json
import os
import stat
from .contracts import canonical, require
from .artifact_staging import MANIFEST_LIMIT, read_regular
from .report_file_contract import (ReportFileReadRequest, ReportFileReadGrant,
    ReportFileChunkRequest, ReportFileChunkReceipt, REPORT_FILES, digest)

def build_report_read_grant(store, *, profile, environment_kind, workspace_revision, request):
    request = ReportFileReadRequest.from_dict(request.to_dict()).require_context(
        namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
        environment_kind=environment_kind, workspace_revision=workspace_revision)
    r = request.to_dict()
    status = store.get_committed_bounded(r["artifact_id"],
        expected_spec_sha256=r["expected_spec_sha256"],
        expected_manifest_sha256=r["expected_manifest_sha256"],
        expected_content_sha256=r["expected_content_sha256"],
        max_payload_bytes=r["max_artifact_bytes"], allowed_roles={"REPORT"},
        allowed_formats=set(REPORT_FILES))
    require(status["state"] == "COMMITTED", "Report payload is not currently verified COMMITTED.",
        code="REPORT_READ_NOT_AVAILABLE", status=409,
        actual_dependencies={"state": status["state"], "reason": status["reason_code"]})
    directory = store.root / "objects" / status["manifest_sha256"]
    raw = read_regular(directory / "manifest.json", limit=MANIFEST_LIMIT)
    manifest = json.loads(raw)
    require(sha256(raw).hexdigest() == r["expected_manifest_sha256"]
        and len(manifest["files"]) == 1,
        "Exact single-file report manifest required.", code="REPORT_READ_GRANT_MISMATCH", status=409)
    descriptor = status["descriptor"] | dict(binary_readable=True,
        byte_limit=r["max_chunk_bytes"], reason_code=None)
    value = dict(schema_version="report-file-read-grant/1", request=r,
        descriptor=descriptor, file=manifest["files"][0],
        producer={k:status[k] for k in ("job_id", "attempt_id", "fencing_token")},
        read_scope="COMMITTED_ENGINEERING_REPORT_FILE_ONLY", artifact_state="COMMITTED",
        current_input_freshness="NOT_REVALIDATED", scientific_qualification="NOT_RUN",
        raw_array_access="NOT_GRANTED", mask_array_access="NOT_GRANTED")
    return ReportFileReadGrant.from_dict(value).require_original(request).require_status(status)

def _read_file_chunk(store, grant, *, offset, byte_count):
    value = grant.to_dict(); entry = value["file"]; manifest = value["request"]["expected_manifest_sha256"]
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    root_fd = os.open(store.root, flags)
    objects_fd = directory_fd = file_fd = None
    identity = lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
    try:
        objects_fd = os.open("objects", flags, dir_fd=root_fd)
        directory_fd = os.open(manifest, flags, dir_fd=objects_fd)
        directory_before = os.fstat(directory_fd)
        file_fd = os.open(entry["path"], os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK, dir_fd=directory_fd)
        before = os.fstat(file_fd)
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
            and before.st_uid == os.getuid() and before.st_size == entry["size_bytes"]
            and before.st_size <= value["request"]["max_artifact_bytes"],
            "Exact bounded independent report file required.", code="REPORT_READ_FILE_CHANGED", status=409)
        h = sha256(); position = 0; parts = []
        while True:
            chunk = os.read(file_fd, min(65536, entry["size_bytes"] - position + 1))
            if not chunk:
                break
            h.update(chunk)
            begin = max(offset, position); end = min(offset + byte_count, position + len(chunk))
            if begin < end:
                parts.append(chunk[begin-position:end-position])
            position += len(chunk)
            require(position <= entry["size_bytes"], "Report grew during read.",
                code="REPORT_READ_FILE_CHANGED", status=409)
        after = os.fstat(file_fd)
        current = os.stat(entry["path"], dir_fd=directory_fd, follow_symlinks=False)
        current_directory = os.stat(manifest, dir_fd=objects_fd, follow_symlinks=False)
        require(position == entry["size_bytes"] and h.hexdigest() == entry["sha256"]
            and identity(before) == identity(after) == identity(current)
            and stat.S_ISDIR(current_directory.st_mode)
            and directory_before.st_dev == current_directory.st_dev
            and directory_before.st_ino == current_directory.st_ino,
            "Report content/path identity changed; no partial bytes returned.",
            code="REPORT_READ_FILE_CHANGED", status=409)
        data = b"".join(parts)
        require(len(data) == byte_count, "Report byte range incomplete.", code="REPORT_READ_FILE_CHANGED", status=409)
        return data
    finally:
        for fd in (file_fd, directory_fd, objects_fd, root_fd):
            if fd is not None:
                os.close(fd)

def read_report_file_chunk(store, *, profile, environment_kind, workspace_revision, request):
    request = ReportFileChunkRequest.from_dict(request.to_dict()); r = request.to_dict()
    original = ReportFileReadGrant.from_dict(r["grant"])
    current = build_report_read_grant(store, profile=profile, environment_kind=environment_kind,
        workspace_revision=workspace_revision,
        request=ReportFileReadRequest.from_dict(r["grant"]["request"]))
    require(current.to_dict() == original.to_dict(), "Original report grant changed; no rebinding.",
        code="REPORT_READ_GRANT_MISMATCH", status=409)
    data = _read_file_chunk(store, current, offset=r["offset"], byte_count=r["byte_count"])
    receipt = ReportFileChunkReceipt.from_dict(dict(schema_version="report-file-chunk-receipt/1",
        grant_sha256=current.sha256, file_sha256=r["grant"]["file"]["sha256"],
        chunk_sha256=sha256(data).hexdigest(), offset=r["offset"], byte_count=r["byte_count"],
        file_size_bytes=r["grant"]["file"]["size_bytes"],
        current_input_freshness="NOT_REVALIDATED", scientific_qualification="NOT_RUN"))
    return data, receipt.require_request(request).require_bytes(data)
