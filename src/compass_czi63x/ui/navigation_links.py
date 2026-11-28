"""Bounded, read-only internal UI location links; never backend commands.

These links are consumed by CompassWindow only. OS protocol registration and
validation of referenced server resources are separate, unimplemented features.
"""
from dataclasses import asdict
import json
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit

from .context import NavigationContext, PhysicalAnchor

SCHEMA = "compass-ui-link/1"
MAX_LINK_BYTES = 16384
_KEYS = frozenset(asdict(NavigationContext("S01")))
_IDS = ("experiment_id", "project_id", "scene_id", "target", "generation_id")


class NavigationLinkError(ValueError):
    code = "UI_INVALID_NAVIGATION_LINK"


def _text(value, limit=512):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= limit
            and not any(unicodedata.category(c) == "Cc" for c in value))


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise NavigationLinkError("Повторяющееся поле ссылки.")
        result[key] = value
    return result


def _invalid_constant(value):
    raise NavigationLinkError("Неконечные координаты в ссылке.")


def _context(body):
    if not isinstance(body, dict) or set(body) != _KEYS:
        raise NavigationLinkError("Неполный или неизвестный контекст ссылки.")
    values = body.copy()
    if any(values[key] is not None and not _text(values[key]) for key in _IDS):
        raise NavigationLinkError("Некорректный идентификатор контекста.")
    anchor = values["physical_anchor"]
    if anchor is not None:
        if (not isinstance(anchor, dict) or set(anchor) !=
                {"world_frame_id", "z_um", "y_um", "x_um"}
                or not _text(anchor["world_frame_id"])):
            raise NavigationLinkError("Нужны frame ID и координаты в микрометрах.")
        values["physical_anchor"] = PhysicalAnchor(**anchor)
    filters = values["filters"]
    if (not isinstance(filters, (list, tuple)) or len(filters) > 64
            or any(not isinstance(row, (list, tuple)) or len(row) != 2
                   or not _text(row[0], 128) or not _text(row[1])
                   for row in filters)):
        raise NavigationLinkError("Некорректные фильтры ссылки.")
    values["filters"] = tuple(tuple(row) for row in filters)
    return NavigationContext(**values)


def location_link(context: NavigationContext) -> str:
    """Encode the whole location, retaining zero source-Z and optional fields."""
    if not isinstance(context, NavigationContext):
        raise NavigationLinkError("Нужен явный контекст навигации.")
    try:
        body = asdict(context)
        _context(body)
        payload = json.dumps({"schema_version": SCHEMA, "context": body},
                             ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False)
        link = "compass-ui://navigate?" + urlencode({"location": payload})
        if len(link.encode("utf-8")) > MAX_LINK_BYTES:
            raise NavigationLinkError("Ссылка превышает допустимый размер.")
        return link
    except (ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, NavigationLinkError):
            raise
        raise NavigationLinkError("Не удалось создать ссылку на контекст.") from exc


def parse_location_link(link: str) -> NavigationContext:
    """Reject external URLs, unknown schemas/fields and invalid coordinates."""
    try:
        if (not isinstance(link, str) or len(link.encode("utf-8")) > MAX_LINK_BYTES
                or any(unicodedata.category(c) == "Cc" for c in link)):
            raise NavigationLinkError("Недопустимый размер или символы ссылки.")
        parts = urlsplit(link)
        if (parts.scheme != "compass-ui" or parts.netloc != "navigate"
                or parts.path or parts.fragment):
            raise NavigationLinkError("Поддерживаются только внутренние ссылки COMPASS.")
        query = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=1)
        if len(query) != 1 or query[0][0] != "location":
            raise NavigationLinkError("Отсутствует единственный location.")
        body = json.loads(query[0][1], object_pairs_hook=_pairs,
                          parse_constant=_invalid_constant)
        if (not isinstance(body, dict) or set(body) != {"schema_version", "context"}
                or body["schema_version"] != SCHEMA):
            raise NavigationLinkError("Версия ссылки не поддерживается.")
        return _context(body["context"])
    except (ValueError, TypeError, KeyError, RecursionError, UnicodeError) as exc:
        if isinstance(exc, NavigationLinkError):
            raise
        raise NavigationLinkError("Некорректная ссылка на контекст.") from exc
