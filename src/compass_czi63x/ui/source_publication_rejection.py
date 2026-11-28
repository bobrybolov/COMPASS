"""Closed private proof of one typed initial rejection; never cancellation or inference."""
from dataclasses import dataclass
import json
from compass_czi63x.contracts import canonical, closed, require
from compass_czi63x.error_contract import ErrorRecord
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.records import sha
from .foundation_client import ClientError, Snapshot
from .pending_byte_command import PendingCommandError
from .pending_source_publication_command import PendingSourcePublicationCommand

SCHEMA = "compass.ui-source-publication-initial-rejection/1"
ORIGIN = "DIRECT_INITIAL_TYPED_HTTP_REJECTION"
MAX_BYTES = 1048576
STATES = frozenset({"INITIAL_REJECTION_OBSERVED","INITIAL_REJECTION_ARCHIVE_PENDING",
    "RESTORED_INITIAL_REJECTION","INITIAL_REJECTION_RETIRED"})


def _evidence(record, value):
    closed(value, {"origin","command_id","http_status","backend_error","registry_snapshot_ref"})
    require(value["origin"] == ORIGIN and value["command_id"] == record.command.command_id
        and type(value["http_status"]) is int and value["http_status"] == 409,
        "Exact direct initial typed rejection required; replay/labels are not evidence.")
    error = ErrorRecord.from_dict(value["backend_error"]).to_dict()
    expected = record.command.expected_revision
    require(error["code"] == "REVISION_CONFLICT" and error.get("stage") == "registry"
        and error.get("expected_dependencies") == {"registry_revision":expected},
        "Initial registry rejection does not bind the full original command.")
    actual = error.get("actual_dependencies")
    require(type(actual) is dict and set(actual) == {"registry_revision"}
        and sha(actual["registry_revision"]) and actual["registry_revision"] != expected,
        "A distinct exact actual registry revision is required.")
    ref = value["registry_snapshot_ref"]
    closed(ref, {"resource_id","revision","environment_kind","state","blockers","data_sha256"})
    require(ref["resource_id"] == "registry" and ref["revision"] == actual["registry_revision"]
        and ref["environment_kind"] == record.identity["environment_kind"] and ref["state"] == "READY"
        and type(ref["blockers"]) is list and ref["blockers"] == [] and sha(ref["data_sha256"]),
        "Complete matching READY registry snapshot reference required.")
    return value


@dataclass(frozen=True)
class InitialRejectedPublicationArchive:
    record_json: str

    @property
    def data(self):
        return json.loads(self.record_json)

    @property
    def original(self):
        return PendingSourcePublicationCommand.parse(self.data["original"])

    @classmethod
    def observe(cls, record, error):
        # Only trusted Gateway.submit calls this on its first freshly sealed direct POST.
        record = PendingSourcePublicationCommand.parse(record.data)
        require(isinstance(error,ClientError) and error.code == "REVISION_CONFLICT" and error.command_id == record.command.command_id
            and type(error.status) is int and error.status == 409
            and isinstance(error.backend_error,ErrorRecord) and isinstance(error.current_snapshot,Snapshot),
            "Actual typed HTTP error and registry snapshot required.")
        snapshot = error.current_snapshot
        evidence = dict(origin=ORIGIN,command_id=error.command_id,http_status=error.status,
            backend_error=error.backend_error.to_dict(),
            registry_snapshot_ref=dict(resource_id=snapshot.resource_id,revision=snapshot.revision,
                environment_kind=snapshot.environment_kind,state=snapshot.state,
                blockers=snapshot.blockers,data_sha256=hash_value(snapshot.data)))
        _evidence(record,evidence)
        value = dict(schema_version=SCHEMA,original=record.data,evidence=evidence)
        value["rejection_sha256"] = hash_value(value)
        return cls.parse(value)

    @classmethod
    def parse(cls, value):
        try:
            closed(value, {"schema_version","original","evidence","rejection_sha256"})
            require(value["schema_version"] == SCHEMA,"Exact initial rejection schema required.")
            record = PendingSourcePublicationCommand.parse(value["original"])
            _evidence(record,value["evidence"])
            require(sha(value["rejection_sha256"]) and value["rejection_sha256"] ==
                hash_value({k:v for k,v in value.items() if k != "rejection_sha256"}),
                "Initial rejection archive digest differs.")
            body = canonical(value)
            require(len(body.encode()) <= MAX_BYTES,"Initial rejection archive exceeds fixed capacity.")
            return cls(body)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise PendingCommandError("Invalid initial rejection archive; preserve all originals.") from error
