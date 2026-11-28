"""Explicit publication fields and read budgets; no recipient, command or IO admission."""
from dataclasses import dataclass
import re
from compass_czi63x.contracts import identifier, text

PUBLICATION_KEYS = frozenset({
    "command_id", "new_source_revision_id", "read_receipt_id", "reason", "max_receipt_bytes"})
READ_CAPACITY_LIMITS = {"producer": 131072, "receipt": 262144}


class PublicationFormError(ValueError):
    def __init__(self, code, message, *, field=None):
        self.code, self.field = code, field
        super().__init__(message)


def _capacity(value, *, field, maximum):
    # Text is never stripped, rounded, clamped or silently replaced by a default.
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)", value):
        raise PublicationFormError("UI_SOURCE_PUBLICATION_CAPACITY_TEXT_REQUIRED",
            "Введите предел целиком как целое число; пустое значение не равно нулю.", field=field)
    try:
        result = int(value)
    except ValueError as error:
        raise PublicationFormError("UI_SOURCE_PUBLICATION_CAPACITY_TEXT_REQUIRED",
            "Предел не удалось прочитать; значение не усечено.", field=field) from error
    if not 1 <= result <= maximum:
        raise PublicationFormError("UI_SOURCE_PUBLICATION_CAPACITY_OUT_OF_RANGE",
            f"Нужен явно заданный предел 1..{maximum}; автоматического расширения нет.", field=field)
    return result


def read_capacity(value, *, kind):
    if kind not in READ_CAPACITY_LIMITS:
        raise PublicationFormError("UI_SOURCE_PUBLICATION_READ_KIND_INVALID",
            "Нужен отдельный предел producer proof или receipt view.")
    return _capacity(value, field=kind + "_max_output_bytes", maximum=READ_CAPACITY_LIMITS[kind])


@dataclass(frozen=True)
class SourcePublicationFields:
    command_id: str
    new_source_revision_id: str
    read_receipt_id: str
    reason: str
    max_receipt_bytes: int

    @classmethod
    def empty_text(cls):
        return {key: "0" if key == "max_receipt_bytes" else "" for key in PUBLICATION_KEYS}

    @classmethod
    def from_text(cls, values):
        if type(values) is not dict or set(values) != PUBLICATION_KEYS:
            raise PublicationFormError("UI_SOURCE_PUBLICATION_FIELDS_INVALID",
                "Нужны все поля публикации без дополнительных source/CAS/original значений.")
        for key in ("command_id", "new_source_revision_id", "read_receipt_id"):
            if not identifier(values[key]):
                raise PublicationFormError("UI_SOURCE_PUBLICATION_ID_REQUIRED",
                    "Введите явный ID; новый ID автоматически не создаётся.", field=key)
        if not text(values["reason"]):
            raise PublicationFormError("UI_SOURCE_PUBLICATION_REASON_REQUIRED",
                "Укажите причину публикации без замены исходного текста.", field="reason")
        capacity = _capacity(values["max_receipt_bytes"], field="max_receipt_bytes", maximum=131072)
        return cls(*(values[key] for key in
            ("command_id", "new_source_revision_id", "read_receipt_id", "reason")), capacity)

    def request_fields(self):
        # The future shared DTO owns all independent originals/context/identity checks.
        return dict(new_source_revision_id=self.new_source_revision_id,
            read_receipt_id=self.read_receipt_id, reason=self.reason,
            max_receipt_bytes=self.max_receipt_bytes)
