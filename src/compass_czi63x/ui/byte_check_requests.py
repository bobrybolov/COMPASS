"""S02 projections of the API1.19 preparation contract; never open a writer/raw file."""
from dataclasses import dataclass
import json
from urllib.parse import quote
from uuid import uuid4

from compass_czi63x.contracts import canonical, identifier
from compass_czi63x.records import sha
from compass_czi63x.queue_contract import JobSpec
from compass_czi63x.source_byte_binding import DeclaredBytePlan
from compass_czi63x.byte_job_prepare import PrepareByteJobRequest, PreparedByteJob
from .foundation_client import ClientError, Command
from .queue_view import QueueView


@dataclass(frozen=True)
class BytePreparationAttempt:
    plan: DeclaredBytePlan
    request_json: str

    @property
    def body(self):
        return json.loads(self.request_json)

    @property
    def path(self):
        return "/v1/projects/" + quote(self.plan.to_dict()["project_id"], safe="") + "/prepared-byte-jobs"

    @classmethod
    def create(cls, plan, queue_snapshot, *, job_id=None, command_id=None):
        try:
            plan = DeclaredBytePlan.from_dict(plan.to_dict())
            value = plan.to_dict()
            queue = QueueView.parse(queue_snapshot)
            if (queue.snapshot.environment_kind != value["source_record"]["environment_kind"]
                    or not sha(queue.snapshot.revision)):
                raise ValueError("unbound queue revision/environment")
            jid = job_id if job_id is not None else "byte-check-" + str(uuid4())
            cid = command_id if command_id is not None else str(uuid4())
            if not identifier(jid) or not identifier(cid):
                raise ValueError("explicit command/job identities")
            request = dict(
                schema_version="prepare-byte-job-request/1",
                namespace_id=value["namespace_id"], source_fingerprint=value["source_fingerprint"],
                environment_kind=value["source_record"]["environment_kind"],
                expected_registry_revision=value["registry_revision"],
                expected_manifest_revision=value["source_manifest_revision"],
                source_revision_id=value["source_record"]["id"], source_directory=value["root"],
                chunk_bytes=value["chunk_bytes"], max_file_bytes=value["max_file_bytes"],
                job_id=jid, command_id=cid, expected_queue_revision=queue.snapshot.revision)
            body = canonical(PrepareByteJobRequest.from_dict(request).to_dict())
            if len(body.encode()) > 65536:
                raise ValueError("bounded request")
            return cls(plan, body)
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_BYTE_PREPARATION",
                              "План и текущая очередь не позволяют подготовить запрос.") from error


@dataclass(frozen=True)
class PreparedByteCheckView:
    body_json: str
    command: Command
    spec: JobSpec
    plan: DeclaredBytePlan

    @property
    def data(self):
        return json.loads(self.body_json)

    @classmethod
    def parse(cls, value, attempt):
        try:
            if not isinstance(attempt, BytePreparationAttempt):
                raise ValueError("explicit original preparation attempt required")
            request = PrepareByteJobRequest.from_dict(attempt.body)
            shared = PreparedByteJob.from_dict(value).require_request(
                request, project_id=attempt.plan.to_dict()["project_id"],
                expected_plan_sha256=attempt.plan.plan_sha256)
            data = shared.to_dict()
            raw = data["command"]
            command = Command.create(raw["payload"], expected_revision=raw["expected_revision"],
                                     environment_kind=raw["environment_kind"], command_id=raw["command_id"])
            spec = JobSpec.from_dict(raw["payload"]["spec"])
            plan = DeclaredBytePlan.from_dict(spec.to_dict()["task_spec"]["plan"])
            return cls(canonical(data), command, spec, plan)
        except (ValueError, TypeError, KeyError, RecursionError, ClientError) as error:
            raise ClientError("UI_INVALID_PREPARED_BYTE_JOB",
                              "Подготовленный запрос не связан с исходным планом, ID и ревизиями.") from error
