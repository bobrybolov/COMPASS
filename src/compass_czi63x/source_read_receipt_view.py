"""Explicit immutable publication lookup; original command stays an independent input."""
from dataclasses import dataclass
import json
from .contracts import canonical, closed, identifier, require, validate_command
from .records import environment, sha
from .queue_contract import hash_value
from .native_source_publication_contract import NativeSourcePublicationRequest
from .source_read_receipt_contract import PublishedSourceReadEntry
from .source_contract import RawSourceRecord

FLAGS = dict(read_scope="RECORDED_REGISTRY_AND_COMMAND_ROWS_ONLY",
    causal_registry_binding="VERIFIED_RECORDED_REVISION_CHAIN",
    current_source_freshness="NOT_REVALIDATED", current_process_presence="NOT_REVALIDATED",
    current_resource_enforcement="NOT_REVALIDATED", source_bytes="NOT_READ",
    native_reader="NOT_EXECUTED", scientific_qualification="NOT_ESTABLISHED_BY_THIS_VIEW")


def accepted_receipt(value):
    closed(value, {"command_id", "accepted", "job_id", "plan_id", "new_revision", "environment_kind", "blockers"})
    require(identifier(value["command_id"]) and value["accepted"] is True
        and value["job_id"] is None and value["plan_id"] is None
        and sha(value["new_revision"]) and environment(value["environment_kind"]) and value["blockers"] == [],
        "Exact accepted registry command receipt required.")
    return value


@dataclass(frozen=True)
class SourceReadReceiptRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
            "expected_workspace_revision", "expected_registry_revision", "project_id",
            "original_command", "max_output_bytes"})
        require(value["schema_version"] == "source-read-receipt-request/1"
            and all(identifier(value[k]) for k in ("namespace_id", "project_id"))
            and environment(value["environment_kind"])
            and all(sha(value[k]) for k in ("source_fingerprint", "expected_workspace_revision",
                "expected_registry_revision")), "Explicit current recipient/workspace/registry required.")
        command = value["original_command"]
        validate_command(command)
        closed(command["payload"], {"request"})
        publication = NativeSourcePublicationRequest.from_dict(command["payload"]["request"]).to_dict()
        require(command["environment_kind"] == value["environment_kind"]
            and command["expected_revision"] == publication["expected_registry_revision"]
            and all(publication[k] == value[k] for k in ("namespace_id", "source_fingerprint",
                "environment_kind", "expected_workspace_revision", "project_id")),
            "Independent complete original command/recipient differs.",
            code="SOURCE_READ_RECEIPT_BINDING_INVALID", status=409)
        capacity = value["max_output_bytes"]
        require(type(capacity) is int and 1 <= capacity <= 262144,
            "Explicit full lookup wire capacity required.", code="SOURCE_READ_RECEIPT_CAPACITY", status=413)
        body = canonical(value)
        require(len(body.encode()) <= 65536, "Full receipt request exceeds HTTP bound.",
            code="COMMAND_TOO_LARGE", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)


@dataclass(frozen=True)
class SourceReadReceiptView:
    data_json: str

    @classmethod
    def from_dict(cls, value, *, request):
        v = SourceReadReceiptRequest.from_dict(request.to_dict()).to_dict()
        command = v["original_command"]
        pub_request = NativeSourcePublicationRequest.from_dict(command["payload"]["request"])
        closed(value, {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
            "workspace_revision", "registry_revision", "project_id", "published_entry",
            "accepted_command_receipt", "command_fingerprint", "publication_registry_revision",
            "current_source_manifest_revision", "source_membership", "current_source_record"} | set(FLAGS))
        require(value["schema_version"] == "source-read-receipt-view/1"
            and all(value[k] == flag for k, flag in FLAGS.items())
            and all(value[k] == v[k] for k in ("namespace_id", "source_fingerprint", "environment_kind", "project_id"))
            and value["workspace_revision"] == v["expected_workspace_revision"]
            and value["registry_revision"] == v["expected_registry_revision"]
            and sha(value["current_source_manifest_revision"]),
            "Full receipt view current context/limits differs.",
            code="SOURCE_READ_RECEIPT_BINDING_INVALID", status=409)
        entry = PublishedSourceReadEntry.from_dict(value["published_entry"]).require_request(
            pub_request, command_id=command["command_id"]).to_dict()
        receipt = accepted_receipt(value["accepted_command_receipt"])
        require(receipt["command_id"] == command["command_id"]
            and receipt["environment_kind"] == value["environment_kind"]
            and receipt["new_revision"] == value["publication_registry_revision"]
            and value["command_fingerprint"] == hash_value(dict(action="publish_native_source_read", command=command)),
            "Recorded command receipt does not bind the independent full original.",
            code="SOURCE_READ_RECEIPT_BINDING_INVALID", status=409)
        current = value["current_source_record"]
        if current is None:
            require(value["source_membership"] == "HISTORICAL_SUPERSEDED_SOURCE",
                "Absent source is historical, never rebound to another revision.")
        else:
            RawSourceRecord.from_dict(current)
            require(value["source_membership"] == "ACTIVE_CURRENT_SOURCE"
                and current == entry["receipt"]["candidate_source_record"],
                "Active membership requires the exact published source revision.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)
