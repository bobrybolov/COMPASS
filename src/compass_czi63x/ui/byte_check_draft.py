"""S02 explicit engineering form inputs -> shared immutable byte plan, not a command.

No source file/stat, application DB, job ID, writer, worker or scientific import.
The server must independently recheck current lineage and input eligibility.
"""
import re

from compass_czi63x.source_byte_binding import DeclaredBytePlan, make_byte_plan
from .foundation_client import ClientError
from .source_inventory import SourceInventoryView


def engineering_integer(value, *, minimum, maximum, field):
    if (not isinstance(value, str) or len(value) > 19
            or re.fullmatch(r"(?:0|[1-9][0-9]*)", value) is None):
        raise ClientError("UI_BYTE_PARAMETER_REQUIRED",
                          field + ": введите целое число байт без единиц и разделителей.")
    number = int(value)
    if not minimum <= number <= maximum:
        raise ClientError("UI_BYTE_PARAMETER_OUT_OF_RANGE", field + ": значение вне допустимого диапазона.")
    return number


def build_byte_check_draft(view, *, project_id, environment_kind, registry_revision,
                           expected_namespace_id, expected_fingerprint, source_revision_id,
                           root_text, chunk_text, max_file_text) -> DeclaredBytePlan:
    """Form draft only. A valid plan is not fresh input, an accepted job or raw IO."""
    if not isinstance(view, SourceInventoryView):
        raise ClientError("UI_BYTE_SOURCE_NOT_CONFIRMED", "Актуальный реестр источников не подтверждён.")
    # Rebind the complete immutable inventory, not a row copied from a previous selection.
    current = SourceInventoryView.parse(view.snapshot, project_id=project_id,
                                        environment_kind=environment_kind)
    if current.snapshot.revision != registry_revision:
        raise ClientError("UI_BYTE_REGISTRY_CHANGED", "Ревизия проекта и реестра источников различается.")
    chunk = engineering_integer(chunk_text, minimum=1, maximum=8*1024*1024,
                                field="Размер блока чтения")
    maximum = engineering_integer(max_file_text, minimum=0, maximum=2**63-1,
                                  field="Предельный размер файла")
    try:
        return make_byte_plan(current.snapshot.data, source_revision_id=source_revision_id,
            namespace_id=expected_namespace_id, source_fingerprint=expected_fingerprint,
            registry_revision=registry_revision, root=root_text, chunk_bytes=chunk,
            max_file_bytes=maximum)
    except (ValueError, TypeError, KeyError, RecursionError) as error:
        raise ClientError(getattr(error, "code", "UI_INVALID_BYTE_DRAFT"),
                          str(error)) from error
