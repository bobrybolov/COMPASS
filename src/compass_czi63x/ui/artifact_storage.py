"""T05 client consumers of the actual artifact-storage/1 status, no new wire DTO."""
from dataclasses import dataclass

from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import closed
from .foundation_client import ClientError, Snapshot
from compass_czi63x.queue_contract import hash_value

STORAGE_RU = {
    "STAGING": "Сохранение не завершено",
    "FINALIZED_UNACCEPTED": "Файлы подготовлены; DB commit не принят",
    "COMMITTED": "Принят контроллером; payload повторно проверен сервером",
    "QUARANTINED": "Карантин",
    "MISSING": "Payload отсутствует",
    "CORRUPT": "Payload повреждён",
    "SUPERSEDED": "Попытка заменена",
    "UNSUPPORTED": "Validator формата недоступен",
}


def require_snapshot(snapshot, *, resource_id, environment=None):
    if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != resource_id
            or snapshot.state != "READY" or snapshot.blockers
            or (environment is not None and snapshot.environment_kind != environment)):
        raise ClientError("UI_STORAGE_CONTEXT_MISMATCH",
                          "Snapshot хранилища заблокирован или относится к другому контексту.")
    if snapshot.revision != hash_value(snapshot.data):
        raise ClientError("UI_INVALID_STORAGE_SNAPSHOT",
                          "Содержимое snapshot хранилища не совпадает с его revision hash.")


def parse_status(payload, *, environment):
    try:
        status = ArtifactStorageStatus.from_dict(payload)
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ClientError("UI_INVALID_STORAGE_STATUS", "Неподдерживаемый storage status.") from exc
    data = status.to_dict()
    if data["spec"]["metadata"]["environment_kind"] != environment:
        raise ClientError("UI_STORAGE_CONTEXT_MISMATCH", "Artifact относится к другому namespace среды.")
    descriptor = data["descriptor"]
    if descriptor is not None and (
        descriptor["binary_readable"] is not False or descriptor["byte_limit"] != 0
        or descriptor["reason_code"] != "BINARY_TRANSPORT_NOT_IMPLEMENTED"
    ):
        raise ClientError("UI_STORAGE_BINARY_CONTRACT_CHANGED",
                          "Binary transport не соответствует текущему read-only контракту.")
    return status


@dataclass(frozen=True)
class StorageListView:
    revision: str
    environment: str
    statuses: tuple[ArtifactStorageStatus, ...]

    @classmethod
    def from_snapshot(cls, snapshot):
        require_snapshot(snapshot, resource_id="artifacts")
        data = snapshot.data
        try:
            closed(data, {"artifacts", "scientific_qualification", "binary_transport"})
            if (not isinstance(data["artifacts"], list) or data["scientific_qualification"] != "NOT_RUN"
                    or data["binary_transport"] != "NOT_IMPLEMENTED"):
                raise ValueError("unsupported storage capabilities")
            statuses = tuple(parse_status(x, environment=snapshot.environment_kind)
                             for x in data["artifacts"])
            identities = [x.to_dict()["spec"]["metadata"]["id"] for x in statuses]
            if len(identities) != len(set(identities)):
                raise ValueError("duplicate artifact identity")
        except ClientError:
            raise
        except (ValueError, TypeError, KeyError) as exc:
            raise ClientError("UI_INVALID_STORAGE_LIST", "Неподдерживаемый список artifacts.") from exc
        return cls(snapshot.revision, snapshot.environment_kind, statuses)


def detail_status(snapshot, *, artifact_id, environment):
    require_snapshot(snapshot, resource_id="artifact/" + artifact_id, environment=environment)
    status = parse_status(snapshot.data, environment=environment)
    if status.to_dict()["spec"]["metadata"]["id"] != artifact_id:
        raise ClientError("UI_STORAGE_CONTEXT_MISMATCH", "Artifact ID не совпадает с запросом.")
    return status
