"""Exploratory animal-level checks for the six figures in the SNc Results."""
from study_inputs import study_value
import csv
from itertools import combinations, permutations, product
from math import comb
from pathlib import Path
from statistics import mean, median

from scipy.stats import rankdata, ttest_1samp


DATA = Path(__file__).resolve().parents[1] / "07_tables/data"
OUT = DATA / "results_significance_audit"
WEEKS = (1, 4, 6, 8)
ANIMALS = (study_value('current.results_significance_audit.l14c11'), study_value('current.results_significance_audit.l14c21'), study_value('current.results_significance_audit.l14c31'), study_value('current.results_significance_audit.l14c43'))
CHANNELS = ("TH", "NeuN", "DAPI")


def selected(source, **criteria):
    with (DATA / source).open(encoding="utf-8", newline="") as handle:
        return [r for r in csv.DictReader(handle) if all(r[k] == v for k, v in criteria.items())]


def per_mouse(rows, value):
    result = {}
    for row in rows:
        week = int(row["week"]) if "week" in row else WEEKS[ANIMALS.index(row["animal"])]
        if week in result:
            raise ValueError(f"Duplicate animal summary for week {week}")
        result[week] = value(row)
    if set(result) != set(WEEKS):
        raise ValueError(f"Incomplete cohort: {result.keys()}")
    return [result[week] for week in WEEKS]


def difference(left, right):
    return [a - b for a, b in zip(left, right, strict=True)]


def save(filename, rows):
    with (OUT / filename).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def sign_result(figure, contrast, values):
    positive = sum(v > 0 for v in values)
    negative = sum(v < 0 for v in values)
    n = positive + negative
    tail = sum(comb(n, i) for i in range(min(positive, negative) + 1))
    p = min(1.0, 2 * tail / 2**n) if n else None
    return dict(figure=figure, contrast=contrast, unit="percentage_points",
                **{f"week_{w}": v for w, v in zip(WEEKS, values, strict=True)},
                median=median(values), positive=positive, negative=negative,
                ties=len(values) - n, p_sign_two_sided_unadjusted=p)


def mouse_checks():
    rows = []
    for feature in ("volume_um3", "axis_ratio_L1_L2"):
        dapi = selected("four_dapi_three_z_20261128/animal.csv", scope="eq3_matched", feature=feature)
        values = per_mouse(dapi, lambda r: 100 * (float(r["concordance"]) - 0.5))
        rows.append(sign_result("main-03", f"DAPI_{feature}_over_half", values))

    association = dict(zone="inner", measure="TH_to_NeuN", state="qualified")
    fractions = []
    for stage in ("strict_anchors_all_partners", "all_anchors_all_partners"):
        anchors = selected(study_value('current.results_significance_audit.l68c27'), stage=stage, **association)
        fractions.append(per_mouse(anchors, lambda r: 100 * int(r["n"]) / int(r["n_anchor"])))
    rows.append(sign_result("main-04", "TH_to_NeuN_strict_minus_all", difference(*fractions)))

    neun = selected("four_th_in_neun_20261128/animal.csv", comparator="zero", scope="ge3")
    values = per_mouse(neun, lambda r: 100 * (float(r["p_net"]) - 0.5))
    rows.append(sign_result("main-05", "TH_in_NeuN_paired_rank_over_half", values))

    transitions = selected("four_th_check_transitions/animal.csv")
    gain = per_mouse(transitions, lambda r: 100 * (int(r["local_tp"]) - int(r["base_tp"])) / int(r["n_gt"]))
    rows.append(sign_result("main-06", "TH_recall_LOCAL_minus_BASE", gain))
    rates = []
    for half in ("high", "low"):
        signal = selected("four_th_check_signal/animal.csv", feature="net_adu", model="local", half=half)
        rates.append(per_mouse(signal, lambda r: 100 * float(r["mean_field_rate"])))
    rows.append(sign_result("main-06", "TH_LOCAL_recall_bright_minus_faint", difference(*rates)))
    save("mouse_contrasts.csv", rows)

    t = ttest_1samp(gain, 0, alternative="two-sided")
    interval = t.confidence_interval()
    save("recall_parametric_sensitivity.csv", [
        dict(contrast="TH_recall_LOCAL_minus_BASE", unit="percentage_points", n_mice=len(gain),
             mean=mean(gain), t=t.statistic, df=t.df, p_t_two_sided=t.pvalue,
             mean_ci95_low=interval.low, mean_ci95_high=interval.high)
    ])


def marker_checks():
    # Four blocks of three untied ranks. The sum of squared column rank sums is
    # an integer monotonically related to the Friedman statistic in this design.
    rank_orders = tuple(permutations((1, 2, 3)))
    def rank_score(blocks):
        return sum(sum(column) ** 2 for column in zip(*blocks))
    null = [rank_score(perm) for perm in product(rank_orders, repeat=len(WEEKS))]
    results = []
    for feature in ("volume_um3", "sphericity"):
        rows = selected("four_measurement_synthesis_20261128/physical-shape.csv",
                        branch="LOCAL", zone="inner_complete", qc="UNION_4", z="3", feature=feature)
        by_channel = [per_mouse([r for r in rows if r["channel"] == c], lambda r: float(r["median"]))
                      for c in CHANNELS]
        blocks = []
        for values in zip(*by_channel):
            if len(set(values)) != len(CHANNELS):
                raise ValueError("Untied-rank reference distribution cannot be used for tied medians")
            blocks.append(tuple(rankdata(values).astype(int)))
        observed = rank_score(blocks)
        n, k = len(WEEKS), len(CHANNELS)
        q = 12 * observed / (n * k * (k + 1)) - 3 * n * (k + 1)
        extreme = sum(score >= observed for score in null)
        results.append(dict(feature=feature, order="/".join(CHANNELS),
                            **{f"ranks_week_{w}": "/".join(map(str, b)) for w, b in zip(WEEKS, blocks)},
                            Q=q, W=q / (n * (k - 1)), extreme=extreme, permutations=len(null),
                            p_raw=extreme / len(null)))
    running = 0.0
    for i, row in enumerate(sorted(results, key=lambda r: r["p_raw"])):
        running = min(1.0, max(running, (len(results) - i) * row["p_raw"]))
        row["p_holm_two_features"] = running
    save("marker_omnibus.csv", results)


def profile_distances():
    rows = selected("four_dominance_20261128/animal_components.csv", branch="BASE", marker="NeuN",
                    features="MORPHOLOGY_PLUS_RELATIVE_PERCENTILE")
    compositions = {}
    for week in WEEKS:
        subset = sorted((r for r in rows if int(r["week"]) == week), key=lambda r: int(r["component"]))
        if [r["component"] for r in subset] != ["0", "1", "2"]:
            raise ValueError(f"Unexpected profile labels for {week}")
        denominators = {int(r["eligible"]) for r in subset}
        counts = [int(r["N"]) for r in subset]
        if len(denominators) != 1 or {int(r["assigned"]) for r in subset} != {sum(counts)}:
            raise ValueError(f"Inconsistent profile counts for {week}")
        total = denominators.pop()
        if total < sum(counts):
            raise ValueError(f"Fewer eligible than assigned cells for {week}")
        compositions[week] = [n / total for n in (*counts, total - sum(counts))]
    distances = []
    for a, b in combinations(WEEKS, 2):
        values = difference(compositions[a], compositions[b])
        distances.append(dict(week_a=a, week_b=b,
                              **{f"{k}_a_minus_b_pp": 100 * v
                                 for k, v in zip(("C0", "C1", "C2", "unassigned"), values)},
                              total_variation_percent=50 * sum(abs(v) for v in values)))
    save("neun_profile_distances.csv", distances)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    mouse_checks()
    marker_checks()
    profile_distances()
