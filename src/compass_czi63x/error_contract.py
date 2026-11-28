"""Closed error wire records. Errors never turn missing science into zero."""
from dataclasses import dataclass
import json
from .contracts import canonical, closed, require, text
from .records import strings

CATEGORIES = frozenset({"INPUT", "POLICY", "SUPPORT", "RESOURCE", "MODEL_IDENTITY", "CONFLICT", "RUNTIME"})


@dataclass(frozen=True)
class ErrorRecord:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"code", "category", "message_ru", "retryable", "affected_unit_ids"},
               {"stage", "expected_dependencies", "actual_dependencies", "evidence_id",
                "details", "scientific_impact", "required_action"})
        require(text(value["code"]) and text(value["message_ru"]), "Нужны error code и читаемое сообщение.")
        require(isinstance(value["category"], str) and value["category"] in CATEGORIES,
                "Неизвестная error category.")
        require(type(value["retryable"]) is bool and strings(value["affected_unit_ids"]),
                "Некорректные retryability/affected units.")
        require(not value["code"].startswith("UNSUPPORTED") or not value["retryable"],
                "Unsupported error не допускает бесконечный retry.")
        for key in ("stage", "evidence_id", "scientific_impact", "required_action"):
            require(key not in value or value[key] is None or text(value[key]), "Некорректный optional error context.")
        for key in ("expected_dependencies", "actual_dependencies"):
            if key in value:
                refs = value[key]
                require(isinstance(refs, dict) and all(text(name) and (ref is None or text(ref))
                                                       for name, ref in refs.items()),
                        "Dependency refs должны быть явным name -> revision/hash/null mapping.")
        require("details" not in value or isinstance(value["details"], dict), "Error details должны быть object.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)
