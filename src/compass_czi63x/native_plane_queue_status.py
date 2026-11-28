"""Immutable observation of opt-in native plane queue; no budget/IO/process grant."""
from dataclasses import dataclass
import json
from .contracts import canonical, closed, identifier, require
from .records import sha, environment

@dataclass(frozen=True)
class NativePlaneQueueStatus:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value, {"schema_version","configuration_state","configuration_revision",
            "source_fingerprint","namespace_id","environment_kind","operation","scope","dispatch_state",
            "reason_code","last_job_id","started_attempts","terminal_attempts","max_attempts",
            "bound_policy_revision","scientific_dispatch","native_plane_scope","pixel_dispatch",
            "runtime_qualification","array_delivery"})
        require(value["schema_version"]=="native-plane-queue-status/1"
            and value["operation"]=="observe-declared-source-native-plane/1"
            and value["scope"]=="NATIVE_PLANE_IO"
            and value["scientific_dispatch"]=="NOT_QUALIFIED"
            and value["native_plane_scope"]=="NATIVE_NONMOSAIC_GRAY16_ONE_PLANE_ONLY"
            and value["pixel_dispatch"]=="RESOURCE_ADMISSION_REQUIRED"
            and value["array_delivery"]=="NOT_INCLUDED"
            and value["runtime_qualification"]=="NOT_ESTABLISHED_BY_CONFIGURATION",
            "Queue observation grants no resource admission, array delivery or runtime/scientific qualification.")
        require(identifier(value["namespace_id"]) and sha(value["source_fingerprint"])
                and environment(value["environment_kind"]),"Exact queue source namespace required.")
        require(isinstance(value["configuration_state"],str)
            and value["configuration_state"] in {"NOT_CONFIGURED","CONFIGURED","BLOCKED"}
            and isinstance(value["dispatch_state"],str)
            and value["dispatch_state"] in {"IDLE","RUNNING","ADMITTING","WAITING_RESOURCES","ADMISSION_CLOSED","BLOCKED"},
            "Unknown native plane queue state.")
        require(all(type(value[k]) is int and 0<=value[k]<=100 for k in
                    ("started_attempts","terminal_attempts"))
                and value["terminal_attempts"]<=value["started_attempts"],
                "Invalid native queue recorded-attempt counts.")
        require(all(value[k] is None or identifier(value[k]) for k in ("reason_code","last_job_id")),
                "Explicit queue reason/job identity required.")
        if value["configuration_state"]=="CONFIGURED":
            require(sha(value["configuration_revision"]) and sha(value["bound_policy_revision"])
                and type(value["max_attempts"]) is int
                and 1<=value["max_attempts"]<=100
                and value["started_attempts"]<=value["max_attempts"],
                "Configured native queue requires exact policy/configuration and bounded attempts.")
        else:
            require(value["configuration_revision"] is None and value["bound_policy_revision"] is None
                and value["max_attempts"] is None and value["last_job_id"] is None
                and value["started_attempts"]==value["terminal_attempts"]==0
                and value["reason_code"] is not None
                and value["dispatch_state"]==("BLOCKED" if value["configuration_state"]=="BLOCKED" else "ADMISSION_CLOSED"),
                "Absent/invalid queue configuration cannot expose dispatch or attempt grants.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    def require_context(self,*,namespace_id,source_fingerprint,environment_kind):
        value=self.to_dict()
        require(value["namespace_id"]==namespace_id and value["source_fingerprint"]==source_fingerprint
            and value["environment_kind"]==environment_kind,
            "Queue observation differs from original namespace/source/environment.",
            code="NATIVE_PLANE_QUEUE_CONTEXT_MISMATCH",status=409)
        return self
