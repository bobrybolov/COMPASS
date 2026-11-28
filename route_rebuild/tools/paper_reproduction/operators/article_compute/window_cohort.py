"""Summarize window selection on exactly the native fields admitted to the article."""
from study_inputs import study_value
from collections import defaultdict
import argparse
import csv
import json
from pathlib import Path

from window_publish import MARK, WEEKS, checksum, table
import matplotlib.pyplot as plt
import numpy as np


TOLERANCE = 1e-9
CONTRASTS = {
    "delta_central": study_value('window_cohort.l15c21'),
    "delta_mean": study_value('window_cohort.l16c18'),
}


def rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def materialize(paper, size):
    data = paper / "07_tables/data"
    windows = data / "four_window_photometry"
    domains = data / ("four_registered" if size == study_value('window_cohort.l28c51') else f"four_domains_LOCAL_{size}")
    destination = data / f"four_windows_{size}"
    destination.mkdir(exist_ok=True)
    source = json.loads((windows / "receipt.json").read_bytes())
    geometry = json.loads((domains / "receipt.json").read_bytes())
    for path, expected in [(windows / k, source["artifacts"][k]) for k in ("gains.csv", "windows.csv")] + [
        (domains / "raw-fields.csv", geometry["files"]["raw-fields.csv"])
    ]:
        if checksum(path) != expected:
            raise ValueError(f"Changed window or field source: {path.name}")
    field_sources = {(r["animal"], r["scene"], r["czi"]) for r in rows(domains / "raw-fields.csv")}
    if len(field_sources) != size or geometry["roster"] != size:
        raise ValueError("The measured fields do not resolve to one native CZI per field")
    fields = [(a, s, z) for a in WEEKS for a1, s, z in sorted(field_sources, key=lambda v:(v[2], v[1])) if a == a1]
    markers = list(MARK.values())
    summary = [r for r in rows(windows / "gains.csv") if (r["animal"], r["scene"], r["czi"]) in field_sources]
    expected = {(a, s, m) for a, s, _ in fields for m in markers}
    if len(summary) != len(expected) or {(r["animal"], r["scene"], r["channel"]) for r in summary} != expected:
        raise ValueError("Window measurements do not cover the exact accepted field–channel roster")
    groups = defaultdict(list)
    for r in summary:
        groups[r["animal"], r["channel"]].append(r)
    records = []
    for animal in WEEKS:
        for marker in markers:
            group = groups[animal, marker]
            matched = sum(r["matched"] == "True" for r in group)
            gaps = np.array([float(r["gap_to_best"]) for r in group if r["gap_to_best"]])
            if not np.isfinite(gaps).all() or (gaps < -TOLERANCE).any():
                raise ValueError("Invalid distance from the channel optimum")
            for contrast in CONTRASTS:
                v = np.array([float(r[contrast]) for r in group if r[contrast]])
                if not np.isfinite(v).all():
                    raise ValueError("A recorded window contrast is not finite")
                better, tied, worse = int((v > TOLERANCE).sum()), int((np.abs(v) <= TOLERANCE).sum()), int((v < -TOLERANCE).sum())
                if better + tied + worse != len(v):
                    raise ValueError("Incomplete window contrast")
                records.append(dict(animal=animal, week=WEEKS[animal], channel=marker, contrast=contrast,
                                    fields=len(group), observed=len(v), missing=len(group)-len(v), better=better,
                                    tied=tied, worse=worse, better_fraction=better/len(v) if len(v) else None,
                                    tied_fraction=tied/len(v) if len(v) else None, worse_fraction=worse/len(v) if len(v) else None,
                                    median_delta=float(np.median(v)) if len(v) else None, mean_delta=float(np.mean(v)) if len(v) else None,
                                    gap_observed=len(gaps), median_gap_to_best=float(np.median(gaps)) if len(gaps) else None,
                                    at_channel_max=int((np.abs(gaps) <= TOLERANCE).sum()), matches_current_P03=matched))
    table(destination / "animals.csv", records)

    heat = defaultdict(dict)
    for r in rows(windows / "windows.csv"):
        key = r["animal"], r["scene"], r["czi"]
        if key in field_sources and r["channel"] == "TH":
            start = int(r["start"])
            if start in heat[key]:
                raise ValueError("Repeated admissible start")
            heat[key][start] = float(r["H"])
    if set(heat) != field_sources:
        raise ValueError("Missing field from TH window heatmap")
    starts = sorted({s for candidates in heat.values() for s in candidates})
    matrix = np.array([[heat[k].get(s, np.nan) for s in starts] for k in fields])
    fig, axes = plt.subplots(2, 2, figsize=(12.5, 8.5), layout="constrained")
    cmap = plt.get_cmap("viridis").copy()
    cmap.set_bad("#ececec")
    ax = axes[0, 0]
    im = ax.imshow(matrix, aspect="auto", interpolation="nearest", cmap=cmap)
    ax.set(xticks=range(len(starts)), xticklabels=starts, xlabel=study_value('window_cohort.l91c65'), title=study_value('window_cohort.l91c125'))
    counts = [sum(k[0] == a for k in fields) for a in WEEKS]
    edges = np.cumsum([0] + counts)
    ax.set_yticks((edges[:-1]+edges[1:]-1) / 2, [(f'{w}' + study_value('window_cohort.l94c49part1') + f'{n}') for w, n in zip(WEEKS.values(), counts)])
    for y in edges[1:-1]:
        ax.axhline(y-.5, color="white", linewidth=.7)
    fig.colorbar(im, ax=ax, label=study_value('window_cohort.l97c34'))
    colors = ["#286e63", "#b3b6b8", "#ad533f"]
    per_group = [(a, m) for a in WEEKS for m in markers]
    labels = [(f'{WEEKS[a]}' + study_value('window_cohort.l100c14part1') + f'{m}') for a, m in per_group]
    ax = axes[0, 1]
    for i, m in enumerate(markers):
        pts = [100*r["at_channel_max"]/r["gap_observed"] if r["gap_observed"] else np.nan
               for r in records if r["channel"] == m and r["contrast"] == "delta_central"]
        ax.plot(range(4), pts, ".-", ms=8, color=["#286e63","#ad533f","#365f9b"][i], label=m)
    ax.set(xticks=range(4), xticklabels=list(WEEKS.values()), xlabel=study_value('window_cohort.l106c69'), ylabel=study_value('window_cohort.l106c102'),
           ylim=(0, 103), title=study_value('window_cohort.l107c32'))
    ax.legend(frameon=False)
    for ax, (contrast, title) in zip(axes[1], CONTRASTS.items()):
        selected = [r for r in records if r["contrast"] == contrast]
        left = np.zeros(len(selected))
        for name, label, color in zip(("better_fraction", "tied_fraction", "worse_fraction"),
                                      (study_value('window_cohort.l113c39'), study_value('window_cohort.l113c51'), study_value('window_cohort.l113c69')), colors):
            width = np.array([100*r[name] if r[name] is not None else np.nan for r in selected])
            ax.barh(range(len(labels)), width, left=left, color=color, label=label)
            left += width
        ax.set(yticks=range(len(labels)), yticklabels=labels, xlim=(0,100), xlabel=study_value('window_cohort.l117c83'), title=title)
        ax.invert_yaxis()
        ax.legend(loc="upper center", bbox_to_anchor=(.5,-.17), ncol=3, frameon=False)
    fig_path = paper / "06_figures/export" / f"four_window_cohort_{size}.svg"
    with plt.rc_context({"svg.hashsalt": f"COMPASS-WINDOW-{size}"}):
        fig.savefig(fig_path, metadata={"Date":None})
    plt.close(fig)
    result = dict(fields=size, sources=len({k[2] for k in fields}), channel_fields=len(summary),
                  fields_observed={a:len(groups[a, markers[0]]) for a in WEEKS},
                  equal_tolerance=TOLERANCE, inputs=dict(window_report=checksum(windows/"receipt.json"),
                  gains=source["artifacts"]["gains.csv"], windows=source["artifacts"]["windows.csv"],
                  cohort=checksum(domains/"receipt.json"), native_fields=geometry["files"]["raw-fields.csv"]),
                  table_sha256=checksum(destination/"animals.csv"), figure_sha256=checksum(fig_path))
    (destination / "receipt.json").write_text(json.dumps(result, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("paper", type=Path)
    parser.add_argument("size", type=int)
    args = parser.parse_args()
    print(materialize(args.paper, args.size))
