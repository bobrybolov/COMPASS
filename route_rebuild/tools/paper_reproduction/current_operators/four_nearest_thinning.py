"""Compare strict nearest-neighbour medians with equally populated within-field random subsets."""
from study_inputs import study_value
import argparse
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
from scipy.spatial.distance import cdist

OUT = Path(__file__).resolve().parents[1] / "07_tables/data/four_nearest_neighbors"
SEED = study_value('current.four_nearest_thinning.l14c7')
CHANNELS = ("TH", "NeuN", "DAPI", "pair")


def check(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def populations(field_points, pairs, window):
    groups = {ch:field_points.loc[field_points.channel == ch].set_index("id").sort_index()
              for ch in CHANNELS[:-1]}
    th = groups["TH"]
    neu = groups["NeuN"]
    coordinates = ["x", "y", "z"]
    lo = window[["inner_lower_"+axis for axis in coordinates]].to_numpy(float)
    hi = window[["inner_upper_"+axis for axis in coordinates]].to_numpy(float)
    midpoints = []
    for p in pairs.itertuples():
        if p.th_id not in th.index or p.neun_id not in neu.index:
            continue
        l = th.loc[p.th_id]
        r = neu.loc[p.neun_id]
        xyz = (l[coordinates].to_numpy(float) + r[coordinates].to_numpy(float)) / 2
        inner = np.all((lo <= xyz) & (xyz < hi))
        midpoints.append((p.th_id, *xyz, inner, bool(l.strict and r.strict)))
    groups["pair"] = pd.DataFrame(midpoints, columns=["id",*coordinates,"inner","strict"]).set_index("id").sort_index()
    return groups


def sample_stratum(population, keep, replicates, rng):
    if len(population) == keep:
        return np.broadcast_to(population, (replicates,keep))
    if keep == 0:
        return np.empty((replicates,0),dtype=int)
    # The keep smallest independent continuous uniforms give a uniform subset.
    keys = rng.random((replicates,len(population)))
    return population[np.argpartition(keys,keep-1,axis=1)[:,:keep]]


def distances_for_field(g, field, channel, seed, replicates):
    inner = g.inner.to_numpy(bool)
    strict = g.strict.to_numpy(bool)
    inside = np.flatnonzero(inner)
    outside = np.flatnonzero(~inner)
    fixed = np.flatnonzero(strict)
    focal = np.flatnonzero(strict & inner)
    ni, no = len(focal), int(strict.sum())-len(focal)
    coverage = dict(all_candidates=len(g),all_focal=len(inside),strict_candidates=ni+no,strict_focal=ni,
                    strict_outer=no,evaluable_focal=(ni if ni+no>1 else 0),evaluable_fields=int(ni>0 and ni+no>1),
                    fields_with_focal=int(ni>0),fields_with_candidates=int(ni+no>0),
                    fields_with_any_input=int(len(g)>0))
    if ni == 0 or ni+no == 1:
        return coverage, None, None
    xyz = g[["x","y","z"]].to_numpy(float)
    distances = cdist(xyz,xyz)
    np.fill_diagonal(distances,np.inf)
    observed = distances[np.ix_(focal,fixed)].min(axis=1)
    block_seed = int.from_bytes(hashlib.sha256(f"{seed}/{field}/{channel}".encode()).digest()[:study_value('current.four_nearest_thinning.l76c95')],"little")
    rng = np.random.default_rng(block_seed)
    anchor = sample_stratum(inside,ni,replicates,rng)
    outer = sample_stratum(outside,no,replicates,rng)
    retained = np.concatenate((anchor,outer),axis=1)
    # Candidates include the anchors. Their own (and only their own) diagonal is infinite.
    sims = np.empty((replicates,ni),dtype=float)
    for first in range(0,replicates,256):
        block = slice(first,min(first+256,replicates))
        sims[block] = distances[anchor[block,:,None],retained[block,None,:]].min(axis=2)
    check(np.isfinite(sims).all() and np.isfinite(observed).all(),field)
    return coverage, observed, sims


def run(folder,seed,replicates):
    check(replicates>=2,"At least two replicates needed")
    paths = {p:folder/p for p in ("points.csv.gz","windows.csv","pair_ids.csv.gz","animal.csv","receipt.json")}
    source_receipt = json.loads(paths["receipt.json"].read_bytes())
    for name,path in paths.items():
        if name != "receipt.json":
            check(sha(path)==source_receipt["files"][name],f"Input SHA differs: {name}")
    points = pd.read_csv(paths["points.csv.gz"],float_precision="round_trip")
    windows = pd.read_csv(paths["windows.csv"],float_precision="round_trip").set_index("field",verify_integrity=True)
    pairs = pd.read_csv(paths["pair_ids.csv.gz"])
    animal = pd.read_csv(paths["animal.csv"],float_precision="round_trip").set_index(["week","relation","qc"],verify_integrity=True)
    per_field = dict(tuple(points.groupby("field")))
    matched = dict(tuple(pairs.groupby("field")))
    check(len(windows)==study_value('current.four_nearest_thinning.l103c24') and set(per_field)<=set(windows.index) and set(matched)<=set(windows.index),"Field coverage")
    report = []
    for week,win in windows.groupby("week",sort=True):
        parts = {ch:[] for ch in CHANNELS}
        observed = {ch:[] for ch in CHANNELS}
        cover = {ch:[] for ch in CHANNELS}
        for field,w in win.sort_index().iterrows():
            field_points = per_field.get(field,points.iloc[:0])
            source = populations(field_points,matched.get(field,pairs.iloc[:0]),w)
            for channel in CHANNELS:
                counts,obs,sims = distances_for_field(source[channel],field,channel,seed,replicates)
                cover[channel].append(dict(czi=w.czi,**counts))
                if sims is not None:
                    parts[channel].append(sims)
                    observed[channel].append(obs)
        for channel in CHANNELS:
            rel = channel+"_"+channel
            subset = pd.DataFrame(cover[channel])
            actual = np.concatenate(observed[channel])
            draws = np.concatenate(parts[channel],axis=1)
            simulated = np.median(draws,axis=1)
            stats = animal.loc[week,rel,"UNION_4"]
            original = animal.loc[week,rel,"ALL"]
            check(draws.shape == (replicates,len(actual)),"Draw sizes differ")
            check(len(actual) == stats.n_with_neighbor == subset.evaluable_focal.sum() and
                  stats.n_anchor == subset.strict_focal.sum() and stats.fields_with_anchor==subset.fields_with_focal.sum() and
                  stats.fields_with_neighbor==subset.evaluable_fields.sum() and original.n_anchor==subset.all_focal.sum(),
                  f"Coverage mismatch: {week}/{channel}")
            median = float(np.median(actual))
            check(abs(median-stats.median_um)<1e-10,f"Strict reference mismatch: {week}/{channel}")
            qlo,mid,qhi = np.quantile(simulated,[.025,.5,.975])
            report.append(dict(week=week,relation=rel,mouse=win.animal.iloc[0],fields=len(win),
                               czi=win.czi.nunique(), czi_with_evaluable_focal=subset.loc[subset.evaluable_fields>0,"czi"].nunique(),
                               **subset.drop(columns="czi").sum().to_dict(),
                               original_all_median_um=original.median_um,observed_strict_median_um=median,
                               random_median_um=mid,random_p025_um=qlo,random_p975_um=qhi,
                               observed_minus_random_median_um=median-mid,
                               observed_relative_to_interval=("below" if median<qlo-1e-10 else "above" if median>qhi+1e-10 else "inside")))
        print(f"Week {week}: checked", flush=True)
    data = pd.DataFrame(report)
    check(len(data)==study_value('current.four_nearest_thinning.l143c21'),"Expected sixteen mouse-by-population estimates")
    with TemporaryDirectory(dir=folder) as tmp:
        tmp=Path(tmp)
        path=tmp/"thinning.csv"
        data.to_csv(path,index=False,float_format="%.17g")
        receipt = dict(branch="LOCAL",fields=len(windows),czi=int(windows.czi.nunique()),seed=seed,replicates=replicates,
                       simulation="Uniform samples without replacement of complete CORE anchors separately inside P10 and outside P10 in the same field; sizes equal the observed strict counts in each stratum. Independent RNG per field and marker via SHA-256 seed. Frozen matched-pair midpoints are sampled as units.",
                       statistic="Nearest Euclidean XYZ distance to a different retained candidate in the entire field. Only P10 focal points. Singleton fields have no measured distance. Each draw uses the median of all evaluable focal distances per mouse; pooled objects within mouse, separate animals.",
                       interpretation="Conditional simulation envelope under exchangeable retention within the two regions of each field, not a population interval or equivalence test. Marker shape, brightness, local density, and relative positions can influence actual retention.",
                       observed_validation="All 16 strict medians, anchor and measurable counts and field counts reproduce animal.csv. Per-draw coverage in every field is fixed by construction.",
                       file_sha256=sha(path), script_sha256=sha(Path(__file__)),
                       source_sha256={k:sha(v) for k,v in paths.items()})
        receipt_path=tmp/"thinning_receipt.json"
        receipt_path.write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+"\n")
        os.replace(path,folder/path.name); os.replace(receipt_path,folder/receipt_path.name)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data",type=Path,default=OUT)
    parser.add_argument("--seed",type=int,default=SEED)
    parser.add_argument("--replicates",type=int,default=study_value('current.four_nearest_thinning.l164c56'))
    args=parser.parse_args()
    run(args.data,args.seed,args.replicates)
