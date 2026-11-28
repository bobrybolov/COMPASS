"""Read localized decimal input without changing machine-facing numeric values."""

import math
import re


DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:[.,][0-9]+)?|[.,][0-9]+)(?:[eE][+-]?[0-9]+)?")
ASSIGNMENT_SEPARATOR = re.compile(r";|,(?=[^,;=]+=)")


def parse_decimal(text):
    value = text.strip().replace("−", "-")
    if not DECIMAL.fullmatch(value):
        raise ValueError("Invalid decimal")
    number = float(value.replace(",", "."))
    if not math.isfinite(number):
        raise ValueError("Decimal out of range")
    return number


def parse_decimal_list(text):
    value = text.strip()
    if not value:
        return []
    if ";" in value:
        return [parse_decimal(item) for item in value.split(";")]
    if DECIMAL.fullmatch(value.replace("−", "-")):
        return [parse_decimal(value)]
    # Keep the prior comma-space notation and unambiguous compact lists.
    items = re.split(r",\s+", value)
    if len(items) == 1:
        items = [item.strip() for item in value.split(",")]
        if any(DECIMAL.fullmatch(f"{a},{b}".replace("−", "-")) for a, b in zip(items, items[1:])):
            raise ValueError("Ambiguous decimal list")
    return [parse_decimal(item) for item in items]


def parse_decimal_assignments(text):
    weights = {}
    if text.strip():
        for item in ASSIGNMENT_SEPARATOR.split(text):
            key, separator, value = item.partition("=")
            key = key.strip()
            if not separator or not key or key in weights:
                raise ValueError("Invalid or repeated assignment")
            weights[key] = parse_decimal(value)
    return weights


def decimal_text(value):
    from .ui_language import application_language

    text = str(value)
    return text.replace(".", ",") if application_language().language == "ru" else text
