"""First actual T05 producer: immutable DOCUMENT_ONLY source-profile archive.

This validates a source document, not a scientific image/model/result.
"""
from .contracts import canonical, require
from .artifact_staging import MANIFEST_LIMIT, read_regular
from .artifact_store import digest
from .artifact_storage_contract import ArtifactSpec

VALIDATOR_ID = "source-profile-json-v1"


def source_profile_spec(profile):
    dependencies = [profile.source_fingerprint, profile.profile_sha256]
    task = {"operation": "archive-source-profile/1", "dependencies": dependencies}
    return ArtifactSpec.from_dict({"schema_version": "artifact-spec/1",
        "logical_key": "source-profile", "expected_unit_key": "source-profile-" + profile.profile_sha256,
        "task_spec_sha256": digest(task), "validator_id": VALIDATOR_ID, "byte_limit": MANIFEST_LIMIT,
        "metadata": {"id": "source-profile-" + profile.profile_sha256, "role": "REPORT",
            "format": "source-profile+json/1", "dtype": "json", "axes": [], "unit": "not_applicable",
            "grid_id": None, "domain_ids": [], "transform_ids": [], "dependency_ids": dependencies,
            "environment_kind": "DOCUMENT_ONLY"},
        "geometry": {"grid": None, "related_grids": [], "transforms": [], "domains": []}}).to_dict()


def profile_validators(profile):
    expected_spec = source_profile_spec(profile)
    expected_payload = canonical(profile.to_dict()).encode()

    def validate(spec, files):
        require(spec == expected_spec and set(files) == {"source-profile.json"},
                "Source profile manifest/spec не совпадает с actual pinned profile.", code="ARTIFACT_PROFILE_MISMATCH")
        require(read_regular(files["source-profile.json"], limit=MANIFEST_LIMIT) == expected_payload,
                "Source profile bytes не совпадают с verified source profile.", code="ARTIFACT_PROFILE_MISMATCH")
    return {VALIDATOR_ID: validate}


def archive_source_profile(store, profile):
    spec = source_profile_spec(profile)
    ticket = store.reserve(spec, attempt_id="archive-" + profile.profile_sha256)
    status = store.get(spec["metadata"]["id"])
    if status["state"] == "COMMITTED":
        return status
    if status["state"] == "FINALIZED_UNACCEPTED":
        return store.accept(ticket, status["manifest_sha256"])
    writer = store.writer(ticket)
    # An interrupted partial directory must be reconciled explicitly, never overwritten.
    writer.write("source-profile.json", [canonical(profile.to_dict()).encode()])
    writer.seal()
    return store.accept(ticket, store.finalize(ticket))
