"""RANK3, implemented directly from the documentary equations and roster rules."""
from __future__ import annotations

import math
from collections import Counter, defaultdict

import numpy as np
from scipy.optimize import linear_sum_assignment

from .core import RouteError, TARGETS, finite, identity

COMPONENTS = ("S", "B", "C", "D")


def _formula(values: list[float]) -> float:
    stability, boundary, contrast, topology = values
    signal = (0.25 * boundary + 0.20 * contrast) / 0.45
    geometry = (0.40 * stability + 0.15 * topology) / 0.55
    return 100.0 * signal ** 0.45 * geometry ** 0.55


def score_components(components: dict) -> dict:
    values, missing, reasons = [], [], {}
    for name in COMPONENTS:
        value = components.get(name)
        if value is None:
            missing.append(name)
            reasons[name] = components.get("reasons", {}).get(name, "COMPONENT_NOT_AVAILABLE")
        else:
            value = finite(value)
            if not 0 <= value <= 1:
                raise RouteError("COMPONENT_OUT_OF_RANGE", "Компоненты рейтинга должны быть в [0,1].", component=name)
        values.append(value)
    low = _formula([0.0 if x is None else x for x in values])
    high = _formula([1.0 if x is None else x for x in values])
    s, b, c, d = values
    return {"q3": None if missing else low,
            "q2": None if missing else 100 * math.prod(x ** w for x, w in zip(values, (0.4, 0.25, 0.2, 0.15))),
            "lower": low, "upper": high,
            "R": None if b is None or c is None else (0.25 * b + 0.20 * c) / 0.45,
            "T": None if s is None or d is None else (0.40 * s + 0.15 * d) / 0.55,
            "components": dict(zip(COMPONENTS, values)), "missing": missing, "reasons": reasons,
            "state": "MISSING_COMPONENTS" if missing else "COMPLETE_NUMERICAL"}


def aggregate(values: list[float | None]) -> float | None:
    numeric = [finite(value) for value in values if value is not None]
    if not numeric:
        return None
    return float((np.quantile(numeric, 0.5, method="linear") +
                  np.quantile(numeric, 0.2, method="linear")) / 2)


def distribution(values: list[float | None]) -> dict:
    numeric = np.asarray([finite(x) for x in values if x is not None], dtype=np.float64)
    result = {"expected_count": len(values), "numeric_count": len(numeric),
              "missing_count": len(values) - len(numeric), "zero_count": int(np.count_nonzero(numeric == 0)),
              "missing_fraction": None if not values else (len(values) - len(numeric)) / len(values),
              "zero_fraction_numeric": None if not len(numeric) else float(np.mean(numeric == 0))}
    result.update({key: None for key in ("mean", "min", "max", "P10", "P20", "P50", "P80", "P90")})
    if len(numeric):
        result.update(mean=float(np.mean(numeric)), min=float(np.min(numeric)), max=float(np.max(numeric)))
        result.update({f"P{p}": float(np.quantile(numeric, p / 100, method="linear")) for p in (10, 20, 50, 80, 90)})
    return result


def summary(children: list[dict], *, roster_complete: bool) -> dict:
    # Equal child weights at each hierarchy level. Never pool all objects to a file.
    values = [child.get("conditional", child.get("q3")) for child in children]
    strict_values = [child.get("strict", child.get("q3")) for child in children]
    complete = bool(children) and roster_complete and all(x is not None for x in strict_values)
    reasons = Counter()
    for child in children:
        reasons.update(child.get("reason_counts", {}))
        reasons.update(child.get("reasons", {}).values())
    bounds_complete = bool(children) and roster_complete and all(x.get("lower") is not None and x.get("upper") is not None for x in children)
    return {"conditional": aggregate(values), "strict": aggregate(strict_values) if complete else None,
            "lower": aggregate([x["lower"] for x in children]) if bounds_complete else None,
            "upper": aggregate([x["upper"] for x in children]) if bounds_complete else None,
            "distribution": distribution(values), "reason_counts": dict(reasons),
            "roster_complete": roster_complete,
            "state": "EMPTY_ROSTER" if not children else "COMPLETE_NUMERICAL" if complete else "PARTIAL"}


def stability_from_masks(baseline: np.ndarray, probes: list[np.ndarray | None]) -> dict[int, dict]:
    """Independent one-to-one IoU matching and overlap graph for every probe."""
    base_ids, counts = np.unique(baseline[baseline > 0], return_counts=True)
    base_area = dict(zip(base_ids.tolist(), counts.tolist()))
    observations = {int(i): {"iou": [], "topology": []} for i in base_ids}
    for probe in probes:
        if probe is None:
            for row in observations.values():
                row["iou"].append(None)
                row["topology"].append(None)
            continue
        if probe.shape != baseline.shape or probe.dtype.kind not in "iu":
            raise RouteError("PROBE_GRID_MISMATCH", "Проба и baseline имеют разные сетки.")
        probe_ids, pc = np.unique(probe[probe > 0], return_counts=True)
        probe_area = dict(zip(probe_ids.tolist(), pc.tolist()))
        intersections = np.zeros((len(base_ids), len(probe_ids)), dtype=np.int64)
        if len(base_ids) and len(probe_ids):
            valid = (baseline > 0) & (probe > 0)
            pairs, pair_counts = np.unique(np.column_stack((baseline[valid], probe[valid])), axis=0, return_counts=True)
            for (a, b), count in zip(pairs, pair_counts):
                intersections[np.searchsorted(base_ids, a), np.searchsorted(probe_ids, b)] = count
        ba = np.asarray([base_area[i] for i in base_ids])[:, None]
        pa = np.asarray([probe_area[i] for i in probe_ids])[None, :]
        union = ba + pa - intersections
        ious = np.divide(intersections, union, out=np.zeros_like(intersections, dtype=float), where=union > 0)
        matches = {}
        if ious.size:
            for a, b in zip(*linear_sum_assignment(-ious)):
                if ious[a, b] > 0:
                    matches[a] = float(ious[a, b])
        overlap = intersections >= 0.2 * np.minimum(ba, pa)
        for a, object_id in enumerate(base_ids):
            row = observations[int(object_id)]
            row["iou"].append(matches.get(a, 0.0))
            neighbors = np.flatnonzero(overlap[a])
            split_or_merge = len(neighbors) > 1 or any(np.count_nonzero(overlap[:, b]) > 1 for b in neighbors)
            row["topology"].append(bool(split_or_merge))
    result = {}
    for object_id, row in observations.items():
        complete = bool(probes) and all(x is not None for x in row["iou"])
        result[object_id] = {"S": float(np.mean(row["iou"])) if complete else None,
                             "D": 1.0 - float(np.mean(row["topology"])) if complete else None,
                             "scheduled_probes": len(probes), "completed_probes": sum(x is not None for x in row["iou"]),
                             "matched_ious": row["iou"], "split_merge": row["topology"]}
    return result


def rank_rows(rows: list[dict], score_key: str = "H3") -> list[dict]:
    groups = defaultdict(list)
    output = [dict(row) for row in rows]
    for row in output:
        groups[(row["target"], row["profile_id"], row.get("domain", "window"))].append(row)
    for pool in groups.values():
        numbers = [r[score_key] for r in pool if r.get(score_key) is not None]
        for row in pool:
            value = row.get(score_key)
            row["rank"] = None if value is None else 1 + sum(x > value for x in numbers)
            row["percentile"] = None if value is None else (sum(x < value for x in numbers) + 0.5 * sum(x == value for x in numbers)) / len(numbers)
            row["numeric_pool"] = len(numbers)
            row["expected_pool"] = len(pool)
            row["nondiscriminating"] = len(set(numbers)) <= 1
    return output


def reaggregate_core(rating, scene, window):
    """Only this adapter's full-native, window-independent plane scores qualify.

    An accepted imported batch keeps its frozen window. No model is rerun, no
    object score is changed, and no CHECK information selects a parameter.
    """
    import copy
    result = copy.deepcopy(rating)
    changed = False
    from .prepared import ordered_z
    core = ordered_z(window["source_z"])
    for row in result["rows"]:
        if (row["scene_key"] != scene["id"] or row["source_sha256"] != scene["source_sha256"]
                or row.get("core_policy") != "RAW_WINDOW_REAGGREGATION_OF_FROZEN_PLANE_SCORES"
                or row.get("admission") == "OWNER_ACCEPTED_PRELIMINARY_PROFILE"
                or (row.get("stale") and row.get("stale_reason") != "RAW_CORE_CHANGED")):
            continue
        if row.get("core_source_z") == core and not row.get("stale"):
            continue
        if row.get("expected_z") != scene["source_z"] or [p["source_z"] for p in row["planes"]] != scene["source_z"]:
            raise RouteError("CORE_REAGGREGATION_ROSTER", "Для обновления H3 нужны сохранённые оценки каждого приобретённого Z.")
        if not set(core) <= set(scene["source_z"]):
            raise RouteError("CORE_REAGGREGATION_ROSTER", "Raw-окно выходит за исходные измерения.")
        selected = [p for p in row["planes"] if p["source_z"] in core]
        aggregate_window = summary(selected, roster_complete=True)
        row.update(core_source_z=core, window=aggregate_window, H3=aggregate_window["conditional"],
                   strict_H3=aggregate_window["strict"], stale=False, stale_reason=None,
                   core_reaggregation={"method":"FROZEN_PLANE_SCORES_ONLY", "window_hash":identity(window),
                                       "previous_rating_hash":identity(rating), "new_model_inference":False})
        changed = True
    if changed:
        result["rows"] = rank_rows(result["rows"])
    return result, changed


def calculate_component_package(package: dict, cancel=None, progress=None) -> dict:
    """Recalculate scalar measurements; imported previous scores are never trusted."""
    from .core import check_cancel
    if package.get("schema") != "czi-route.components/1":
        raise RouteError("UNSUPPORTED_COMPONENT_PACKAGE", "Выберите пакет измерений czi-route.components/1.")
    records = package.get("scenes", [])
    output = []
    for index, scene in enumerate(records):
        check_cancel(cancel)
        required = ("scene_key", "source_sha256", "target", "profile_id", "model_sha256", "candidate_hash", "probe_profile_hash", "expected_z", "planes")
        if any(k not in scene for k in required) or scene["target"] not in TARGETS:
            raise RouteError("COMPONENT_LINEAGE_MISSING", "Измерения не содержат обязательное происхождение.")
        z_values = scene["expected_z"]
        if len(set(z_values)) != len(z_values):
            raise RouteError("DUPLICATE_SOURCE_Z", "В перечне исходных Z есть повторы.")
        by_z = {p["source_z"]: p for p in scene["planes"]}
        if len(by_z) != len(scene["planes"]) or any(z not in z_values for z in by_z):
            raise RouteError("PLANE_ROSTER_MISMATCH", "Перечень измеренных плоскостей некорректен.")
        plane_results = []
        for z in z_values:
            plane = by_z.get(z)
            if plane is None:
                plane_results.append({"source_z": z, **summary([], roster_complete=False)})
                continue
            ids = [o["id"] for o in plane["objects"]]
            if len(set(ids)) != len(ids):
                raise RouteError("DUPLICATE_OBJECT_ID", "Повтор ID в одной плоскости.")
            scores = [dict(id=o["id"], **score_components(o)) for o in plane["objects"]]
            item = summary(scores, roster_complete=plane.get("roster_complete") is True)
            plane_results.append({"source_z": z, "objects": scores, **item})
        full = summary(plane_results, roster_complete=True)
        core = scene.get("core_source_z", [])
        window_planes = [p for p in plane_results if p["source_z"] in core]
        window = summary(window_planes, roster_complete=bool(core) and len(window_planes) == len(core))
        row = {k: value for k, value in scene.items() if k != "planes"}
        row.update(domain="window", core_source_z=core, Q3=full["conditional"], H3=window["conditional"],
                   strict_Q3=full["strict"], strict_H3=window["strict"], full=full, window=window,
                   planes=plane_results, method="P02/3.0", scientific_qualification=False,
                   admission=scene.get("admission", "PRELIMINARY_UNQUALIFIED"),
                   package_input_hash=identity(scene))
        output.append(row)
        if progress:
            progress(index + 1, len(records), "Пересчёт RANK3")
    return {"schema": "czi-route.rating/1", "method": "P02/3.0",
            "input_hash": identity(package), "rows": rank_rows(output),
            "import_provenance": package.get("import_provenance"),
            "scientific_qualification": False}
