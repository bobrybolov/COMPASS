"""Explicit native preparation fields; no I/O, generated identities or parameter defaults."""
from dataclasses import dataclass
import re

from compass_czi63x.contracts import canonical
from compass_czi63x.native_metadata import SELECTOR_AXES
from compass_czi63x.native_plane_prepare import PrepareNativePlaneJobRequest
from compass_czi63x.source_byte_binding import DeclaredBytePlan


@dataclass(frozen=True)
class PreparationField:
    key: str
    title: str
    section: str
    integer: bool = False


FIELDS = (
    PreparationField("job_id", "ID новой задачи", "Задача"),
    PreparationField("command_id", "ID команды", "Задача"),
    PreparationField("expected_queue_revision", "Ожидаемая редакция очереди (SHA256)", "Задача"),
    PreparationField("native_parameters.execution_generation", "Новое поколение выполнения", "Задача"),
    PreparationField("lease_parameters.heartbeat_seconds", "Интервал heartbeat (с)", "Задача", True),
    PreparationField("lease_parameters.lease_expiry_seconds", "Срок lease (с)", "Задача", True),
    PreparationField("lease_parameters.max_attempts", "Предел попыток", "Задача", True),
    PreparationField("native_parameters.reader_identity.package", "Пакет reader", "Reader"),
    PreparationField("native_parameters.reader_identity.version", "Версия reader", "Reader"),
    PreparationField("native_parameters.reader_identity.wrapper_sha256", "SHA256 Python wrapper", "Reader"),
    PreparationField("native_parameters.reader_identity.native_extension_sha256", "SHA256 native extension", "Reader"),
    PreparationField("native_parameters.reader_identity.identity_evidence", "Основание identity", "Reader"),
    PreparationField("native_parameters.reader_identity.scientific_qualification", "Научная квалификация reader", "Reader"),
    PreparationField("native_parameters.plane_limits.max_array_bytes", "Предел массива (байт)", "Лимиты", True),
    PreparationField("native_parameters.plane_limits.max_dimension_sets", "Предел наборов размерностей", "Лимиты", True),
    PreparationField("native_parameters.plane_limits.decoder_cores", "Число decoder cores", "Лимиты", True),
    PreparationField("native_parameters.max_metadata_bytes", "Предел metadata (байт)", "Лимиты", True),
)
FIELD_KEYS = frozenset(field.key for field in FIELDS)
SOURCE_BINDINGS = {
    "namespace_id": "namespace_id", "source_fingerprint": "source_fingerprint",
    "registry_revision": "expected_registry_revision",
    "source_manifest_revision": "expected_manifest_revision", "root": "source_directory",
    "chunk_bytes": "chunk_bytes", "max_file_bytes": "max_file_bytes",
}


class NativePreparationFormError(ValueError):
    def __init__(self, code, message, *, field=None):
        self.code, self.field = code, field
        super().__init__(message)


def source_values(source_plan):
    if not isinstance(source_plan, DeclaredBytePlan):
        raise NativePreparationFormError("UI_NATIVE_FORM_SOURCE_REQUIRED",
                                         "Сначала выберите независимый исходный план.")
    source = DeclaredBytePlan.from_dict(source_plan.to_dict()).to_dict()
    return {request_key: source[source_key] for source_key, request_key in SOURCE_BINDINGS.items()} | {
        "environment_kind": source["source_record"]["environment_kind"],
        "source_revision_id": source["source_record"]["id"],
    }


def _integer(value, title, key):
    if not isinstance(value, str) or not re.fullmatch(r"-?(?:0|[1-9][0-9]*)", value):
        raise NativePreparationFormError("UI_NATIVE_FORM_INTEGER_REQUIRED",
            title + ": введите целое число целиком; пустое значение не равно нулю.", field=key)
    try:
        return int(value)
    except ValueError as error:
        raise NativePreparationFormError("UI_NATIVE_FORM_INTEGER_REQUIRED",
            title + ": число не удалось прочитать; ввод не усечён.", field=key) from error


def request_from_fields(source_plan, values, selector_rows):
    """Bind immutable source facts and all explicit editable fields to the shared closed DTO."""
    common = source_values(source_plan)
    if not isinstance(values, dict) or set(values) != FIELD_KEYS:
        raise NativePreparationFormError("UI_NATIVE_FORM_FIELDS_INVALID",
                                         "Нужен полный набор полей формы без неизвестных полей.")
    if not isinstance(selector_rows, (tuple, list)) or not selector_rows:
        raise NativePreparationFormError("UI_NATIVE_FORM_SELECTOR_REQUIRED",
                                         "Добавьте хотя бы одну явно выбранную native ось.", field="selector")
    selector = {}
    for i, row in enumerate(selector_rows):
        if not isinstance(row, (tuple, list)) or len(row) != 2 or row[0] not in SELECTOR_AXES:
            raise NativePreparationFormError("UI_NATIVE_FORM_AXIS_REQUIRED",
                                             "Строка индексов: выберите поддерживаемую native ось.", field="selector")
        axis, text = row
        if axis in selector:
            raise NativePreparationFormError("UI_NATIVE_FORM_DUPLICATE_AXIS",
                "Ось " + axis + " указана дважды; ни одна строка не заменена автоматически.", field="selector")
        selector[axis] = _integer(text, "Индекс " + axis, "selector." + axis)
    body = {"schema_version": "prepare-native-plane-job-request/1", **common,
            "native_parameters": {"selector": selector, "reader_identity": {}, "plane_limits": {}},
            "lease_parameters": {}}
    for field in FIELDS:
        text = values[field.key]
        if not isinstance(text, str) or text == "":
            raise NativePreparationFormError("UI_NATIVE_FORM_VALUE_REQUIRED",
                field.title + ": значение не предоставлено.", field=field.key)
        value = _integer(text, field.title, field.key) if field.integer else text
        target = body
        parts = field.key.split(".")
        for part in parts[:-1]:
            target = target[part]
        target[parts[-1]] = value
    try:
        # The shared validator owns reader pins, scalar bounds, leases and request capacity.
        return PrepareNativePlaneJobRequest.from_dict(body)
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as error:
        raise NativePreparationFormError(getattr(error, "code", "UI_NATIVE_FORM_INVALID"),
            "Параметры не соответствуют действующему контракту: " + str(error)) from error


def fields_from_request(source_plan, request):
    """Validate before returning any replacements; reject foreign source facts without rebasing."""
    if not isinstance(request, PrepareNativePlaneJobRequest):
        raise NativePreparationFormError("UI_NATIVE_FORM_REQUEST_REQUIRED", "Нужен полный проверенный запрос.")
    request = PrepareNativePlaneJobRequest.from_dict(request.to_dict())
    body, common = request.to_dict(), source_values(source_plan)
    if any(body[key] != value for key, value in common.items()):
        raise NativePreparationFormError("UI_NATIVE_FORM_SOURCE_MISMATCH",
            "Запрос относится к другому исходному плану; source pins не заменены.")
    values = {}
    for field in FIELDS:
        value = body
        for key in field.key.split("."):
            value = value[key]
        values[field.key] = str(value) if field.integer else value
    rows = tuple(body["native_parameters"]["selector"].items())
    restored = request_from_fields(source_plan, values, tuple((axis, str(value)) for axis, value in rows))
    if canonical(restored.to_dict()) != canonical(body):
        raise NativePreparationFormError("UI_NATIVE_FORM_ROUNDTRIP_MISMATCH",
                                         "Форма не воспроизводит полный исходный запрос.")
    return values, tuple((axis, str(value)) for axis, value in rows)
