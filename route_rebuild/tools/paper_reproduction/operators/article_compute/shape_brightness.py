"Study-dependent module description is in the Dataset."
from study_inputs import study_value
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

WEEKS = {study_value('shape_brightness.l16c9'): 1, study_value('shape_brightness.l16c22'): 4, study_value('shape_brightness.l16c35'): 6, study_value('shape_brightness.l16c50'): 8}
MARKERS = {"488_soma": "TH", "647_soma": "NeuN", "DAPI_nucleus": "DAPI"}
FEATURES = ("volume_um3", "axis_ratio_L1_L2")
ZONES = ("whole", "inner", "edge")
REPEATS = 500
TAG = study_value('shape_brightness.l21c6')
RULES = ("GEOMETRY_FRAGMENTED", "LOW_CONTRAST", "LOW_MARGIN")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path):
    return json.loads(path.read_bytes())


def read_csv(path):
    with (gzip.open(path, "rt") if path.suffix == ".gz" else path.open()) as fp:
        yield from csv.DictReader(fp)


def save_csv(path, rows):
    # gzip header has no filename or timestamp, so identical results have identical digests.
    if path.suffix == ".gz":
        with path.open("wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
                with io.TextIOWrapper(compressed, encoding="utf8", newline="") as stream:
                    write_rows(stream, rows)
    else:
        with path.open("w", encoding="utf8", newline="") as stream:
            write_rows(stream, rows)


def write_rows(stream, rows):
    iterator = iter(rows)
    first = next(iterator)
    writer = csv.DictWriter(stream, fieldnames=list(first), lineterminator="\n")
    writer.writeheader()
    writer.writerow(first)
    writer.writerows(iterator)


def load_fields(data, returned):
    old = data / study_value('shape_brightness.l60c17')
    photo = data / "four_window_photometry"
    proof = read_json(old / "receipt.json")
    photometry = read_json(photo / "receipt.json")
    for file, expected in [(old / k, proof["artifacts"][k]) for k in ("field-split.json", "assignments.csv.gz")] + [
        (photo / "modes.csv", photometry["artifacts"]["modes.csv"])
    ]:
        if sha(file) != expected:
            raise ValueError(f"Checksum mismatch: {file}")
    fields = proof["field_files"]
    if proof["branch"] != "LOCAL" or proof["fields"] != study_value('shape_brightness.l70c56') or len(fields) != study_value('shape_brightness.l70c78'):
        raise ValueError(study_value('shape_brightness.l71c25'))
    excluded = set(read_json(old / "field-split.json")["excludes_check_CZI"])
    modes = {(r["animal"], r["scene"], r["channel"]): (r["czi"], r["mode"]) for r in read_csv(photo / "modes.csv")}
    if len(modes) != study_value('shape_brightness.l74c21') * 3 or len(excluded) != study_value('shape_brightness.l74c49'):
        raise ValueError("Mode register or CHECK-source exclusion incomplete")

    sources = {}
    all_targets = {}
    reference = defaultdict(lambda: defaultdict(dict))
    object_ids = set()
    for entry in fields:
        animal, scene = entry["animal"], entry["scene"]
        key = (animal, scene)
        choices = [base / animal / (scene + ".json.gz") for base in (returned / "biology", returned / "extra-biology" / "LOCAL")]
        files = [path for path in choices if path.is_file()]
        if key in sources or len(files) != 1 or sha(files[0]) != entry["sha256"]:
            raise ValueError(f"Unresolved, duplicate or changed field {key}")
        with gzip.open(files[0], "rt") as fp:
            field = json.load(fp)
        czi = field["source_sha256"]
        if (field["animal"], field["scene"]) != key or set(field["channels"]) != set(MARKERS):
            raise ValueError(f"Incompatible field {key}")
        sources[key] = czi
        for channel, marker in MARKERS.items():
            source, mode = modes[animal, scene, marker]
            if source != czi or not mode:
                raise ValueError(f"Invalid mode or native source for {key}, {marker}")
            targets = []
            for o in field["channels"][channel]["objects"]:
                if not o["core"] or not o["complete"] or any(o["rules"][k] == "TRUE" for k in RULES):
                    continue
                depth = len(set(o["z"]))
                q = o.get("q_net")
                if depth < 2 or q is None or not math.isfinite(q) or o["background"]["state"] != "OBSERVED" or o.get("digital_endpoint_fraction") != 0:
                    continue
                if not math.isclose(q, o["q_raw"] - o["background"]["median"], abs_tol=1e-8):
                    raise ValueError(f"Inconsistent native net signal in {scene}")
                if czi not in excluded:
                    reference[animal, marker, mode][czi].setdefault(scene, []).append((depth, q))
                if depth < 3:
                    continue
                ident = (animal, marker, scene, o["key"])
                if ident in object_ids:
                    raise ValueError(f"Duplicate target object {ident}")
                object_ids.add(ident)
                targets.append(dict(animal=animal, week=WEEKS[animal], marker=marker, scene=scene, czi=czi,
                                    mode=mode, object_key=o["key"], inner=o["inner"], occupied_z=depth,
                                    **{k: o[k] for k in FEATURES}, q_raw=o["q_raw"],
                                    background_adu=o["background"]["median"], q_net=q,
                                    unknown_qc=any(o["rules"][k] == "UNKNOWN" for k in RULES)))
            all_targets[animal, marker, scene] = targets

    matched = set()
    for row in read_csv(old / "assignments.csv.gz"):
        if (row["space"] == "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE" and row["strict"] == "True"
                and row["complete"] == "True" and row["rank_status"] != "RAW_MISSING_OR_DIGITAL_LIMIT"):
            animal, scene, marker = row["animal"], row["field"], MARKERS[row["target"]]
            if modes[animal, scene, marker] != (row["czi"], row["mode"]):
                raise ValueError(f"Different native source or acquisition mode for {scene}")
            matched.add((animal, marker, scene, row["key"]))
    if matched != object_ids:
        raise ValueError(f"Target identity differs from signed assignments: {len(matched ^ object_ids)}")
    return sources, all_targets, reference, modes, excluded


def zone_objects(objects, zone):
    if zone == "whole":
        return objects
    return [o for o in objects if o["inner"] == (zone == "inner")]


def pair_counts(objects, feature):
    valid = [o for o in objects if o[feature] is not None and math.isfinite(o[feature])]
    x = np.array([o[feature] for o in valid])
    y = np.array([o["q_net"] for o in valid])
    i, j = np.triu_indices(len(x), 1)
    dx = np.sign(x[i] - x[j])
    products = dx * np.sign(y[i] - y[j])
    pairs = (dx != 0)
    n = int(pairs.sum())
    above = int((products > 0).sum())
    below = int((products < 0).sum())
    ties = n - above - below
    return dict(valid_shape=len(valid), paired_objects=len(valid) if n else 0, pairs=n,
                concordant=above, discordant=below, equal_signal=ties, equal_shape=len(dx)-n,
                concordance=(above + 0.5 * ties) / n if n else None)


def concordance(objects, modes):
    field_rows, source_rows, animal_rows = [], [], []
    per_source = defaultdict(list)
    per_animal = defaultdict(list)
    for (animal, marker, scene), targets in sorted(objects.items()):
        czi, mode = modes[animal, scene, marker]
        for zone in ZONES:
            selected = zone_objects(targets, zone)
            for feature in FEATURES:
                stats = pair_counts(selected, feature)
                row = dict(animal=animal, week=WEEKS[animal], marker=marker, zone=zone, feature=feature,
                           scene=scene, czi=czi, mode=mode, eligible_objects=len(selected), **stats)
                field_rows.append(row)
                per_source[animal, marker, zone, feature, czi].append(row)
    def totals(rows):
        return {k: sum(r[k] for r in rows) for k in (
            "eligible_objects", "valid_shape", "paired_objects", "pairs", "concordant", "discordant", "equal_signal", "equal_shape")}
    for (animal, marker, zone, feature, czi), rows in sorted(per_source.items()):
        values = [r["concordance"] for r in rows if r["concordance"] is not None]
        row = dict(animal=animal, week=WEEKS[animal], marker=marker, zone=zone, feature=feature, czi=czi,
                   fields_total=len(rows), fields_evaluable=len(values), **totals(rows),
                   concordance=np.mean(values) if values else None)
        source_rows.append(row)
        per_animal[animal, marker, zone, feature].append(row)
    for (animal, marker, zone, feature), rows in sorted(per_animal.items()):
        values = [r["concordance"] for r in rows if r["concordance"] is not None]
        loo = [(sum(values)-v)/(len(values)-1) for v in values] if len(values) > 1 else []
        animal_rows.append(dict(animal=animal, week=WEEKS[animal], marker=marker, zone=zone, feature=feature,
                                fields_total=sum(r["fields_total"] for r in rows), fields_evaluable=sum(r["fields_evaluable"] for r in rows),
                                czi_total=len(rows), czi_evaluable=len(values), **totals(rows),
                                concordance=np.mean(values) if values else None,
                                leave_czi_out_min=min(loo, default=None), leave_czi_out_max=max(loo, default=None)))
    return field_rows, source_rows, animal_rows


def midcounts(sorted_values, query):
    return np.searchsorted(sorted_values, query, side="left") + np.searchsorted(sorted_values, query, side="right")


def tertile(ranks):
    return np.minimum(2, np.floor(ranks * 3 / 100 + 1e-12)).astype(int)


def resample_reference(field_values, query, full, key):
    """Draw complete fields without replacement up to support of at least 20 objects/3 fields."""
    sizes = np.array([len(values) for values in field_values])
    contributions = np.array([midcounts(values, query) for values in field_values], dtype=np.float64)
    seed = int.from_bytes(hashlib.sha256("|".join(map(str, key)).encode()).digest()[:study_value('shape_brightness.l206c85')], "big")
    rng = np.random.default_rng(seed)
    subsets = np.zeros((REPEATS, len(sizes)))
    for row in subsets:
        order = rng.permutation(len(sizes))
        until = max(3, int(np.searchsorted(np.cumsum(sizes[order]), 20)) + 1)
        row[order[:until]] = 1
    small = 50 * (subsets @ contributions) / (subsets @ sizes)[:, None]
    return np.count_nonzero(tertile(small) != tertile(full)[None, :]), np.abs(small - full).ravel()

def rank_targets(objects, reference, excluded):
    groups = defaultdict(list)
    for targets in objects.values():
        for o in targets:
            groups[o["animal"], o["marker"], o["mode"], o["czi"]].append(o)
    references, sensitivity = [], defaultdict(list)
    for (animal, marker, mode, czi), targets in sorted(groups.items()):
        sources = reference[animal, marker, mode]
        queries = np.array([o["q_net"] for o in targets])
        for zmin in (2, 3):
            pool = []
            field_names = []
            source_names = set()
            for donor, fields in sorted(sources.items()):
                if donor == czi:
                    continue
                if donor in excluded:
                    raise ValueError("CHECK source in reference")
                for scene, objects_in_field in sorted(fields.items()):
                    values = sorted(q for z, q in objects_in_field if z >= zmin)
                    if values:
                        field_names.append(scene)
                        source_names.add(donor)
                        pool.append(values)
            n = sum(map(len, pool))
            nf = len(pool)
            references.append(dict(animal=animal, week=WEEKS[animal], marker=marker, mode=mode,
                                   target_czi=czi, target_is_check=czi in excluded, reference_min_z=zmin,
                                   n_reference=n, fields=nf, czi_count=len(source_names),
                                   source_czi="|".join(sorted(source_names)), scenes="|".join(field_names)))
            ranks = 50 * midcounts(np.sort(np.concatenate(pool)), queries) / n if n >= study_value('shape_brightness.l246c87') and nf >= 3 else None
            for index, o in enumerate(targets):
                o[f"reference_n_z{zmin}"] = n
                o[f"reference_fields_z{zmin}"] = nf
                for minimum in (50, 20):
                    key = f"r{minimum}_z{zmin}"
                    o[key] = ranks[index] if n >= minimum and ranks is not None else None
                    o[key + "_state"] = ("BELOW_OBJECT_AND_FIELD_MINIMUM" if n < minimum and nf < 3
                                         else "BELOW_OBJECT_MINIMUM" if n < minimum
                                         else "BELOW_FIELD_MINIMUM" if nf < 3 else "OBSERVED")
            if n >= study_value('shape_brightness.l256c20') and nf >= 3:
                flips, delta = resample_reference(pool, queries, ranks, (animal, marker, mode, czi, zmin))
                sensitivity[animal, marker, zmin].append((len(targets), flips, delta))
    sens_rows = []
    for animal, week in WEEKS.items():
        for marker in MARKERS.values():
            for zmin in (2, 3):
                records = sensitivity[animal, marker, zmin]
                n = sum(r[0] for r in records)
                diffs = np.concatenate([r[2] for r in records]) if records else []
                flips = sum(int(r[1]) for r in records)
                sens_rows.append(dict(animal=animal, week=week, marker=marker, reference_min_z=zmin,
                                      full_min_objects=50, draw_min_objects=20, min_reference_fields=3,
                                      draws=REPEATS, objects=n, groups=len(records), comparisons=n*REPEATS,
                                      tertile_changes=flips, change_fraction=flips/(n*REPEATS) if n else None,
                                      median_abs_percentile_shift=np.median(diffs) if n else None,
                                      p90_abs_percentile_shift=np.quantile(diffs, 0.90) if n else None))
    return references, sens_rows


def counts_and_quantiles(objects):
    rows = []
    for animal, week in WEEKS.items():
        for marker in MARKERS.values():
            all_rows = [o for (a, m, _), rr in objects.items() if a == animal and m == marker for o in rr]
            for zone in ZONES:
                targets = zone_objects(all_rows, zone)
                for zmin in (2, 3):
                    for threshold in (50, 20):
                        key = f"r{threshold}_z{zmin}"
                        good = [r for r in targets if r[key] is not None]
                        bounds = np.quantile([r[key] for r in good], [.1, .25, .5, .75, .9]) if good else [None]*5
                        rows.append(dict(animal=animal, week=week, marker=marker, zone=zone,
                                         target_min_z=3, reference_min_z=zmin, min_objects=threshold,
                                         min_reference_fields=3, eligible=len(targets), with_percentile=len(good),
                                         fraction=len(good)/len(targets) if targets else None,
                                         fields=len({r["scene"] for r in good}), czi=len({r["czi"] for r in good}),
                                         modes=len({r["mode"] for r in good}),
                                         below_objects=sum(r[key+"_state"] == "BELOW_OBJECT_MINIMUM" for r in targets),
                                         below_fields=sum(r[key+"_state"] == "BELOW_FIELD_MINIMUM" for r in targets),
                                         below_both=sum(r[key+"_state"] == "BELOW_OBJECT_AND_FIELD_MINIMUM" for r in targets),
                                         **dict(zip(("p10", "p25", "median", "p75", "p90"), bounds))))
                        if any(o[key] != o[f"r20_z{zmin}"] for o in good) and threshold == study_value('shape_brightness.l298c91'):
                            raise ValueError("Lowering the gate changed a rank using an identical reference")
    return rows


def compute(paper, returned):
    data = paper / "07_tables/data"
    sources, objects, reference, modes, excluded = load_fields(data, returned)
    by_animal = Counter(a for a, _ in sources)
    if by_animal != {study_value('shape_brightness.l307c21'): study_value('shape_brightness.l307c31'), study_value('shape_brightness.l307c36'): study_value('shape_brightness.l307c46'), study_value('shape_brightness.l307c51'): study_value('shape_brightness.l307c63'), study_value('shape_brightness.l307c68'): study_value('shape_brightness.l307c78')} or len(set(sources.values())) != study_value('shape_brightness.l307c116'):
        raise ValueError(study_value('shape_brightness.l308c25'))
    field_rows, source_rows, animal_rows = concordance(objects, modes)
    refs, sensitivity = rank_targets(objects, reference, excluded)
    coverage = counts_and_quantiles(objects)
    dest = data / TAG
    with TemporaryDirectory(prefix=".shape-brightness-", dir=data) as temp:
        out = Path(temp)
        for filename, rows in [
            ("field-pairs.csv.gz", field_rows), ("czi-concordance.csv", source_rows),
            ("animal-concordance.csv", animal_rows), ("object-percentiles.csv.gz", (o for key in sorted(objects) for o in objects[key])),
            ("reference-groups.csv.gz", refs), ("coverage.csv", coverage), ("sensitivity.csv", sensitivity)
        ]:
            save_csv(out / filename, rows)
        inputs = [
            study_value('shape_brightness.l322c12'), study_value('shape_brightness.l322c52'),
            study_value('shape_brightness.l323c12'), "four_window_photometry/receipt.json", "four_window_photometry/modes.csv"
        ]
        receipt = dict(schema="compass.article.shape-brightness/1", branch="LOCAL", fields=study_value('shape_brightness.l325c91'), czi=study_value('shape_brightness.l325c100'),
                       fields_by_animal=dict(by_animal), targets_matched_to_signed_assignments=True,
                       returned_field_hashes=study_value('shape_brightness.l327c45'),
                       inputs={f: sha(data/f) for f in inputs}, implementation_sha256=sha(Path(__file__)),
                       signal="Native RAW object mean ADU minus measured local background median; digital endpoint fraction zero",
                       selection="Complete masks with anchors in CORE; positive diagnostic flags for fragmentation, low contrast and low margin excluded; unknown retained and recorded; actual occupied native Z used for axial gate",
                       shape_min_z=3, fields_for_pair="same mouse, marker and field", features=list(FEATURES),
                       concordance="ties in shape omitted; brightness ties receive half; equal fields within CZI then equal CZI within mouse",
                       reference="same mouse, marker and photometry mode; all eligible fields except entire target CZI and 16 CHECK CZI",
                       reference_check_sources=sorted(excluded), reference_min_field_count=3,
                       reference_variants=[[2,50],[2,20],[3,50],[3,20]],
                       percentile="100*(number lower + half the number equal)/reference size",
                       sensitivity=f"{REPEATS} deterministic draws of whole reference fields without replacement to >=20 objects and >=3 fields, on strata supported at 50; tertiles [0,1/3),[1/3,2/3),[2/3,1]",
                       artifacts={f.name:sha(f) for f in sorted(out.iterdir())})
        (out / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+"\n")
        if dest.exists():
            if any(not (dest/name).is_file() or sha(dest/name) != digest for name, digest in receipt["artifacts"].items()):
                raise RuntimeError("A different result exists for this revision; publish with a new version")
            os.replace(out/"receipt.json", dest/"receipt.json")
        else:
            os.replace(out, dest)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("returned", type=Path, help="Local verified return containing biology/ and extra-biology/LOCAL/")
    parser.add_argument("--paper", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    print(compute(args.paper, args.returned))
