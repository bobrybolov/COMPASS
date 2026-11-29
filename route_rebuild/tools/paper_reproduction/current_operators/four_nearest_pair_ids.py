"""Recover mutual TH/NeuN partners in the full LOCAL context before filtering anchors."""
from study_inputs import study_value
import argparse
import csv
import gzip
import io
import json
import os
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from four_neun_three_z_20261128 import DEFAULT_ARCHIVE, checked_bytes, iou_matrix, partner, sha
from four_th_in_neun_raw_20261128 import tiff

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "07_tables/data/four_nearest_neighbors"
REFERENCE = ROOT / "07_tables/data/four_th_in_neun_20261128/object.csv"
TARGETS = ("488_soma", "647_soma")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def context_mask(archive, scene, target, digest, grid, extra):
    if extra:
        path = archive / "extra-units/LOCAL" / scene / target / "masks.npz"
        with np.load(io.BytesIO(checked_bytes(path, digest)), allow_pickle=False) as src:
            require(list(src["source_Z"]) == grid["context_source_z"] and
                    list(src["core_Z"]) == grid["core_source_z"], f"Z coordinates differ: {scene}")
            mask = src["labels3D"]
    else:
        mask = tiff(digest)
    require(mask.dtype.kind in "ui" and mask.shape == (study_value('current.four_nearest_pair_ids.l38c55'), *grid["shape_yx"]), f"Invalid mask: {scene}")
    return mask


def recover_field(task):
    archive, animal, scene, measure_sha, association_sha, reference_ids = task
    proof = archive / "association-fields/LOCAL" / animal / (scene + ".json")
    association = json.loads(checked_bytes(proof, association_sha))
    require(association["measurement_sha256"] == measure_sha, f"Different measurements: {scene}")
    name = Path(animal) / (scene + ".json.gz")
    choices = [folder / name for folder in (archive / "biology", archive / "extra-biology/LOCAL")]
    matches = [path for path in choices if path.is_file()]
    require(len(matches) == 1, f"Expected one measured field: {scene}")
    document = json.loads(gzip.decompress(checked_bytes(matches[0], measure_sha)))
    require((document["animal"], document["scene"]) == (animal, scene), f"Wrong field: {scene}")
    masks = [context_mask(archive, scene, target, digest, document["grid"], matches[0] == choices[1])
             for target, digest in zip(TARGETS, association["mask_sha256"])]
    neu_ids, th_ids, iou = iou_matrix(masks[1], masks[0])
    pairs = []
    for index, neu_id in enumerate(neu_ids[1:], start=1):
        state, th_id, score = partner(index, iou, th_ids)
        if state == "qualified":
            pairs.append((th_id, int(neu_id), float(score)))
    matches_by_channel = [{pair[i] for pair in pairs} for i in (0, 1)]
    require(all(len(ids) == len(pairs) for ids in matches_by_channel), f"Non-unique pairs: {scene}")
    objects = [document["channels"][target]["objects"] for target in TARGETS]
    lookup = {(r["zone"],r["stage"],r["measure"]): (r["n"],r["denominator"]) for r in association["rows"]
              if r["state"] == "qualified" and r["measure"] in ("TH_to_NeuN","NeuN_to_TH")}
    comparisons = 0
    for i, measurement in enumerate(("TH_to_NeuN", "NeuN_to_TH")):
        for stage in ("all_anchors_all_partners", "strict_anchors_all_partners"):
            eligible = [o for o in objects[i] if o["core"] and o["complete"] and
                        (stage.startswith("all_") or "TRUE" not in o["rules"].values())]
            for zone in ("whole", "inner", "edge"):
                ids = {o["id"] for o in eligible if zone == "whole" or o["inner"] == (zone == "inner")}
                observed = (len(matches_by_channel[i] & ids), len(ids))
                require(observed == lookup[zone,stage,measurement], f"Archived counts differ: {scene}/{stage}/{zone}/{measurement}")
                comparisons += 1
    strict_neu = {o["id"] for o in objects[1] if o["core"] and o["inner"] and o["complete"]
                  and "TRUE" not in o["rules"].values()}
    require(set(reference_ids) == strict_neu, f"Endpoint reference scope differs: {scene}")
    identified = {neu:th for th,neu,_ in pairs if neu in strict_neu}
    require(identified == {neu:th for neu,th in reference_ids.items() if th is not None},
            f"Published partner ID differs: {scene}")
    return animal, scene, pairs, comparisons, len(strict_neu), len(identified)


def run(archive, output, jobs):
    roster_path = archive / study_value('current.four_nearest_pair_ids.l86c28')
    associations_path = archive / study_value('current.four_nearest_pair_ids.l87c34')
    roster = json.loads(roster_path.read_bytes())
    associations = json.loads(associations_path.read_bytes())
    expected = defaultdict(dict)
    with REFERENCE.open() as file:
        for r in csv.DictReader(file):
            rows = expected[r["animal"], r["field"]]
            neu = int(r["neun_id"])
            require(neu not in rows, f"Duplicate reference row: {r['field']}")
            rows[neu] = int(r["th_id"]) if r["state"] == "qualified" else None
    tasks = []
    for row in roster["field_files"]:
        animal, scene = row["animal"], row["scene"]
        ref = associations["masks_and_measurements"][f"{animal}/{scene}.json"]
        tasks.append((archive, animal, scene, row["sha256"], ref, expected.pop((animal,scene),{})))
    require(not expected and len(tasks) == len(associations["masks_and_measurements"]) == study_value('current.four_nearest_pair_ids.l102c90') and
            len({(t[1],t[2]) for t in tasks}) == study_value('current.four_nearest_pair_ids.l103c49'), "Incomplete field roster")
    fields, totals = Counter(), Counter()
    comparisons = strict_objects = verified_ids = 0
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as temp:
        temp = Path(temp)
        path = temp / "pair_ids.csv.gz"
        with path.open("wb") as raw, gzip.GzipFile(filename="",mode="wb",fileobj=raw,mtime=0) as compressed, \
                io.TextIOWrapper(compressed, encoding="utf-8", newline="") as stream, ProcessPoolExecutor(jobs) as pool:
            writer = csv.writer(stream,lineterminator="\n")
            writer.writerow(["animal","field","th_id","neun_id","iou"])
            for i, (animal, scene, pairs, checks, nstrict, nverified) in enumerate(pool.map(recover_field,tasks),start=1):
                fields[animal] += 1
                totals[animal] += len(pairs)
                comparisons += checks
                strict_objects += nstrict
                verified_ids += nverified
                writer.writerows((animal,scene,th,neu,score) for th,neu,score in sorted(pairs))
                if i % study_value('current.four_nearest_pair_ids.l121c23') == 0:
                    print(f"{i}/{len(tasks)} fields verified",flush=True)
        require(strict_objects == study_value('current.four_nearest_pair_ids.l123c34') and comparisons == study_value('current.four_nearest_pair_ids.l123c58') * study_value('current.four_nearest_pair_ids.l123c64'), "Incomplete validation")
        receipt = dict(branch="LOCAL", fields=dict(fields), qualified_pairs_by_mouse=dict(totals),
                       matches="Mutual best IoU at least 0.30; margin over the runner-up in each direction at least 0.10. All nonzero masks on 13 acquired planes compete before any anchor or QC filter.",
                       validation_checks_per_field=12, count_and_denominator_comparisons=comparisons,
                       strict_inner_neun_identities_checked=strict_objects, strict_inner_confirmed_partner_ids=verified_ids,
                       sources={str(p):sha(p.read_bytes()) for p in (roster_path,associations_path,REFERENCE,Path(__file__))},
                       pairs_sha256=sha(path.read_bytes()))
        receipt_path = temp / "pair_receipt.json"
        receipt_path.write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+"\n")
        os.replace(path, output / path.name)
        os.replace(receipt_path, output / receipt_path.name)
        print(json.dumps(receipt,ensure_ascii=False),flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive",type=Path,default=DEFAULT_ARCHIVE)
    parser.add_argument("--output",type=Path,default=OUT)
    parser.add_argument("--jobs",type=int,default=4)
    options = parser.parse_args()
    run(options.archive,options.output,options.jobs)
