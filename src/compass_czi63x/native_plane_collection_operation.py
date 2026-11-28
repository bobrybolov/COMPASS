"""Sequential private collection staging with one shared source byte interval.

No queue, DB, resource admission or artifact publication. The caller must supply
a separately admitted process for blocking native decode. A successful context
exposes private files only after all source checks. Every exit removes only the
temporary directory allocated by this operation; errors/cancellation expose none.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .contracts import canonical, require
from .native_metadata import _reader_binding
from .native_plane import NativePlaneLimits, read_native_plane
from .native_plane_collection_plan import NativePlaneCollectionPlan, OPERATION
from .native_plane_collection_contract import (
    SCHEMA, FLAGS, REPORT_FILENAME, member_record, validate_collection_success)
from .native_plane_snapshot import snapshot_native_plane
from .source_byte_binding import verify_declared_bytes
from .source_scan import _cancelled, _progress
from .verified_native_source import verified_native_source


@dataclass(frozen=True)
class NativePlaneCollectionCapture:
    status: str
    reason: object
    report_json: str
    directory: object

    def report(self):
        return json.loads(self.report_json)


def _write_private(directory, name, payload):
    """Only flat operation-generated names in a newly allocated private directory."""
    fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())


def _capture(plan, directory, *, cancel, progress):
    value = plan.to_dict()
    source_plan = plan.source_plan
    source = source_plan.to_dict()
    record = source["source_record"]
    report = dict(schema_version=SCHEMA, operation=OPERATION,
        plan_sha256=plan.plan_sha256, source_plan_sha256=source_plan.plan_sha256,
        status="NOT_RUN", reason=None, byte_before=None, byte_after=None,
        members=[], source_hash_io=None, **FLAGS)

    def finish(status, reason):
        report.update(status=status, reason=reason)
        # Partial native members are never returned as usable collection evidence.
        if status != "OBSERVED_NATIVE_PLANE_COLLECTION":
            report["members"] = []
        require(len(canonical(report).encode()) <= value["max_report_bytes"],
                "Collection report exceeds explicit capacity; no truncation.",
                code="NATIVE_COLLECTION_OUTPUT_LIMIT", status=413)
        return report

    def hash_progress(phase):
        return None if progress is None else lambda e: _progress(progress, e | dict(operation_stage=phase))

    before = verify_declared_bytes(source_plan, cancel=cancel,
        progress=hash_progress("SOURCE_SHA_BEFORE_NATIVE_COLLECTION"))
    report["byte_before"] = before
    if before["status"] != "VERIFIED_DECLARED_BYTES":
        return finish(before["status"], before["reason"])
    if _cancelled(cancel):
        return finish("CANCELLED", "CANCEL_REQUESTED")
    _, actual = _reader_binding()
    require(canonical(actual) == canonical(plan.sequence.plans()[0].to_dict()["reader_identity"]),
            "Installed reader differs from immutable collection.",
            code="NATIVE_COLLECTION_READER_MISMATCH", status=409)
    row = dict(relative_path=record["relative_path"], kind="FILE", eligibility="ELIGIBLE",
        reason="DECLARED_NATIVE_PLANE_COLLECTION", identity=before["observed_file_identity"])
    # Keep one verified readonly descriptor alive across every decode and the
    # final full hash. The context also checks its descriptor AND current path
    # identities on exit; a path replacement cannot select another CZI member.
    with verified_native_source(source["root"], row,
            expected_root=before["observed_root_identity"],
            max_file_bytes=source["max_file_bytes"], buffer_bytes=source["chunk_bytes"]) as handle:
        plans = plan.sequence.plans()
        for index, (original, expected) in enumerate(zip(plans, value["expected_planes"])):
            if _cancelled(cancel):
                return finish("CANCELLED", "CANCEL_REQUESTED")
            _progress(progress, dict(stage="NATIVE_COLLECTION_PLANE_DECODE",
                operation_stage="NATIVE_COLLECTION_PLANE_DECODE",
                index=index, total_planes=len(plans), bytes_read=None, total_bytes=None))
            if _cancelled(cancel):
                return finish("CANCELLED", "CANCEL_REQUESTED")
            request = original.to_dict()
            handle.seek(0)
            plane = read_native_plane(handle, limits=NativePlaneLimits.from_dict(request["plane_limits"]),
                selector=request["selector"], environment_kind=record["environment_kind"])
            if _cancelled(cancel):
                return finish("CANCELLED", "CANCEL_REQUESTED")
            snapshot = snapshot_native_plane(original, plane)
            header = snapshot.header()
            require(header["storage"]["axes"] == expected["returned_axes"]
                    and header["storage"]["dtype"] == expected["dtype"],
                    "Collection native axes/dtype differ; conversion is forbidden.",
                    code="NATIVE_COLLECTION_EXPECTATION_MISMATCH", status=409)
            member = member_record(index, original, header["plane_metadata"],
                payload_size=len(snapshot.payload), payload_sha256=sha256(snapshot.payload).hexdigest())
            _write_private(directory, member["storage"]["filename"], snapshot.payload)
            report["members"].append(member)
            # Retain metadata/digests only; no arrays or payloads across planes.
            del plane, snapshot
            require(sum(m["storage"]["size_bytes"] for m in report["members"])
                    + value["max_report_bytes"] <= value["max_staged_bytes"],
                    "Collection staged-byte capacity exceeded.", code="NATIVE_COLLECTION_OUTPUT_LIMIT", status=413)
        if _cancelled(cancel):
            return finish("CANCELLED", "CANCEL_REQUESTED")
        after = verify_declared_bytes(source_plan, cancel=cancel,
            progress=hash_progress("SOURCE_SHA_AFTER_NATIVE_COLLECTION"))
        report["byte_after"] = after
        if after["status"] != "VERIFIED_DECLARED_BYTES":
            return finish(after["status"], after["reason"])
        if any(before[k] != after[k] for k in ("observed_root_identity", "observed_file_identity")):
            return finish("STALE", "SOURCE_IDENTITY_CHANGED_BETWEEN_STAGES")
    if _cancelled(cancel):
        return finish("CANCELLED", "CANCEL_REQUESTED")
    report["source_hash_io"] = dict(completed_full_passes=2,
        logical_bytes_read=before["bytes_read"] + report["byte_after"]["bytes_read"],
        scope="DECLARED_SOURCE_HASH_READS_EXCLUDES_NATIVE_DECODER_IO")
    report = finish("OBSERVED_NATIVE_PLANE_COLLECTION", None)
    validate_collection_success(plan, report)
    _write_private(directory, REPORT_FILENAME, canonical(report).encode())
    if _cancelled(cancel):
        return finish("CANCELLED", "CANCEL_REQUESTED")
    return report


@contextmanager
def stage_native_plane_collection(plan, *, staging_parent, cancel=None, progress=None):
    """Scope-bound private files, never a committed artifact or worker grant.

    Failed/cancelled captures yield directory=None. Success paths are valid only
    inside this context. The caller must not publish until separate owned-job,
    current-input and ArtifactStore acceptance gates have all passed.
    """
    plan = NativePlaneCollectionPlan.from_dict(plan.to_dict())
    with TemporaryDirectory(prefix="native-collection-", dir=staging_parent) as path:
        directory = Path(path)
        report = _capture(plan, directory, cancel=cancel, progress=progress)
        if report["status"] != "OBSERVED_NATIVE_PLANE_COLLECTION":
            # Clean before exposing even a failure result to the caller.
            for child in directory.iterdir():
                child.unlink()
            exposed = None
        else:
            exposed = directory
        yield NativePlaneCollectionCapture(report["status"], report["reason"], canonical(report), exposed)
