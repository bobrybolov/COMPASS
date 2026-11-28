"""Summarize saved object and anchor ledgers; reapply frozen profiles without fitting."""
from study_inputs import study_value

import argparse
import csv
import gzip
import hashlib
import json
from collections import Counter, defaultdict
from math import fsum, isclose, isfinite
from pathlib import Path

import numpy as np
from scipy.special import logsumexp
from scipy.stats import chi2

CHANNELS = {"488_soma": "TH", "647_soma": "NeuN", "DAPI_nucleus": "DAPI"}
FRAMES = (
    "P10_common",
    "CORE_anchor",
    "CORE_complete_anchor",
    "inside_guard_anchor",
    "outside_guard_anchor",
)
PHOTO = {"q_net", "internal_spread", "background_contrast"}


def load(path):
    return json.loads(path.read_bytes())


def field_geometry(pair, reports):
    core_ids = {}
    areas = {}
    for animal in (study_value('pair_guard_profiles.l34c19'), study_value('pair_guard_profiles.l34c31')):
        manifest = load(reports / (animal + "-geometry.json"))
        for name in manifest["files"]:
            field = load(reports / "measured" / animal / name)
            assert field["fingerprint"] == manifest["fingerprint"]
            scene = field["scene_id"]
            parent = field["parent"]
            areas[animal, scene] = parent["A_um2"]
            for item in field["spatial"]:
                if item["profile"] == "ALL_IDS":
                    key = animal, scene, item["target"]
                    assert key not in core_ids
                    core_ids[key] = set(item["common_CORE"]["anchor_ids"])
    fields = load(pair / "fields.json")
    assert len(fields) == len(core_ids) == study_value('pair_guard_profiles.l48c43') and len(areas) == study_value('pair_guard_profiles.l48c66')
    return fields, core_ids, areas


def score(template, values):
    bio = template["basis"] == "RELATIVE_RAW_RANKS"
    if bio and values["raw_digital_top"] != 0:
        return None
    if any(
        values.get(k) is None or not isfinite(values[k])
        for k in template["eligibility_features"]
    ):
        return None
    x = []
    for k in template["features"]:
        v = values[k]
        if k in ("volume_um3", "acquired_Z"):
            if v <= 0:
                return None
            v = np.log(v)
        elif bio and k in PHOTO:
            ref = template["rank_reference"][k]
            v = (np.searchsorted(ref, v, "left") + np.searchsorted(ref, v, "right")) / (
                2 * len(ref)
            )
        x.append((v - template["center"][k]) / template["scale"][k])
    model = template["model"]
    var = np.asarray(model["covars"])
    dist = np.sum((np.asarray(x) - model["means"]) ** 2 / var, axis=1)
    lp = np.log(model["weights"]) - 0.5 * (dist + np.log(var).sum(axis=1))
    k = int(np.argmax(lp))
    if (
        np.exp(lp[k] - logsumexp(lp)) < template["min_posterior"]
        or dist[k] > template["max_dist"]
    ):
        return None
    return k


def save(path, rows):
    with path.open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def run(pair, reports, followup, out):
    objects_path = pair / "objects.jsonl.gz"
    receipt = load(pair / "source-receipt.json")["files"]
    for file in (objects_path, pair / "fields.json"):
        assert hashlib.sha256(file.read_bytes()).hexdigest() == receipt[file.name]
    frozen_file = followup / "Frozen-profiles.json"
    assert (
        hashlib.sha256(frozen_file.read_bytes()).hexdigest()
        == load(followup / study_value('pair_guard_profiles.l102c27'))["files"][frozen_file.name]
    )
    frozen = load(frozen_file)
    assert frozen["ledger_source_sha"] == receipt[objects_path.name]
    templates = defaultdict(list)
    for t in frozen["profiles"]:
        t["max_dist"] = chi2.ppf(t["mahalanobis_quantile"], len(t["features"]))
        templates[t["animal"], t["target"], t["mode"]].append(t)
    fields, core, areas = field_geometry(pair, reports)
    boxes = {(f["animal"], f["scene"], f["target"]): f["frame"] for f in fields}
    counters = defaultdict(Counter)
    prof = defaultdict(Counter)
    seen_core = defaultdict(set)
    with gzip.open(objects_path, "rt") as stream:
        for line in stream:
            r = json.loads(line)
            a, t, scene = r["animal"], r["target"], r["scene"]
            key = a, scene, t
            anchor = r["object_id"] in core[key]
            if anchor:
                assert r["object_id"] not in seen_core[key]
                seen_core[key].add(r["object_id"])
            guarded = r["COMMON_P10"]
            assert not guarded or (anchor and r["observed_complete"])
            passed = "TRUE" not in r["rule"].values()
            assert bool(guarded and passed) == r["UNION_4"]
            box = boxes[key]
            inside = anchor and all(
                lo <= x < hi
                for x, lo, hi in zip(
                    r["point"], box["lower_xyz_um"], box["upper_xyz_um"]
                )
            )
            assert guarded == bool(inside and r["observed_complete"])
            active = (
                guarded,
                anchor,
                anchor and r["observed_complete"],
                inside,
                anchor and not inside,
            )
            frames = [frame for frame, selected in zip(FRAMES, active) if selected]
            if not frames:
                continue
            assignments = [
                (tm, score(tm, r["values"])) for tm in templates[a, t, r["mode"]]
            ]
            for frame in frames:
                for qc in ("all", "union4") if passed else ("all",):
                    c = counters[a, t, frame, qc]
                    c["count"] += 1
                    c["incomplete"] += not r["observed_complete"]
                    c["unknown_risk"] += "UNKNOWN" in r["rule"].values()
                    for tm, comp in assignments:
                        g = prof[a, t, tm["basis"], frame, qc]
                        g["n"] += 1
                        if comp is not None:
                            g["assigned"] += 1
                            g[comp] += 1
    assert all(seen_core[k] == v for k, v in core.items())
    rows = []
    for (a, t, frame, qc), c in sorted(counters.items()):
        ff = [f for f in fields if f["animal"] == a and f["target"] == t]
        p10 = frame in ("P10_common", "inside_guard_anchor")
        shell = frame == "outside_guard_anchor"
        if shell:
            v = fsum(f["CORE_um3"] - f["volume_um3"] for f in ff)
            area = depth = v40 = n40 = None
            assert (
                c["count"] + counters[a, t, "inside_guard_anchor", qc]["count"]
                == counters[a, t, "CORE_anchor", qc]["count"]
            )
        else:
            v = fsum(f["volume_um3" if p10 else "CORE_um3"] for f in ff)

            def projected_area(f):
                if not p10:
                    return areas[a, f["scene"]]
                lo, hi = f["frame"]["lower_xyz_um"], f["frame"]["upper_xyz_um"]
                return (hi[0] - lo[0]) * (hi[1] - lo[1])

            area = fsum(projected_area(f) for f in ff)
            depth = v / area
            depths = [
                f["volume_um3" if p10 else "CORE_um3"] / projected_area(f) for f in ff
            ]
            assert all(isclose(d, depth, rel_tol=1e-8) for d in depths)
            v40 = 40 * area / 1e9
            n40 = c["count"] * 40 / depth
        rows.append(
            dict(
                animal=a,
                channel=CHANNELS[t],
                frame=frame,
                qc=qc,
                fields=len(ff),
                N=c["count"],
                incomplete=c["incomplete"],
                with_unknown_flag=c["unknown_risk"],
                volume_mm3=v / 1e9,
                density_per_mm3=c["count"] * 1e9 / v,
                observed_depth_um=depth,
                area_um2=area,
                model_V40_mm3=v40,
                model_N40=n40,
            )
        )
    out.mkdir(parents=True, exist_ok=True)
    save(out / "pair_guard_counts_20261125.csv", rows)
    fractions = []
    for t in frozen["profiles"]:
        for frame in FRAMES:
            for qc in ("all", "union4"):
                c = prof[t["animal"], t["target"], t["basis"], frame, qc]
                domain = [
                    f
                    for f in fields
                    if (f["animal"], f["target"], f["mode"])
                    == (t["animal"], t["target"], t["mode"])
                ]
                if frame == "outside_guard_anchor":
                    vol = fsum(f["CORE_um3"] - f["volume_um3"] for f in domain)
                    depth = None
                else:
                    volume_key = (
                        "volume_um3"
                        if frame in ("P10_common", "inside_guard_anchor")
                        else "CORE_um3"
                    )
                    vol = fsum(f[volume_key] for f in domain)
                    if volume_key == "CORE_um3":
                        depths = [
                            f["CORE_um3"] / areas[f["animal"], f["scene"]]
                            for f in domain
                        ]
                    else:
                        depths = [
                            f["frame"]["upper_xyz_um"][2]
                            - f["frame"]["lower_xyz_um"][2]
                            for f in domain
                        ]
                    depth = depths[0]
                    assert all(isclose(depth, d, rel_tol=1e-8) for d in depths)
                for index, component in enumerate(t["candidate_components"], 1):
                    n = c[component]
                    fractions.append(
                        dict(
                            animal=t["animal"],
                            channel=CHANNELS[t["target"]],
                            basis=t["basis"],
                            candidate_pair=index,
                            local_component=component,
                            mode=t["mode"],
                            frame=frame,
                            qc=qc,
                            N_profile=n,
                            N_assigned=c["assigned"],
                            N_retained=c["n"],
                            fraction_of_assigned=(
                                n / c["assigned"] if c["assigned"] else None
                            ),
                            fraction_of_retained=n / c["n"] if c["n"] else None,
                            fields_in_mode=len(domain),
                            observed_frame_mm3=vol / study_value('pair_guard_profiles.l265c53'),
                            profile_density_per_mm3=n * 1e9 / vol,
                            model_N_profile_40=(
                                n * 40 / depth if depth is not None else None
                            ),
                            model_frame_40_mm3=(
                                vol * 40 / depth / 1e9 if depth is not None else None
                            ),
                        )
                    )
    save(out / "pair_guard_profiles_20261125.csv", fractions)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("pair", "reports", "followup", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    run(**vars(parser.parse_args()))
