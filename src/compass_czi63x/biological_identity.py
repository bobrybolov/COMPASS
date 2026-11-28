"""Declared biological identity without inventing an external specimen identifier.

Legacy unit records keep their exact shape. Version 2 records describe the
owner's single-sample declaration; its label is not an external identity key
and cannot certify independence of source files or biological samples.
"""
from copy import deepcopy
import unicodedata

from .contracts import closed, identifier, require, text

DECLARED_UNIT_SCHEMA = "biological-unit/2"
DECLARED_UNIT_STATUS = "OWNER_DECLARED_EXTERNAL_ID_UNKNOWN"
EXTERNAL_ID_REASON = "NOT_PROVIDED_BY_OWNER"
LEGACY_FIELDS = {"id", "specimen_identifier", "aliases", "provenance"}
DECLARED_FIELDS = LEGACY_FIELDS | {
    "schema_version", "identity_status", "declared_label", "specimen_identifier_reason",
}


def validate_biological_unit(value):
    """Return an independent record; unknown identifiers remain actual null."""
    require(isinstance(value, dict), "Нужна запись биологической единицы.")
    declared = "schema_version" in value
    closed(value, DECLARED_FIELDS if declared else LEGACY_FIELDS)
    require(identifier(value["id"]) and text(value["provenance"]),
            "Нужны внутренний ID единицы и основание биологической привязки.")
    require(isinstance(value["aliases"], list) and all(text(x) for x in value["aliases"]),
            "Некорректные внешние алиасы образца.")
    if declared:
        require(value["schema_version"] == DECLARED_UNIT_SCHEMA,
                "Версия биологической единицы не поддерживается.",
                code="UNSUPPORTED_BIOLOGICAL_UNIT_VERSION")
        require(value["identity_status"] == DECLARED_UNIT_STATUS
                and value["specimen_identifier"] is None
                and value["specimen_identifier_reason"] == EXTERNAL_ID_REASON
                and text(value["declared_label"]) and len(value["declared_label"]) <= 512
                and value["aliases"] == [],
                "Заявленный образец требует отдельного названия, null внешнего ID, "
                "причины отсутствия и отсутствия неподтверждённых внешних алиасов.",
                code="INVALID_DECLARED_BIOLOGICAL_IDENTITY")
    else:
        require(text(value["specimen_identifier"]),
                "Для прежней записи нужен заявленный внешний референс образца.")
    return deepcopy(value)


def external_identity_keys(value):
    """Only recorded external identifiers/aliases participate in alias matching."""
    unit = validate_biological_unit(value)
    if unit.get("schema_version") == DECLARED_UNIT_SCHEMA:
        return frozenset()
    return frozenset(unicodedata.normalize("NFC", item.strip()).casefold()
                     for item in [unit["specimen_identifier"], *unit["aliases"]])
