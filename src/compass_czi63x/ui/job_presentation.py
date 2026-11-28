"""S10 presentation of the shared job/1 record, without scheduler policy."""
from dataclasses import dataclass

from compass_czi63x.job_contract import JobRecord
from .foundation_client import ClientError

STATE_RU = {
    "CREATED": "Создана", "WAITING_DEPENDENCIES": "Ожидает зависимости",
    "WAITING_RESOURCES": "Ожидает ресурсы", "RUNNING": "Выполняется",
    "CHECKPOINTING": "Сохраняет контрольную точку", "PAUSED": "Приостановлена",
    "RECOVERING": "Восстанавливается", "SUCCEEDED": "Завершена",
    "FAILED": "Ошибка", "CANCELLED": "Отменена", "BLOCKED_INPUT": "Нет доступного входа",
    "BLOCKED_POLICY": "Заблокирована политикой", "UNSUPPORTED": "Не поддерживается",
}
INTENT_RU = {"RUN": "Выполнение запрошено", "PAUSE": "Пауза запрошена",
             "CANCEL": "Отмена запрошена"}


@dataclass(frozen=True)
class JobPresentation:
    record: JobRecord
    rows: tuple[tuple[str, str], ...]

    @classmethod
    def from_payload(cls, payload):
        try:
            record = JobRecord.from_dict(payload)
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise ClientError("UI_UNSUPPORTED_JOB_RECORD",
                              "Запись задачи повреждена или использует неподдерживаемый контракт.") from exc
        data = record.to_dict()
        cap, progress = data["capabilities"], data["progress"]
        rows = [
            ("Задача / revision", data["id"] + " / " + data["revision"]),
            ("Среда", data["environment_kind"]),
            ("Запрошено", INTENT_RU[data["desired_intent"]] + " [" + data["desired_intent"] + "]"),
            ("Фактически", STATE_RU[data["observed_state"]] + " [" + data["observed_state"] + "]"),
            ("Причина", data["reason_code"] or "Не предоставлена"),
            ("Попытка", data["attempt_id"] or "Не предоставлена"),
            ("Task spec SHA256", data["task_spec_sha256"]),
            ("Checkpoint reference", data["checkpoint_artifact_id"] or "Не предоставлен"),
            ("Пауза — capability", cap["pause_mode"]),
            ("Возобновление — capability", cap["resume_mode"]),
            ("Повтор — capability", "Разрешён сервером" if cap["retryable"] else "Не разрешён"),
            ("Причина capability", cap["reason_code"] or "Не предоставлена"),
        ]
        if progress is None:
            rows.append(("Прогресс", "Не предоставлен — не равен 0%"))
        else:
            total = "неизвестно" if progress["total"] is None else str(progress["total"])
            rows += [
                ("Стадия", progress["stage_id"]),
                ("Единицы работы", f'{progress["completed"]} / {total} {progress["unit"]}'),
                ("Elapsed, s", str(progress["elapsed_seconds"])),
                ("ETA, s", "Не предоставлен" if progress["eta_seconds"] is None
                 else str(progress["eta_seconds"])),
                ("Cost-model evidence", progress["cost_model_evidence_id"] or "Не предоставлено"),
            ]
        return cls(record, tuple(rows))
