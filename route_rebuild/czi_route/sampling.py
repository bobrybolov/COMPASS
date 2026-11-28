"""Six-source joint quantile assignment using constrained bipartite matching.

This is a new implementation. It uses repeated linear assignment, not a legacy
selection program, and exposes the exact integer objective and stable tie rule.
"""
from __future__ import annotations

import numpy as np
from scipy.optimize import linear_sum_assignment

from .core import RouteError, TARGETS, finite, identity

SLOT_NUMERATORS = (7, 13, 2, 7, 13, 18)
SLOT_ROLES = ("TRAIN_DEVELOPMENT", "TRAIN_DEVELOPMENT", "CHECK_DEVELOPMENT",
              "CHECK_DEVELOPMENT", "CHECK_DEVELOPMENT", "CHECK_DEVELOPMENT")


def assign_six(candidates: list[dict], *, retained_train=(), excluded_sources=()) -> dict:
    if retained_train and len(retained_train) != 2:
        raise RouteError("SAMPLE_TRAIN_CHANGED", "При замене CHECK закрепляются оба TRAIN.")
    n = len(candidates)
    slots_to_fill = tuple(range(len(retained_train), len(SLOT_ROLES)))
    excluded_sources = set(excluded_sources) | {r["source_sha256"] for r in retained_train}
    if not n:
        return {"state": "INSUFFICIENT_SOURCE_DISJOINT_RATED_CANDIDATES", "selected": []}
    if len({r["scene_key"] for r in candidates}) != n:
        raise RouteError("DUPLICATE_SCENE", "Сцена повторяется в выборке кандидатов.")
    groups = sorted({r["source_sha256"] for r in candidates} - excluded_sources)
    if len(groups) < len(slots_to_fill):
        return {"state": "INSUFFICIENT_SOURCE_DISJOINT_RATED_CANDIDATES", "selected": [],
                "source_groups": len(groups), "required": len(slots_to_fill)}
    for row in candidates:
        if not row["source_sha256"] or set(row["H"]) != set(TARGETS):
            raise RouteError("INVALID_SAMPLING_INPUT", "Нужны идентичность источника и три оценки H.")
        for value in row["H"].values():
            if not 0 <= finite(value) <= 100:
                raise RouteError("INVALID_RATING", "Оценка H должна быть в диапазоне [0,100].")
    ranks2 = {}
    for target in TARGETS:
        values = [r["H"][target] for r in candidates]
        ranks2[target] = {v: 2 * sum(x < v for x in values) + sum(x == v for x in values) for v in set(values)}
    edges = []
    # Errors use a common denominator 20*N, so exact ties need no tolerance.
    for index, row in enumerate(candidates):
        if row["source_sha256"] in excluded_sources:
            continue
        for slot in slots_to_fill:
            numerator = SLOT_NUMERATORS[slot]
            errors = tuple(abs(10 * ranks2[t][row["H"][t]] - numerator * n) for t in TARGETS)
            edges.append({"index": index, "slot": slot, "group": row["source_sha256"],
                          "max": max(errors), "sum": sum(errors), "af": errors[0], "errors": errors})
    secondary_base = 120 * n + 1
    largest_cost = 360 * n * secondary_base + 120 * n
    if largest_cost >= 2**52:
        raise RouteError("SAMPLING_POOL_TOO_LARGE", "Пул превышает точный целочисленный диапазон назначения.")

    def solve(limit: int, fixed: dict[int, dict] | None = None):
        fixed = fixed or {}
        used = {edge["group"] for edge in fixed.values()}
        slots = [s for s in slots_to_fill if s not in fixed]
        remaining_groups = [g for g in groups if g not in used]
        fixed_cost = sum(e["sum"] * secondary_base + e["af"] for e in fixed.values())
        if not slots:
            return fixed_cost, dict(fixed)
        matrix = np.full((len(slots), len(remaining_groups)), np.inf)
        choices = {}
        for edge in edges:
            if edge["max"] > limit or edge["slot"] not in slots or edge["group"] not in remaining_groups:
                continue
            i, j = slots.index(edge["slot"]), remaining_groups.index(edge["group"])
            key = (edge["sum"] * secondary_base + edge["af"], candidates[edge["index"]]["scene_key"])
            if (i, j) not in choices or key < choices[i, j][0]:
                choices[i, j] = (key, edge)
                matrix[i, j] = key[0]
        try:
            a, b = linear_sum_assignment(matrix)
        except ValueError:
            return None
        if len(a) != len(slots) or not np.isfinite(matrix[a, b]).all():
            return None
        result = dict(fixed)
        for i, j in zip(a, b):
            result[slots[i]] = choices[i, j][1]
        return fixed_cost + sum(int(matrix[i, j]) for i, j in zip(a, b)), result

    thresholds = sorted({e["max"] for e in edges})
    low, high = 0, len(thresholds) - 1
    while low < high:
        middle = (low + high) // 2
        if solve(thresholds[middle]) is None:
            low = middle + 1
        else:
            high = middle
    threshold = thresholds[low]
    optimum = solve(threshold)
    if optimum is None:
        return {"state": "INSUFFICIENT_SOURCE_DISJOINT_RATED_CANDIDATES", "selected": []}
    cost, _ = optimum
    fixed = {}
    # Fix each slot to the smallest source/scene identity that preserves the
    # optimal first three objectives. This makes the fourth objective explicit.
    for slot in slots_to_fill:
        choices = sorted((e for e in edges if e["slot"] == slot and e["max"] <= threshold),
                         key=lambda e: (e["group"], candidates[e["index"]]["scene_key"]))
        for edge in choices:
            if edge["group"] in {e["group"] for e in fixed.values()}:
                continue
            attempt = solve(threshold, fixed | {slot: edge})
            if attempt is not None and attempt[0] == cost:
                fixed[slot] = edge
                break
        else:
            raise RouteError("ASSIGNMENT_INCONSISTENT", "Не удалось разрешить точную ничью назначения.")
    selected = list(retained_train)
    for slot in slots_to_fill:
        edge = fixed[slot]
        row = candidates[edge["index"]]
        selected.append({**row, "role": SLOT_ROLES[slot], "slot": slot + 1,
                         "quantile_target": SLOT_NUMERATORS[slot] / 20,
                         "percentiles": {t: ranks2[t][row["H"][t]] / (2 * n) for t in TARGETS},
                         "errors_integer": list(edge["errors"])})
    return {"schema": "czi-route.sample/1", "state": "SELECTION_PLAN_READY", "frozen": False,
            "selected": selected, "candidate_count": n, "denominator": 20 * n,
            "objective_integer": [threshold, sum(e["sum"] for e in fixed.values()), sum(e["af"] for e in fixed.values())],
            "input_hash": identity(candidates), "biological_n": 1,
            "nondiscriminating_targets": [t for t in TARGETS if len(ranks2[t]) == 1]}


def candidates_from_ratings(rating: dict, policy: dict) -> tuple[list[dict], list[dict]]:
    from .sampling_preliminary import MODE, candidates
    if policy.get("mode") == MODE:
        return candidates(rating, policy)
    grouped, excluded = {}, []
    for row in rating["rows"]:
        channels = grouped.setdefault(row["scene_key"], {})
        if row["target"] in channels:
            raise RouteError("AMBIGUOUS_SCORE_PROFILE", "Для сцены и канала есть несколько строк рейтинга. Зафиксируйте одну партию с единым профилем; порядок строк не выбирает профиль.",
                             scene=row["scene_key"], target=row["target"])
        channels[row["target"]] = row
    candidates = []
    preliminary = policy.get("mode") == "OWNER_ACCEPTED_PRELIMINARY_PROFILE"
    if preliminary and policy.get("owner_amendment_sha256") != "a9407898a427e8933ebdf33d087310e88f9215e74190c61923310a86eee28c8d":
        raise RouteError("SAMPLING_POLICY_MISMATCH", "Нет принятого происхождения предварительной политики.")
    for scene_key, channels in sorted(grouped.items()):
        reasons = []
        if set(channels) != set(TARGETS):
            reasons.append("MISSING_TARGET_CHANNEL")
        if not reasons:
            rows = [channels[t] for t in TARGETS]
            if any(r.get("stale") for r in rows):
                reasons.append("SOURCE_INPUTS_SUPERSEDED")
            if len({r["source_sha256"] for r in rows}) != 1 or len({tuple(r["core_source_z"]) for r in rows}) != 1:
                reasons.append("CHANNEL_LINEAGE_MISMATCH")
            if preliminary:
                if channels["DAPI_nucleus"]["profile_id"] != "da14fbb0ac1080d2d1b8":
                    reasons.append("OUTSIDE_ACCEPTED_DAPI_PROFILE")
                if any(r.get("admission") != "OWNER_ACCEPTED_PRELIMINARY_PROFILE" for r in rows):
                    reasons.append("SOURCE_SCOPE_NOT_ADMITTED")
            elif any(r.get("scientific_qualification") is not True for r in rows):
                reasons.append("FINAL_PROFILE_NOT_QUALIFIED")
            key = "H3" if preliminary else "strict_H3"
            if any(r.get(key) is None for r in rows):
                reasons.append("RATING_UNAVAILABLE")
            if not reasons:
                candidates.append({"scene_key": scene_key, "source_sha256": rows[0]["source_sha256"],
                                   "core_source_z": rows[0]["core_source_z"],
                                   "H": {t: channels[t][key] for t in TARGETS},
                                   "profiles": {t: channels[t]["profile_id"] for t in TARGETS},
                                   "policy_hash": identity(policy), "preliminary": preliminary})
        if reasons:
            excluded.append({"scene_key": scene_key, "reasons": reasons})
    for target in TARGETS:
        if len({r["profiles"][target] for r in candidates}) > 1:
            raise RouteError("INCOMPARABLE_SCORE_PROFILES", "Нельзя объединять разные профили рейтинга.", target=target)
    return candidates, excluded
