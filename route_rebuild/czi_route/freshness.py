"""Current draft versus immutable reference; no frozen bytes are rewritten."""
import json
import zlib
from functools import lru_cache

from .core import identity


@lru_cache(maxsize=32)
def reviewed_signature(depth):
    import numpy as np
    from .annotation import encode_array
    return encode_array(np.ones(depth, dtype=np.uint8))


def reference_is_current(project, reference):
    row = project.db.execute("SELECT state FROM annotation_states WHERE id=?", (reference.get("task_id"),)).fetchone()
    if row is None:
        return False
    state = json.loads(zlib.decompress(row[0]))
    return reference_matches_state(state, reference)


def reference_matches_state(state, reference):
    """Same TRAIN predicate for a consistent read-only dependency snapshot."""
    if state is None:
        return False
    lineage = reference.get("lineage", {})
    if state.get("lineage_hash") != identity(lineage):
        return False
    depth = len(lineage.get("source_z", []))
    # Compare persisted encodings, not decoded label/support/review arrays.
    # A frozen reference necessarily has every acquired core plane reviewed.
    if state.get("review") != reviewed_signature(depth):
        return False
    values = {"lineage": lineage, "labels": state["labels"], "support": state["support"],
              "review": [1]*depth}
    if reference.get("validation_scope") == "ENGINEERING_GUI_TEST":
        values["validation_scope"] = "ENGINEERING_GUI_TEST"
    return identity(values) == reference["id"]
