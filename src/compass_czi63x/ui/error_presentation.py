"""Read-only presentation of shared ErrorRecord context; no retry policy."""
from dataclasses import dataclass
import json

from compass_czi63x.error_contract import ErrorRecord


def _refs(title, data, key):
    if key not in data:
        return [title + ": не предоставлены."]
    lines = [title + ":"]
    if not data[key]:
        lines.append("  Пустой набор ссылок.")
    for name, value in data[key].items():
        lines.append(f"  {name}: {value if value is not None else 'отсутствует [null]'}")
    return lines


@dataclass(frozen=True)
class ErrorPresentation:
    heading: str
    details: str

    @classmethod
    def from_error(cls, error):
        code = getattr(error, "code", "UI_REGISTRY_ERROR")
        message = getattr(error, "message_ru", "Не удалось выполнить действие.")
        lines = []
        status, command = getattr(error, "status", None), getattr(error, "command_id", None)
        if status is not None:
            lines.append(f"HTTP status: {status}")
        if command is not None:
            lines.append(f"Command ID: {command}")
        record = getattr(error, "backend_error", None)
        if isinstance(record, ErrorRecord):
            data = record.to_dict()
            lines += [
                f"Категория: {data['category']}",
                "Этап: " + (data.get("stage") or "не предоставлен"),
                "Затронутые единицы: " + (", ".join(data["affected_unit_ids"]) or "не перечислены"),
                "Повторяемость по контракту: " + ("да" if data["retryable"] else "нет"),
            ]
            lines += _refs("Ожидаемые зависимости", data, "expected_dependencies")
            lines += _refs("Фактические зависимости", data, "actual_dependencies")
            lines += [
                "Научное влияние: " + (data.get("scientific_impact") or "не предоставлено"),
                "Требуемое действие: " + (data.get("required_action") or "не предоставлено"),
                "Evidence ID: " + (data.get("evidence_id") or "не предоставлен"),
            ]
            if "details" in data:
                lines.append("Дополнительные сведения: " +
                             json.dumps(data["details"], ensure_ascii=False, sort_keys=True, indent=2))
        else:
            lines.append("Подтверждённый error context от backend отсутствует.")
        lines.append("Ошибка не подтверждает принятие команды. Автоматического повтора мутации нет.")
        return cls(f"{code}: {message}", "\n".join(lines))
