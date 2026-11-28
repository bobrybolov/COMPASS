"""Finite-frame repeated field sampling for the four COMPASS control mice."""
from study_inputs import study_value
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data"
INPUT = DATA / "four_sampling_inputs/fields.csv"
OUT = DATA / "four_sampling_design"
BATCH_SIZE = study_value('four_sampling_design.l14c13')
SEED = study_value('four_sampling_design.l15c7')
MARKERS = ("TH", "NeuN", "DAPI")
PROFILES = tuple(f"{m}_C{i}" for m in ("NeuN", "DAPI") for i in range(3))
ENDPOINTS = tuple("density_" + m for m in MARKERS) + PROFILES
COLUMNS = (tuple("n_" + m for m in MARKERS) + tuple("vol_" + m + "_um3" for m in MARKERS)
           + ("NeuN_eligible", "DAPI_eligible") + PROFILES)
DESIGNS = ("concentrated", "dispersed")
CONFIGS = (("all", "randomized", 24), ("all", "randomized", 12), ("all", "randomized", 48),
           ("all", "fixed", 24), ("unrestricted", "none", 24))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def csv_out(name, rows):
    if not rows:
        raise ValueError(f"No records for {name}")
    with (OUT / name).open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def ratio(totals):
    nums = totals[..., [0, 1, 2, study_value('four_sampling_design.l40c33'), study_value('four_sampling_design.l40c36'), study_value('four_sampling_design.l40c39'), study_value('four_sampling_design.l40c43'), study_value('four_sampling_design.l40c47'), study_value('four_sampling_design.l40c51')]]
    dens = totals[..., [3, study_value('four_sampling_design.l41c27'), study_value('four_sampling_design.l41c30'), study_value('four_sampling_design.l41c33'), study_value('four_sampling_design.l41c36'), study_value('four_sampling_design.l41c39'), study_value('four_sampling_design.l41c42'), study_value('four_sampling_design.l41c45'), study_value('four_sampling_design.l41c48')]]
    ret = np.full(nums.shape, np.nan)
    np.divide(nums, dens, out=ret, where=dens > 0)
    ret[..., :3] *= 1e9
    ret[..., 3:] *= 100
    return ret


def errors(totals, target):
    delta = ratio(totals) - target
    delta[..., :3] *= 100 / target[:3]
    return delta


def quotas(rng, capacities, budget, quota):
    """Common mode quotas per pair. Randomized rounding preserves proportional expectation exactly."""
    n = capacities.sum()
    if quota in ("fixed", "none"):
        base = capacities * budget // n
        residual = budget - base.sum()
        largest = np.argsort(-(capacities * budget % n), kind="stable")
        base[largest[:residual]] += 1
        return np.tile(base, (BATCH_SIZE, 1))
    perm = rng.random((BATCH_SIZE, len(capacities))).argsort(axis=1)
    prefix = np.cumsum(capacities[perm], axis=1)
    offset = rng.integers(n, size=(BATCH_SIZE, 1))
    cumulative = (prefix * budget + offset) // n
    counts = np.diff(cumulative, axis=1, prepend=0)
    return np.take_along_axis(counts, perm.argsort(axis=1), axis=1)


def file_counts(rng, sizes, draws):
    """Occupancy of clustered and evenly spaced positions on a randomized circular ordering."""
    capacity = sizes.sum()
    perm = rng.random((BATCH_SIZE, len(sizes))).argsort(axis=1)
    upper = sizes[perm].cumsum(axis=1)
    lower = upper - sizes[perm]
    origin = rng.integers(capacity, size=(BATCH_SIZE, 1))
    q = draws[:, None]
    low, high = lower - origin, upper - origin

    def block_cdf(bound):
        return (bound // capacity) * q + np.minimum(bound % capacity, q)

    def system_cdf(bound):
        return (bound * q + capacity - 1) // capacity

    sort = perm.argsort(axis=1)
    counts = np.stack([np.take_along_axis(fn(high) - fn(low), sort, axis=1)
                       for fn in (block_cdf, system_cdf)])
    if (counts < 0).any() or (counts > sizes).any() or not (counts.sum(axis=2) == draws).all():
        raise ValueError("CZI allocations violate capacities or budget")
    for i in range(3):
        k = int(draws[i])
        labels = np.repeat(perm[i], sizes[perm[i]])
        schedules = (np.arange(k), np.arange(k) * capacity // max(1, k))
        for d, positions in enumerate(schedules):
            actual = labels[(origin[i, 0] + positions) % capacity]
            if not np.array_equal(np.bincount(actual, minlength=len(sizes)), counts[d, i]):
                raise ValueError("Cyclic interval integration disagrees with explicit field positions")
    return counts


def batch(rows, scope, quota, budget, seedseq):
    rng = np.random.default_rng(seedseq)
    table = np.asarray([[float(r[c]) for c in COLUMNS] for r in rows])
    modes = sorted({r["mode_joint"] for r in rows})
    files = sorted({r["czi"] for r in rows})
    file_id = {c:i for i,c in enumerate(files)}
    groups = defaultdict(lambda: defaultdict(list))
    for i, r in enumerate(rows):
        groups[r["mode_joint"] if scope == "all" else "*"][r["czi"]].append(i)
    strata = sorted(groups)
    capacities = np.array([sum(map(len, groups[m].values())) for m in strata])
    picks = quotas(rng, capacities, budget, quota)
    if not (picks.sum(axis=1) == budget).all() or (picks > capacities).any():
        raise ValueError("Invalid common quotas")
    totals = np.zeros((2, BATCH_SIZE, len(COLUMNS)), dtype=float)
    by_file = np.zeros((2, BATCH_SIZE, len(files)), dtype=np.int16)
    frequency = np.zeros((2, len(rows)), dtype=int)
    examples = [[[] for _ in range(5)] for _ in range(2)]
    ix = np.arange(BATCH_SIZE)
    for j, mode in enumerate(strata):
        entries = sorted(groups[mode].items())
        sizes = np.array([len(ids) for _,ids in entries])
        allocation = file_counts(rng, sizes, picks[:,j])
        for l,(czi,ids) in enumerate(entries):
            ids = np.asarray(ids)
            # Shared random field priorities: identical draws within a CZI whenever its quotas agree.
            perm = rng.random((BATCH_SIZE,len(ids))).argsort(axis=1)
            prefix = np.cumsum(table[ids[perm]], axis=1)
            for d in range(2):
                count = allocation[d,:,l]
                by_file[d,:,file_id[czi]] += count
                sums = prefix[ix, np.maximum(count-1, 0)]
                totals[d] += np.where(count[:,None] > 0, sums, 0)
                selected = np.arange(len(ids)) < count[:,None]
                frequency[d,ids] += np.bincount(perm[selected], minlength=len(ids))
                for r in range(len(examples[d])):
                    examples[d][r].extend(ids[perm[r,:count[r]]].tolist())
    if not (by_file.sum(axis=2) == budget).all():
        raise ValueError("Duplicate CZI or incomplete field allocation")
    file_modes = {f:{r["mode_joint"] for r in rows if r["czi"]==f} for f in files}
    if any(len(t) != 1 for t in file_modes.values()):
        raise ValueError("Current archive expected one exact mode tuple per CZI")
    by_mode = np.stack([by_file[:,:, [i for i,f in enumerate(files) if m in file_modes[f]]].sum(axis=2)
                        for m in modes],axis=2)
    if scope == "all" and (not np.array_equal(by_mode[0],by_mode[1])
                           or not np.array_equal(by_mode[0],picks)):
        raise ValueError("Paired designs have different exact acquisition-mode counts")
    return totals,by_file,by_mode,frequency,examples


def summaries(rows, week, config, config_index, lists, portable):
    scope, quota, budget = config
    keys = dict(week=week, scope=scope, quota=quota, budget=budget)
    original = np.asarray([[float(r[c]) for c in COLUMNS] for r in rows])
    reference = ratio(original.sum(axis=0))
    if not np.isfinite(reference).all() or (reference[:3] <= 0).any():
        raise ValueError("Full-frame target not estimable")
    replications = [batch(rows,scope,quota,budget,np.random.SeedSequence([SEED,week,config_index,i]))
                    for i in range(2)]
    totals,by_file,by_mode = [np.concatenate([r[i] for r in replications],axis=1) for i in range(3)]
    field_frequency = sum(r[3] for r in replications)
    mode_labels = sorted(set(r["mode_joint"] for r in rows))
    n = 2 * BATCH_SIZE
    czi_coverage = (by_file>0).sum(axis=2)
    coverage_of_modes = (by_mode>0).sum(axis=2)
    delta = errors(totals,reference)
    if scope=="all" and quota=="randomized" and budget==study_value('four_sampling_design.l170c56'):
        portable[f"week{week}_totals"] = totals
        portable[f"week{week}_czi_counts"] = by_file
        portable[f"week{week}_czi_ids"] = np.array(sorted(set(r["czi"] for r in rows)))
    for d,design in enumerate(DESIGNS):
        key=dict(**keys,design=design)
        counts=czi_coverage[d]
        lists["coverage"].append(dict(**key,n_draws=n,full_czi=by_file.shape[2],full_modes=len(mode_labels),
             min_czi=counts.min(),p10_czi=np.quantile(counts,.10),median_czi=np.median(counts),
             p90_czi=np.quantile(counts,.90),max_czi=counts.max(),mean_czi=counts.mean(),
             median_modes=np.median(coverage_of_modes[d]),min_modes=coverage_of_modes[d].min(),
             max_modes=coverage_of_modes[d].max(),decrease_czi_vs_other=(counts<czi_coverage[1-d]).sum(),
             same_czi_as_other=(counts==czi_coverage[1-d]).sum(),increase_czi_vs_other=(counts>czi_coverage[1-d]).sum()))
        for i,field in enumerate(rows):
            mode=field["mode_joint"]
            fields_mode=sum(r["mode_joint"]==mode for r in rows)
            chance=(budget/len(rows) if quota!="fixed" else by_mode[d,0,mode_labels.index(mode)]/fields_mode)
            lists["inclusions"].append(dict(**key,field=field["field"],mode=mode,czi=field["czi"],
               n_samples_including=field_frequency[d,i],n_draws=n,design_probability=chance,
               observed_frequency=field_frequency[d,i]/n))
        for i,mode in enumerate(mode_labels):
            vals=by_mode[d,:,i]
            lists["quotas"].append(dict(**key,mode=mode,fields=sum(r["mode_joint"]==mode for r in rows),
               czi=len({r["czi"] for r in rows if r["mode_joint"]==mode}),min_fields=vals.min(),
               mean_fields=vals.mean(),max_fields=vals.max(),empty_draws=(vals==0).sum(),n_draws=n))
        for e,endpoint in enumerate(ENDPOINTS):
            values=delta[d,:,e]
            valid=values[np.isfinite(values)]
            unit="relative_percent" if e<3 else "percentage_points"
            row=dict(**key,endpoint=endpoint,unit=unit,reference=reference[e],n_draws=n,
                     n_valid=len(valid),n_missing=n-len(valid),median_signed=np.median(valid),
                     median_abs=np.median(np.abs(valid)),p90_abs=np.quantile(np.abs(valid),.90))
            lists["endpoints"].append(row)
            batches=[v[np.isfinite(v)] for v in np.split(values,2)]
            p90s=[np.quantile(np.abs(v),.9) for v in batches]
            lists["convergence"].append(dict(**key,endpoint=endpoint,draws_per_batch=BATCH_SIZE,
                        p90_first=p90s[0],p90_second=p90s[1],difference=p90s[1]-p90s[0],
                        n_valid_first=len(batches[0]),n_valid_second=len(batches[1])))
        for ix,indices in enumerate(replications[0][study_value('four_sampling_design.l208c52')][d]):
            if len(set(indices))!=budget or not np.allclose(original[indices].sum(axis=0),
                                            totals[d,ix],rtol=1e-12,atol=1e-8):
                raise ValueError("Archived example does not reproduce ratio inputs")
            lists["examples"].append(dict(**key,batch=0,draw=ix,n_czi=counts[ix],
                                     fields="|".join(rows[i]["field"] for i in sorted(indices))))
    for e,endpoint in enumerate(ENDPOINTS):
        values=np.abs(delta[:,:,e])
        left,right=values[:,np.isfinite(values).all(axis=0)]
        equal=np.isclose(left,right,rtol=1e-12,atol=1e-10)
        p90s=[np.nanquantile(v,.9) for v in values]
        lists["contrasts"].append(dict(**keys,endpoint=endpoint,common_valid=len(left),
             p90_concentrated=p90s[0],p90_dispersed=p90s[1],p90_reduction=p90s[0]-p90s[1],
             median_paired_reduction=np.median(left-right),fraction_dispersed_closer=np.mean((right<left)&~equal),
             fraction_equal=np.mean(equal),fraction_concentrated_closer=np.mean((left<right)&~equal)))
    print(week,scope,quota,budget,"complete",flush=True)


def main():
    rows=list(csv.DictReader(INPUT.open()))
    if len(rows)!=study_value('four_sampling_design.l228c18') or len({r["field"] for r in rows})!=study_value('four_sampling_design.l228c58'):
        raise ValueError(study_value('four_sampling_design.l229c25'))
    source=json.loads((INPUT.parent/"receipt.json").read_text())
    if sha(INPUT) not in json.dumps(source):
        raise ValueError("Input checksum differs from the field manifest")
    lists=defaultdict(list)
    portable=dict(columns=np.asarray(COLUMNS),designs=np.asarray(DESIGNS))
    for w in (1,4,6,8):
        animal=sorted([r for r in rows if int(r["week"])==w],key=lambda r:r["field"])
        for i,cfg in enumerate(CONFIGS):
            summaries(animal,w,cfg,i,lists,portable)
    OUT.mkdir(parents=True,exist_ok=True)
    for name,records in lists.items():
        csv_out(name+".csv",records)
    np.savez_compressed(OUT/"primary_draw_totals.npz", **portable)
    names=[name+".csv" for name in lists]+["primary_draw_totals.npz"]
    receipt=dict(source_fields=str(INPUT.relative_to(ROOT)),input_sha256=sha(INPUT),
         input_receipt_sha256=sha(INPUT.parent/"receipt.json"),script_sha256=sha(Path(__file__)),
         arrays="primary_draw_totals.npz includes both schemes, 24000 identical-budget paired rows per mouse; columns and CZI labels included",
         seed=SEED, numpy=np.__version__,draws_per_batch=BATCH_SIZE,batches=2,
         seed_rule="SeedSequence([seed,week,config index,batch index]); default_rng PCG64",
         config_order=CONFIGS, endpoints=ENDPOINTS,
         target="Ratio of full finite-frame sums for each mouse; LOCAL strict whole nine-layer measured volume in mm3; frozen BASE profile count / all eligible strict P10 objects in percent",
         quota="Randomized systematic rounding of proportional mode quotas with independent order and phase for each pair. Expected q in mode = budget * capacity / all fields. Fixed quotas use largest remainders, breaking ties by the sorted mode fingerprint.",
         design="Random permutation of CZI blocks per mode and per paired draw. Uniform integer circular start. Consecutive positions for concentrated, floor(j*N/q) offsets for dispersed. Shared random priorities within each CZI. A file is used only once per mouse/mode; its fields sampled without replacement. Both layouts have equal marginal inclusion q/N within mode, including small CZI.",
         error="Median signed, median absolute and 90th percentile absolute deviation on estimable draws only, linear percentile. Density relative percent, profile fractions percentage points. Zero denominator omitted and counted; zero numerator retained.",
         boundary="Repetitions randomize existing fields of each individual animal. Four mice give four individual estimates. CZI treated as acquisition files. No out-of-frame inference, animal power calculation, confidence interval or re-fitting.",
         outputs={name:sha(OUT/name) for name in names})
    (OUT/"receipt.json").write_text(json.dumps(receipt,indent=2,ensure_ascii=False)+"\n")


if __name__=="__main__":
    main()
