"""Within-field 3D distances in the four LOCAL mouse projects, in physical micrometres."""
from study_inputs import study_value
import argparse
import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.spatial.distance import cdist

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data"
OUT = DATA / "four_nearest_neighbors"
RETURNED = Path(study_value('current.four_nearest_neighbors.l16c16'))
ROSTER = ROOT / study_value('current.four_nearest_neighbors.l17c16')
CHANNELS = {"488_soma": "TH", "647_soma": "NeuN", "DAPI_nucleus": "DAPI"}
RADIUS = 8.0
# Only the entry on the same channel or the frozen TH--NeuN correspondence is excluded.
COMPARISONS = {
    "TH_TH": ("TH", "TH", "self"),
    "NeuN_NeuN": ("NeuN", "NeuN", "self"),
    "DAPI_DAPI": ("DAPI", "DAPI", "self"),
    "pair_pair": ("pair", "pair", "self"),
    "TH_NeuN_other": ("TH", "NeuN", "partner"),
    "NeuN_TH_other": ("NeuN", "TH", "partner"),
    "TH_NeuN_any": ("TH", "NeuN", "none"),
    "NeuN_TH_any": ("NeuN", "TH", "none"),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_csv(frame, name):
    path = OUT / name
    tmp = path.with_name(name + ".tmp")
    compression = {"method": "gzip", "mtime": 0, "compresslevel": 5} if name.endswith(".gz") else None
    frame.to_csv(tmp, index=False, compression=compression, float_format="%.17g")
    tmp.replace(path)


def extract(archive):
    atlas = pd.read_csv(ROSTER, sep="\t").set_index("field", verify_integrity=True)
    proofs = json.loads((DATA / study_value('current.four_nearest_neighbors.l47c32')).read_bytes())["field_files"]
    assert len(proofs) == study_value('current.four_nearest_neighbors.l48c26') and set(atlas.index) == {p["scene"] for p in proofs}
    assert len(atlas.reset_index().drop_duplicates(["CZI_SHA256", "scene_zero_based"])) == study_value('current.four_nearest_neighbors.l49c91')

    def read_field(proof):
        field, animal = proof["scene"], proof["animal"]
        paths = [archive / stem / animal / (field + ".json.gz") for stem in ("biology", "extra-biology/LOCAL")]
        present = [p for p in paths if p.is_file()]
        assert len(present) == 1, field
        content = present[0].read_bytes()
        assert sha(content) == proof["sha256"], field
        d = json.loads(gzip.decompress(content))
        a = atlas.loc[field]
        assert (animal, field, a.CZI_SHA256, int(a.scene_zero_based)) == (
            d["animal"], d["scene"], d["source_sha256"], int(d["selectors"]["S"]))
        assert len(d["grid"]["core_source_z"]) == study_value('current.four_nearest_neighbors.l62c50') and len(d["grid"]["context_source_z"]) == study_value('current.four_nearest_neighbors.l62c94')
        assert set(d["channels"]) == set(CHANNELS)
        bounds = {f"{frame}_{side}_{axis}": v for frame in ("whole", "inner")
                  for side in ("lower", "upper")
                  for axis, v in zip("xyz", d["frames"][frame][side + "_xyz_um"])}
        objects = []
        for source, channel in CHANNELS.items():
            for o in d["channels"][source]["objects"]:
                if not (o["complete"] and o["core"]):
                    continue
                point = o["point"]
                assert len(point) == 3 and np.isfinite(point).all()
                strict = "TRUE" not in o["rules"].values()
                assert not strict or len(set(o["z"])) >= 3
                objects.append((field, channel, o["id"], *point, bool(o["inner"]), strict))
        return dict(field=field, animal=animal, week=int(a.week), czi=a.CZI_SHA256, **bounds), objects

    fields, points = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for f, cells in pool.map(read_field, proofs):
            fields.append(f)
            points.extend(cells)
    frame = pd.DataFrame(fields)
    pcs = pd.DataFrame(points, columns=["field", "channel", "id", "x", "y", "z", "inner", "strict"])
    assert not pcs.duplicated(["field", "channel", "id"]).any()
    assert len(frame.czi.unique()) == study_value('current.four_nearest_neighbors.l87c38')
    write_csv(frame, "windows.csv")
    write_csv(pcs, "points.csv.gz")


def nearest(distances, focal_ids, candidate_ids, omit):
    """First minimizing candidate (sorted label IDs break ties), including true zeros."""
    matrix = distances.copy()
    if omit:
        col_index = {key: j for j, key in enumerate(candidate_ids)}
        for i, focal in enumerate(focal_ids):
            skip = col_index.get(omit.get(focal))
            if skip is not None:
                matrix[i, skip] = np.inf
    if not len(candidate_ids):
        return np.full(len(focal_ids), np.nan), np.full(len(focal_ids), -1, dtype=int)
    which = matrix.argmin(axis=1)
    distance = matrix[np.arange(len(focal_ids)), which]
    unavailable = ~np.isfinite(distance)
    which[unavailable] = -1
    distance[unavailable] = np.nan
    return distance, which


def selfcheck():
    # Physical 3-4-5 triangle, distinct coincident points, no self, no partner and singletons.
    a = np.array([[0, 0, 0], [0, 0, 0], [0, 3, 4]])
    d = cdist(a, a)
    ids = [1, 2, 3]
    v, _ = nearest(d, ids, ids, dict(zip(ids, ids)))
    np.testing.assert_allclose(v, [0, 0, 5])
    v, pos = nearest(np.array([[1., 4.], [1., 4.]]), [1, 2], [7, 8], {1: 7})
    np.testing.assert_allclose(v, [4, 1])
    assert list(pos) == [1, 0]
    for arr, candidates in [(np.zeros((1, 0)), []), (np.zeros((1, 1)), [1])]:
        v, pos = nearest(arr, [1], candidates, {1: 1})
        assert np.isnan(v[0]) and pos[0] == -1


def field_distances(field, window, points, pair_rows):
    # Numeric local IDs in pair_ids are those of the original per-channel masks.
    lo = np.array([window["whole_lower_" + c] for c in "xyz"])
    hi = np.array([window["whole_upper_" + c] for c in "xyz"])
    ilo = np.array([window["inner_lower_" + c] for c in "xyz"])
    ihi = np.array([window["inner_upper_" + c] for c in "xyz"])
    populations = {name: points[points.channel == name].set_index("id").sort_index()
                   for name in CHANNELS.values()}
    th, neu = populations["TH"], populations["NeuN"]
    tn = dict(zip(pair_rows.th_id, pair_rows.neun_id))
    nt = dict(zip(pair_rows.neun_id, pair_rows.th_id))
    assert len(tn) == len(nt) == len(pair_rows)
    pairs = []
    for t, n in sorted(tn.items()):
        if t not in th.index or n not in neu.index:
            continue
        left, right = th.loc[t], neu.loc[n]
        xyz = (left[["x", "y", "z"]].to_numpy(float) + right[["x", "y", "z"]].to_numpy(float)) / 2
        inside = bool(np.all(xyz >= ilo) and np.all(xyz < ihi))
        pairs.append((t, *xyz, inside, bool(left.strict and right.strict)))
    # A pair is stable across QC stages and is keyed by its unique TH label.
    populations["pair"] = pd.DataFrame(pairs, columns=["id", "x", "y", "z", "inner", "strict"]).set_index("id")
    frames = []
    for qc in ("ALL", "UNION_4"):
        ready = {}
        for name, pop in populations.items():
            selected = pop if qc == "ALL" else pop.loc[pop.strict.astype(bool)]
            ready[name] = (selected.index.to_numpy(dtype=int), selected[["x", "y", "z"]].to_numpy(float),
                           selected.inner.to_numpy(dtype=bool))
        for relation, (src, dst, rule) in COMPARISONS.items():
            ids, locations, inner = ready[src]
            focal, xyz = ids[inner], locations[inner]
            if len(focal) == 0:
                continue
            dest, positions, _ = ready[dst]
            omit = {}
            if rule == "self":
                omit = dict(zip(focal, focal))
            elif rule == "partner":
                omit = tn if src == "TH" else nt
            distance, col = nearest(cdist(xyz, positions), focal, dest, omit)
            edge = np.minimum(xyz - lo, hi - xyz).min(axis=1)
            assert np.all(edge >= -1e-7)
            observed = col >= 0
            neighbor = np.full(len(focal), -1, dtype=int)
            neighbor[observed] = dest[col[observed]]
            frames.append(pd.DataFrame(dict(week=window.week, czi=window.czi, field=field, relation=relation,
                         qc=qc, anchor_id=focal, neighbor_id=neighbor, distance_um=distance, border_um=edge)))
    return frames


def summarize(g):
    d = g.distance_um.dropna()
    safe = g.border_um >= RADIUS
    close = safe & (g.distance_um <= RADIUS)
    # Empty observed candidate pools are genuine zero events for the guarded-radius statistic.
    return dict(n_anchor=len(g), n_with_neighbor=len(d), fields_with_anchor=g.field.nunique(),
                fields_with_neighbor=g.loc[g.distance_um.notna(), "field"].nunique(), czi_with_anchor=g.czi.nunique(),
                q25_um=d.quantile(.25), median_um=d.median(), q75_um=d.quantile(.75),
                radius_um=RADIUS, n_radius=int(safe.sum()), n_within_radius=int(close.sum()),
                frac_within_radius=float(close.sum()/safe.sum()) if safe.any() else np.nan)


def summarize_fixed_anchor(rows):
    keys = ["week", "czi", "field", "relation", "anchor_id"]
    common = rows.pivot(index=keys, columns="qc", values="distance_um")
    strict_ids = rows.loc[rows.qc == "UNION_4", keys].set_index(keys).index
    common = common.loc[strict_ids].reset_index()
    out = []
    for (week, relation), g in common.groupby(["week", "relation"]):
        assert not (g.ALL.isna() & g.UNION_4.notna()).any()
        paired = g.dropna(subset=["ALL", "UNION_4"])
        diff = paired.UNION_4 - paired.ALL
        assert (diff >= -1e-7).all(), (week, relation)
        out.append(dict(week=week, relation=relation, retained_anchor=len(g), both_measurable=len(paired),
                        lost_neighbor=int((g.ALL.notna() & g.UNION_4.isna()).sum()),
                        missing_both=int((g.ALL.isna() & g.UNION_4.isna()).sum()),
                        farther=int((diff > 1e-7).sum()), equal=int((abs(diff) <= 1e-7).sum()),
                        paired_median_change_um=diff.median()))
    return pd.DataFrame(out)



def partners_as_nearest(points, pairs, rows):
    """Distances within confirmed pairs versus nearest eligible opposite-channel object."""
    linked = pairs[["field", "th_id", "neun_id"]].copy()
    xyz = ["x", "y", "z"]
    for ch, key, code in [("TH", "th_id", "t"), ("NeuN", "neun_id", "n")]:
        selected = points.loc[points.channel == ch, ["field", "id", *xyz, "strict"]]
        names = {"id": key, **{col: f"{col}_{code}" for col in [*xyz, "strict"]}}
        linked = linked.merge(selected.rename(columns=names), on=["field", key], validate="one_to_one")
    left = linked[[col + "_t" for col in xyz]].to_numpy()
    right = linked[[col + "_n" for col in xyz]].to_numpy()
    linked["partner_distance"] = np.linalg.norm(left - right, axis=1)
    out = []
    for (week, relation, qc), g in rows.loc[rows.relation.str.endswith("_any")].groupby(["week", "relation", "qc"]):
        allowed = linked if qc == "ALL" else linked.loc[linked.strict_t & linked.strict_n]
        key = "th_id" if relation == "TH_NeuN_any" else "neun_id"
        found = g.merge(allowed[["field", key, "partner_distance"]].rename(columns={key:"anchor_id"}),
                        on=["field", "anchor_id"], validate="one_to_one")
        assert found.distance_um.notna().all() and (found.distance_um <= found.partner_distance + 1e-7).all()
        out.append(dict(week=week, relation=relation, qc=qc, n_anchor=len(g),
                        n_with_admissible_partner=len(found),
                        n_partner_is_nearest_including_ties=int(np.isclose(found.distance_um, found.partner_distance,
                                                                           rtol=0, atol=1e-7).sum()),
                        median_within_pair_distance_um=found.partner_distance.median()))
    return pd.DataFrame(out)

def analyze():
    points = pd.read_csv(OUT / "points.csv.gz", float_precision="round_trip")
    windows = pd.read_csv(OUT / "windows.csv", float_precision="round_trip").set_index("field")
    all_pairs = pd.read_csv(OUT / "pair_ids.csv.gz")
    assert set(all_pairs.field).issubset(windows.index)
    pts = dict(tuple(points.groupby("field", sort=False)))
    pairs = dict(tuple(all_pairs.groupby("field", sort=False)))
    rows = []
    for field, window in windows.iterrows():
        local_pairs = pairs.get(field, all_pairs.iloc[:0])
        assert local_pairs.animal.eq(window.animal).all()
        rows.extend(field_distances(field, window, pts.get(field, points.iloc[:0]), local_pairs))
    result = pd.concat(rows, ignore_index=True)
    # Reconcile all eligible individual-marker focal objects with the published P10 table.
    refs = pd.read_csv(DATA / study_value('current.four_nearest_neighbors.l248c30'))
    stage = {"ALL": "all_anchors_all_partners", "UNION_4": "strict_anchors_all_partners"}
    for (week, relation, qc), g in result.groupby(["week", "relation", "qc"]):
        marker = relation.split("_")[0]
        if relation not in ("TH_TH", "NeuN_NeuN", "DAPI_DAPI"):
            continue
        measure = {"TH":"TH_to_NeuN","NeuN":"NeuN_to_TH","DAPI":"DAPI_both"}[marker]
        mouse = windows[windows.week == week].animal.iloc[0]
        ref = refs[(refs.animal == mouse) & (refs.zone == "inner") & (refs.stage == stage[qc]) & (refs.measure == measure)]
        assert ref.n_anchor.nunique() == 1 and int(ref.n_anchor.iloc[0]) == len(g), (week, relation, qc, ref)
    estimates = []
    for (week, relation, qc), g in result.groupby(["week", "relation", "qc"]):
        stats = summarize(g)
        deletions = [g.loc[g.czi != czi, "distance_um"].median() for czi in windows.loc[windows.week == week, "czi"].unique()]
        estimates.append(dict(week=week, relation=relation, qc=qc, **stats,
                         leave_czi_median_min_um=np.nanmin(deletions), leave_czi_median_max_um=np.nanmax(deletions)))
    animal = pd.DataFrame(estimates)
    assert len(animal) == study_value('current.four_nearest_neighbors.l265c26') * len(COMPARISONS) * 2
    group = animal.groupby(["relation", "qc"],as_index=False).agg(
        mice=("week", "nunique"), median_um=("median_um","median"), min_um=("median_um","min"),
        max_um=("median_um","max"), median_frac_within_radius=("frac_within_radius","median"))
    wide = animal.pivot(index=["relation", "week"],columns="qc",values="median_um")
    diff = (wide.UNION_4 - wide.ALL).groupby(level="relation").median()
    group["median_paired_mouse_delta_um"] = group.relation.map(diff)
    write_csv(summarize_fixed_anchor(result), "retained_anchors.csv")
    write_csv(partners_as_nearest(points, all_pairs, result), "partners.csv")
    # Lists are in-field, permitting an audit of absent neighbours, ties and animal-level pooling.
    write_csv(result, "distances.csv.gz")
    write_csv(group, "group.csv")
    write_csv(animal, "animal.csv")
    evidence = dict(software="COMPASS 0.54.5rc3 LOCAL", fields=len(windows), czi=windows.czi.nunique(),
                    weeks=[1,4,6,8], unit="um", radius_um=RADIUS,
                    focal="complete P10", candidates="complete with anchor in whole nine-plane field",
                    center="center of physical bounding box; midpoint for frozen one-to-one TH--NeuN pairs",
                    all="no diagnostic exclusions", strict="UNION_4; both endpoints, both members of each pair",
                    source_roster_sha256=sha(ROSTER.read_bytes()),
                    measurement_receipt_sha256=sha((DATA/study_value('current.four_nearest_neighbors.l284c57')).read_bytes()),
                    files={p:sha((OUT/p).read_bytes()) for p in ("windows.csv","points.csv.gz","pair_ids.csv.gz",
                           "distances.csv.gz","retained_anchors.csv","partners.csv","animal.csv","group.csv")})
    (OUT/"receipt.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extract", action="store_true", help="Verify archive and write complete CORE point coordinates")
    parser.add_argument("--archive", type=Path, default=RETURNED)
    opts = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    selfcheck()
    if opts.extract:
        extract(opts.archive)
    else:
        analyze()
