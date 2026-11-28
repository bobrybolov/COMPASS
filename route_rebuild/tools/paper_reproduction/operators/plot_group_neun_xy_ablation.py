"""Render the four-mouse NeuN cross-section and profile refit comparison."""
from study_inputs import study_value
import csv
import gzip
import hashlib
import math
from pathlib import Path

import numpy as np
from matplotlib.collections import PolyCollection
from matplotlib.ticker import MaxNLocator

from plot_four_three_z_20261128 import (
    DATA, HIGHLIGHT, INK, MUTED, RULE, TEAL, WEEKS, label, line, marker, new_page,
    records, save, scale,
)

STEM = "F04_group_neun_xy_ablation"
XY = "four_neun_xy_sections"
FITS = "four_neun_z_ablation"
RETURNED = Path(study_value('plot_group_neun_xy_ablation.l20c16'))
PROFILES = {
    "0": ("o", "#235E66", study_value('plot_group_neun_xy_ablation.l22c26')),
    "1": ("s", "#72ADA6", study_value('plot_group_neun_xy_ablation.l23c26')),
    "2": ("D", "#AB682F", study_value('plot_group_neun_xy_ablation.l24c26')),
}
FEATURES = ("max_xy_area_um2", "xy_axis_ratio")
VARIANTS = ("no_z", "xy_only")


def russian(value, digits=1):
    return f"{value:.{digits}f}".replace(".", ",")


def component_examples(stats):
    """Show real sections from the 6-week mouse, nearest the class area median."""
    with gzip.open(DATA / XY / "objects.csv.gz", "rt", encoding="utf-8", newline="") as stream:
        objects = list(csv.DictReader(stream))
    sources = {(r["animal"], r["field"]): r for r in records(XY, "fields.csv")}
    examples = {}
    for component in PROFILES:
        row = stats[study_value('plot_group_neun_xy_ablation.l41c20'), component]
        candidates = [r for r in objects if int(r["week"]) == study_value('plot_group_neun_xy_ablation.l42c62') and r["component"] == component
                      and int(r["acquired_z"]) == study_value('plot_group_neun_xy_ablation.l43c50') and all(r[k] == "True" for k in ("inner", "strict", "complete", "eligible"))]
        if len(candidates) != int(row["n"]):
            raise ValueError(f"Section example selection differs from plotted C{component} cohort")
        area = float(row["median_max_xy_area_um2"])
        obj = min(candidates, key=lambda r: (abs(float(r["max_xy_area_um2"])-area), r["key"]))
        source = sources[obj["animal"], obj["field"]]
        mask_file = RETURNED / source["masks_path"]
        if hashlib.sha256(mask_file.read_bytes()).hexdigest() != source["masks_sha256"]:
            raise ValueError(f"Mask file changed for {obj['key']}")
        with np.load(mask_file, allow_pickle=False) as data:
            plane = list(map(int, data["source_Z"])).index(int(obj["max_source_z"]))
            mask = data["labels3D"][plane] == int(obj["label_id"])
        px, py = float(obj["pitch_x_um"]), float(obj["pitch_y_um"])
        if not np.isclose(mask.sum()*px*py, float(obj["max_xy_area_um2"])):
            raise ValueError("Displayed section differs from the measured maximum area")
        y, x = np.where(mask)
        examples[component] = (mask[y.min():y.max()+1, x.min():x.max()+1], px, py, obj)
    return examples


def silhouette(ax, x, y, section, zoom, color):
    """Union of exact, unrotated XY pixel footprints, drawn as vector scan lines."""
    mask, px, py, _obj = section
    dx, dy = px*zoom, py*zoom
    origin_x, origin_y = x-mask.shape[1]*dx/2, y-mask.shape[0]*dy/2
    bars = []
    for i, occupied in enumerate(mask):
        edges = np.flatnonzero(np.diff(np.r_[False, occupied, False].astype(int))).reshape(-1, 2)
        for a, b in edges:
            x0, x1 = origin_x+int(a)*dx, origin_x+int(b)*dx
            y0 = origin_y+i*dy
            bars.append(((x0, y0), (x1, y0), (x1, y0+dy), (x0, y0+dy)))
    poly = PolyCollection(bars, facecolors=color, edgecolors="none", antialiaseds=False)
    ax.add_collection(poly)


def panel_examples(ax, examples):
    label(ax, 12, 45, study_value('plot_group_neun_xy_ablation.l80c22'), 10.2, color=HIGHLIGHT, bold=True)
    label(ax, 28, 45, study_value('plot_group_neun_xy_ablation.l81c22'), 10.4, bold=True)
    dimensions = [(shape.shape[1]*px, shape.shape[0]*py) for shape, px, py, _ in examples.values()]
    zoom = min(61/max(x for x,y in dimensions), 49/max(y for x,y in dimensions))
    for i, (c, (shape, color, name)) in enumerate(PROFILES.items()):
        x = 53+91*i
        marker(ax, x-22, 65, shape, color, color, 4.2)
        label(ax, x-15, 65, name, 7.9)
        silhouette(ax, x+4, 103, examples[c], zoom, color)
        obj = examples[c][3]
        label(ax, x+4, 140, russian(float(obj["max_xy_area_um2"]))+study_value('plot_group_neun_xy_ablation.l90c67'), 8.1, ha="center")
    label(ax, 315, 76, study_value('plot_group_neun_xy_ablation.l91c23'), 8.7, bold=True)
    label(ax, 315, 91, study_value('plot_group_neun_xy_ablation.l92c23'), 7.9)
    label(ax, 315, 104, study_value('plot_group_neun_xy_ablation.l93c24'), 7.9)
    line(ax, 316, 316+5*zoom, 130, 130, INK, 2.1)
    label(ax, 322+5*zoom, 130, study_value('plot_group_neun_xy_ablation.l95c31'), 7.9)
    line(ax, 12, 498, 153, 153)


def section_stats():
    rows = records(XY, "animal.csv")
    stats = {(int(r["week"]), r["component"]):r for r in rows if r["component"] in PROFILES}
    if len(stats) != study_value('plot_group_neun_xy_ablation.l102c21'):
        raise ValueError("Expected four animals with three original classes in the exact-4-Z stratum")
    return stats


def panel_shape(ax, stats):
    label(ax, 12, 172, study_value('plot_group_neun_xy_ablation.l108c23'), 10.2, color=HIGHLIGHT, bold=True)
    label(ax, 28, 172, study_value('plot_group_neun_xy_ablation.l109c23'), 10.1, bold=True)
    label(ax, 12, 188, study_value('plot_group_neun_xy_ablation.l110c23'), 7.9, color=MUTED)
    label(ax, 12, 208, study_value('plot_group_neun_xy_ablation.l111c23'), 8.1, bold=True)
    label(ax, 480, 208, study_value('plot_group_neun_xy_ablation.l112c24'), 8.1, ha="center", bold=True)
    for i, feature in enumerate(FEATURES):
        x0, x1 = ((study_value('plot_group_neun_xy_ablation.l114c19'), study_value('plot_group_neun_xy_ablation.l114c23')), (study_value('plot_group_neun_xy_ablation.l114c30'), study_value('plot_group_neun_xy_ablation.l114c35')))[i]
        label(ax, x0, 208, (study_value('plot_group_neun_xy_ablation.l115c28'), study_value('plot_group_neun_xy_ablation.l115c56'))[i], 8.8, bold=True)
        minimum = min(float(r["q25_"+feature]) for r in stats.values())
        maximum = max(float(r["q75_"+feature]) for r in stats.values())
        lower = 0.0 if i == 0 else 1.0
        if minimum < lower-1e-9:
            raise ValueError("Incompatible limits for section measurement")
        ticks = MaxNLocator(nbins=4, steps=[1, 2, 2.5, 5, 10]).tick_values(lower, maximum)
        ticks = [v for v in ticks if v >= lower-1e-9]
        upper = ticks[-1]
        for t in ticks:
            x = scale(t, lower, upper, x0, x1)
            label(ax, x, 224, russian(t, 0 if i == 0 else 1), 7.2, color=MUTED, ha="center")
            line(ax, x, x, 232, 354, RULE, .55)
        for j, week in enumerate(WEEKS):
            center = 244+32*j
            if i == 0:
                label(ax, 12, center, (f'{week}' + study_value('plot_group_neun_xy_ablation.l131c38part1')), 8.4)
            for k, (c, (symbol, color, _)) in enumerate(PROFILES.items()):
                r = stats[week,c]
                q1, med, q3 = [float(r[prefix+feature]) for prefix in ("q25_", "median_", "q75_")]
                if not lower <= q1 <= med <= q3 <= upper:
                    raise ValueError("Invalid quartile interval")
                l, m, h = [scale(v, lower, upper, x0, x1) for v in (q1, med, q3)]
                y = center+8.9*(k-1)
                line(ax, l, h, y, y, color, 1.35)
                marker(ax, m, y, symbol, color, color, 4.1)
                if i == 0:
                    label(ax, 480, y, r["n"], 7.55, color=color if c != "1" else HIGHLIGHT,
                          bold=int(r["n"]) <= 3, ha="center")
    label(ax, 12, 369, study_value('plot_group_neun_xy_ablation.l144c23'), 7.45, color=MUTED)
    line(ax, 12, 498, 382, 382)


def refit_inputs():
    fits = {(int(r["week"]), r["variant"], r["depth"]):r
            for r in records(FITS, "animal.csv") if r["domain"] == "all"}
    for w in WEEKS:
        for v in VARIANTS:
            for d in ("all","4"):
                r = fits[w,v,d]
                if r["retention"] and r["purity"]:
                    n, old, new = map(int, (r["overlap"],r["old_large"],r["new_large"]))
                    if not (math.isclose(n/old, float(r["retention"]), abs_tol=1e-6)
                            and math.isclose(n/new, float(r["purity"]), abs_tol=1e-6)):
                        raise ValueError("Overlap fractions disagree with their denominators")
    return fits


def panel_refit(ax, fits):
    label(ax, 12, 401, study_value('plot_group_neun_xy_ablation.l164c23'), 10.2, color=HIGHLIGHT, bold=True)
    label(ax, 28, 401, study_value('plot_group_neun_xy_ablation.l165c23'), 10, bold=True)
    marker(ax, 16, 417, "o", "white", TEAL, 4.4)
    label(ax, 24, 417, study_value('plot_group_neun_xy_ablation.l167c23'), 7.9)
    marker(ax, 253, 417, "D", "#A8612E", "#A8612E", 4.1)
    label(ax, 262, 417, study_value('plot_group_neun_xy_ablation.l169c24'), 7.9)
    xstarts = (65, 170, 288, 393)
    for variant_index, variant in enumerate(VARIANTS):
        group = fits[WEEKS[0], variant, "all"]
        k = int(group["components"])
        heading = (study_value('plot_group_neun_xy_ablation.l174c19'), study_value('plot_group_neun_xy_ablation.l174c42'))[variant_index]
        heading += (' · ' + f'{k}' + study_value('plot_group_neun_xy_ablation.l175c19part2'))
        label(ax, sum(xstarts[2*variant_index:2*variant_index+2])/2+48, 438, heading, 8.6, bold=True, ha="center")
        line(ax, xstarts[2*variant_index]-7, xstarts[2*variant_index+1]+99, 448, 448, RULE)
        if k <= 1:
            xmid = sum(xstarts[2*variant_index:2*variant_index+2])/2 + 48
            label(ax, xmid, 492, study_value('plot_group_neun_xy_ablation.l180c33'), 8.3, bold=True, ha="center")
            label(ax, xmid, 507, study_value('plot_group_neun_xy_ablation.l181c33'), 7.8, ha="center")
            continue
        for depth_idx, depth in enumerate(("all", "4")):
            left = xstarts[2*variant_index+depth_idx]
            label(ax, left+44, 460, (study_value('plot_group_neun_xy_ablation.l185c37'),study_value('plot_group_neun_xy_ablation.l185c61'))[depth_idx], 8.15, ha="center")
            for i, w in enumerate(WEEKS):
                y = 481 + 29*i
                r = fits[w,variant,depth]
                if int(r["components"]) != k:
                    raise ValueError("Inconsistent model size within the cohort")
                n, before, after = map(int,(r["overlap"],r["old_large"],r["new_large"]))
                for offset, denom, mark, color, fill in ((-4.25,before,"o",TEAL,"white"), (4.25,after,"D","#A8612E","#A8612E")):
                    ycell = y+offset
                    if denom:
                        pos = left + 40 * n / denom
                        line(ax, left, left+40, ycell, ycell, RULE, 1.1)
                        marker(ax, pos, ycell, mark, fill, color, 3.7)
                        val = f"{n}/{denom}"
                    else:
                        val = "0/0"
                    label(ax, left+48, ycell, val, 7.6, color=color)
    for i,w in enumerate(WEEKS):
        label(ax, 12, 481+29*i, (f'{w}' + study_value('plot_group_neun_xy_ablation.l203c32part1')), 8.3)
    line(ax, 12, 498, 589, 589)
    label(ax, 12, 603, study_value('plot_group_neun_xy_ablation.l205c23'), 7.65)
    centers = [r for r in records(FITS, "training_centers.csv") if r["variant"] == "xy_only"]
    centers.sort(key=lambda row: -float(row["max_xy_area_um2"]))
    top, second = centers[:2]
    if top["largest_on_train"] != "1" or float(top["xy_axis_ratio"]) >= float(second["xy_axis_ratio"]):
        raise ValueError("XY model changed; review the comparison of its large components")
    label(ax, 12, 618, study_value('plot_group_neun_xy_ablation.l211c23'), 7.6, color=MUTED)
    label(ax, 12, 631, study_value('plot_group_neun_xy_ablation.l212c23'), 7.6, color=MUTED)
    area = [russian(float(r["max_xy_area_um2"])) for r in (top, second)]
    axes = [russian(float(r["xy_axis_ratio"]), 2) for r in (top, second)]
    label(ax, 12, 644, ('(' + f'{area[0]}' + study_value('plot_group_neun_xy_ablation.l215c23part2') + f'{area[1]}' + study_value('plot_group_neun_xy_ablation.l215c23part4') + f'{axes[0]}' + study_value('plot_group_neun_xy_ablation.l215c23part6') + f'{axes[1]}' + study_value('plot_group_neun_xy_ablation.l215c23part8')), 7.6, color=MUTED)


def render():
    stats = section_stats()
    fits = refit_inputs()
    examples = component_examples(stats)
    for w in WEEKS:
        if int(stats[w, "2"]["n"]) != int(fits[w, "baseline", "4"]["old_large"]):
            raise ValueError("Original C2 size differs between the two sources")
    fig, ax = new_page(657, STEM)
    title = study_value('plot_group_neun_xy_ablation.l226c12')
    label(ax, 12, 16, title, 13.5, bold=True)
    label(ax, 12, 31, study_value('plot_group_neun_xy_ablation.l228c22'), 7.9, color=MUTED)
    panel_examples(ax, examples)
    panel_shape(ax, stats)
    panel_refit(ax, fits)
    return fig, title


if __name__ == "__main__":
    save(render, STEM)
