"""Conditional permutation checks for the two exact-three-plane DAPI outcomes in figure 3."""
from study_inputs import study_value
import argparse
import csv
import gzip
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np


DATA = Path(__file__).resolve().parents[1] / "07_tables/data"
SOURCE = DATA / study_value('current.results_dapi_conditional.l16c16')
FIG3 = DATA / "four_dapi_three_z_20261128"
MANIFEST = DATA / study_value('current.results_dapi_conditional.l18c18')
OUT = DATA / "results_significance_audit"
RETURNED = Path(study_value('current.results_dapi_conditional.l20c16'))
MICE = (study_value('current.results_dapi_conditional.l21c8'), study_value('current.results_dapi_conditional.l21c18'), study_value('current.results_dapi_conditional.l21c28'), study_value('current.results_dapi_conditional.l21c40'))
FEATURES = ("volume_um3", "axis_ratio_L1_L2")
REPEATS = study_value('current.results_dapi_conditional.l23c10')
SEED = study_value('current.results_dapi_conditional.l24c7')
BLOCK = 256


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", newline="", encoding="utf8") as stream:
        yield from csv.DictReader(stream)


def field_key(row):
    return tuple(row[name] for name in ("animal", "czi", "scene", "mode"))


def load_inputs():
    receipt = json.loads((FIG3 / "receipt.json").read_text())
    paths = [SOURCE / "object-percentiles.csv.gz", FIG3 / "field.csv.gz", FIG3 / "animal.csv",
             FIG3 / "group.csv", FIG3 / "receipt.json", MANIFEST]
    hashes = {str(path.relative_to(DATA)): sha(path) for path in paths}
    for path in paths[:study_value('current.results_dapi_conditional.l47c23')]:
        expected = receipt["inputs"] if path.parent == SOURCE else receipt["artifacts"]
        if hashes[str(path.relative_to(DATA))] != expected[path.name]:
            raise ValueError(f"Figure input changed: {path}")
    fields = defaultdict(dict)
    for row in read(SOURCE / "object-percentiles.csv.gz"):
        if row["marker"] != "DAPI" or int(row["occupied_z"]) != 3:
            continue
        key = field_key(row)
        ident = row["object_key"]
        if ident in fields[key]:
            raise ValueError(f"Duplicate nucleus {key}, {ident}")
        raw, background, net = (float(row[n]) for n in ("q_raw", "background_adu", "q_net"))
        if not np.isclose(raw-background, net, atol=1e-8, rtol=0):
            raise ValueError(f"Invalid background correction at {key}, {ident}")
        measure = [net, *(float(row[name]) for name in FEATURES)]
        if not np.isfinite(measure).all():
            raise ValueError(f"Missing target feature or signal in {key}, {ident}")
        fields[key][ident] = measure
    return fields, hashes


def identical_planes(fields, returned):
    proof = json.loads(MANIFEST.read_text())
    expected = {(r["animal"], r["scene"]): r["sha256"] for r in proof["field_files"]}
    if proof["branch"] != "LOCAL" or len(expected) != study_value('current.results_dapi_conditional.l72c54'):
        raise ValueError("Invalid source manifest for per-object plane lists")
    by_field = {}
    for key, objects in sorted(fields.items()):
        if len(objects) < 2:
            continue
        animal, czi, scene, _ = key
        candidates = [base / animal / (scene + ".json.gz")
                      for base in (returned / "biology", returned / "extra-biology" / "LOCAL")]
        paths = [p for p in candidates if p.is_file()]
        if len(paths) != 1 or sha(paths[0]) != expected[animal,scene]:
            raise ValueError(f"Missing, duplicate or changed LOCAL field {key}")
        with gzip.open(paths[0], "rt") as stream:
            field = json.load(stream)
        if (field["animal"], field["source_sha256"], field["scene"]) != (animal,czi,scene):
            raise ValueError(f"Source field identity differs: {key}")
        strata = defaultdict(list)
        matched = set()
        for o in field["channels"]["DAPI_nucleus"]["objects"]:
            ident = o["key"]
            if ident not in objects:
                continue
            z = tuple(sorted(set(o["z"])))
            if ident in matched or len(z) != 3 or not np.isfinite(o["point"]).all():
                raise ValueError(f"Invalid object location {key}, {ident}")
            np.testing.assert_allclose(objects[ident], [o["q_net"], *(o[n] for n in FEATURES)],
                                       atol=1e-10, rtol=0)
            strata[z].append(objects[ident])
            matched.add(ident)
        if matched != set(objects):
            raise ValueError(f"Mask keys differ for {key}")
        by_field[key] = list(strata.values())
    return by_field


@dataclass
class Stratum:
    """Ranks for one set of nuclei whose intensity labels can be exchanged."""
    left: np.ndarray
    right: np.ndarray
    shape: np.ndarray
    rank: np.ndarray
    pairs: np.ndarray

    @classmethod
    def from_objects(cls, objects):
        arr = np.asarray(objects)
        left, right = np.triu_indices(len(arr), 1)
        shape = np.sign(arr[left,1:] - arr[right,1:]).T.astype(np.int16)
        signal = np.unique(arr[:,0], return_inverse=True)[1].astype(np.int32)
        return cls(left, right, shape, signal, np.count_nonzero(shape, axis=1))

    def concordance_numerator(self, ranks):
        direction = np.sign(ranks[:,self.left] - ranks[:,self.right])
        return self.shape @ direction.T


def calculate(strata, figure_fields=None):
    fields = {}
    field_counts = Counter()
    for key, groups in sorted(strata.items()):
        eligible = [Stratum.from_objects(g) for g in groups if len(g) >= 2]
        if not eligible:
            continue
        pairs = sum(s.pairs for s in eligible)
        if not pairs.any():
            continue
        fields[key] = eligible, pairs
        for j, feat in enumerate(FEATURES):
            if pairs[j]:
                field_counts[key[0], key[1], feat] += 1
    czi_counts = Counter((mouse, feat) for mouse, czi, feat in field_counts)
    rng = np.random.Generator(np.random.PCG64(SEED))
    observed = np.zeros((len(MICE), len(FEATURES)))
    null = np.zeros((len(MICE), len(FEATURES), REPEATS))
    coverage = defaultdict(Counter)
    checked = set()
    for key, (eligible, pairs) in fields.items():
        mouse, czi, _, _ = key
        mouse_i = MICE.index(mouse)
        weights = np.zeros(len(FEATURES))
        original = sum(s.concordance_numerator(s.rank[None,:])[:,0] for s in eligible)
        for j, feat in enumerate(FEATURES):
            if not pairs[j]:
                continue
            n_objects = sum(len(s.rank) for s in eligible if s.pairs[j] > 0)
            centered = original[j]/(2*pairs[j])
            if figure_fields is not None:
                r = figure_fields[key,feat]
                if (int(r["eligible_objects"]) != n_objects or int(r["pairs"]) != pairs[j]
                    or not np.isclose(.5+centered, float(r["concordance"]), atol=1e-12, rtol=0)):
                    raise ValueError(f"Original field values differ for {key}, {feat}")
                checked.add((key,feat))
            weight = 1/(field_counts[mouse,czi,feat]*czi_counts[mouse,feat])
            weights[j] = weight/(2*pairs[j])
            observed[mouse_i,j] += centered*weight
            coverage[feat].update(fields=1, nuclei=n_objects, unequal_shape_pairs=int(pairs[j]))
        for s in eligible:
            for start in range(0, REPEATS, BLOCK):
                stop = min(REPEATS, start+BLOCK)
                # Independent permutations for every stratum and replicate; both outcomes use the same order.
                shifted = rng.permuted(np.broadcast_to(s.rank,(stop-start,len(s.rank))), axis=1)
                null[mouse_i,:,start:stop] += s.concordance_numerator(shifted)*weights[:,None]

    observed_group = np.median(observed, axis=0)
    if figure_fields is not None:
        if checked != set(figure_fields):
            raise ValueError("Archived figure roster mismatch")
        animals = {(r["animal"],r["feature"]): float(r["concordance"])
                   for r in read(FIG3 / "animal.csv") if r["scope"] == "eq3_matched"}
        group = {r["feature"]:float(r["median"])
                 for r in read(FIG3 / "group.csv") if r["scope"] == "eq3_matched"}
        np.testing.assert_allclose(.5+observed, [[animals[m,f] for f in FEATURES] for m in MICE],
                                   atol=1e-12, rtol=0)
        np.testing.assert_allclose(observed_group+.5, [group[f] for f in FEATURES], atol=1e-12, rtol=0)
    permuted_group = np.median(null,axis=0)
    extreme = np.sum(np.abs(permuted_group) >= np.abs(observed_group[:,None])-1e-12, axis=1)
    p = (extreme+1)/(REPEATS+1)
    order = np.argsort(p)
    adjusted = np.zeros(len(p))
    adjusted[order] = np.minimum(1,np.maximum.accumulate(p[order]*np.arange(len(p),0,-1)))
    analysis = "field" if figure_fields is not None else "field_and_exact_plane_set"
    results = []
    for j,feat in enumerate(FEATURES):
        if any(czi_counts[m,feat] == 0 for m in MICE):
            raise ValueError(f"No evaluable CZI in one or more mice for {feat}")
        results.append(dict(analysis=analysis,marker="DAPI",occupied_z=3,feature=feat,**coverage[feat],
                            CZI=sum(czi_counts[m,feat] for m in MICE),mice=len(MICE),
                            **{f"fraction_{m}":.5+observed[i,j] for i,m in enumerate(MICE)},
                            median_fraction=.5+observed_group[j],effect_pp=100*observed_group[j],
                            permutations=REPEATS,extreme=int(extreme[j]),p_mc_two_sided=p[j],
                            p_holm_two_features=adjusted[j]))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--returned",type=Path,default=RETURNED,help="Signed LOCAL field object tables")
    args = parser.parse_args()
    fields, hashes = load_inputs()
    figure_fields = {(field_key(r), r["feature"]):r for r in read(FIG3 / "field.csv.gz")
                     if r["scope"] == "eq3_matched"}
    results = calculate({k:[list(objects.values())] for k,objects in fields.items()}, figure_fields)
    results.extend(calculate(identical_planes(fields, args.returned)))
    metadata = dict(scope="Figure 3 eq3_matched, LOCAL, whole observed nine-plane window; conditional on four fixed brains.",
                    null_hypothesis="The joint distribution of measured background-corrected RAW intensities is invariant under independent permutations of nucleus labels within each comparable stratum, given selected objects and shape values.",
                    analysis_field="Published figure. Stratum is one field at exactly three occupied Z planes. Verify all evaluable field pair counts, concordances, 8 individual and 2 group estimates against the original; tolerance 1e-12.",
                    analysis_field_and_exact_plane_set="Axial sensitivity. Both members of a pair have the identical set of three acquired planes in the same field. Within each field combine numerators across eligible strata and divide by that field's total unequal-shape pairs. Nuclei only counted for strata giving eligible pairs; fields and CZI only counted if informative. Same equal field/CZI weights and median, reapplied to evaluable units.",
                    statistic="Two-sided absolute deviation of the median of four mouse concordances from 0.5. Ties in shape omitted, signal ties score 0.5. Equal fields per CZI and evaluable CZI per mouse.",
                    null_resampling="Whole intensity labels exchanged within each stratum using the same permutation for both outcomes. Empirical p=(extreme+1)/(repeats+1). Holm over the two figure 3 outcomes within each specification separately; second specification is exploratory sensitivity.",
                    limitations="XY location and exact three plane IDs are available in the signed per-field object tables. The additional specification controls the axial position. Unmodelled XY gradients, microanatomy, spatial correlations and dependence of segmentation/selection on native fluorescence can violate exchangeability. Fixed-field conditional inference cannot establish population association across mice, a disease effect, causation, equivalence or measurement validity.",
                    inputs_sha256=hashes,seed=SEED,repeats=REPEATS,numpy=np.__version__,generator="PCG64",
                    reference="https://pubmed.ncbi.nlm.nih.gov/21044043/",
                    sorted_field_order=["animal","czi","scene","mode"])
    OUT.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=OUT) as tmp:
        table=Path(tmp)/"dapi_conditional.csv"
        with table.open("w",encoding="utf8",newline="") as fp:
            writer=csv.DictWriter(fp,fieldnames=results[0],lineterminator="\n")
            writer.writeheader()
            writer.writerows(results)
        metadata["result_sha256"]=sha(table)
        receipt_out=Path(tmp)/"dapi_conditional.json"
        receipt_out.write_text(json.dumps(metadata,indent=2)+"\n",encoding="utf8")
        table.replace(OUT/table.name)
        receipt_out.replace(OUT/receipt_out.name)


if __name__ == "__main__":
    main()
