"""Explicit TransferSession producer over private staged bytes; no HTTP or acceptance.

query() rehashes PRESENT parts. verify_whole is an explicit additional ordered
whole-file pass, not a metadata-only vs data-I/O switch. The caller owns its I/O
budget, trusted target selection and authoritative UTC.
"""
from dataclasses import dataclass
import json

from .contracts import closed, identifier, require
from .records import sha
from .remote_transfer_bytes import TransferByteCheck
from .remote_transfer_contract import TransferCreateCommand, TransferManifest, TransferSession
from .remote_transfer_staging import TransferPartStaging

STAGING_STATES = {"PARTIAL_STAGING", "PARTS_PRESENT_UNFINALIZED",
                  "INCOMPLETE_STAGING", "EXPIRED_PARTS_RETAINED"}


@dataclass(frozen=True)
class TransferSessionProjection:
    session: TransferSession
    whole_file_check: object

    def to_dict(self):
        return dict(session=self.session.to_dict(),
            whole_file_check=None if self.whole_file_check is None else self.whole_file_check.to_dict(),
            part_readback_scope="ALL_PRESENT_STAGED_PARTS",
            permits_artifact_registration=False, source_registration="NOT_PERFORMED",
            server_authentication="NOT_ESTABLISHED", scientific_qualification="NOT_RUN")


def transfer_session_snapshot(staging, *, original_command, expected_transfer_id,
                              expected_server_id, current_source_fingerprint,
                              now_utc, verify_whole):
    require(type(staging) is TransferPartStaging and type(original_command) is TransferCreateCommand,
            "Exact staging owner and independently selected original command required.")
    require(type(verify_whole) is bool and identifier(expected_transfer_id)
            and type(expected_server_id) is str and bool(expected_server_id)
            and sha(current_source_fingerprint),
            "Explicit whole-verification choice and independent target/source required.")
    original = TransferCreateCommand.from_dict(original_command.to_dict())
    data = original.to_dict()
    binding = json.loads(staging._metadata)  # Closed internal transfer-staging/1, not an auth receipt.
    require(binding["schema_version"] == "transfer-staging/1"
            and binding["expected_server_id"] == expected_server_id
            and binding["source_fingerprint"] == current_source_fingerprint
            and staging.transfer_id == expected_transfer_id
            and staging.command.to_dict() == data,
            "Original transfer/command/server/source context differs; no data access or rebind.",
            code="REMOTE_TRANSFER_CONTEXT_MISMATCH")
    status = staging.query(now_utc=now_utc)
    closed(status, {"schema_version", "transfer_id", "command_id", "manifest_sha256",
        "state", "reason", "verified_parts", "part_count", "whole_file_verified",
        "permits_artifact_registration", "scientific_acceptance", "worker_exit_proven"})
    require(status["schema_version"] == "transfer-staging-status/1"
            and status["state"] in STAGING_STATES
            and status["transfer_id"] == expected_transfer_id
            and status["command_id"] == data["command_id"]
            and status["manifest_sha256"] == data["manifest_sha256"]
            and status["whole_file_verified"] is False
            and status["permits_artifact_registration"] is False
            and status["worker_exit_proven"] is False
            and status["scientific_acceptance"] == "NOT_IMPLIED_BY_TRANSFER",
            "Unsupported or mismatched staging status; never infer acceptance.",
            code="REMOTE_TRANSFER_STAGING_STATUS_UNSUPPORTED")
    manifest = TransferManifest.from_dict(data["manifest"])
    file = manifest.to_dict()["files"][0]
    proof = None
    if status["state"] == "EXPIRED_PARTS_RETAINED":
        state, reason = "EXPIRED", status["reason"] or "EXPIRED_STAGED_BYTES_RETAINED"
    elif status["reason"] is not None:
        state, reason = "TRANSFERRING", "STAGING_RECONCILIATION_REQUIRED:" + status["reason"]
    elif status["state"] == "PARTS_PRESENT_UNFINALIZED" and verify_whole:
        proof = staging.verify_complete(now_utc=now_utc)
        require(type(proof) is TransferByteCheck and proof.manifest_sha256 == manifest.revision
                and proof.sha256 == file["sha256"] and proof.size_bytes == file["size_bytes"],
                "Actual whole-file check differs from the original.",
                code="REMOTE_TRANSFER_WHOLE_HASH_MISMATCH")
        state, reason = "VERIFIED", None
    else:
        state = "TRANSFERRING" if status["verified_parts"] else "CREATED"
        reason = ("WHOLE_FILE_VERIFICATION_NOT_RUN" if status["state"] == "PARTS_PRESENT_UNFINALIZED"
                  else "PARTS_INCOMPLETE")
    value = dict(schema_version="transfer-session/1", id=expected_transfer_id,
        project_id=data["project_id"], direction=data["direction"],
        manifest_sha256=manifest.revision, total_bytes=file["size_bytes"],
        part_count=status["part_count"], verified_parts=status["verified_parts"], state=state,
        whole_sha256=file["sha256"], expires_at_utc=data["expires_at_utc"],
        reason=reason, scientific_acceptance="NOT_IMPLIED_BY_TRANSFER")
    session = TransferSession.from_dict(value, manifest=manifest,
        expected_project_id=data["project_id"], expected_direction=data["direction"])
    return TransferSessionProjection(session, proof)
