"""Relate reference-mask RAW TH intensity and size to IoU50 agreement within each CHECK field."""
from study_inputs import study_value
import argparse
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

import numpy as np
from aicspylibczi import CziFile
from scipy.ndimage import distance_transform_edt, find_objects


ROOT = Path(__file__).resolve().parents[1]
TABLES = ROOT / "07_tables/data"
RETURNED = Path(study_value('four_th_check_signal.l17c16'))
ORIGINALS = Path(study_value('four_th_check_signal.l18c17'))
TH = "488_soma"


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(8 << 20), b""):
            digest.update(part)
    return digest.hexdigest()


def write_csv(path, rows):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def read_signal(case, entry, original, geometry):
    source_hash = sha(original)
    if source_hash != case["CZI_SHA256"] or source_hash != entry["source_sha"]:
        raise ValueError(f"Source CZI mismatch: {original}")
    assert entry["registration"] == "VERIFIED_SAME_SOURCE_SCENE_AXES"
    assert case["core_z"] == entry["grid"]["core_source_z"]
    assert np.allclose(case["spacing"], entry["grid"]["spacing_zyx_um"])
    native_shape = entry["capture"]["shape_yx"]
    target_shape = tuple(entry["grid"]["shape_yx"])
    assert np.allclose(np.array(native_shape) * np.array(entry["native_pitch"][1:]),
                       np.array(target_shape) * np.array(case["spacing"][1:]))
    native = CziFile(original)
    channel = entry["capture"]["channel_map"][TH]
    signal, clipped = [], []
    for z in case["source_z"]:
        plane, axes = native.read_image(**entry["selector"], C=channel, Z=z)
        assert [axis for axis, n in axes if n > 1] == ["Y", "X"]
        plane = plane.squeeze()
        assert tuple(native_shape) == plane.shape and plane.dtype == np.uint16
        signal.append(geometry(plane, target_shape))
        clipped.append(geometry(plane == np.iinfo(plane.dtype).max, target_shape) > 0)
    signal = np.stack(signal)
    # Check the archived fingerprint of the intensity distribution; retain raw ADU throughout.
    norm = case["normalization"]["RAW_" + TH]
    assert case["source_z"] == norm["source_Z_for_normalization"]
    limits = np.percentile(signal.astype(np.float64), norm["percentile"])
    if not np.allclose(limits, norm["limits"], rtol=0, atol=1e-5):
        raise ValueError(f"Native TH window or channel differs: {case['case']} {limits} vs {norm['limits']}")
    positions = [case["source_z"].index(z) for z in case["core_z"]]
    return signal[positions], np.stack(clipped)[positions], source_hash


def measure(truth, signal, clipped, pitch):
    """Annular background at 1–3 microns in the occupied planes; exclude every TH reference soma."""
    if truth.shape != signal.shape or clipped.shape != signal.shape:
        raise ValueError("Signal and reference grid differ")
    margin = int(np.ceil(3 / min(pitch[1:]))) + 1
    for label, bounds in enumerate(find_objects(truth), start=1):
        if bounds is None:
            continue
        window = (bounds[0],) + tuple(slice(max(0, s.start-margin), min(n, s.stop+margin))
                                       for s, n in zip(bounds[1:], truth.shape[1:]))
        labels, intensities = truth[window], signal[window]
        mask = labels == label
        signal_values = intensities[mask]
        shell = []
        for layer, layer_lab, image in zip(mask, labels, intensities):
            if layer.any():
                dist = distance_transform_edt(~layer, sampling=pitch[1:])
                shell.append(image[(dist >= 1) & (dist <= 3) & (layer_lab == 0)])
        background_values = np.concatenate(shell)
        raw = float(signal_values.mean(dtype=np.float64))
        background = float(np.median(background_values)) if len(background_values) else None
        yield dict(gt_id=label, voxels=int(mask.sum()), volume_um3=float(mask.sum()*np.prod(pitch)),
                   raw_adu=raw, background_adu=background,
                   net_adu=raw-background if background is not None else None,
                   background_grid_pixels=len(background_values),
                   grid_pixels_with_saturated_native_input=int(np.count_nonzero(clipped[window][mask])))


def aggregate_objects(objects, cases):
    fields = []
    for row in objects:
        row["net_adu_unsaturated"] = row["net_adu"] if row["grid_pixels_with_saturated_native_input"] == 0 else None
    for case in cases:
        rows = [r for r in objects if r["case"] == case["case"]]
        for feature in ("net_adu", "raw_adu", "volume_um3", "net_adu_unsaturated"):
            valid = [r for r in rows if r[feature] is not None]
            if not valid:
                continue
            cut = float(np.median([r[feature] for r in valid]))
            for half, subset in (("low", [r for r in valid if r[feature] < cut]),
                                 ("high", [r for r in valid if r[feature] > cut])):
                if not subset:
                    raise ValueError(f"No comparison in {case['case']} for {feature}")
                for model in ("base", "local"):
                    hits = sum(r["transition"] in ("both", model + "_only") for r in subset)
                    fields.append(dict(week=rows[0]["week"], animal=case["animal"], case=case["case"],
                                       feature=feature, half=half, field_median=cut, model=model, matched=hits,
                                       n=len(subset), rate=hits/len(subset)))
    groups = defaultdict(list)
    for r in fields:
        groups[r["week"], r["animal"], r["feature"], r["model"], r["half"]].append(r)
    animal = []
    for (week, mouse, feature, model, half), rows in sorted(groups.items()):
        assert len(rows) == study_value('four_th_check_signal.l152c28')
        animal.append(dict(week=week, animal=mouse, feature=feature, model=model, half=half,
                           fields=len(rows), n=sum(r["n"] for r in rows), matched=sum(r["matched"] for r in rows),
                           mean_field_rate=mean(r["rate"] for r in rows)))
    return fields, animal


def analyze(args):
    import sys
    sys.path.insert(0, str(args.compass))
    from czi_route.geometry import area_resample
    input_list = RETURNED / "check/inputs.json"
    cases = json.loads(input_list.read_bytes())["cases"]
    catalog_file = RETURNED / "catalog/catalog.json"
    catalog = {(r["animal"], r["scene"]): r for r in json.loads(catalog_file.read_bytes()) if r["target"] == TH}
    output = TABLES / "four_th_check_signal"
    objects, files = [], []
    raw_fields = {}
    for case in cases:
        entry = catalog[case["animal"], case["scene"]]
        original = ORIGINALS / case["animal"] / "63x" / Path(entry["image_path"]).name
        photo, clipped, h = read_signal(case, entry, original, area_resample)
        raw_fields[case["case"]] = photo, clipped, h, original
        print("Verified RAW", case["case"], flush=True)
    from four_th_check_transitions import load_gt
    for case in cases:
        photo, clipped, h, original = raw_fields.pop(case["case"])
        truth, proof = load_gt(case, args.truth_dir)
        measured = list(measure(truth, photo, clipped, case["spacing"]))
        objects.extend(dict(case=case["case"], week=int(case["case"].split("w-")[0]),
                            animal=case["animal"], **r) for r in measured)
        files.append(dict(case=case["case"], raw=str(original), sha256=h, **proof))
        print(case["case"], len(measured), flush=True)
    with args.transitions.open() as f:
        transitions = {(r["case"], int(r["gt_id"])):r["transition"] for r in csv.DictReader(f)}
    assert len(objects) == len(transitions)
    for row in objects:
        row["transition"] = transitions[row["case"], row["gt_id"]]
    fields, animal = aggregate_objects(objects, cases)
    output.mkdir(parents=True, exist_ok=True)
    destinations = {"object.csv":objects, "field.csv":fields, "animal.csv":animal}
    for fname, rows in destinations.items():
        write_csv(output/fname, rows)
    proof = dict(raw_inputs=files, check_inputs_sha256=sha(input_list), catalog_sha256=sha(catalog_file),
                 gt_transitions_file=args.transitions.name, gt_transitions_sha256=sha(args.transitions),
                 operator_sha256=sha(Path(__file__)), compass_geometry_sha256=sha(args.compass/"czi_route/geometry.py"),
                 n_gt=len(objects), n_czi=len(files), n_animals=study_value('four_th_check_signal.l163c64'),
                 definition="Original registered TH channel in ADU, exact area footprint averaging to CHECK grid. Local planar background median pooled over the object's occupied planes at distances 1–3 µm of grid-pixel centres from the GT contour, omitting all TH GT masks. Includes boundary objects. No between-animal ADU comparison. Field median ties excluded. Equal weights for four CHECK per animal.",
                 outputs={f:sha(output/f) for f in destinations})
    (output/"receipt.json").write_text(json.dumps(proof, ensure_ascii=False, indent=2)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--truth-dir", type=Path, default=RETURNED/"check/inputs")
    parser.add_argument("--compass", type=Path, default=Path(study_value('four_th_check_signal.l172c61')))
    parser.add_argument("--transitions", type=Path, default=TABLES/"four_th_check_transitions/gt_objects.csv")
    analyze(parser.parse_args())
