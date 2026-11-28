"""Load opaque study-specific scalar inputs; path bindings stay within the Dataset."""
from functools import lru_cache
import json
import os
from pathlib import Path


@lru_cache(maxsize=4)
def _bindings(root):
    return json.loads((root / "study-values.json").read_bytes())


def study_value(key):
    location = os.environ.get("COMPASS_PAPER_DATASET")
    if not location:
        raise ValueError("Set COMPASS_PAPER_DATASET to the extracted Dataset directory")
    root = Path(location).resolve(strict=True)
    value = _bindings(root)[key]
    if isinstance(value, dict):
        if set(value) != {"relative_path"} or Path(value["relative_path"]).is_absolute():
            raise ValueError(f"Invalid study path binding: {key}")
        path = (root / value["relative_path"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"Path outside Dataset: {key}")
        return str(path)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ValueError(f"Invalid scalar study binding: {key}")
