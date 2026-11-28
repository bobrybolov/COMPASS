"""Trace all archived TH reference soma IDs across BASE/LOCAL on the 16 W/G0 CHECK fields."""
from study_inputs import study_value

import argparse
import csv
from collections import Counter, defaultdict
import hashlib
import io
import tarfile
from functools import lru_cache
import json
from pathlib import Path
from statistics import median

import tifffile
import numpy as np
from scipy.optimize import linear_sum_assignment


ROOT = Path(__file__).resolve().parents[1]
RETURNED = Path(
    study_value('four_th_check_transitions.l21c4')
)
LATE = Path(
    study_value('four_th_check_transitions.l24c4')
)
OUTPUT = ROOT / "07_tables/data/four_th_check_transitions"
CHANNEL = "488_soma"
WEEKS = {study_value('four_th_check_transitions.l28c9'): 1, study_value('four_th_check_transitions.l28c22'): 4, study_value('four_th_check_transitions.l28c35'): 6, study_value('four_th_check_transitions.l28c50'): 8}
TRANSITIONS = ("both", "base_only", "local_only", "neither")
GEOMETRY = ("no_edge", "one_to_one", "split", "merge", "complex")


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_bytes())


def verified(path, expected):
    actual = sha(path)
    check(actual == expected, f"Checksum mismatch for {path}")
    return actual


@lru_cache(maxsize=2)
def archive_gt_files(archive_name):
    # Read each compressed archive once for all four scenes from the mouse.
    index = read_json(OUTPUT / "native_references.json")
    wanted = {
        str(Path(r["member"]).parent / name)
        for r in index.values()
        if r["archive"] == archive_name
        for name in ("GT_manifest.json", "labels.ome.tif", "valid_support.ome.tif")
    }
    files = {}
    with tarfile.open(archive_name, mode="r|*") as archive:
        for member in archive:
            name = member.name.removeprefix("./")
            if name in wanted:
                check(
                    name not in files and member.isfile(),
                    "Duplicate or invalid archive member",
                )
                files[name] = archive.extractfile(member).read()
                if files.keys() == wanted:
                    break
    check(files.keys() == wanted, "Incomplete reference archive")
    return files


def native_gt(case, truth_dir):
    name = case["case"]
    ref = read_json(OUTPUT / "native_references.json")[name]
    manifest_name = ref["member"]
    base = Path(manifest_name).parent
    cache = truth_dir / name
    if (cache / "GT_manifest.json").is_file():

        def read(name):
            return (cache / name).read_bytes()
    else:
        files = archive_gt_files(ref["archive"])

        def read(name):
            return files[str(base / name)]

    raw_manifest = read("GT_manifest.json")
    check(
        hashlib.sha256(raw_manifest).hexdigest() == ref["manifest_sha256"],
        "Incorrect frozen reference manifest",
    )
    manifest = json.loads(raw_manifest)
    lineage = manifest["lineage"]
    check(
        manifest["id"] == base.name
        and lineage["target"] == CHANNEL
        and lineage["scene_key"] == case["scene"]
        and lineage["source_sha256"] == case["CZI_SHA256"]
        and lineage["source_z"] == case["core_z"]
        and lineage["spacing_zyx_um"] == case["spacing"]
        and manifest["unknown_pixels"] == 0,
        "Unpaired native reference",
    )
    matrices = []
    for file in ("labels.ome.tif", "valid_support.ome.tif"):
        data = read(file)
        check(
            hashlib.sha256(data).hexdigest() == manifest["files"][file],
            "Reference TIFF checksum mismatch",
        )
        matrices.append(tifffile.imread(io.BytesIO(data)))
    proof = dict(
        truth_path=ref["archive"],
        truth_member=manifest_name,
        truth_manifest_sha256=ref["manifest_sha256"],
        truth_sha256=manifest["files"]["labels.ome.tif"],
        support_sha256=manifest["files"]["valid_support.ome.tif"],
        truth_source="native_frozen_reference_archive_verified_with_CHECK_geometry",
    )
    return matrices[0], matrices[1], proof


def load_gt(case, truth_dir):
    """A legacy source or the exact nine-plane GT/support extracted from the approved CHECK arrays."""
    name = case["case"]
    full = truth_dir / name / "arrays.npz"
    late = LATE / (name + ".npz")
    if full.is_file():
        source = full
        checksum = verified(source, case["arrays_sha256"])
        gt_name, support_name = "GT_" + CHANNEL, "SUPPORT_" + CHANNEL
        origin = "full_check_arrays"
    elif isinstance(case["GT_source_sha256"], str) and late.is_file():
        source = late
        checksum = verified(source, case["GT_source_sha256"])
        gt_name, support_name = CHANNEL, "valid_" + CHANNEL
        origin = "original_gt_source"
    else:
        gt, support, proof = native_gt(case, truth_dir)
        source = None
    if source is not None:
        with np.load(source, allow_pickle=False) as payload:
            gt, support = payload[gt_name], payload[support_name]
        proof = dict(truth_path=str(source), truth_sha256=checksum, truth_source=origin)
    check(
        gt.ndim == 3
        and gt.dtype.kind in "ui"
        and gt.shape[0] == study_value('four_th_check_transitions.l159c27')
        and support.shape == gt.shape
        and np.all(support == 1),
        "Unexpected GT grid or support",
    )
    return gt, proof


def contingency(truth, prediction):
    """Return original positive IDs, volumes and exact pairwise voxel intersections."""
    gids, gvol = np.unique(truth, return_counts=True)
    pids, pvol = np.unique(prediction, return_counts=True)
    gids, gvol = gids[gids != 0], gvol[gids != 0]
    pids, pvol = pids[pids != 0], pvol[pids != 0]
    positive = (truth != 0) & (prediction != 0)
    enc = np.searchsorted(gids, truth[positive]) * len(pids) + np.searchsorted(
        pids, prediction[positive]
    )
    overlap = np.bincount(enc.astype(np.intp), minlength=len(gids) * len(pids)).reshape(
        len(gids), len(pids)
    )
    return gids, pids, gvol, pvol, overlap


def score_model(folder, commit, case, row, gt):
    unit = folder / "units" / row["unit_key"]
    result_sha = verified(unit / "result.json", commit["sha256"])
    res = read_json(unit / "result.json")
    ctx = res["input"]
    check(
        res["key"] == row["unit_key"]
        and res["case"] == case["case"]
        and res["scene_id"] == case["scene"]
        and res["biological_unit_id"] == case["animal"]
        and res["logical"]
        == {k: row[k] for k in ("animal", "case", "input", "model", "target")},
        "Wrong prediction unit",
    )
    check(
        res["assembly"]["method"] == "G0"
        and res["reference_status"] == "ARCHIVAL_MODEL_ASSISTED_NOT_INDEPENDENT_V03"
        and res["CHECK_used_for_selection"] is False,
        "Wrong assembly or reference",
    )
    check(
        ctx["arrays_sha256"] == case["arrays_sha256"]
        and ctx["GT_sha256"] == case["GT_source_sha256"]
        and ctx["CZI_SHA256"] == case["CZI_SHA256"]
        and ctx["weights_sha256"] == row["weights_sha256"],
        "Identity mismatch",
    )
    check(commit["masks_sha256"] == res["masks_sha256"], "Conflicting mask checksums")
    masks = unit / "masks.npz"
    verified(masks, res["masks_sha256"])
    with np.load(masks, allow_pickle=False) as payload:
        z = list(map(int, payload["source_Z"]))
        check(
            z == case["source_z"] and payload["core_Z"].tolist() == case["core_z"],
            "Source plane mismatch",
        )
        pred = payload["labels3D"][[z.index(k) for k in case["core_z"]]]
    metric = res["metric_3d"]
    check(
        gt.shape == pred.shape == tuple(metric["shape_zyx"])
        and list(metric["spacing_zyx_um"]) == list(case["spacing"])
        and metric["support_voxels"] == gt.size,
        "Different core geometry",
    )
    gids, pids, gv, pv, overlap = contingency(gt, pred)
    check(
        (len(gids), len(pids)) == (metric["N_GT"], metric["N_pred"]),
        "Instance count mismatch",
    )
    roi = res["P10"]
    g10, p10 = set(roi["GT"]["IDs"]), set(roi["prediction"]["IDs"])
    check(
        g10 <= set(gids)
        and p10 <= set(pids)
        and (len(g10), len(p10)) == (int(row["N_GT"]), int(row["N_pred"])),
        "P10/object IDs mismatch",
    )
    union = gv[:, None] + pv - overlap
    iou = overlap / union
    topology = metric["topology"]
    graph = study_value('four_th_check_transitions.l243c12') * overlap >= np.minimum(gv[:, None], pv)
    edge_rows = {
        (int(gids[i]), int(pids[j]), int(gv[i]), int(pv[j]), int(overlap[i, j]))
        for i, j in zip(*np.where(graph))
    }
    saved_edges = {
        (
            e["GT_id"],
            e["prediction_id"],
            e["GT_voxels"],
            e["prediction_voxels"],
            e["intersection_voxels"],
        )
        for e in topology["edges"]
    }
    check(
        topology["edge_threshold"] == 0.2 and edge_rows == saved_edges,
        "Topology disagreement",
    )
    check(
        np.sum(graph.sum(1) > 1) == topology["N_split_GT"]
        and np.sum(graph.sum(0) > 1) == topology["N_merge_pred"],
        "Topology degree mismatch",
    )
    eligible = iou >= 0.50
    weights = eligible * (min(iou.shape) + 1) + np.where(eligible, iou, 0.0)
    g, p = linear_sum_assignment(weights, maximize=True)
    matches = {
        int(gids[i]): (int(pids[j]), float(iou[i, j]))
        for i, j in zip(g, p)
        if eligible[i, j]
    }
    ap = metric["metrics"]["AP50"]
    recorded = {m["GT_id"]: (m["prediction_id"], m["IoU"]) for m in ap["matches"]}
    check(
        matches == recorded
        and (len(matches), len(gids) - len(matches), len(pids) - len(matches))
        == (int(row["3D_AP50_TP"]), int(row["3D_AP50_FN"]), int(row["3D_AP50_FP"])),
        "AP50 disagreement",
    )
    rows = {}
    pred_degree = graph.sum(axis=0)
    for i, gt_id in enumerate(gids):
        g = int(gt_id)
        neighbours = np.flatnonzero(graph[i])
        shared = any(pred_degree[j] > 1 for j in neighbours)
        split = len(neighbours) > 1
        shape = (
            "no_edge"
            if not len(neighbours)
            else {
                (False, False): "one_to_one",
                (True, False): "split",
                (False, True): "merge",
                (True, True): "complex",
            }[split, shared]
        )
        contacts = np.flatnonzero(overlap[i] > 0)
        j = int(np.argmax(iou[i])) if len(contacts) else None
        rows[g] = dict(
            matched=int(g in matches),
            matched_pred_id=matches.get(g, ("", ""))[0],
            matched_iou=matches.get(g, ("", ""))[1],
            graph_geometry=shape,
            positive_contacts=len(contacts),
            edge_count=len(neighbours),
            iou50_candidates=int(eligible[i].sum()),
            best_iou=float(iou[i, j]) if j is not None else 0.0,
            best_pred_id=int(pids[j]) if j is not None else "",
            best_gt_coverage=float(overlap[i, j] / gv[i]) if j is not None else 0.0,
            best_prediction_purity=float(overlap[i, j] / pv[j])
            if j is not None
            else "",
            best_pred_voxels=int(pv[j]) if j is not None else "",
            intersection_with_any_pred_fraction=float(overlap[i].sum() / gv[i]),
            edge_prediction_ids="|".join(str(int(pids[k])) for k in neighbours),
        )
    voxel_volume = float(np.prod(case["spacing"]))
    metadata = dict(
        key=row["unit_key"],
        result_sha256=result_sha,
        mask_sha256=res["masks_sha256"],
        weights_sha256=row["weights_sha256"],
        gt_ids=g10,
        pred_p10=len(p10),
        n_pred=len(pids),
        gt_voxels=dict(zip(map(int, gids), map(int, gv))),
        recipe=res["assembly"]["recipe_sha256"],
        voxel_um3=voxel_volume,
        normalized_input=ctx["normalization"],
        p10_volume_um3=roi["V_um3"],
    )
    return rows, metadata


def pull_case(folder, case, rows, commits, truth_dir):
    gt, proof = load_gt(case, truth_dir)
    scored = {}
    metadata = {}
    header = dict(
        animal=case["animal"],
        week=WEEKS[case["animal"]],
        case=case["case"],
        scene=case["scene"],
        czi_sha256=case["CZI_SHA256"],
    )
    for branch in ("base", "local"):
        row = rows[case["case"], branch]
        scored[branch], metadata[branch] = score_model(
            folder, commits[row["unit_key"]], case, row, gt
        )
    base, local = metadata["base"], metadata["local"]
    for same in ("gt_ids", "p10_volume_um3", "gt_voxels", "normalized_input", "recipe"):
        check(base[same] == local[same], "Unpaired core/inputs/recipe")
    check(
        scored["base"].keys() == scored["local"].keys(), "Unpaired GT object identity"
    )
    planes = defaultdict(list)
    for zi, z in enumerate(case["core_z"]):
        for gid in np.unique(gt[zi]):
            if gid:
                planes[int(gid)].append(z)
    objects = []
    for g in sorted(scored["base"]):
        base_found = scored["base"][g]["matched"]
        local_found = scored["local"][g]["matched"]
        transition = {
            (1, 1): "both",
            (1, 0): "base_only",
            (0, 1): "local_only",
            (0, 0): "neither",
        }[base_found, local_found]
        obj = dict(
            **header,
            gt_id=g,
            transition=transition,
            p10=int(g in base["gt_ids"]),
            gt_voxels=base["gt_voxels"][g],
            gt_volume_um3=base["gt_voxels"][g] * base["voxel_um3"],
            gt_source_z="|".join(map(str, planes[g])),
            gt_occupied_z=len(planes[g]),
            touches_z_bound=int(
                planes[g][0] == case["core_z"][0] or planes[g][-1] == case["core_z"][-1]
            ),
        )
        for branch in ("base", "local"):
            obj.update(
                {branch + "_" + key: value for key, value in scored[branch][g].items()}
            )
        objects.append(obj)
    counts = Counter(o["transition"] for o in objects)
    field = dict(
        **header,
        fields=1,
        n_gt=len(objects),
        **{k: counts[k] for k in TRANSITIONS},
        p10_n_gt=len(base["gt_ids"]),
    )
    for branch, meta in metadata.items():
        matched = sum(o[branch + "_matched"] for o in objects)
        field.update(
            {
                branch + "_n_pred": meta["n_pred"],
                branch + "_tp": matched,
                branch + "_fn": len(objects) - matched,
                branch + "_fp": meta["n_pred"] - matched,
                branch + "_net_count_error": meta["n_pred"] - len(objects),
                branch + "_p10_n_pred": meta["pred_p10"],
                branch + "_p10_net_count_error": meta["pred_p10"] - field["p10_n_gt"],
            }
        )
        proof.update(
            {
                branch + "_" + k: meta[k]
                for k in ("key", "result_sha256", "mask_sha256", "weights_sha256")
            }
        )
    return (
        field,
        objects,
        dict(
            **header,
            **proof,
            gt_source_sha256=case["GT_source_sha256"],
            full_arrays_sha256=case["arrays_sha256"],
        ),
    )


def reasons(records, animal):
    counts = []
    for model in ("base", "local"):
        for transition in ("all", *TRANSITIONS):
            subset = [
                o
                for o in records
                if (transition == "all" or o["transition"] == transition)
                and o[model + "_matched"] == 0
            ]
            counter = Counter(o[model + "_graph_geometry"] for o in subset)
            zero = sum(o[model + "_positive_contacts"] == 0 for o in subset)
            n = len(subset)
            row = dict(
                animal=animal,
                week=WEEKS[animal],
                model=model.upper(),
                transition=transition,
                n_unmatched=n,
                **{k: counter[k] for k in GEOMETRY},
                zero_voxel_overlap=zero,
                weak_overlap_only=counter["no_edge"] - zero,
                any_eligible_iou50=sum(
                    o[model + "_iou50_candidates"] > 0 for o in subset
                ),
            )
            check(
                sum(counter.values()) == n and 0 <= zero <= counter["no_edge"],
                "Reasons did not partition misses",
            )
            counts.append(row)
    return counts


def emit(path, rows):
    with path.open("w", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def aggregate_objects(all_objects, by_field):
    animals = []
    reason = []
    sizes = []
    for animal, week in WEEKS.items():
        fields = [f for f in by_field if f["animal"] == animal]
        objects = [o for o in all_objects if o["animal"] == animal]
        additive = [
            k
            for k in fields[0]
            if k not in ("animal", "week", "case", "scene", "czi_sha256")
        ]
        animals.append(
            dict(
                animal=animal,
                week=week,
                **{k: sum(f[k] for f in fields) for k in additive},
            )
        )
        never_matched = [o for o in objects if o["transition"] == "neither"]
        animals[-1]["neither_no_voxel_overlap_either_model"] = sum(
            o["base_positive_contacts"] == 0 and o["local_positive_contacts"] == 0
            for o in never_matched
        )
        reason.extend(reasons(objects, animal))
        for transition in TRANSITIONS:
            selected = [o for o in objects if o["transition"] == transition]
            sizes.append(
                dict(
                    animal=animal,
                    week=week,
                    transition=transition,
                    n_gt=len(selected),
                    median_gt_volume_um3=median(o["gt_volume_um3"] for o in selected)
                    if selected
                    else "",
                    median_occupied_planes=median(o["gt_occupied_z"] for o in selected)
                    if selected
                    else "",
                    touches_z_bound=sum(o["touches_z_bound"] for o in selected),
                )
            )
    return animals, reason, sizes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--returned", type=Path, default=RETURNED)
    parser.add_argument(
        "--truth-dir", type=Path, help="Folder containing original <case>/arrays.npz"
    )
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    folder = args.returned / "check"
    truth_dir = args.truth_dir or folder / "inputs"
    commits_file = folder / "report-commit.json"
    commit = read_json(commits_file)
    for name in ("fields.csv", "report.json"):
        verified(folder / name, commit["files"][name])
    final_integrity = read_json(folder / "final-integrity.json")
    verified(commits_file, final_integrity["final_commit_sha256"])
    check(final_integrity["full576_verified"] is True, "Not the final CHECK archive")
    report = read_json(folder / "report.json")
    commits = {Path(entry["path"]).parent.name: entry for entry in report["commits"]}
    ready = read_json(folder / "ready.json")
    inputs_path = folder / "inputs.json"
    verified(inputs_path, ready["sha256"])
    inputs = read_json(inputs_path)
    check(
        inputs["CHECK_used_for_selection"] is False and ready["fields"] == study_value('four_th_check_transitions.l497c75'),
        "CHECK roster incomplete",
    )
    with (folder / "fields.csv").open() as fp:
        fields = list(csv.DictReader(fp))
    rows = {}
    for row in fields:
        if (
            row["input"] != "W"
            or row["target"] != CHANNEL
            or row["model"] not in ("BASE", "LOCAL_" + row["animal"])
        ):
            continue
        branch = "base" if row["model"] == "BASE" else "local"
        key = row["case"], branch
        check(
            key not in rows and row["state"] == "COMPLETE",
            "Duplicate or non-complete case",
        )
        rows[key] = row
    cases = sorted(inputs["cases"], key=lambda c: (WEEKS[c["animal"]], c["case"]))
    check(
        len(rows) == study_value('four_th_check_transitions.l519c21')
        and len({c["case"] for c in cases}) == study_value('four_th_check_transitions.l520c47')
        and Counter(c["animal"] for c in cases) == {a: study_value('four_th_check_transitions.l521c55') for a in WEEKS},
        "Incomplete field pairs",
    )
    all_objects = []
    by_field = []
    sources = []
    for case in cases:
        field, objects, source = pull_case(folder, case, rows, commits, truth_dir)
        all_objects.extend(objects)
        by_field.append(field)
        sources.append(source)
    animals, reason, sizes = aggregate_objects(all_objects, by_field)
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    tables = {
        "gt_objects.csv": all_objects,
        "field.csv": by_field,
        "animal.csv": animals,
        "reasons.csv": reason,
        "gt_size.csv": sizes,
    }
    for name, data in tables.items():
        emit(output / name, data)
    receipt = dict(
        analysis="COMPASS 0.54.5rc3 CHECK W/G0, LOCAL is the animal's own adapted model",
        scope="Archived nine-plane 3D GT in full observed support; four disjoint ID sets at IoU >= 0.50; local degrees at intersection/min(volume) >= 0.20",
        matching="Maximum cardinality then maximum summed IoU; pairs and all threshold edges reproduced from voxels exactly",
        denominators="Four independent mice. P10 N_pred and N_GT use the common guard separately and are not AP50 instance counts.",
        source_units=sources,
        inputs={
            n: sha(folder / n)
            for n in (
                "inputs.json",
                "ready.json",
                "report-commit.json",
                "fields.csv",
                "report.json",
            )
        },
        native_reference_index_sha256=sha(OUTPUT / "native_references.json"),
        operator_sha256=sha(Path(__file__)),
        outputs={n: sha(output / n) for n in tables},
    )
    (output / "receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
