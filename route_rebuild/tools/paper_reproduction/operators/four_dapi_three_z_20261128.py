"""Compare within-field DAPI shape/brightness concordance at exactly 3 and >=3 native Z planes."""
from study_inputs import study_value
import csv
import json
import math
import os
import statistics
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from article_compute import shape_brightness as original


DATA = Path(__file__).resolve().parents[1] / "07_tables/data"
INPUT = DATA / study_value('four_dapi_three_z_20261128.l15c15')
OUTPUT = DATA / "four_dapi_three_z_20261128"
COUNTS = ("eligible_objects", "valid_shape", "paired_objects", "pairs", "concordant",
          "discordant", "equal_signal", "equal_shape")
SCOPES = {"ge3_all": ">=3 Z, all fields in original analysis",
          "ge3_matched": ">=3 Z in fields evaluable at exactly 3 Z for this feature",
          "eq3_matched": "exactly 3 Z in those same fields"}


def check_original(computed, archived):
    for name in COUNTS:
        if computed[name] != int(archived[name]):
            raise ValueError(f"Mismatch against original {name} for {archived}")
    previous = archived["concordance"]
    current = computed["concordance"]
    if (previous == "") != (current is None) or (
            current is not None and not math.isclose(current, float(previous), abs_tol=1e-12, rel_tol=0)):
        raise ValueError(f"Concordance differs from the original for {archived}")


def verify_inputs():
    receipt = json.loads((INPUT / "receipt.json").read_bytes())
    if (receipt["branch"], receipt["fields"], receipt["czi"], receipt["shape_min_z"]) != ("LOCAL", study_value('four_dapi_three_z_20261128.l37c99'), study_value('four_dapi_three_z_20261128.l37c104'), 3):
        raise ValueError(study_value('four_dapi_three_z_20261128.l38c25'))
    names = ["object-percentiles.csv.gz", "field-pairs.csv.gz", "czi-concordance.csv", "animal-concordance.csv"]
    digests = {name: original.sha(INPUT / name) for name in names}
    for name, digest in digests.items():
        if digest != receipt["artifacts"][name]:
            raise ValueError(f"Unexpected source digest for {name}")
    return digests


def field_estimates():
    fields = defaultdict(list)
    ids = set()
    for row in original.read_csv(INPUT / "object-percentiles.csv.gz"):
        if row["marker"] != "DAPI":
            continue
        identity = row["animal"], row["scene"], row["object_key"]
        if identity in ids:
            raise ValueError(f"Duplicate nucleus {identity}")
        ids.add(identity)
        depth = int(row["occupied_z"])
        obj = {name: (float(row[name]) if row[name] else None) for name in original.FEATURES}
        obj["q_net"] = float(row["q_net"])
        if (depth < 3 or not math.isfinite(obj["q_net"]) or
                not math.isclose(obj["q_net"], float(row["q_raw"]) - float(row["background_adu"]), abs_tol=1e-8)):
            raise ValueError(f"Unexpected depth or fluorescence for {identity}")
        fields[row["animal"], row["czi"], row["scene"], row["mode"]].append((depth, obj))

    results = []
    seen = set()
    coverage = set()
    for archived in original.read_csv(INPUT / "field-pairs.csv.gz"):
        if archived["marker"] != "DAPI" or archived["zone"] != "whole":
            continue
        key = tuple(archived[name] for name in ("animal", "czi", "scene", "mode"))
        feature = archived["feature"]
        if (key, feature) in seen or feature not in original.FEATURES:
            raise ValueError(f"Duplicate or unexpected field statistic {key}, {feature}")
        seen.add((key, feature))
        coverage.add(key)
        objects = fields.get(key, [])
        ge3 = [obj for depth, obj in objects]
        eq3 = [obj for depth, obj in objects if depth == 3]
        base = {name: archived[name] for name in ("animal", "week", "czi", "scene", "mode", "feature")}
        overall = dict(eligible_objects=len(ge3), **original.pair_counts(ge3, feature))
        exact = dict(eligible_objects=len(eq3), **original.pair_counts(eq3, feature))
        check_original(overall, archived)
        results.append(dict(**base, scope="ge3_all", **overall))
        if exact["pairs"]:
            if not overall["pairs"] >= exact["pairs"]:
                raise ValueError("The exact-3 comparison must be nested within the >=3 comparison")
            results.append(dict(**base, scope="ge3_matched", **overall))
            results.append(dict(**base, scope="eq3_matched", **exact))
    if len(coverage) != study_value('four_dapi_three_z_20261128.l90c24') or len(seen) != study_value('four_dapi_three_z_20261128.l90c44') * len(original.FEATURES) or not fields.keys() <= coverage:
        raise ValueError("Field coverage mismatch")
    return results


def summarize(field_rows):
    by_czi, by_mouse = defaultdict(list), defaultdict(list)
    czi_rows, animal_rows, loo_rows = [], [], []
    grouped = ("animal", "week", "feature", "scope")
    for row in field_rows:
        by_czi[tuple(row[k] for k in (*grouped, "czi"))].append(row)
    for key, rows in sorted(by_czi.items()):
        evaluable = [r["concordance"] for r in rows if r["concordance"] is not None]
        row = dict(zip((*grouped, "czi"), key))
        row.update(fields_total=len(rows), fields_evaluable=len(evaluable),
                   **{k: sum(r[k] for r in rows) for k in COUNTS},
                   concordance=statistics.mean(evaluable) if evaluable else None)
        czi_rows.append(row)
        by_mouse[key[:-1]].append(row)
    for key, rows in sorted(by_mouse.items()):
        evaluable = [r for r in rows if r["concordance"] is not None]
        if len(evaluable) < 2:
            raise ValueError(f"Insufficient CZI for leave-one-out {key}")
        omitted = []
        for r in evaluable:
            value = statistics.mean(v["concordance"] for v in evaluable if v["czi"] != r["czi"])
            omitted.append(value)
            loo_rows.append(dict(zip(grouped, key), excluded_czi=r["czi"],
                                 remaining_czi=len(evaluable) - 1, concordance=value))
        animal_rows.append(dict(zip(grouped, key), czi_total=len(rows), czi_evaluable=len(evaluable),
                                **{k: sum(r[k] for r in rows) for k in ("fields_total", "fields_evaluable", *COUNTS)},
                                concordance=statistics.mean(r["concordance"] for r in evaluable),
                                leave_czi_out_min=min(omitted), leave_czi_out_max=max(omitted)))
    for rows, filename, keys in [(animal_rows, "animal-concordance.csv", ("animal", "feature")),
                                 (czi_rows, "czi-concordance.csv", ("animal", "feature", "czi"))]:
        lookup = {tuple(r[k] for k in keys): r for r in rows if r["scope"] == "ge3_all"}
        for previous in original.read_csv(INPUT / filename):
            if previous["marker"] == "DAPI" and previous["zone"] == "whole":
                check_original(lookup.pop(tuple(previous[k] for k in keys)), previous)
        if lookup:
            raise ValueError(f"Some full-cohort rows missing in {filename}")
    return czi_rows, animal_rows, loo_rows


def group_estimates(animal_rows):
    grouped = []
    for feature in original.FEATURES:
        for scope in SCOPES:
            rows = [r for r in animal_rows if r["feature"] == feature and r["scope"] == scope]
            values = [r["concordance"] for r in rows]
            if len(rows) != study_value('four_dapi_three_z_20261128.l140c28'):
                raise ValueError("Four individual estimates required")
            grouped.append(dict(feature=feature, scope=scope, animals=len(rows), median=statistics.median(values),
                                minimum=min(values), maximum=max(values), below_half=sum(v < .5 for v in values),
                                above_half=sum(v > .5 for v in values)))
    return grouped


def main():
    digests = verify_inputs()
    field_rows = field_estimates()
    czi_rows, animal_rows, loo_rows = summarize(field_rows)
    with TemporaryDirectory(prefix=".dapi-exact-z-", dir=DATA) as temp:
        staging = Path(temp)
        for filename, rows in [("field.csv.gz", field_rows), ("czi.csv", czi_rows), ("animal.csv", animal_rows),
                               ("leave_one_czi_out.csv", loo_rows), ("group.csv", group_estimates(animal_rows))]:
            original.save_csv(staging / filename, rows)
        receipt = dict(schema="compass.article.dapi-within-field-exact-three-z/1",
                       branch="LOCAL", marker="DAPI", domain="whole observed nine-plane window",
                       biological_n=study_value('four_dapi_three_z_20261128.l159c36'), original_fields=study_value('four_dapi_three_z_20261128.l159c55'), original_czi=study_value('four_dapi_three_z_20261128.l159c73'),
                       feature_selection="Pair nuclei from the same field only; finite shape, omit equal shape, score equal q_net half",
                       brightness="Native RAW mean inside the object minus local background median, in ADU",
                       object_source="All eligible recorded nuclei regardless of percentile availability; strict, complete, no digital endpoint",
                       weighting="Equal fields per CZI, then equal evaluable CZI per mouse; group median of four mice",
                       field_matching="For each feature include fields with at least one unequal-shape pair at exactly three acquired Z",
                       scopes=SCOPES, input_dir=INPUT.name, inputs=digests,
                       original_crosscheck="Integer pair counts and concordance reproduced for every DAPI whole field, CZI and mouse",
                       implementation_sha256=original.sha(Path(__file__)),
                       metric_source_sha256=original.sha(Path(original.__file__)),
                       artifacts={p.name: original.sha(p) for p in sorted(staging.iterdir())})
        (staging / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
        if OUTPUT.exists():
            for path in staging.iterdir():
                existing = OUTPUT / path.name
                if not existing.is_file() or original.sha(existing) != original.sha(path):
                    raise RuntimeError(f"Different existing result {existing}")
        else:
            os.replace(staging, OUTPUT)
    print(OUTPUT)


if __name__ == "__main__":
    main()
