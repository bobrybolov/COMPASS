"""Closed historical collection metadata; no raw/native/array access or grant."""
from dataclasses import dataclass
from hashlib import sha256
import json
from types import SimpleNamespace

from .contracts import canonical, closed, identifier, require
from .records import sha
from .queue_contract import JobSpec
from .artifact_storage_contract import ArtifactSpec, ArtifactStorageStatus
from .native_plane_collection_plan import NativePlaneCollectionPlan
from .native_plane_collection_contract import validate_collection_success, REPORT_FILENAME
from .native_plane_collection_profile import collection_spec, plan_from_spec, PLAN_FILENAME

MAX_VIEW_BYTES = 2 * 1024 * 1024 - 4096
ERROR = "NATIVE_COLLECTION_HEADER_MISMATCH"
FLAGS = dict(read_scope="COMMITTED_COLLECTION_PLAN_REPORT_AND_MANIFEST_METADATA_ONLY",
    array_delivery="NOT_INCLUDED", raw_czi_io="NOT_RUN", native_decoder="NOT_RUN",
    mask_array_io="NOT_RUN", current_source_freshness="NOT_REVALIDATED",
    current_process_presence="NOT_REVALIDATED", current_resource_enforcement="NOT_REVALIDATED",
    array_payload_freshness="NOT_REVALIDATED", physical_geometry="NOT_QUALIFIED",
    channel_role_mapping="NOT_RESOLVED", scientific_execution="NOT_RUN",
    scientific_qualification="NOT_RUN", preparation="NOT_RUN",
    metadata_dictionary_additions="NONE_IMAGE_DESCRIPTOR_FIELDS_ONLY",
    payload_integrity="METADATA_HASHES_VERIFIED_ARRAYS_BOUND_TO_COMMITTED_MANIFEST_NOT_REREAD")


def _check(condition, message):
    require(condition, message, code=ERROR, status=409)


def _capacity(value):
    require(type(value) is int and 1 <= value <= MAX_VIEW_BYTES,
        "Explicit bounded complete collection metadata capacity required.",
        code="NATIVE_COLLECTION_HEADER_CAPACITY_INVALID")


def _job_plan(spec):
    spec = JobSpec.from_dict(spec).to_dict()
    plan = plan_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
                                               source_fingerprint=spec["source_fingerprint"]))
    return spec, plan


@dataclass(frozen=True)
class NativeCollectionHeaderRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        hashes = {"source_fingerprint", "expected_workspace_revision", "expected_manifest_sha256",
                  "expected_content_sha256", "expected_task_spec_sha256", "expected_plan_sha256"}
        closed(value, hashes | {"schema_version", "namespace_id", "environment_kind",
                                "max_output_bytes", "original_plan", "original_job_spec"})
        _check(value["schema_version"] == "native-collection-header-request/1"
            and identifier(value["namespace_id"]) and value["environment_kind"] in {"REAL","SYNTHETIC"}
            and all(sha(value[k]) for k in hashes), "Exact independent collection read context required.")
        _capacity(value["max_output_bytes"])
        plan = NativePlaneCollectionPlan.from_dict(value["original_plan"])
        spec, bound = _job_plan(value["original_job_spec"])
        _check(plan == bound and value["expected_plan_sha256"] == plan.plan_sha256
            and value["namespace_id"] == spec["namespace_id"]
            and value["source_fingerprint"] == spec["source_fingerprint"]
            and value["environment_kind"] == spec["environment_kind"]
            and value["expected_task_spec_sha256"] == JobSpec.from_dict(spec).task_spec_sha256,
            "Independent collection plan and producer JobSpec differ.")
        require(len(canonical(value).encode()) <= 65536, "Complete collection read request too large.",
                code="COMMAND_TOO_LARGE", status=413)
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


def collection_inventory(plan, report):
    rows = [dict(path=PLAN_FILENAME, size_bytes=len(plan.data_json.encode()),
                 sha256=sha256(plan.data_json.encode()).hexdigest()),
            dict(path=REPORT_FILENAME, size_bytes=len(canonical(report).encode()),
                 sha256=sha256(canonical(report).encode()).hexdigest())]
    rows.extend(dict(path=m["storage"]["filename"],size_bytes=m["storage"]["size_bytes"],
                     sha256=m["storage"]["sha256"]) for m in report["members"])
    return sorted(rows, key=lambda row:row["path"])


@dataclass(frozen=True)
class NativeCollectionHeaderView:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, set(FLAGS) | {"schema_version","artifact_id","format","environment_kind",
            "namespace_id","source_fingerprint","workspace_revision","manifest_sha256","content_sha256",
            "task_spec_sha256","collection_plan_sha256","collection_plan","report","file_inventory",
            "producer","max_output_bytes"})
        _check(value["schema_version"] == "native-collection-header-view/1"
            and value["format"] == "raw-native-plane-collection/1"
            and all(type(value[k]) is type(v) and value[k] == v for k,v in FLAGS.items()),
            "Collection header cannot confer arrays, current integrity, execution or scientific qualification.")
        _capacity(value["max_output_bytes"])
        plan = NativePlaneCollectionPlan.from_dict(value["collection_plan"])
        validate_collection_success(plan, value["report"])
        source = plan.source_plan.to_dict()
        spec = collection_spec(plan)
        inventory = collection_inventory(plan,value["report"])
        _check(value["file_inventory"] == inventory
            and value["content_sha256"] == sha256(canonical(inventory).encode()).hexdigest()
            and value["task_spec_sha256"] == spec["task_spec_sha256"]
            and value["collection_plan_sha256"] == plan.plan_sha256
            and value["artifact_id"] == spec["metadata"]["id"]
            and value["environment_kind"] == spec["metadata"]["environment_kind"]
            and value["namespace_id"] == source["namespace_id"]
            and value["source_fingerprint"] == source["source_fingerprint"]
            and sha(value["workspace_revision"]) and sha(value["manifest_sha256"]),
            "Collection plan/order/report/inventory/namespace binding differs.")
        producer = value["producer"]
        closed(producer, {"job_id","attempt_id","fencing_token"})
        _check(all(identifier(producer[k]) and len(producer[k]) <= 256 for k in ("job_id","attempt_id"))
            and type(producer["fencing_token"]) is int and 1 <= producer["fencing_token"] < 2**63,
            "Recorded owned collection producer required.")
        body = canonical(value)
        require(len(body.encode()) <= value["max_output_bytes"],
            "Complete collection metadata exceeds explicit capacity; no truncation.",
            code="NATIVE_COLLECTION_HEADER_OUTPUT_LIMIT", status=413, category="RESOURCE")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    def require_job(self, original_spec):
        spec, plan = _job_plan(original_spec)
        value = self.to_dict()
        _check(plan.to_dict() == value["collection_plan"]
            and spec["id"] == value["producer"]["job_id"]
            and JobSpec.from_dict(spec).task_spec_sha256 == value["task_spec_sha256"],
            "Collection header differs from the independent original producer.")
        return self

    def require_artifact(self, status):
        status = ArtifactStorageStatus.from_dict(status).to_dict()
        value = self.to_dict()
        spec = collection_spec(NativePlaneCollectionPlan.from_dict(value["collection_plan"]))
        _check(status["state"] == "COMMITTED" and status["spec"] == spec
            and status["manifest_sha256"] == value["manifest_sha256"]
            and {k:status[k] for k in value["producer"]} == value["producer"]
            and status["descriptor"] == ArtifactSpec.from_dict(spec).descriptor(
                content_sha256=value["content_sha256"],manifest_sha256=value["manifest_sha256"]),
            "Collection header differs from independently selected committed storage/producer.")
        return self

    def require_request(self, request):
        request = NativeCollectionHeaderRequest.from_dict(request.to_dict()).to_dict()
        value = self.to_dict()
        mapping = dict(namespace_id="namespace_id", source_fingerprint="source_fingerprint",
            environment_kind="environment_kind",workspace_revision="expected_workspace_revision",
            manifest_sha256="expected_manifest_sha256",content_sha256="expected_content_sha256",
            task_spec_sha256="expected_task_spec_sha256",collection_plan_sha256="expected_plan_sha256",
            max_output_bytes="max_output_bytes")
        _check(all(value[k] == request[v] for k,v in mapping.items())
            and value["collection_plan"] == request["original_plan"],
            "Collection header differs from independent request; no rebinding.")
        return self.require_job(request["original_job_spec"])


def collection_header_data(*,status,original_job_spec,report,inventory,workspace_revision,max_output_bytes):
    spec,plan = _job_plan(original_job_spec)
    value = dict(schema_version="native-collection-header-view/1",
        artifact_id=status["spec"]["metadata"]["id"],format=status["spec"]["metadata"]["format"],
        environment_kind=spec["environment_kind"],namespace_id=spec["namespace_id"],
        source_fingerprint=spec["source_fingerprint"],workspace_revision=workspace_revision,
        manifest_sha256=status["manifest_sha256"],
        content_sha256=status["descriptor"]["artifact"]["content_sha256"],
        task_spec_sha256=JobSpec.from_dict(spec).task_spec_sha256,
        collection_plan_sha256=plan.plan_sha256,collection_plan=plan.to_dict(),report=report,
        file_inventory=inventory,producer={k:status[k] for k in ("job_id","attempt_id","fencing_token")},
        max_output_bytes=max_output_bytes,**FLAGS)
    return NativeCollectionHeaderView.from_dict(value).require_artifact(status).require_job(spec)
