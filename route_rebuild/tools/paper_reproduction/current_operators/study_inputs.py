"""Resolve an edition's additional scalar bindings alongside the signed base Dataset."""
from functools import lru_cache
import json
import os
from pathlib import Path


@lru_cache(maxsize=4)
def _read(path):
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def study_value(key):
    root = Path(os.environ["COMPASS_PAPER_DATASET"]).resolve(strict=True)
    if key.startswith("current."):
        location = Path(os.environ["COMPASS_PAPER_EDITION"]) / "current-study-values.json"
    else:
        location = root / "study-values.json"
    value = _read(location)[key]
    if isinstance(value, dict):
        if set(value) != {"relative_path"} or Path(value["relative_path"]).is_absolute():
            raise ValueError(f"Invalid study path for {key}")
        path = (root / value["relative_path"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"Study path escaped the Dataset for {key}")
        return str(path)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ValueError(f"Invalid scalar for {key}")
