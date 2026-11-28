"""Parse-only S15 resource ledger projection. No OS probe, placement or grant."""
from dataclasses import dataclass
from compass_czi63x.contracts import canonical, closed, identifier
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.records import sha
from compass_czi63x.resource_contract import DIMENSIONS, ResourcePolicy, ResourceDemand, vector
from compass_czi63x.worker_identity import WorkerIdentity
from .foundation_client import ClientError, Snapshot

DIMENSION_LABELS = {
    "cpu_tokens": "CPU tokens — выделения, не CPU load",
    "ram_bytes": "RAM bytes — выделения, не measured RSS",
    "vram_bytes": "VRAM bytes — policy allocation, не GPU capacity",
    "io_slots": "I/O slots — выделения, не IOPS",
}


def invalid(message="Некорректный resource-admission contract."):
    raise ClientError("UI_INVALID_ADMISSION_RESPONSE", message)


@dataclass(frozen=True)
class LeaseView:
    lease_id: str
    state: str
    summary: tuple[str, ...]
    details: str


@dataclass(frozen=True)
class AdmissionView:
    snapshot: Snapshot
    annotation_priority: bool
    policy_present: bool
    budget_rows: tuple[tuple[str, str, str, str], ...]
    policy_rows: tuple[tuple[str, str], ...]
    leases: tuple[LeaseView, ...]

    @classmethod
    def from_snapshot(cls, snapshot, *, expected_namespace, expected_fingerprint):
        if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != "platform/admission"
                or snapshot.environment_kind != expected_namespace or snapshot.state != "READY" or snapshot.blockers):
            invalid("Admission snapshot не относится к подтверждённому namespace/resource.")
        try:
            data = snapshot.data
        except (ValueError, TypeError) as error:
            raise ClientError("UI_INVALID_ADMISSION_RESPONSE", "Admission JSON не подтверждён.") from error
        if not isinstance(data, dict):
            invalid()
        if data.get("schema_version") != "resource-admission/1":
            raise ClientError("UI_UNSUPPORTED_SCHEMA", "Неподдерживаемая версия resource admission.")
        try:
            closed(data, {"schema_version", "source_fingerprint", "policy_revision", "policy",
                          "annotation_priority", "leases", "reserved", "worker_dispatch", "scientific_qualification"})
            if data["worker_dispatch"] != "NOT_QUALIFIED" or data["scientific_qualification"] != "NOT_QUALIFIED":
                raise ClientError("UI_UNSUPPORTED_SCHEMA", "Изменён qualification contract; научный допуск не принят UI.")
            if data["source_fingerprint"] != expected_fingerprint or snapshot.revision != hash_value(data):
                invalid("Admission source fingerprint или revision hash не подтверждён.")
            if type(data["annotation_priority"]) is not bool or not isinstance(data["leases"], list):
                invalid()
            policy = data["policy"]
            if policy is None:
                if data["policy_revision"] is not None:
                    invalid("Null policy не имеет принятой policy revision.")
                policy_rows = (("Policy", "Не настроена [RESOURCE_POLICY_NOT_CONFIGURED]"),
                               ("Policy revision", "null — не нулевой бюджет"),
                               ("Capacity / batch / ETA", "NOT_PROVIDED; UI не выбирает defaults"))
            else:
                parsed = ResourcePolicy.from_dict(policy)
                if parsed.revision != data["policy_revision"] or policy["source_fingerprint"] != expected_fingerprint:
                    invalid("Policy/source revision mismatch.")
                policy_rows = (
                    ("Profile ID", policy["profile_id"]), ("Policy revision", parsed.revision),
                    ("Qualification", "ENGINEERING_ONLY; не scientific admission"),
                    ("OS RAM floor, bytes", str(policy["system_ram_floor_bytes"])),
                    ("BLAS ceiling, threads", str(policy["max_blas_threads"])),
                    ("Observation age bound, seconds", str(policy["observation_max_age_seconds"])),
                    ("Allowed scopes — явные", canonical(policy["allowed_scopes"])),
                    ("UI reserve", "Защищён от новых BATCH grants; не measured usage"),
                )
            reserved = vector(data["reserved"])
            held_totals = {key: 0 for key in DIMENSIONS}
            lease_ids, request_ids, held_job_ids, leases = set(), set(), set(), []
            for row in data["leases"]:
                closed(row, {"lease_id", "policy_revision", "request", "state", "owner", "boot_id",
                             "created_monotonic_ns", "expiry_monotonic_ns", "release_reason"})
                demand = ResourceDemand.from_dict(row["request"]).to_dict()
                state, identity = row["state"], row["owner"]
                if (not identifier(row["lease_id"]) or not sha(row["policy_revision"]) or not identifier(row["boot_id"])
                        or state not in {"RESERVED", "LAUNCHING", "BOUND", "RELEASED"}
                        or row["lease_id"] in lease_ids or demand["request_id"] in request_ids
                        or demand["source_fingerprint"] != expected_fingerprint
                        or demand["environment_kind"] != expected_namespace):
                    invalid("Lease identity/source/namespace/state mismatch.")
                lease_ids.add(row["lease_id"])
                request_ids.add(demand["request_id"])
                start, expiry = row["created_monotonic_ns"], row["expiry_monotonic_ns"]
                if (type(start) is not int or start < 0 or type(expiry) is not int
                        or expiry != start + demand["lease_seconds"] * 1_000_000_000):
                    invalid("Lease monotonic interval не соответствует manifest.")
                reason = row["release_reason"]
                if ((state == "RELEASED") != (reason is not None)
                        or (reason is not None and not identifier(reason))):
                    invalid("Lease release state/reason mismatch.")
                if identity is not None:
                    owner = WorkerIdentity.from_dict(identity)
                    if owner.boot_id != row["boot_id"] or state not in {"BOUND", "RELEASED"}:
                        invalid("Lease recorded owner mismatch.")
                    owner_text = (f"Recorded worker={owner.worker_id}; PID={owner.pid}; start_ticks={owner.start_ticks}; "
                                  f"boot={owner.boot_id}; uid={owner.uid}. Live presence NOT_OBSERVED by UI.")
                else:
                    if state == "BOUND":
                        invalid("BOUND lease без recorded owner.")
                    owner_text = ("Identity/исход запуска UNKNOWN; budget удержан."
                                  if state == "LAUNCHING" else "Process owner NOT_PROVIDED; это не запуск процесса.")
                if state != "RELEASED":
                    if (policy is None or row["policy_revision"] != data["policy_revision"]
                            or demand["job_id"] in held_job_ids):
                        invalid("Held lease policy/job binding mismatch.")
                    held_job_ids.add(demand["job_id"])
                    for key in DIMENSIONS:
                        held_totals[key] += demand["resources"][key]
                held = ("Не удерживается [RELEASED]; не job/artifact acceptance"
                        if state == "RELEASED" else "Удерживается; expiry не является process absence")
                quantities = "; ".join(f"{key}={demand['resources'][key]}" for key in DIMENSIONS)
                details = "\n\n".join((
                    f"Lease {row['lease_id']} — {state}. {held}",
                    owner_text,
                    "Recorded monotonic interval only: "
                    f"created={start}; expiry={expiry}; boot={row['boot_id']}. "
                    "UI не сравнивает с host/guest wall, не освобождает по таймеру и не убивает PID.",
                    "Demand/estimate — allocation request, не измеренная нагрузка:\n" + canonical(demand),
                    "Policy revision: " + row["policy_revision"],
                    "Release reason: " + (reason if reason is not None else "NOT_PROVIDED; lease удерживается"),
                    "Unknown/live owner удерживает budget; RELEASED не означает exit0, job success или committed artifacts.",
                ))
                leases.append(LeaseView(row["lease_id"], state,
                    (row["lease_id"], demand["job_id"], state, demand["priority"], quantities, held), details))
            if held_totals != reserved:
                invalid("Reserved vector не совпадает с суммой удержанных ledger allocations.")
            budgets = tuple((DIMENSION_LABELS[key],
                             str(policy["limits"][key]) if policy is not None else "NOT_PROVIDED",
                             str(policy["interactive_reserve"][key]) if policy is not None else "NOT_PROVIDED",
                             str(reserved[key])) for key in DIMENSIONS)
            return cls(snapshot, data["annotation_priority"], policy is not None, budgets,
                       tuple(policy_rows), tuple(leases))
        except ClientError:
            raise
        except (ValueError, TypeError, KeyError) as exc:
            raise ClientError("UI_INVALID_ADMISSION_RESPONSE",
                              "Resource ledger/policy/lease schema или связность не подтверждены.") from exc
