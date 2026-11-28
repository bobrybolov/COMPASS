"""Measure the largest acquired XY section of each frozen BASE NeuN object."""
from study_inputs import study_value
import argparse
import csv
import gzip
import hashlib
import io
import json
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import mean

import numpy as np
from scipy.ndimage import find_objects

from four_neun_three_z_20261128 import DEFAULT_ARCHIVE, SPACE, WEEKS, checked_bytes, sha

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "07_tables/data/four_neun_xy_sections"
TARGET = "647_soma"
FEATURES = ("max_xy_area_um2", "xy_axis_ratio")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def section_metrics(mask, source_z, pitch):
    """Use all pixels of this 3D label. Treat each XY pixel as a physical rectangle."""
    sizes = np.count_nonzero(mask, axis=(1, 2))
    peak = int(np.argmax(sizes))  # source_z is strictly ascending
    maximum = int(sizes[peak])
    y, x = np.nonzero(mask[peak])
    dy, dx = pitch[1:]
    coords = np.column_stack([y * dy, x * dx])
    centered = coords - np.mean(coords, axis=0)
    covariance = centered.T @ centered / maximum + np.diag([dy**2, dx**2]) / 12
    eigen = np.linalg.eigvalsh(covariance)
    require(eigen[0] > 0, "Singular pixel-footprint covariance")
    return dict(acquired_z=int(np.count_nonzero(sizes)), max_source_z=int(source_z[peak]),
                tied_max_z=int(np.count_nonzero(sizes == maximum)), max_xy_pixels=maximum,
                max_xy_area_um2=maximum * dy * dx, xy_axis_ratio=float(np.sqrt(eigen[1] / eigen[0]))), sizes


def read_field(args):
    archive, doc, profiles, association_sha = args
    animal, field = doc["animal"], doc["scene"]
    assoc_path = archive / "association-fields/BASE" / animal / (field + ".json")
    assoc = json.loads(checked_bytes(assoc_path, association_sha))
    require(doc["sha256"] == assoc["measurement_sha256"], f"Profile and measurement disagreement: {field}")
    bio = archive / "common/biology" / animal / (field + ".json.gz")
    if not bio.is_file():
        bio = archive / "extra-biology/BASE" / animal / (field + ".json.gz")
    data = json.loads(gzip.decompress(checked_bytes(bio, doc["sha256"])))
    grid, ch = data["grid"], data["channels"][TARGET]
    require(data["animal"] == animal and data["scene"] == field and ch["mode"] == "BASE" and ch["method"] == "G0",
            f"Incorrect biology unit {field}")
    path = archive / ("extra-units" if data["model_set"] == "EXTRA_BASE" else "common/units") / ch["unit"] / "masks.npz"
    require(assoc["mask_sha256"][1] == ch["labels"], f"Mask and biology disagreement: {field}")
    with np.load(io.BytesIO(checked_bytes(path, ch["labels"])), allow_pickle=False) as masks:
        source_z, core_z, labels = masks["source_Z"], masks["core_Z"], masks["labels3D"]
    pitch = grid["spacing_zyx_um"]
    require(grid["axes"] == "ZYX" and labels.dtype.kind in "ui" and labels.ndim == 3 and labels.shape[0] == study_value('four_neun_xy_sections.l64c108')
            and list(labels.shape[1:]) == grid["shape_yx"] and len(core_z) == study_value('four_neun_xy_sections.l65c78') and np.all(np.diff(source_z) == 1)
            and min(pitch) > 0 and list(source_z) == grid["context_source_z"] and list(core_z) == grid["core_source_z"],
            f"Unexpected mask geometry: {field}")
    czi = data["source_sha256"]
    boxes = find_objects(labels)
    rows = []
    seen = set()
    for obj in ch["objects"]:
        if not obj["core"]:
            continue
        key, lab = obj["key"], int(obj["id"])
        require(key not in seen and lab > 0 and boxes[lab - 1] is not None, f"Missing or duplicated label {key}")
        seen.add(key)
        assignment = profiles[key]
        require(czi == assignment["czi"] and obj["inner"] == (assignment["inner"] == "True")
                and obj["complete"] == (assignment["complete"] == "True"), f"Profile geometry mismatch: {key}")
        box = boxes[lab - 1]
        actual_z = source_z[box[0]]
        measured, sizes = section_metrics(labels[box] == lab, actual_z, pitch)
        z_values = actual_z[sizes > 0].tolist()
        volume = float(sizes.sum()) * float(np.prod(pitch))
        require(sorted(set(obj["z"])) == z_values and np.isclose(volume, obj["volume_um3"], atol=1e-8, rtol=1e-10),
                f"Original depth or volume not reproduced: {key}")
        rows.append(dict(week=WEEKS[animal], animal=animal, field=field, czi=czi,
                         key=key, label_id=lab, mode=assignment["mode"], component=assignment["component"] or "unassigned",
                         inner=assignment["inner"], strict=assignment["strict"], complete=assignment["complete"],
                         eligible=assignment["eligible"], reference_source=assignment["reference_source"],
                         extra=assignment["extra"], rank=assignment["rank"], pitch_x_um=pitch[2], pitch_y_um=pitch[1],
                         volume_um3=obj["volume_um3"], axis_ratio_L1_L2=obj["axis_ratio_L1_L2"],
                         axis_ratio_L2_L3=obj["axis_ratio_L2_L3"], bbox_extent=obj["bbox_extent"], **measured))
    require(set(profiles) == seen, f"Unmatched archived core anchors: {field}")
    source = dict(week=WEEKS[animal], animal=animal, field=field, czi=czi, masks_path=str(path.relative_to(archive)),
                  masks_sha256=ch["labels"], measurement_path=str(bio.relative_to(archive)), measurement_sha256=doc["sha256"],
                  association_sha256=association_sha, pitch_x_um=pitch[2], pitch_y_um=pitch[1], pitch_z_um=pitch[0],
                  core_anchors=len(rows))
    return rows, source


def by(rows, keys):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[k] for k in keys)].append(row)
    return groups


def summary(rows):
    s = dict(n=len(rows), **{name:len({r[key] for r in rows})
                             for name, key in (("fields","field"),("czi","czi"),("modes","mode"))})
    for feat in FEATURES:
        for prefix, value in zip(("q25", "median", "q75"), np.quantile([r[feat] for r in rows], [.25,.5,.75])):
            s[f"{prefix}_{feat}"] = value
    return s


def overlap_groups(rows, comparator, level, feature):
    group_keys = {"mode":["mode"], "czi":["mode","czi"], "field":["mode","czi","field"]}[level]
    parts = []
    for key, subset in by(rows, group_keys).items():
        large = [r for r in subset if r["component"] == "2"]
        control = [r for r in subset if r["component"] == comparator]
        if not large or not control:
            continue
        delta = np.subtract.outer([r[feature] for r in large], [r[feature] for r in control])
        parts.append(dict(zip(group_keys, key), n_C2=len(large), n_comparator=len(control),
                          pairs=delta.size, probability=float(np.mean((delta > 0) + .5*(delta == 0)))))
    return parts


def stratified(rows, comparator, level, feature):
    parts = overlap_groups(rows, comparator, level, feature)
    stats = dict(common_strata=len(parts), n_C2=sum(r["n_C2"] for r in parts),
                 n_comparator=sum(r["n_comparator"] for r in parts), pairs=sum(r["pairs"] for r in parts))
    if level == "field" and parts:
        # Equal fields per CZI, equal CZI per animal.
        ps = [mean(r["probability"] for r in v) for v in by(parts, ["czi"]).values()]
    elif level == "czi" and parts:
        ps = [mean(r["probability"] for r in v) for v in by(parts, ["czi"]).values()]
    else:
        ps = [r["probability"] for r in parts]  # one comparison per shared acquisition mode
    return dict(**stats, conditional_probability=mean(ps) if ps else None)


def make_summaries(rows):
    selected = [r for r in rows if r["inner"] == r["strict"] == r["complete"] == r["eligible"] == "True"]
    exact = [r for r in selected if r["acquired_z"] == study_value('four_neun_xy_sections.l149c55')]
    animals, by_mode, contrasts, loo = [], [], [], []
    for (week, animal, comp), v in sorted(by(exact, ["week","animal","component"]).items()):
        animals.append(dict(week=week,animal=animal,component=comp,**summary(v)))
    for (week, animal, mode, comp), v in sorted(by(exact, ["week","animal","mode","component"]).items()):
        by_mode.append(dict(week=week,animal=animal,mode=mode,component=comp,**summary(v)))
    for (week, animal), v in sorted(by(exact, ["week","animal"]).items()):
        for comp in ("0","1"):
            pair = [r for r in v if r["component"] in (comp,"2")]
            common_modes = {k for k,g in by(pair,["mode"]).items() if len({r["component"] for r in g})==2}
            shared = [r for r in pair if (r["mode"],) in common_modes]
            for feature in FEATURES:
                for level in ("mode","czi","field"):
                    contrasts.append(dict(week=week,animal=animal,comparator=comp,feature=feature,stratum=level,
                                          **stratified(shared,comp,level,feature)))
                for czi in sorted({r["czi"] for r in shared}):
                    other = [r for r in shared if r["czi"] != czi]
                    loo.append(dict(week=week,animal=animal,comparator=comp,feature=feature,omitted_czi=czi,
                                    **stratified(other,comp,"mode",feature)))
    return dict(animal=animals, by_mode=by_mode, contrasts=contrasts, leave_one_czi=loo)


def csv_bytes(rows):
    s = io.StringIO(newline="")
    w = csv.DictWriter(s, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return s.getvalue().encode()


def save(path, rows):
    content = csv_bytes(rows)
    if path.suffix == ".gz":
        content = gzip.compress(content, mtime=0)
    path.write_bytes(content)
    return sha(content)


def run(archive, out, jobs):
    base = archive / study_value('four_neun_xy_sections.l188c21')
    profile_receipt = json.loads((base / "receipt.json").read_bytes())
    a_file = base / "assignments.csv.gz"
    all_rows = checked_bytes(a_file, profile_receipt["artifacts"][a_file.name])
    index = defaultdict(dict)
    with gzip.open(io.BytesIO(all_rows), "rt") as f:
        for row in csv.DictReader(f):
            if row["target"] == TARGET and row["space"] == SPACE:
                group = index[row["animal"],row["field"]]
                require(row["key"] not in group, "Duplicate profile row")
                group[row["key"]] = row
    card = base / f"{TARGET}-{SPACE}.json"
    reference = json.loads(checked_bytes(card,profile_receipt["artifacts"][card.name]))
    association = archive / study_value('four_neun_xy_sections.l201c28')
    proofs = json.loads(association.read_bytes())["masks_and_measurements"]
    tasks = [(archive, d,index[d["animal"],d["scene"]],proofs[d["animal"]+"/"+d["scene"]+".json"])
             for d in profile_receipt["field_files"]]
    require(len(tasks) == len(proofs) == len({(x[1]["animal"],x[1]["scene"]) for x in tasks}) == study_value('four_neun_xy_sections.l205c97'), "Roster mismatch")
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(read_field, tasks, chunksize=6))
    rows = [row for items, _ in results for row in items]
    proof_rows = [r for _, r in results]
    allkeys = {r["key"] for r in rows}
    require(len(allkeys) == len(rows) and set(reference["fit"]) <= allkeys, "Missing training object keys")
    out.mkdir(parents=True, exist_ok=True)
    outputs = {"objects.csv.gz":save(out/"objects.csv.gz", rows),
               "fields.csv":save(out/"fields.csv", proof_rows)}
    for name, records in make_summaries(rows).items():
        outputs[name+".csv"] = save(out/(name+".csv"), records)
    receipt = dict(operator_sha256=sha(Path(__file__).read_bytes()), archive=str(archive), branch=study_value('four_neun_xy_sections.l217c98'),
                   selection="NeuN frozen joint eligible, strict, complete, inner; exactly four occupied acquired planes",
                   max_plane="Largest labelled XY area over all 13 context planes; lowest source Z on ties; all labelled pixels",
                   xy_ratio="Square root of eigenvalue ratio for uniform union of physical pixel rectangles; within-pixel diagonal pitch^2/12; singleton has ratio max(pitch)/min(pitch)",
                   contrasts="Probability C2 exceeds comparator, ties half. Equal weights across shared modes. CZI/field sensitivity limited to common modes and CZI/fields, equal weights by CZI and by fields inside CZI. Leave-one-CZI reselects shared modes.",
                   fields=len(tasks),objects=len(rows), fit_keys_verified=len(reference["fit"]),
                   inputs={str(p.relative_to(archive)):sha(p.read_bytes()) for p in
                           (a_file, base/"receipt.json", card, association)},outputs=outputs)
    (out/"receipt.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive",type=Path,default=DEFAULT_ARCHIVE)
    parser.add_argument("--output",type=Path,default=OUT)
    parser.add_argument("--jobs",type=int,default=4)
    args=parser.parse_args()
    run(args.archive,args.output,args.jobs)
