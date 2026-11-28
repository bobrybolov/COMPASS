"""Read-only bounded attempt page, frozen to the original immutable job spec."""
from dataclasses import dataclass
from urllib.parse import quote
from compass_czi63x.contracts import canonical
from compass_czi63x.job_attempt_view import RecordedAttemptPage, validate_cursor
from compass_czi63x.queue_contract import hash_value
from .foundation_client import ClientError, Snapshot
from .queue_view import JobDetailView


@dataclass(frozen=True)
class AttemptRead:
    detail: JobDetailView
    after_fence: int
    limit: int

    @classmethod
    def create(cls, detail, *, after_fence, limit):
        try:
            if not isinstance(detail, JobDetailView):
                raise ValueError("No original job/spec")
            validate_cursor(after_fence, limit)
            return cls(detail, after_fence, limit)
        except (ValueError, TypeError, KeyError) as error:
            raise ClientError("UI_INVALID_ATTEMPT_REQUEST",
                "Нужны исходный job/spec и явные допустимые cursor/limit.") from error

    @property
    def path(self):
        return ("/v1/jobs/" + quote(self.detail.record.to_dict()["id"], safe="")
                + f"/attempts?after_fence={self.after_fence}&limit={self.limit}")


@dataclass(frozen=True)
class AttemptPagePresentation:
    snapshot: Snapshot
    request: AttemptRead
    page: RecordedAttemptPage

    @classmethod
    def from_snapshot(cls, snapshot, request):
        try:
            spec = request.detail.spec.to_dict()
            record = request.detail.record.to_dict()
            if (not isinstance(snapshot, Snapshot)
                    or snapshot.resource_id != "job-attempts/" + record["id"]
                    or snapshot.environment_kind != spec["environment_kind"]
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.revision != hash_value(snapshot.data)):
                raise ValueError("Attempt snapshot context/hash mismatch")
            page = RecordedAttemptPage.from_dict(snapshot.data).require_spec(spec).require_context(
                namespace_id=spec["namespace_id"], source_fingerprint=spec["source_fingerprint"],
                environment_kind=spec["environment_kind"], job_id=record["id"],
                task_spec_sha256=record["task_spec_sha256"])
            data = page.to_dict()
            if data["after_fence"] != request.after_fence or data["limit"] != request.limit:
                raise ValueError("Response is another page")
            return cls(snapshot, request, page)
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_ATTEMPT_RESPONSE",
                "Попытки не связаны с исходным job/spec, cursor или закрытым caps/terminal контрактом.") from error

    def rows(self):
        rows = []
        for row in self.page.to_dict()["attempts"]:
            terminal = row["terminal_receipt"]
            rows.append((str(row["fencing_token"]), row["attempt_id"], row["state"],
                "true" if row["started_confirmed"] else "false",
                row["admission_mode"], row["runtime_caps_status"],
                "UNKNOWN — NOT_PROVIDED" if terminal is None else str(terminal["exit_code"]),
                "NOT_PROVIDED" if terminal is None else terminal["reported_outcome"],
                row["error_code"] or "NOT_PROVIDED"))
        return tuple(rows)

    def selected(self, attempt_id):
        return next((row for row in self.page.to_dict()["attempts"] if row["attempt_id"] == attempt_id), None)

    def details(self, attempt_id):
        row = self.selected(attempt_id)
        if row is None:
            return ()
        owner, caps, terminal = row["owner"], row["runtime_caps"], row["terminal_receipt"]
        rows = [
            ("Attempt / fencing token", row["attempt_id"] + " / " + str(row["fencing_token"])),
            ("Записанное состояние", row["state"]),
            ("Подтверждение старта — запись", str(row["started_confirmed"])),
            ("Worker ID — recorded", owner["worker_id"]),
            ("PID — recorded", str(owner["pid"])),
            ("Start ticks — recorded", str(owner["start_ticks"])),
            ("Boot ID — recorded", owner["boot_id"]),
            ("UID — recorded", str(owner["uid"])),
            ("Текущее присутствие процесса", "NOT_REVALIDATED; PID/start/boot не являются текущим OS probe"),
            ("Последний heartbeat — controller monotonic s", str(row["last_heartbeat"])),
            ("Истечение lease — controller monotonic s", str(row["lease_expiry"])),
            ("Время", "Исторические monotonic значения; не wall-clock, ETA или команда освобождения"),
            ("Admission mode — запись", row["admission_mode"]),
            ("Resource lease / evidence", str(row["resource_lease_id"]) + " / " + row["admission_evidence_id"]),
            ("Runtime caps status", row["runtime_caps_status"]),
        ]
        if caps is None:
            rows.append(("Runtime limits / RSS", "NOT_PROVIDED — не ноль и не измеренная capacity"))
        else:
            rows.extend([
                ("Runtime Python / prefix — записано при старте", caps["python"] + " / " + caps["prefix"]),
                ("CPU IDs — recorded", canonical(caps["cpu_ids"])),
                ("Address-space ceiling, bytes — recorded", str(caps["address_space_limit_bytes"])),
                ("RSS при START_CONFIRMATION, bytes", str(caps["peak_rss_bytes"]) + " — не итоговый peak RSS"),
                ("Thread environment — recorded", canonical(caps["thread_environment"])),
                ("Cap scope — recorded", caps["scope"]),
                ("Текущее применение ограничений", "NOT_REVALIDATED; не prlimit/affinity/RSS probe"),
            ])
            if "reader_identity" in caps:
                rows.append(("Recorded reader identity / versions",
                    canonical(dict(reader_identity=caps["reader_identity"],
                                   environment_versions=caps["environment_versions"],
                                   interpreter_sha256=caps["interpreter_sha256"]))))
        if caps is not None and row["admission_mode"] == "NATIVE_PLANE_COLLECTION_RESOURCE_ADMITTED":
            rows.extend([
                ("Native decoder cores — записано при старте", str(caps["decoder_cores"])),
                ("Предел одной native плоскости, bytes — declared", str(caps["max_plane_array_bytes"])),
                ("Явных плоскостей — declared, не coverage или biological n", str(caps["declared_plane_count"])),
                ("Предел private staging, bytes — declared, не свободный диск/RAM", str(caps["max_staged_bytes"])),
                ("CPU time ceiling, seconds — записано при старте", str(caps["cpu_time_limit_seconds"])),
            ])
        elif caps is not None and "decoder_cores" in caps:
            rows.extend([
                ("Native decoder cores — записано при старте", str(caps["decoder_cores"])),
                ("Native array ceiling, bytes — записано при старте", str(caps["max_array_bytes"])),
                ("CPU time ceiling, seconds — записано при старте", str(caps["cpu_time_limit_seconds"])),
            ])
        rows.extend([
            ("Исходная terminal receipt", "NOT_PROVIDED — исход UNKNOWN, не exit0" if terminal is None else canonical(terminal)),
            ("Научный результат / artifact acceptance", "NOT_ESTABLISHED_BY_THIS_VIEW; reported outcome не подтверждает COMMITTED/science"),
            ("Source freshness", "NOT_REVALIDATED"),
        ])
        return tuple(rows)
