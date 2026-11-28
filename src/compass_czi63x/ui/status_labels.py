"""Shared presentation labels; enum authority remains contracts.py."""
from typing import Any

AVAILABILITY_RU = {
    "NUMERIC": "Числовое наблюдение",
    "EMPTY_POPULATION": "Пустая популяция (valid-empty)",
    "UNAVAILABLE": "Недоступно",
    "UNSUPPORTED": "Не поддерживается",
    "ERROR": "Ошибка",
    "NOT_COMPUTED": "Не рассчитано",
    "IN_PROGRESS": "Выполняется",
    "CANCELLED": "Отменено",
    "STALE": "Устарело",
}
QUALIFICATION_RU = {
    "NOT_QUALIFIED": "Не квалифицировано",
    "QUALIFIED_WITH_LIMITS": "Квалифицировано с ограничениями",
    "QUALIFIED": "Квалифицировано",
    "NOT_APPLICABLE": "Не применимо",
}


def environment_text(value) -> str:
    if value == "SYNTHETIC":
        return "SYNTHETIC — тестовые данные интерфейса; научный расчёт не выполнялся."
    if value == "DOCUMENT_ONLY":
        return "DOCUMENT_ONLY — документальный пример; выполнение не подтверждено."
    if value == "REAL":
        return "Данные проекта [REAL]"
    return "Среда не поддерживается или не указана: " + str(value)


def status_text(axis, value):
    labels = {"availability": AVAILABILITY_RU, "qualification": QUALIFICATION_RU}[axis]
    text = labels.get(value) if isinstance(value, str) else None
    return f"{text} [{value}]" if text else f"Не поддерживается [{value}]"
