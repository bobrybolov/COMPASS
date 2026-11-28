"""Relate frozen BASE NeuN profiles at three acquired Z to archived geometric TH partners."""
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
from statistics import mean, median

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARCHIVE = Path(study_value('four_neun_three_z_20261128.l16c23'))
OUT = ROOT / "07_tables/data/four_neun_three_z_20261128"
WEEKS = {study_value('four_neun_three_z_20261128.l18c9'): 1, study_value('four_neun_three_z_20261128.l18c22'): 4, study_value('four_neun_three_z_20261128.l18c35'): 6, study_value('four_neun_three_z_20261128.l18c50'): 8}
CHANNELS = ("488_soma", "647_soma")
STATES = ("qualified", "weak", "ambiguous", "zero")
SPACE = "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def checked_bytes(path, digest):
    data = path.read_bytes()
    if sha(data) != digest:
        raise ValueError(f"Checksum mismatch: {path}")
    return data


def keep_anchor(obj):
    return (obj["core"] and obj["complete"] and obj["inner"]
            and "TRUE" not in obj["rules"].values())


def label_sizes(label):
    ids, counts = np.unique(label[label > 0], return_counts=True)
    # Background never enters a numerator or a partner competition.
    return np.r_[0, ids].astype(np.int64), np.r_[0, counts]


def iou_matrix(neun, th):
    if neun.shape != th.shape or neun.ndim != 3 or neun.shape[0] != study_value('four_neun_three_z_20261128.l47c68'):
        raise ValueError("Registered 13-plane arrays required")
    nid, ncounts = label_sizes(neun)
    tid, tcounts = label_sizes(th)
    hits = (neun > 0) & (th > 0)
    bins = np.searchsorted(nid, neun[hits]) * len(tid) + np.searchsorted(tid, th[hits])
    overlap = np.bincount(bins, minlength=len(nid) * len(tid)).reshape(len(nid), len(tid))
    union = ncounts[:, None] + tcounts[None, :] - overlap
    return nid, tid, np.divide(overlap, union, out=np.zeros_like(union, dtype=float), where=union > 0)


def runner_up(v):
    return np.partition(v, -2)[-2] if len(v) > 1 else 0.


def partner(i, iou, tid):
    v = iou[i]
    j = int(v.argmax())
    best = v[j]
    if best == 0:
        return "zero", None, best
    if best < .30:
        return "weak", None, best
    reverse = iou[:, j]
    if reverse.argmax() != i or best - max(runner_up(v), runner_up(reverse)) < .10:
        return "ambiguous", None, best
    return "qualified", int(tid[j]), best


def read_task(task):
    run, animal, field, units, assoc_sha, bio_sha, profiles = task
    assoc_path = run / "association-fields/BASE" / animal / (field + ".json")
    archived = json.loads(checked_bytes(assoc_path, assoc_sha))
    base = "common/biology" if units else "extra-biology/BASE"
    biological_path = run / base / animal / (field + ".json.gz")
    if archived["measurement_sha256"] != bio_sha:
        raise ValueError(f"Association and profile inputs disagree at {field}")
    measured = json.loads(gzip.decompress(checked_bytes(biological_path, bio_sha)))
    assert (measured["animal"], measured["scene"]) == (animal, field)
    czi = measured["source_sha256"]
    expected_z = measured["grid"]["context_source_z"]
    maps = []
    for i, target in enumerate(CHANNELS):
        unit = (run / "common/units" / units[target] if units else
                run / "extra-units/BASE" / field / target)
        with np.load(io.BytesIO(checked_bytes(unit / "masks.npz", archived["mask_sha256"][i])),
                     allow_pickle=False) as masks:
            assert list(masks["source_Z"]) == expected_z
            maps.append(masks["labels3D"])
    th, neun = maps
    nid, tid, iou = iou_matrix(neun, th)
    anchor_rows = [o for o in measured["channels"][CHANNELS[1]]["objects"] if keep_anchor(o)]
    assert len(anchor_rows) == len({o["key"] for o in anchor_rows})
    assert len(anchor_rows) == len({o["id"] for o in anchor_rows})
    states = Counter()
    matched = set()
    object_rows = []
    three_z_coverage = Counter()
    for o in anchor_rows:
        i = np.searchsorted(nid, o["id"])
        assert nid[i] == o["id"]
        state, th_id, best = partner(i, iou, tid)
        states[state] += 1
        profile = profiles.get(o["key"])
        if profile is None:
            continue
        assert profile["czi"] == czi
        matched.add(o["key"])
        if len(set(o["z"])) != 3:
            continue
        component = profile["component"]
        three_z_coverage[component or "unassigned"] += 1
        if component not in ("0", "1"):
            continue
        assert np.count_nonzero((neun == o["id"]).any(axis=(1, 2))) == 3
        object_rows.append(dict(animal=animal, weeks=WEEKS[animal], czi=czi, field=field,
                                object_key=o["key"], neun_label=o["id"], component=component,
                                volume_um3=o["volume_um3"], percentile=profile["rank"],
                                state=state, th_label=th_id, best_iou=best))
    assert matched == set(profiles)
    archived_counts = {r["state"]: (r["n"], r["denominator"]) for r in archived["rows"]
                       if (r["measure"], r["zone"], r["stage"]) ==
                       ("NeuN_to_TH", "inner", "strict_anchors_all_partners")}
    assert archived_counts == {s: (states[s], len(anchor_rows)) for s in STATES}
    included = three_z_coverage["0"] > 0 and three_z_coverage["1"] > 0
    audit = dict(animal=animal, weeks=WEEKS[animal], czi=czi, field=field,
                 n_anchor=len(anchor_rows), **{s: states[s] for s in STATES},
                 eligible_profiles=len(matched), eligible_exact_3z=sum(three_z_coverage.values()),
                 exact_3z_C0=three_z_coverage["0"], exact_3z_C1=three_z_coverage["1"],
                 exact_3z_C2=three_z_coverage["2"], exact_3z_unassigned=three_z_coverage["unassigned"],
                 mixed_field=int(included), archive_four_states_match=True,
                 association_sha256=assoc_sha, measurement_sha256=bio_sha,
                 th_mask_sha256=archived["mask_sha256"][0], neun_mask_sha256=archived["mask_sha256"][1])
    return audit, object_rows if included else []


def inputs(run):
    profiles_dir = run / study_value('four_neun_three_z_20261128.l144c25')
    prof_receipt = json.loads((profiles_dir / "receipt.json").read_bytes())
    source = profiles_dir / "assignments.csv.gz"
    data = checked_bytes(source, prof_receipt["artifacts"][source.name])
    index = defaultdict(dict)
    for row in csv.DictReader(io.StringIO(gzip.decompress(data).decode())):
        if row["target"] == CHANNELS[1] and row["space"] == SPACE and row["eligible"] == "True":
            if all(row[k] == "True" for k in ("inner", "complete", "strict")):
                group = index[(row["animal"], row["field"])]
                assert row["key"] not in group
                group[row["key"]] = row
    plan = run / "common/plan.json"
    units = defaultdict(dict)
    for row in json.loads(plan.read_bytes())["roster"]:
        units[(row["animal"], row["scene"])][row["target"]] = row["key"]
    selection = run / study_value('four_neun_three_z_20261128.l159c22')
    proofs = json.loads(selection.read_bytes())["masks_and_measurements"]
    tasks = []
    for row in prof_receipt["field_files"]:
        animal, field = row["animal"], row["scene"]
        tasks.append((run, animal, field, units.get((animal, field)),
                      proofs[f"{animal}/{field}.json"], row["sha256"], index[(animal, field)]))
    assert len(tasks) == len(proofs) == len({(t[1], t[2]) for t in tasks}) == study_value('four_neun_three_z_20261128.l166c78')
    provenance = {str(p.relative_to(run)): sha(p.read_bytes()) for p in
                  (source, profiles_dir / "receipt.json", plan, selection, run / "association_four.py")}
    return tasks, provenance


def rowset(objects):
    result = {}
    for component in ("0", "1"):
        subset = [o for o in objects if o["component"] == component]
        suffix = f"_C{component}"
        counts = Counter(o["state"] for o in subset)
        result["N" + suffix] = len(subset)
        for state in STATES:
            result[state + suffix] = counts[state]
        result["pooled_fraction" + suffix] = counts["qualified"] / len(subset)
        result["median_volume_um3" + suffix] = median(o["volume_um3"] for o in subset)
    return result


def balanced(children, key_prefix):
    a, b = [mean(r[key_prefix + f"_C{i}"] for r in children) for i in (0, 1)]
    return dict(balanced_fraction_C0=a, balanced_fraction_C1=b, delta_C1_minus_C0_pp=100*(b-a))


def size_sensitivity(by_field, primary_fields):
    """Within-field cross-profile pairs with at most a 25% ratio of soma volumes."""
    primary = {(r["animal"], r["czi"], r["field"]): r for r in primary_fields}
    fields, czi_rows, animal_rows = [], [], []
    for (animal, czi, field), objects in sorted(by_field.items()):
        groups = [[o for o in objects if o["component"] == str(k)] for k in (0, 1)]
        paired_keys = [set(), set()]
        differences = []
        for dim in groups[0]:
            for bright in groups[1]:
                volumes = (dim["volume_um3"], bright["volume_um3"])
                if min(volumes) <= 0:
                    raise ValueError("Expected positive physical volume")
                if max(volumes) > 1.25 * min(volumes):
                    continue
                paired_keys[0].add(dim["object_key"])
                paired_keys[1].add(bright["object_key"])
                differences.append(int(bright["state"] == "qualified") -
                                   int(dim["state"] == "qualified"))
        if differences:
            fields.append(dict(animal=animal, weeks=WEEKS[animal], czi=czi, field=field,
                               pairs=len(differences), paired_C0=len(paired_keys[0]), paired_C1=len(paired_keys[1]),
                               size_matched_delta_pp=100 * mean(differences),
                               unrestricted_delta_same_fields_pp=primary[(animal, czi, field)]["delta_C1_minus_C0_pp"]))
    for animal, week in WEEKS.items():
        subset = [r for r in fields if r["animal"] == animal]
        for czi in sorted({r["czi"] for r in subset}):
            ff = [r for r in subset if r["czi"] == czi]
            czi_rows.append(dict(animal=animal, czi=czi,
                                 size_matched_delta_pp=mean(r["size_matched_delta_pp"] for r in ff),
                                 unrestricted_delta_same_fields_pp=mean(r["unrestricted_delta_same_fields_pp"] for r in ff)))
        cc = [r for r in czi_rows if r["animal"] == animal]
        animal_rows.append(dict(animal=animal, weeks=week, fields=len(subset), czi=len(cc),
                                pairs=sum(r["pairs"] for r in subset),
                                paired_C0=sum(r["paired_C0"] for r in subset),
                                paired_C1=sum(r["paired_C1"] for r in subset),
                                size_matched_delta_pp=mean(r["size_matched_delta_pp"] for r in cc),
                                unrestricted_delta_same_fields_pp=mean(r["unrestricted_delta_same_fields_pp"] for r in cc)))
    return {"size_sensitivity": animal_rows, "size_sensitivity_field": fields}


def aggregate(objects, audit):
    by_field = defaultdict(list)
    by_czi = defaultdict(list)
    by_animal = defaultdict(list)
    for o in objects:
        k = (o["animal"], o["czi"], o["field"])
        by_field[k].append(o)
        by_czi[k[:2]].append(o)
        by_animal[k[0]].append(o)
    fields, czis, animals, loo = [], [], [], []
    for (animal, czi, f), oo in sorted(by_field.items()):
        counts = rowset(oo)
        fields.append(dict(animal=animal, weeks=WEEKS[animal], czi=czi, field=f,
                           **counts, **balanced([counts], "pooled_fraction")))
    for (animal, czi), oo in sorted(by_czi.items()):
        ff = [r for r in fields if (r["animal"], r["czi"]) == (animal, czi)]
        czis.append(dict(animal=animal, weeks=WEEKS[animal], czi=czi, fields=len(ff),
                         **rowset(oo), **balanced(ff, "balanced_fraction")))
    for animal, week in WEEKS.items():
        cc = [r for r in czis if r["animal"] == animal]
        for excluded in cc:
            left = [r for r in cc if r["czi"] != excluded["czi"]]
            loo.append(dict(animal=animal, weeks=week, excluded_czi=excluded["czi"],
                            **balanced(left, "balanced_fraction")))
        aa = [r for r in audit if r["animal"] == animal]
        ff = [r for r in fields if r["animal"] == animal]
        estimates = [r["delta_C1_minus_C0_pp"] for r in loo if r["animal"] == animal]
        animals.append(dict(animal=animal, weeks=week, fields=len(ff), czi=len(cc),
                            **rowset(by_animal[animal]), **balanced(cc, "balanced_fraction"),
                            loo_min_pp=min(estimates), loo_max_pp=max(estimates),
                            fields_with_neither_profile_qualified=sum(
                                r["qualified_C0"] == r["qualified_C1"] == 0 for r in ff),
                            eligible_exact_3z_all_fields=sum(r["eligible_exact_3z"] for r in aa),
                            unassigned_exact_3z_all_fields=sum(r["exact_3z_unassigned"] for r in aa)))
    return {"field": fields, "czi": czis, "animal": animals, "leave_one_czi": loo,
            **size_sensitivity(by_field, fields)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    tasks, provenance = inputs(args.archive)
    with ProcessPoolExecutor(args.workers) as pool:
        results = list(pool.map(read_task, tasks, chunksize=2))
    audit = [x for x, _ in results]
    objects = [o for _, rows in results for o in rows]
    tables = {"source_fields": audit, "matched_field_objects": objects, **aggregate(objects, audit)}

    expected = [(study_value('four_neun_three_z_20261128.l283c17'), study_value('four_neun_three_z_20261128.l283c21'), study_value('four_neun_three_z_20261128.l283c25'), study_value('four_neun_three_z_20261128.l283c29')), (study_value('four_neun_three_z_20261128.l283c35'), study_value('four_neun_three_z_20261128.l283c39'), study_value('four_neun_three_z_20261128.l283c42'), study_value('four_neun_three_z_20261128.l283c46')), (study_value('four_neun_three_z_20261128.l283c52'), study_value('four_neun_three_z_20261128.l283c56'), study_value('four_neun_three_z_20261128.l283c60'), study_value('four_neun_three_z_20261128.l283c65')), (study_value('four_neun_three_z_20261128.l283c71'), study_value('four_neun_three_z_20261128.l283c75'), study_value('four_neun_three_z_20261128.l283c79'), study_value('four_neun_three_z_20261128.l283c83'))]
    actual = [tuple(r[k] for k in ("fields", "czi", "N_C0", "N_C1")) for r in tables["animal"]]
    assert expected == actual
    args.out.mkdir(exist_ok=True, parents=True)
    digests = {}
    for name, rows in tables.items():
        path = args.out / (name + ".csv")
        with path.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        digests[path.name] = sha(path.read_bytes())
    receipt = dict(archive=str(args.archive), operator_sha256=sha(Path(__file__).read_bytes()),
                   inputs=provenance, outputs=digests, fields_checked=len(audit),
                   contexts_checked=len(audit)*2, occupied_planes=3, mask_context_planes=13,
                   verified_strict_inner_anchor_count=sum(r["n_anchor"] for r in audit),
                   matched_fields=len(tables["field"]), objects=len(objects),
                   branch="BASE", partner_pool="all TH labels in registered 13-plane context",
                   archive_agreement="Exact counts for four states and denominator in every field",
                   delta_unit="percentage points, bright C1 minus dim C0",
                   size_sensitivity="Exploratory. All C0 x C1 pairs within a primary field, max(volume)/min(volume)<=1.25. Mean of qualified(C1)-qualified(C0) over pairs; equal eligible fields within CZI and CZI within mouse. Compare unrestricted primary field differences on these same fields.",
                   weighting="objects within profile and field, equal fields within CZI, equal CZI within mouse")
    (args.out / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+"\n")
    for row in tables["animal"]:
        print(row["animal"], row["qualified_C0"], row["N_C0"], row["qualified_C1"], row["N_C1"],
              row["balanced_fraction_C0"], row["balanced_fraction_C1"], row["delta_C1_minus_C0_pp"],
              row["loo_min_pp"], row["loo_max_pp"])


if __name__ == "__main__":
    main()
