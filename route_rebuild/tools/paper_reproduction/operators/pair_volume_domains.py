"""Summarize archived CORE signal and cross-channel counting domains for 6w and 8w.

Run from the manuscript root: python3 tools/pair_volume_domains.py
Only archived masks, tables and geometry are read; no model is run.
"""
from study_inputs import study_value

import csv
import gzip
import hashlib
import io
import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
import tifffile

SCRATCH = Path(study_value('pair_volume_domains.l19c15'))
FULL = SCRATCH / study_value('pair_volume_domains.l20c17')
PAIR = SCRATCH / "COMPASS-SNc-6w8w-20261124.o6Vqoz"
SNAPS = SCRATCH / study_value('pair_volume_domains.l22c18')
GUARDS = SCRATCH / "COMPASS-common-P10-1wvpxvdk"
ASSETS = {
    study_value('pair_volume_domains.l25c4'): SCRATCH / "COMPASS-1p5-P10-full-20261122-rlmVsi4L/context-masks",
    study_value('pair_volume_domains.l26c4'): SCRATCH / study_value('pair_volume_domains.l26c24'),
}
MARKER = {"488_soma": "TH", "647_soma": "NeuN", "DAPI_nucleus": "DAPI"}
PAIRS = [("488_soma", "647_soma"), ("647_soma", "DAPI_nucleus")]
OUTPUT = Path("07_tables/data/pair_volume_domains_20261125.csv")
COLUMNS = [
    "animal",
    "target",
    "domain",
    "mask_profile",
    "acquisition_mode",
    "depth",
    "fields",
    "metric",
    "numerator",
    "denominator_um3",
    "value",
    "unit",
    "status",
]


def read(p):
    return json.loads(p.read_bytes())


def close(a, b):
    if not math.isclose(a, b, rel_tol=3e-8, abs_tol=1e-6):
        raise ValueError(f"Domain mismatch: {a} vs {b}")


def checked(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Hash mismatch: {path}")
    return data


def snapshots(root, table):
    meta = read(root / "snapshot.json")
    for part in meta["tables"][table]["shards"]:
        payload = checked(root / "tables" / part["file"], part["sha256"])
        yield from map(json.loads, payload.splitlines())


def read_mask(animal, unit):
    label = unit["labels"]
    if animal == study_value('pair_volume_domains.l73c17'):
        path = ASSETS[animal] / (label["sha256"] + ".tif")
    else:
        path = (
            ASSETS[animal]
            / "project"
            / unit["scene_id"]
            / unit["target"]
            / unit["mode"]
            / unit["method"]
            / Path(label["path"]).name
        )
    return tifffile.imread(io.BytesIO(checked(path, label["sha256"])))


def donor_frame(unit, grid, dimensions):
    pitch = np.asarray(grid["spacing_zyx_um"])[::-1]
    origin = np.asarray(grid["origin_xyz_um"])
    native = unit["native"]
    if native["registration"] != "VERIFIED_SAME_SOURCE_SCENE_AXES":
        raise ValueError("Unconfirmed grid")
    epsilon = (
        0.5 * np.maximum(pitch, np.asarray(native["spacing_zyx_um"])[::-1])
        + native["coordinate_error_xyz_um"]
    )
    margin = 0.5 * np.asarray(dimensions) + epsilon
    context, core = grid["context_source_z"], grid["core_source_z"]
    ny, nx = grid["shape_yx"]
    if context != list(range(context[0], context[-1] + 1)) or core != list(
        range(core[0], core[-1] + 1)
    ):
        raise ValueError("Noncontiguous z")
    lower = np.maximum(
        origin + [0, 0, core[0] * pitch[2]],
        origin + [0, 0, context[0] * pitch[2]] + margin,
    )
    upper = np.minimum(
        origin + pitch * [nx, ny, core[-1] + 1],
        origin + pitch * [nx, ny, context[-1] + 1] - margin,
    )
    return lower, upper


def projection_factor(domain, frame_depth_um, core_depth_um):
    """Extend a field's observed support using its own physical depth."""
    if domain == "FRAME":
        depth, label = frame_depth_um, "SCENARIO_40_FRAME_COLUMN"
    elif domain == "MASK":
        depth, label = core_depth_um, "SCENARIO_40_CONSTANT_MASK_FRACTION"
    else:
        raise ValueError(f"Unexpected domain: {domain}")
    if not math.isfinite(depth) or depth <= 0:
        raise ValueError(f"Invalid depth: {depth}")
    return label, 40.0 / depth


def count_fields(animal, fields, units, objects, named_fields):
    totals = defaultdict(lambda: [0, 0.0, 0])
    scenarios = defaultdict(lambda: [0.0, 0.0, 0])
    reference = fields["input"]["guard_profile"]["D95_xyz_um"]
    for scene, fld in fields["fields"].items():
        for target, donor in PAIRS:
            unit_key = fld["source_channels"][donor]["unit_key"]
            unit = units[unit_key]
            grid = unit["grid"]
            pitch = np.array(grid["spacing_zyx_um"])[::-1]
            origin = grid["origin_xyz_um"]
            raw = read_mask(animal, unit)
            zlist = grid["context_source_z"]
            core = grid["core_source_z"]
            if (
                fld["source_channels"][target]["grid"]
                != fld["source_channels"][donor]["grid"]
            ):
                raise ValueError("Unequal grids")
            assert raw.shape == (len(zlist), *grid["shape_yx"])
            vv = float(pitch.prod())
            vox = np.bincount(raw[[zlist.index(z) for z in core]].ravel())
            retained = {
                r["object_id"]
                for r in objects[(animal, scene, donor)]
                if "TRUE" not in r["rule"].values()
            }
            lo, hi = donor_frame(unit, grid, reference[donor])
            vframe = float((hi - lo).prod())
            close(vframe, named_fields[(animal, scene, donor)]["channel_frame_um3"])
            counts = defaultdict(int)
            for r in objects[(animal, scene, target)]:
                point = np.asarray(r["point"])
                ix, iy, iz = np.floor((point - origin) / pitch).astype(int)
                if iz not in core or not (
                    0 <= ix < raw.shape[2] and 0 <= iy < raw.shape[1]
                ):
                    continue
                donor_id = int(raw[zlist.index(iz), iy, ix])
                ok = "TRUE" not in r["rule"].values()
                for profile in ("ALL_IDS", "UNION_4"):
                    if profile == "UNION_4" and not ok:
                        continue
                    if all(point >= lo) and all(point < hi):
                        counts["FRAME", profile] += 1
                    if donor_id and (profile == "ALL_IDS" or donor_id in retained):
                        counts["MASK", profile] += 1
            archive_row = next(
                r
                for r in fld["variants"]["ALL_IDS|ALL_IDS"]["rows"]
                if r["target"] == target and r["donor"] == donor
            )["values"]["WHOLE"]
            close(counts["MASK", "ALL_IDS"], archive_row["N_anchor"])
            close(vox[1:].sum() * vv, archive_row["V_um3"])
            for profile in ("ALL_IDS", "UNION_4"):
                vmask = vv * (
                    vox[1:].sum()
                    if profile == "ALL_IDS"
                    else sum(vox[i] for i in retained if i < len(vox))
                )
                for domain, vol in [("FRAME", vframe), ("MASK", vmask)]:
                    key = target, domain + "_" + MARKER[donor], profile
                    count = counts[domain, profile]
                    rec = totals[key]
                    rec[0] += count
                    rec[1] += vol
                    rec[2] += 1
                    scenario, factor = projection_factor(
                        domain, hi[2] - lo[2], fld["parent"]["effective_depth_um"]
                    )
                    projected = scenarios[key + (scenario,)]
                    projected[0] += factor * count
                    projected[1] += factor * vol
                    projected[2] += 1
    for (t, domain, profile), (n, v, fs) in sorted(totals.items()):
        yield [
            animal,
            MARKER[t],
            domain,
            profile,
            "ALL",
            "OBSERVED_CORE",
            fs,
            "ANCHOR_DENSITY",
            n,
            v,
            1e9 * n / v,
            "count/mm3",
            "OBSERVED",
        ]
    for (t, domain, profile, scenario), (n, v, fs) in sorted(scenarios.items()):
        yield [
            animal,
            MARKER[t],
            domain,
            profile,
            "ALL",
            scenario,
            fs,
            "ANCHOR_DENSITY",
            n,
            v,
            1e9 * n / v if v else "",
            "count/mm3",
            "EXTRAPOLATED",
        ]


def photometry(animal, domain, objects):
    """Aggregate the saved native CORE integral of each retained object; use full-volume reference per field."""
    batches = defaultdict(
        lambda: dict(V=0.0, Vm=0.0, Jm=0.0, Jn=0.0, Vn=0.0, Jw=0.0, expected=0)
    )
    report = read(FULL / (animal + "-results.json"))
    mode_rows = [
        r
        for r in report["mode_measures"]
        if r["cohort"] == "ALL_EXPECTED"
        and r["depth"] == "OBSERVED_CORE"
        and r["profile"] == "ALL_IDS"
    ]
    for r in mode_rows:
        if r["metric_id"] != "RAW_WHOLE_MEAN":
            continue
        for profile in ("ALL_IDS", "UNION_4"):
            batch = batches[r["target"], r["mode"], profile]
            batch.update(
                V=r["denominator"],
                Jw=r["numerator"],
                expected=r["coverage"]["expected"],
            )
            close(r["coverage"]["V_RAW"], r["coverage"]["V_geom"])
    selected = {
        r["key"]: r for (an, _, _), rs in objects.items() if an == animal for r in rs
    }
    seen = set()
    for record in snapshots(SNAPS / animal / "snapshot", "OBJECTS"):
        key = record["object_key"]
        if key not in selected:
            continue
        assert key not in seen
        seen.add(key)
        obj = selected[key]
        d = record["domains"]["COMMON_CORE"]
        close(d["V_RAW_um3"], d["V_um3"])
        for profile in ("ALL_IDS", "UNION_4"):
            if profile == "UNION_4" and "TRUE" in obj["rule"].values():
                continue
            batch = batches[obj["target"], obj["mode"], profile]
            batch["Jm"] += d["J_raw_covered"]
            batch["Vm"] += d["V_RAW_um3"]
            if d["J_net_covered"] is not None:
                batch["Jn"] += d["J_net_covered"]
                batch["Vn"] += d["V_RAW_um3"]
    assert seen == set(selected)
    saved = {(r["target"], r["mode"], r["metric_id"]): r for r in mode_rows}
    for (target, mode, profile), b in sorted(batches.items()):
        if profile == "ALL_IDS":
            close(b["Jm"], saved[target, mode, "RAW_MASK"]["numerator"])
            close(b["Vm"], saved[target, mode, "RAW_MASK_VOLUME"]["numerator"])
        for depth, factor in [
            ("OBSERVED_CORE", 1.0),
            ("SCENARIO_40_FROM_CORE", 40 / 22.5),
        ]:
            for metric, num, den in [
                ("RAW_WHOLE_MEAN", "Jw", "V"),
                ("RAW_MASK_MEAN", "Jm", "Vm"),
                ("RAW_MASK_ON_SUPPORT", "Jm", "V"),
                ("NET_MASK_MEAN", "Jn", "Vn"),
            ]:
                n, d = b[num] * factor, b[den] * factor
                state = "OBSERVED" if depth == "OBSERVED_CORE" else "EXTRAPOLATED"
                if num == "Jn" and b["Vn"] < b["Vm"] - 1e-6:
                    state += "_PARTIAL_BACKGROUND_COVERAGE"
                yield [
                    animal,
                    MARKER[target],
                    domain,
                    profile,
                    mode,
                    depth,
                    b["expected"],
                    metric,
                    n,
                    d,
                    n / d if d else "",
                    "ADU",
                    state,
                ]
            yield [
                animal,
                MARKER[target],
                domain,
                profile,
                mode,
                depth,
                b["expected"],
                "NET_VOLUME_COVERAGE",
                b["Vn"] * factor,
                b["Vm"] * factor,
                b["Vn"] / b["Vm"] if b["Vm"] else "",
                "1",
                "OBSERVED" if depth == "OBSERVED_CORE" else "EXTRAPOLATED",
            ]


def main():
    fields = {
        (r["animal"], r["scene"], r["target"]): r for r in read(PAIR / "fields.json")
    }
    objects = defaultdict(list)
    with gzip.open(PAIR / "objects.jsonl.gz") as f:
        for r in map(json.loads, f):
            objects[r["animal"], r["scene"], r["target"]].append(r)
    rows = []
    for animal in ASSETS:
        summary = read(GUARDS / (animal + "-common-P10.json"))["summary"]
        for field in summary["fields"].values():
            close(field["parent"]["effective_depth_um"], 22.5)
        units = {
            r["unit_key"]: r
            for r in snapshots(SNAPS / animal / "snapshot", "MODEL_PROVENANCE")
        }
        rows.extend(count_fields(animal, summary, units, objects, fields))
        for depth, multiplier in [
            ("OBSERVED_CORE", 1.0),
            ("SCENARIO_40_FROM_CORE", 40 / 22.5),
        ]:
            vol = (
                sum(f["parent"]["V_um3"] for f in summary["fields"].values())
                * multiplier
            )
            nfields = len(summary["fields"])
            rows.append(
                [
                    animal,
                    "ALL",
                    "CORE",
                    "GEOMETRY",
                    "ALL",
                    depth,
                    nfields,
                    "VOLUME",
                    "",
                    "",
                    vol,
                    "um3",
                    "OBSERVED" if depth == "OBSERVED_CORE" else "EXTRAPOLATED",
                ]
            )
        rows.extend(photometry(animal, "CORE", objects))
    with OUTPUT.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(COLUMNS)
        writer.writerows(rows)


if __name__ == "__main__":
    main()
