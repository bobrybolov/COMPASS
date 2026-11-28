"""Identify re-encoded LOCAL labels from the two portable reports and verify voxel geometry."""
from study_inputs import study_value
import argparse
import gzip
import hashlib
import io
import json
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import tifffile
from scipy.ndimage import find_objects

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "07_tables/data/four_th_in_neun_20261128"
ARCHIVE = Path(study_value('four_th_in_neun_labels_20261128.l17c15'))
REPORTS = Path(study_value('four_th_in_neun_labels_20261128.l18c15'))
MICE = (study_value('four_th_in_neun_labels_20261128.l19c8'), study_value('four_th_in_neun_labels_20261128.l19c18'))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    temp.replace(path)


def read_checked(z, name, digest_map):
    data = z.read(name)
    assert digest(data) == digest_map[name]
    return data


def report_path(animal):
    return REPORTS / animal / (animal + "-COMPASS-analysis.zip")


def make_index(catalog):
    sources = {}
    for animal in MICE:
        path = report_path(animal)
        with ZipFile(path) as z:
            commit = json.loads(z.read("commit.json"))["files"]
            report = json.loads(read_checked(z, "report.json", commit))
            binding = {u["key"]: u for u in report["source_plan"]["units"]}
            for row in (r for r in catalog if r["animal"] == animal):
                key = row["unit"]
                member = f"view-cache/{key}/labels.ome.tif"
                plan = binding[key]
                assert (plan["scene_id"], plan["target"], plan["grid"], plan["labels"]["sha256"]) == (
                    row["scene"], row["target"], row["grid"], row["label"]["sha256"])
                read_checked(z, member, commit)
                sources[row["label"]["sha256"]] = dict(zip=str(path), member=member, view_sha256=commit[member], unit=key)
    OUT.mkdir(parents=True, exist_ok=True)
    write_json(OUT / "view-cache-index.json", dict(sources=sources))


def check_field(labels, doc, counter):
    grid = doc["grid"]
    pitch = np.array(grid["spacing_zyx_um"])
    z_values = np.array(grid["context_source_z"])
    origin = np.array(grid["origin_xyz_um"])
    core = [list(z_values).index(z) for z in grid["core_source_z"]]
    for t, lab in labels.items():
        objects = doc["channels"][t]["objects"]
        keys = {o["id"] for o in objects}
        assert lab.shape == (study_value('four_th_in_neun_labels_20261128.l71c29'), *grid["shape_yx"])
        counts = np.bincount(lab.ravel())
        found = find_objects(lab)
        assert set(np.unique(lab[core])) - {0} == keys
        for o in objects:
            i = o["id"]
            bbox = found[i - 1]
            active_z = np.flatnonzero((lab[bbox] == i).any(axis=(1, 2))) + bbox[0].start
            assert list(z_values[active_z]) == o["z"]
            vol = counts[i] * np.prod(pitch)
            assert np.isclose(vol, o["volume_um3"], atol=1e-7, rtol=1e-10)
            centre = np.array([(b.start + b.stop) / 2 for b in bbox])
            centre[0] += z_values[0]
            assert np.allclose((centre * pitch)[::-1] + origin, o["point"], rtol=0, atol=1e-7)
        counter["objects"] += len(objects)
    for pair, observed in doc["overlaps"].items():
        a, b = (labels[name][core] for name in pair.split("|"))
        take = (a != 0) & (b != 0)
        values = (a[take].astype("uint64") << np.uint64(32)) | b[take]
        keys, counts = np.unique(values, return_counts=True)
        result = [[int(k) >> 32, int(k) & 0xffffffff, int(n)] for k, n in zip(keys, counts)]
        assert result == observed
        counter["intersections"] += len(result)


def verify(catalog):
    summary = {}
    for animal in MICE:
        groups = defaultdict(list)
        for row in catalog:
            if row["animal"] == animal:
                groups[row["scene"]].append(row)
        counts = dict(fields=0, objects=0, intersections=0)
        with ZipFile(report_path(animal)) as z:
            commit = json.loads(z.read("commit.json"))["files"]
            for scene, rows in sorted(groups.items()):
                field = ARCHIVE / "biology" / animal / (scene + ".json.gz")
                doc = json.loads(gzip.decompress(field.read_bytes()))
                labels = {}
                assert len(rows) == 3
                for r in rows:
                    key = r['unit']
                    assert r["source_sha"] == doc["source_sha256"]
                    assert r["grid"] == doc["grid"]
                    assert r["label"]["sha256"] == doc["channels"][r["target"]]["labels"]
                    data = read_checked(z, f"view-cache/{key}/labels.ome.tif", commit)
                    labels[r['target']] = tifffile.imread(io.BytesIO(data))
                    support = read_checked(z, f"view-cache/{key}/support.ome.tif", commit)
                    assert tifffile.imread(io.BytesIO(support)).all()
                check_field(labels, doc, counts)
                counts["fields"] += 1
        summary[animal] = counts
    write_json(OUT / "labels_verification.json", dict(
        report_roots={a: str(report_path(a)) for a in MICE},
        tests="Portable TIFF commit + catalog identity, all 3 channels, original saved occupied Z, voxel counts, bounding-box centers and all pairwise core intersections vs archived measurements",
        catalog_sha256=digest((ARCHIVE/"catalog/catalog.json").read_bytes()),
        index_sha256=digest((OUT/"view-cache-index.json").read_bytes()), by_animal=summary))
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    catalog = json.loads((ARCHIVE / "catalog/catalog.json").read_bytes())
    if args.verify:
        verify(catalog)
    else:
        make_index(catalog)
