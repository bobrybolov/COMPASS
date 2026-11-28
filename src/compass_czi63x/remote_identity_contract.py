"""T04 pure remote identity declarations. No transport, receipt trust or execution grant."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json

from .contracts import canonical, closed, require
from .records import sha

QUALIFICATIONS = ("NOT_RUN", "FAILED", "QUALIFIED_FOR_DECLARED_SCOPE")
BINDINGS = ("execution_profile_sha256", "application_build", "overlay_manifest_sha256",
            "source_fingerprint", "runtime_lock_sha256")
IDENTITY_FIELDS = ("server_id", "service_instance_id", "boot_id", "project_id",
    "workspace_id", "application_build", "overlay_manifest_sha256", "source_fingerprint",
    "api_schema_range", "execution_profile_sha256", "runtime_lock_sha256",
    "gpu_uuid", "environment_kind")
HASH_FIELDS = frozenset({"overlay_manifest_sha256", "source_fingerprint",
                       "execution_profile_sha256", "runtime_lock_sha256"})
ENVIRONMENTS = ("REAL", "SYNTHETIC", "DOCUMENT_ONLY")


def _text(value):
    return (isinstance(value, str) and bool(value) and len(value) <= 4096
            and value.strip() == value and all(ord(c) >= 32 for c in value))


def _strings(value, *, required=False):
    return isinstance(value, list) and (bool(value) or not required) and all(_text(x) for x in value)


@dataclass(frozen=True)
class QualificationRecord:
    """A self-declared record; evidence IDs are not verified by parsing them."""
    data_json: str

    @classmethod
    def from_dict(cls, value):
        require(isinstance(value, dict), "Qualification declaration must be an object.")
        closed(value, {"status", "declared_scope", "evidence_ids", *BINDINGS,
                      "model_load_receipt_ids"})
        require(value["status"] in QUALIFICATIONS,
                "Unknown remote qualification status is unsupported.",
                code="REMOTE_QUALIFICATION_STATUS_UNSUPPORTED")
        require(_strings(value["declared_scope"], required=True)
                and _strings(value["evidence_ids"])
                and _strings(value["model_load_receipt_ids"]),
                "Explicit scope and receipt/evidence identifiers required.")
        require(_text(value["application_build"])
                and all(sha(value[k]) for k in HASH_FIELDS),
                "Exact build/source/profile/overlay/runtime declarations required.")
        if value["status"] == "QUALIFIED_FOR_DECLARED_SCOPE":
            require(bool(value["evidence_ids"]), "Qualified declaration lacks evidence identifiers.",
                    code="REMOTE_QUALIFICATION_DECLARATION_INCOMPLETE")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


@dataclass(frozen=True)
class RemoteServerSnapshot:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        require(isinstance(value, dict), "Remote server declaration must be an object.")
        closed(value, {"schema_version", *IDENTITY_FIELDS, "gpu_qualification",
                      "observed_at_utc", "qualification_records"})
        require(value["schema_version"] == "remote-server/1",
                "Unknown remote server schema is unsupported.",
                code="REMOTE_SERVER_SCHEMA_UNSUPPORTED")
        require(all(_text(value[k]) for k in IDENTITY_FIELDS
                    if k not in HASH_FIELDS | {"gpu_uuid", "environment_kind"})
                and all(sha(value[k]) for k in HASH_FIELDS)
                and value["environment_kind"] in ENVIRONMENTS
                and (value["gpu_uuid"] is None or _text(value["gpu_uuid"])),
                "Exact remote identity and explicit nullable GPU identity required.")
        require(value["gpu_qualification"] in QUALIFICATIONS,
                "Unknown remote GPU qualification is unsupported.",
                code="REMOTE_QUALIFICATION_STATUS_UNSUPPORTED")
        require(_text(value["observed_at_utc"]), "Declared UTC observation is missing.")
        try:
            observed = datetime.fromisoformat(value["observed_at_utc"])
            utc = observed.tzinfo is not None and observed.utcoffset() == timedelta(0)
        except ValueError:
            utc = False
        require(utc, "A syntactically valid UTC timestamp is required; freshness is separate.",
                code="REMOTE_OBSERVATION_TIME_INVALID")
        require(isinstance(value["qualification_records"], list),
                "Explicit remote qualification record list required.")
        records = [QualificationRecord.from_dict(x).to_dict()
                   for x in value["qualification_records"]]
        qualified = [r for r in records if r["status"] == "QUALIFIED_FOR_DECLARED_SCOPE"]
        for record in qualified:
            require(all(record[k] == value[k] for k in BINDINGS),
                    "Qualified declaration belongs to another build/source/profile/lock.",
                    code="REMOTE_QUALIFICATION_BINDING_MISMATCH")
        if value["gpu_qualification"] == "QUALIFIED_FOR_DECLARED_SCOPE":
            require(_text(value["gpu_uuid"]) and bool(qualified),
                    "Qualified GPU declaration needs a GPU identity and matching scoped record.",
                    code="REMOTE_QUALIFICATION_DECLARATION_INCOMPLETE")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def revision(self):
        return sha256(self.data_json.encode()).hexdigest()


@dataclass(frozen=True)
class RemoteIdentityComparison:
    """Exact declared-field comparison, not authentication or API-range negotiation."""
    snapshot_revision: str
    mismatched_fields: tuple
    unconfigured_fields: tuple

    @property
    def verdict(self):
        if self.unconfigured_fields:
            return "EXPECTED_IDENTITY_UNCONFIGURED"
        if self.mismatched_fields:
            return "DECLARED_IDENTITY_MISMATCH"
        return "DECLARATIONS_MATCH_ONLY"

    @property
    def allows_mutations(self):
        return False

    @property
    def qualification_authority(self):
        return "UNVERIFIED_SELF_DECLARED_METADATA"


def compare_declared_identity(snapshot, *, expected, current_source_fingerprint):
    """Caller supplies active source separately; historical proposal pins never rebind it."""
    require(type(snapshot) is RemoteServerSnapshot, "Exact remote snapshot required.")
    snapshot = RemoteServerSnapshot.from_dict(snapshot.to_dict())
    require(isinstance(expected, dict), "Explicit expected remote identity required.")
    closed(expected, set(IDENTITY_FIELDS))
    require(sha(current_source_fingerprint), "Explicit current scientific source required.")
    unknown, mismatches = [], []
    data = snapshot.to_dict()
    for key in IDENTITY_FIELDS:
        value = expected[key]
        if key == "gpu_uuid":
            require(value is None or _text(value), "Expected GPU identity is string or explicit null.")
        elif value is None:
            unknown.append(key)
            continue
        elif key in HASH_FIELDS:
            require(sha(value), "Expected source/profile/overlay/lock must be exact hashes.")
        elif key == "environment_kind":
            require(value in ENVIRONMENTS, "Expected remote namespace is unsupported.")
        else:
            require(_text(value), "Expected remote identity field is invalid.")
        if data[key] != value:
            mismatches.append(key)
    # The proposal may retain an older source fingerprint for provenance. Even
    # matching old server+expected declarations must not match the active source.
    if (data["source_fingerprint"] != current_source_fingerprint
            or expected["source_fingerprint"] != current_source_fingerprint):
        if "source_fingerprint" not in mismatches:
            mismatches.append("source_fingerprint")
    return RemoteIdentityComparison(snapshot.revision, tuple(mismatches), tuple(unknown))
