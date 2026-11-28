"""Render the two animal-level 3-plane comparisons for the COMPASS manuscript."""
from study_inputs import study_value
import argparse
import csv
import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data"
NEUN = "F04_group_th_partner_3z"
DAPI = "F06_group_dapi_brightness_3z"
WEEKS = (1, 4, 6, 8)
FEATURES = ("volume_um3", "axis_ratio_L1_L2")
WIDTH = 510
INK = "#1C373B"
MUTED = "#485F62"
RULE = "#D5E0DF"
REF = "#648185"
TEAL = "#235E66"
LIGHT = "#72ADA6"
HIGHLIGHT = "#186B70"


def records(dirname, filename="animal.csv"):
    with (DATA / dirname / filename).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def fmt(value, signed=False):
    if abs(value) < .05:
        value = 0
    out = f"{value:+.1f}" if signed and value else f"{value:.1f}"
    return out.replace("-", "−").replace(".", ",")


def new_page(height, stem):
    plt.rcParams.update({"font.family": "DejaVu Sans", "svg.fonttype": "none",
                         "svg.hashsalt": stem, "pdf.fonttype": 42})
    fig = plt.figure(figsize=(WIDTH / 72, height / 72), facecolor="white")
    ax = fig.add_axes((0, 0, 1, 1), xlim=(0, WIDTH), ylim=(height, 0))
    ax.set_axis_off()
    return fig, ax


def label(ax, x, y, value, size=8.2, *, bold=False, color=INK, ha="left"):
    return ax.text(x, y, value, fontsize=size, fontweight="bold" if bold else "normal",
                   color=color, ha=ha, va="center", zorder=4)


def line(ax, x0, x1, y0, y1, color=RULE, width=.65, style="-"):
    ax.plot((x0, x1), (y0, y1), color=color, lw=width, ls=style,
            solid_capstyle="round", zorder=1)


def marker(ax, x, y, shape, face, edge, size=4.7):
    ax.plot(x, y, marker=shape, markersize=size, mec=edge, mfc=face,
            mew=1.05, ls="none", zorder=3)


def scale(value, lo, hi, x0, x1):
    return x0 + (x1 - x0) * (value - lo) / (hi - lo)


def render_neun():
    rows = sorted(records("four_neun_three_z_20261128"), key=lambda r: int(r["weeks"]))
    if [int(r["weeks"]) for r in rows] != list(WEEKS):
        raise ValueError("Expected four mouse summaries in NeuN table")
    size = sorted(records("four_neun_three_z_20261128", "size_sensitivity.csv"),
                  key=lambda r: int(r["weeks"]))
    if [r["animal"] for r in size] != [r["animal"] for r in rows]:
        raise ValueError("Size sensitivity and primary analysis have different animal IDs")
    total_fields = sum(int(r["fields"]) for r in rows)
    total_czi = sum(int(r["czi"]) for r in rows)
    title = study_value('plot_four_three_z_20261128.l78c12')
    fig, ax = new_page(449, NEUN)
    label(ax, 12, 16, title, 14, bold=True)
    label(ax, 12, 36, study_value('plot_four_three_z_20261128.l81c22'), 10, bold=True, color=HIGHLIGHT)
    label(ax, 27, 36, (study_value('plot_four_three_z_20261128.l82c22part0') + f'{total_fields}' + study_value('plot_four_three_z_20261128.l82c22part2') + f'{total_czi}' + study_value('plot_four_three_z_20261128.l82c22part4')), 8.8, bold=True)
    marker(ax, 16, 55, "o", TEAL, TEAL)
    label(ax, 24, 55, study_value('plot_four_three_z_20261128.l84c22'), 8.1)
    marker(ax, 196, 55, "s", LIGHT, TEAL)
    label(ax, 204, 55, study_value('plot_four_three_z_20261128.l86c23'), 8.1)
    line(ax, 12, 498, 68, 68)

    label(ax, 12, 82, study_value('plot_four_three_z_20261128.l89c22'), 8.2, bold=True)
    label(ax, 72, 82, study_value('plot_four_three_z_20261128.l90c22'), 8.6, bold=True)
    label(ax, 253, 82, study_value('plot_four_three_z_20261128.l91c23'), 8.6, bold=True)
    label(ax, 443, 82, study_value('plot_four_three_z_20261128.l92c23'), 8.6, bold=True, ha="center")
    label(ax, 427, 99, "C0", 8.2, bold=True, color=TEAL, ha="center")
    label(ax, 479, 99, "C1", 8.2, bold=True, color=TEAL, ha="center")
    proportions = (float(r[f"balanced_fraction_C{k}"]) * 100 for r in rows for k in (0, 1))
    vmax = max(proportions)
    share_hi = next(limit for limit in (10, 20, 30, 40, 50, 60, 80, 100) if vmax <= limit)
    maximal = max(abs(float(r[col])) for r in rows for col in
                  ("delta_C1_minus_C0_pp", "loo_min_pp", "loo_max_pp"))
    dmax = max(5, math.ceil(maximal / 5) * 5)
    sharepos = lambda value: scale(value, 0, share_hi, 72, 234)
    deltapos = lambda value: scale(value, -dmax, dmax, 255, 342)
    for tick in (0, share_hi / 2, share_hi):
        x = sharepos(tick)
        label(ax, x, 99, f"{tick:g}", 7.2, color=MUTED, ha="center")
        line(ax, x, x, 108, 201)
    for tick in (-dmax, 0, dmax):
        x = deltapos(tick)
        label(ax, x, 99, (f"{tick:+d}" if tick else "0").replace("-", "−"),
              7.2, color=MUTED, ha="center")
        line(ax, x, x, 108, 201, REF if tick == 0 else RULE, .8 if tick == 0 else .55,
             (0, (3, 2)) if tick == 0 else "-")
    for row_index, r in enumerate(rows):
        y = 118 + 24 * row_index
        a, b = (float(r[f"balanced_fraction_C{k}"]) * 100 for k in (0, 1))
        delta = float(r["delta_C1_minus_C0_pp"])
        if not math.isclose(b - a, delta, abs_tol=.00001):
            raise ValueError(f"Conflicting weighted contrast in {r['animal']}")
        label(ax, 12, y, (f"{r['weeks']}" + study_value('plot_four_three_z_20261128.l119c25part1')), 8.6)
        x0, x1 = sharepos(a), sharepos(b)
        line(ax, x0, x1, y - 1.8, y + 1.8, "#789396", 1.25)
        marker(ax, x0, y - 1.8, "o", TEAL, TEAL)
        marker(ax, x1, y + 1.8, "s", LIGHT, TEAL)
        l, h = [deltapos(float(r[col])) for col in ("loo_min_pp", "loo_max_pp")]
        line(ax, l, h, y, y, TEAL, 1.15)
        for x in (l, h):
            line(ax, x, x, y - 2.3, y + 2.3, TEAL, .8)
        marker(ax, deltapos(delta), y, "D", TEAL, TEAL, 4.1)
        label(ax, 386, y, fmt(delta, signed=True), 8.4, bold=True, ha="right")
        for k, x in ((0, 427), (1, 479)):
            qualified, n = int(r[f"qualified_C{k}"]), int(r[f"N_C{k}"])
            if not 0 <= qualified <= n or n == 0:
                raise ValueError("Invalid raw partner counts")
            label(ax, x, y, f"{qualified}/{n}", 8.3, ha="center")
    line(ax, 12, 498, 205, 205)
    label(ax, 12, 217, study_value('plot_four_three_z_20261128.l136c23'), 7.55)
    label(ax, 12, 230, study_value('plot_four_three_z_20261128.l137c23'), 7.55, color=MUTED)
    line(ax, 12, 498, 242, 242)

    label(ax, 12, 256, study_value('plot_four_three_z_20261128.l140c23'), 10, bold=True, color=HIGHLIGHT)
    label(ax, 27, 256, study_value('plot_four_three_z_20261128.l141c23'), 9.4, bold=True)
    nfields = sum(int(r["fields"]) for r in size)
    pairs = sum(int(r["pairs"]) for r in size)
    label(ax, 12, 275, (f'{nfields}' + study_value('plot_four_three_z_20261128.l144c23part1') + f'{total_fields}' + study_value('plot_four_three_z_20261128.l144c23part3') + f'{pairs}' + study_value('plot_four_three_z_20261128.l144c23part5')), 8.1)

    label(ax, 12, 297, study_value('plot_four_three_z_20261128.l146c23'), 8.2, bold=True)
    label(ax, 70, 297, study_value('plot_four_three_z_20261128.l147c23'), 8.5, bold=True)
    label(ax, 276, 297, study_value('plot_four_three_z_20261128.l148c24'), 8.0, bold=True, ha="center")
    label(ax, 362, 297, study_value('plot_four_three_z_20261128.l149c24'), 8.0, bold=True, ha="center")
    label(ax, 431, 297, study_value('plot_four_three_z_20261128.l150c24'), 8.0, bold=True, ha="center")
    label(ax, 480, 297, study_value('plot_four_three_z_20261128.l151c24'), 8.0, bold=True, ha="center")
    marker(ax, 276, 309, "o", "white", MUTED, 4)
    marker(ax, 362, 309, "D", "#96501F", "#96501F", 4)
    pos = lambda value: scale(value, -dmax, dmax, 72, 228)
    for tick in (-dmax, 0, dmax):
        x = pos(tick)
        label(ax, x, 310, (f"{tick:+d}" if tick else "0").replace("-", "−"),
              7.3, ha="center", color=MUTED)
        line(ax, x, x, 318, 401, REF if tick == 0 else RULE, .8 if tick == 0 else .55,
             (0, (3, 2)) if tick == 0 else "-")
    for wi, r in enumerate(size):
        no_size = float(r["unrestricted_delta_same_fields_pp"])
        with_size = float(r["size_matched_delta_pp"])
        if max(abs(no_size), abs(with_size)) > dmax or int(r["fields"]) > int(rows[wi]["fields"]):
            raise ValueError("Sensitivity plot would exceed its scale or primary field coverage")
        y = 328 + 21 * wi
        label(ax, 12, y, (f"{r['weeks']}" + study_value('plot_four_three_z_20261128.l167c25part1')), 8.6)
        line(ax, pos(no_size), pos(with_size), y - 1.7, y + 1.7, "#869799", 1.2)
        marker(ax, pos(no_size), y - 1.7, "o", "white", MUTED)
        marker(ax, pos(with_size), y + 1.7, "D", "#96501F", "#96501F", 4.1)
        label(ax, 276, y, fmt(no_size, signed=True), 8.4, ha="center")
        label(ax, 362, y, fmt(with_size, signed=True), 8.4, ha="center", bold=True)
        label(ax, 431, y, r["fields"], 8.2, ha="center")
        label(ax, 480, y, r["pairs"], 8.2, ha="center")
    line(ax, 12, 498, 405, 405)
    label(ax, 12, 418, study_value('plot_four_three_z_20261128.l176c23'), 7.35)
    label(ax, 12, 433, study_value('plot_four_three_z_20261128.l177c23'), 7.35, color=MUTED)
    return fig, title


def render_dapi():
    rows = records("four_dapi_three_z_20261128")
    data = {(int(row["week"]), row["feature"], row["scope"]): row for row in rows}
    if len(data) != len(rows):
        raise ValueError("Duplicate mouse, feature and depth combination")
    title = study_value('plot_four_three_z_20261128.l186c12')
    fig, ax = new_page(281, DAPI)
    label(ax, 12, 16, title, 12.8, bold=True)
    label(ax, 12, 36, study_value('plot_four_three_z_20261128.l189c22'), 8.35)
    marker(ax, 16, 55, "o", "white", MUTED)
    label(ax, 25, 55, study_value('plot_four_three_z_20261128.l191c22'), 8)
    marker(ax, 226, 55, "D", HIGHLIGHT, HIGHLIGHT, 4.4)
    label(ax, 235, 55, study_value('plot_four_three_z_20261128.l193c23'), 8)
    line(ax, 12, 498, 69, 69)
    ranges = [float(data[w,f,s]["concordance"]) * 100 for w in WEEKS for f in FEATURES
              for s in ("ge3_matched", "eq3_matched")]
    ranges.extend(float(data[w,f,"eq3_matched"][k]) * 100 for w in WEEKS for f in FEATURES
                  for k in ("leave_czi_out_min", "leave_czi_out_max"))
    radius = max(10, 10 * math.ceil(max(abs(p - 50) for p in ranges) / 10))
    lo, hi = 50 - radius, 50 + radius
    for f_index, (feature, subtitle) in enumerate(zip(FEATURES, (study_value('plot_four_three_z_20261128.l201c65'), study_value('plot_four_three_z_20261128.l201c96')))):
        x0 = 63 if f_index == 0 else 291
        label(ax, x0, 84, subtitle, 10, bold=True)
        pos = lambda value: scale(value, lo, hi, x0, x0 + 115)
        for tick in (lo, 50, hi):
            x = pos(tick)
            label(ax, x, 100, f"{tick:.0f}", 7.4, ha="center", color=MUTED)
            line(ax, x, x, 109, 201, REF if tick == study_value('plot_four_three_z_20261128.l208c52') else RULE,
                 .8 if tick == study_value('plot_four_three_z_20261128.l209c31') else .6, (0, (3, 2)) if tick == study_value('plot_four_three_z_20261128.l209c66') else "-")
        label(ax, x0 + 159, 100, "≥3 Z  /  3 Z", 7.6, ha="center", color=MUTED)
        for wi, week in enumerate(WEEKS):
            a, b = (data[week,feature,s] for s in ("ge3_matched", "eq3_matched"))
            if any(a[k] != b[k] for k in ("czi_evaluable", "fields_evaluable")):
                raise ValueError("Unmatched field sets in plot inputs")
            pa, pb = float(a["concordance"]) * 100, float(b["concordance"]) * 100
            y = 118 + 24 * wi
            if f_index == 0:
                label(ax, 12, y, (f'{week}' + study_value('plot_four_three_z_20261128.l218c33part1')), 8.6)
            l, h = (pos(float(b[k]) * 100) for k in ("leave_czi_out_min", "leave_czi_out_max"))
            line(ax, l, h, y + 2, y + 2, TEAL, 1.15)
            for x in (l, h):
                line(ax, x, x, y, y + 4, TEAL, .8)
            line(ax, pos(pa), pos(pb), y - 2, y + 2, "#7F9696", 1.25)
            marker(ax, pos(pa), y - 2, "o", "white", MUTED)
            marker(ax, pos(pb), y + 2, "D", HIGHLIGHT, HIGHLIGHT, 4.4)
            label(ax, x0 + 159, y, f"{fmt(pa)} / {fmt(pb)}", 8, ha="center")
    label(ax, 12, 100, study_value('plot_four_three_z_20261128.l227c23'), 7.8, bold=True)
    line(ax, 12, 498, 205, 205)
    label(ax, 12, 220, study_value('plot_four_three_z_20261128.l229c23'), 7.25)
    label(ax, 12, 235, study_value('plot_four_three_z_20261128.l230c23'), 7.25, color=MUTED)
    label(ax, 12, 250, study_value('plot_four_three_z_20261128.l231c23'), 7.0, color=MUTED)
    case = data[study_value('plot_four_three_z_20261128.l232c16'),FEATURES[1],"eq3_matched"]
    bounds = [fmt(float(case[k]) * 100) for k in ("leave_czi_out_min", "leave_czi_out_max")]
    label(ax, 12, 265, (study_value('plot_four_three_z_20261128.l234c23part0') + f'{bounds[0]}' + study_value('plot_four_three_z_20261128.l234c23part2') + f'{bounds[1]}' + '%.'), 7.4)
    return fig, title


def save(build, stem):
    fig, title = build()
    try:
        fig.savefig(ROOT / "06_figures/export" / f"{stem}.svg",
                    metadata={"Title": title, "Date": None})
        fig.savefig(ROOT / "build" / f"{stem}.pdf",
                    metadata={"Title": title, "CreationDate": None})
    finally:
        plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--figure", choices=("neun", "dapi", "both"), default="both")
    selected = parser.parse_args().figure
    if selected in ("neun", "both"):
        save(render_neun, NEUN)
    if selected in ("dapi", "both"):
        save(render_dapi, DAPI)
