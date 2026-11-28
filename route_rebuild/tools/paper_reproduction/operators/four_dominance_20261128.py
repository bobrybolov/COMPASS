"""Summarize archived COMPASS profile assignments and the robustness of their ranks."""

from __future__ import annotations
from study_inputs import study_value

import csv
import gzip
import hashlib
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import Normalize
from matplotlib.patches import Rectangle

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data"
OUT = DATA / "four_dominance_20261128"
FIG = ROOT / "06_figures/export/four_dominance_synthesis_20261128.svg"
MICE = {study_value('four_dominance_20261128.l25c8'): 1, study_value('four_dominance_20261128.l25c21'): 4, study_value('four_dominance_20261128.l25c34'): 6, study_value('four_dominance_20261128.l25c49'): 8}
CHANNEL = {"488_soma": "TH", "647_soma": "NeuN", "DAPI_nucleus": "DAPI"}
SPACES = ("MORPHOLOGY", "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE")
FEATURES = (
    "volume_um3",
    "axis_ratio_L1_L2",
    "axis_ratio_L2_L3",
    "acquired_Z",
    "bbox_extent",
    "sphericity",
    "relative_q_net_percentile",
)
ELIGIBLE = "eligible"


def checked_file(directory, filename, expected):
    path = directory / filename
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Checksum mismatch: {path}")
    return path


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(name, rows):
    with (OUT / name).open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def rank(counts, component):
    if not counts or max(counts.values()) == 0:
        return None
    return 1 + sum(v > counts[component] for v in counts.values())


def tally_assignments(path, excluded):
    by_source = defaultdict(lambda: defaultdict(Counter))
    held_out = defaultdict(Counter)
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if not all(r[k] == "True" for k in ("inner", "strict", "eligible")):
                continue
            key = r["target"], r["space"], r["animal"]
            bins = [by_source[key][r["czi"]]]
            if r["reference_source"] == "False" and r["czi"] not in excluded:
                bins.append(held_out[key])
            for counts in bins:
                counts[ELIGIBLE] += 1
                if r["component"] != "":
                    counts[int(r["component"])] += 1
    return by_source, held_out


def percent(a, b):
    return 100 * a / b if b else None


def analyse_branch(branch):
    raw = DATA / ('four_profiles_' + f'{branch}' + study_value('four_dominance_20261128.l88c17part2'))
    estimates = DATA / ('four_profile_estimates_' + f'{branch}' + study_value('four_dominance_20261128.l89c23part2'))
    receipt = json.loads((raw / "receipt.json").read_text())
    assert receipt["fields"] == study_value('four_dominance_20261128.l91c32') and receipt["CHECK_used_for_selection"] is False
    files = receipt["artifacts"]
    split = json.loads(
        checked_file(raw, "field-split.json", files["field-split.json"]).read_text()
    )
    by_source, heldout = tally_assignments(
        checked_file(raw, "assignments.csv.gz", files["assignments.csv.gz"]),
        set(split["excludes_check_CZI"]),
    )
    coverage = read_csv(checked_file(raw, "coverage.csv", files["coverage.csv"]))
    ereceipt = json.loads((estimates / "receipt.json").read_text())
    measurements = read_csv(
        checked_file(estimates, "components.csv", ereceipt["files"]["components.csv"])
    )
    lookup_cov = {
        (r["target"], r["space"], r["animal"], r["zone"], r["qc"]): r for r in coverage
    }
    measurements_by_key = defaultdict(list)
    for r in measurements:
        measurements_by_key[
            r["target"], r["space"], r["animal"], r["zone"], r["qc"]
        ].append(r)
    summary, source_stability, availability, conditions = [], [], [], []
    for target, label in CHANNEL.items():
        for space in SPACES:
            filename = f"{target}-{space}.json"
            model = json.loads(checked_file(raw, filename, files[filename]).read_text())
            fit = model["result"]["model"]
            k = int(fit["components"]) if fit else 0
            for animal, week in MICE.items():
                key = (target, space, animal)
                ident = dict(
                    branch=branch, marker=label, features=space, mouse=animal, week=week
                )
                entry = lookup_cov[(*key, "inner", "UNION_4")]
                total = int(entry["eligible"])
                ns = int(entry["assigned"])
                czi_counts = by_source[key]
                summed = sum(czi_counts.values(), Counter())
                assert (
                    summed[ELIGIBLE] == total and sum(summed[i] for i in range(k)) == ns
                )
                hold = heldout[key]
                availability.append(
                    dict(
                        **ident,
                        model=model["id"],
                        fit_state=model["result"]["state"],
                        fitted_components=k,
                        strict_anchors=int(entry["all_anchors"]),
                        eligible=total,
                        assigned=ns,
                        unassigned=total - ns,
                        eligible_CZI=len(czi_counts),
                        nonreference_nonCHECK_eligible=hold[ELIGIBLE],
                    )
                )
                for geom, qc in (
                    ("inner", "UNION_4"),
                    ("whole", "UNION_4"),
                    ("edge", "UNION_4"),
                    ("inner", "ALL_IDS"),
                ):
                    values = measurements_by_key[(*key, geom, qc)]
                    nums = {
                        int(x["component"]): int(x["assigned_count"] or 0)
                        for x in values
                    }
                    for r in values:
                        i = int(r["component"])
                        den = int(r["eligible"])
                        n = nums[i]
                        rk = rank(nums, i)
                        conditions.append(
                            dict(
                                **ident,
                                area=geom,
                                qc=qc,
                                component=i,
                                N=n if den else None,
                                eligible=den,
                                percent_eligible=percent(n, den),
                                rank=rk,
                            )
                        )
                        if (geom, qc) != ("inner", "UNION_4"):
                            continue
                        assert summed[i] == n
                        hold_rank = rank({j: hold[j] for j in range(k)}, i)
                        loos = []
                        for czi, ex in sorted(czi_counts.items()):
                            e = den - ex[ELIGIBLE]
                            sub = {j: summed[j] - ex[j] for j in range(k)}
                            srank = rank(sub, i)
                            if srank is None or e <= 0:
                                continue
                            value = percent(sub[i], e)
                            loos.append((srank, value))
                            source_stability.append(
                                dict(
                                    **ident,
                                    component=i,
                                    excluded_CZI=czi,
                                    N=sub[i],
                                    eligible=e,
                                    percent_eligible=value,
                                    rank=srank,
                                )
                            )
                        profile = dict(
                            **ident,
                            component=i,
                            fitted_components=k,
                            profile_status=r["profile_status"],
                            N=n if den else None,
                            eligible=den,
                            assigned=ns,
                            all_strict_anchors=int(entry["all_anchors"]),
                            percent_eligible=percent(n, den),
                            percent_assigned=percent(n, ns),
                            rank=rk,
                            n_rank1_ties=(
                                sum(x == max(nums.values()) for x in nums.values())
                                if ns
                                else None
                            ),
                            positive_fields=r["fields"],
                            positive_CZI=r["czi"],
                            eligible_CZI=len(czi_counts),
                            positive_modes=r["modes"],
                            largest_CZI_share=r["max_czi_fraction"],
                            largest_mode_share=r["max_mode_fraction"],
                            heldout_N=hold[i] if hold[ELIGIBLE] else None,
                            heldout_eligible=hold[ELIGIBLE],
                            heldout_rank=hold_rank,
                            loo_rank1=sum(s == 1 for s, _ in loos),
                            loo_testable=len(loos),
                            loo_min_percent=min((x for _, x in loos), default=None),
                            loo_max_percent=max((x for _, x in loos), default=None),
                        )
                        for f in FEATURES:
                            profile[f + "_median"] = r[f + "_median"]
                        summary.append(profile)
    return summary, source_stability, availability, conditions


def aggregate(animals):
    groups = defaultdict(list)
    for r in animals:
        groups[r["branch"], r["marker"], r["features"], r["component"]].append(r)
    out = []
    for (branch, marker, features, component), group in groups.items():
        usable = [r for r in group if r["eligible"] > 0]
        vals = [r["percent_eligible"] for r in usable]
        out.append(
            dict(
                branch=branch,
                marker=marker,
                features=features,
                component=component,
                assessable_mice=len(usable),
                mice_with_profile=sum(r["N"] > 0 for r in usable),
                mice_sole_rank1=sum(
                    r["rank"] == 1 and r["n_rank1_ties"] == 1 for r in usable
                ),
                mice_with_rank1_including_ties=sum(r["rank"] == 1 for r in usable),
                average_percent_equal_mice=statistics.mean(vals),
                median_percent_equal_mice=statistics.median(vals),
                min_individual_percent=min(vals),
                max_individual_percent=max(vals),
            )
        )
    for r in out:
        peers = [
            x
            for x in out
            if (x["branch"], x["marker"], x["features"])
            == (r["branch"], r["marker"], r["features"])
        ]
        r["rank_by_equal_mouse_mean"] = 1 + sum(
            x["average_percent_equal_mice"] > r["average_percent_equal_mice"]
            for x in peers
        )
    return out


def figure(rows, cover):
    plt.rcParams.update(
        {
            "svg.fonttype": "none",
            "svg.hashsalt": "dominance-four-20261128",
            "font.size": 9,
        }
    )
    fig, axes = plt.subplots(3, 4, figsize=(13.1, 8.6))
    fig.subplots_adjust(
        left=0.095, right=0.95, top=0.84, bottom=0.20, wspace=0.32, hspace=0.45
    )
    cmap = plt.get_cmap("Blues")
    cmap.set_bad("#eff0ef")
    norm = Normalize(0, 100)
    for i, marker in enumerate(CHANNEL.values()):
        for j, (space, branch) in enumerate(
            [(s, b) for s in SPACES for b in ("BASE", "LOCAL")]
        ):
            ax = axes[i, j]
            cov = [
                c
                for c in cover
                if (c["marker"], c["features"], c["branch"]) == (marker, space, branch)
            ]
            k = cov[0]["fitted_components"]
            mat = np.full((max(k, 1), 4), np.nan)
            lookup = {}
            for r in rows:
                if (r["marker"], r["features"], r["branch"]) != (marker, space, branch):
                    continue
                h = list(MICE).index(r["mouse"])
                mat[r["component"], h] = (
                    r["percent_eligible"]
                    if r["percent_eligible"] is not None
                    else np.nan
                )
                lookup[r["component"], h] = r
            for y in range(mat.shape[0]):
                for x in range(4):
                    val = mat[y, x]
                    color = cmap(norm(val)) if np.isfinite(val) else "#eff0ef"
                    ax.add_patch(
                        Rectangle(
                            (x - 0.5, y - 0.5),
                            1,
                            1,
                            facecolor=color,
                            edgecolor="white",
                            linewidth=0.45,
                        )
                    )
            ax.set_xlim(-0.5, 3.5)
            ax.set_ylim(mat.shape[0] - 0.5, -0.5)
            if k:
                for y in range(k):
                    for x in range(4):
                        r = lookup[y, x]
                        if np.isfinite(mat[y, x]):
                            v = mat[y, x]
                            ax.text(
                                x,
                                y,
                                f"{v:.0f}",
                                va="center",
                                ha="center",
                                color="white" if v >= study_value('four_dominance_20261128.l343c54') else "#162638",
                                fontsize=8,
                            )
                            if r["rank"] == 1:
                                ax.add_patch(
                                    Rectangle(
                                        (x - 0.47, y - 0.43),
                                        0.94,
                                        0.86,
                                        fill=False,
                                        edgecolor="#c55b12",
                                        linewidth=1.6,
                                    )
                                )
                        else:
                            ax.text(x, y, "—", ha="center", va="center", color="#666")
            else:
                ax.text(
                    1.5,
                    0,
                    study_value('four_dominance_20261128.l363c20'),
                    ha="center",
                    va="center",
                    fontsize=10,
                )
            ax.set_yticks(range(k), [f"C{x}" for x in range(k)])
            ax.set_xticks(range(4), [str(w) for w in MICE.values()])
            ax.tick_params(length=0, pad=3)
            for spine in ax.spines.values():
                spine.set_visible(False)
            if j == 0:
                ax.set_ylabel(marker, fontsize=13, labelpad=11, fontweight="bold")
            if i == 0:
                ax.set_title(
                    (study_value('four_dominance_20261128.l377c21') if space == SPACES[0] else study_value('four_dominance_20261128.l377c61'))
                    + " · "
                    + branch,
                    fontsize=11,
                )
    fig.text(
        0.052,
        0.966,
        study_value('four_dominance_20261128.l385c8'),
        fontsize=20,
        weight="bold",
        va="top",
    )
    fig.text(
        0.052,
        0.91,
        study_value('four_dominance_20261128.l393c8'),
        fontsize=11,
    )
    fig.text(
        0.052,
        0.12,
        study_value('four_dominance_20261128.l399c8'),
        fontsize=10,
    )
    fig.text(
        0.052,
        0.081,
        study_value('four_dominance_20261128.l405c8'),
        fontsize=10,
    )
    fig.text(
        0.052,
        0.042,
        study_value('four_dominance_20261128.l411c8'),
        fontsize=10,
    )
    fig.savefig(FIG, metadata={"Date": None})
    plt.close(fig)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    rows, stability, coverage, conditions = [], [], [], []
    for branch in ("BASE", "LOCAL"):
        for target, result in zip(
            (rows, stability, coverage, conditions), analyse_branch(branch)
        ):
            target.extend(result)
    write_csv("animal_components.csv", rows)
    write_csv("animal_coverage.csv", coverage)
    write_csv("equal_mouse_summary.csv", aggregate(rows))
    write_csv("leave_one_CZI.csv", stability)
    write_csv("domain_qc_sensitivity.csv", conditions)
    figure(rows, coverage)


if __name__ == "__main__":
    main()
