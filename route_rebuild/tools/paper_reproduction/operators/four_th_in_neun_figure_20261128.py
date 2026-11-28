"""Plot verified whole-soma and regional TH contrasts from matched NeuN somata."""
from study_inputs import study_value

import hashlib
import json

import matplotlib.pyplot as plt

from four_th_neun_radial_figure import example_panel
from plot_four_three_z_20261128 import (
    DATA, HIGHLIGHT, INK, MUTED, REF, RULE, TEAL, WEEKS, fmt, label, line,
    marker, new_page, records, save, scale,
)

STEM = "F02_group_th_in_neun"
WHOLE = "four_th_in_neun_20261128"
RADIAL = "four_th_neun_radial"
OCHRE = "#955021"
SLATE = "#546A80"
SOURCE_COUNTS = ("fields", "czi", "strata", "pairs", "n_qualified", "n_reference")


def verified_rows(directory, comparators):
    folder = DATA / directory
    receipt = json.loads((folder / "receipt_compare.json").read_text())
    digest = hashlib.sha256((folder / "animal.csv").read_bytes()).hexdigest()
    if receipt["branch"] != "LOCAL" or receipt["artifacts"]["animal.csv"] != digest:
        raise ValueError(f"Unverified animal estimates in {directory}")
    selected = [row for row in records(directory) if row["scope"] == "ge3" and
                row["comparator"] in comparators]
    by_key = {(int(row["week"]), row["comparator"]): row for row in selected}
    if len(selected) != len(by_key) or set(by_key) != {(w, key) for w in WEEKS for key in comparators}:
        raise ValueError(f"Unexpected study cohort or repeated comparisons in {directory}")
    return by_key


def study_data():
    whole = verified_rows(WHOLE, {"zero", "not_qualified"})
    radial = verified_rows(RADIAL, {"zero"})
    for week in WEEKS:
        first = whole[week, "zero"]
        second = radial[week, "zero"]
        if any(first[key] != second[key] for key in SOURCE_COUNTS + ("animal",)):
            raise ValueError(f"Different common support for whole soma and regional comparison, {week}")
    return whole, radial


def proportion(row, key):
    value = float(row[key])
    if not 0 <= value <= 1:
        raise ValueError(f"Invalid {key} for {row['animal']}")
    return value


def heading(ax, y, letter, title):
    label(ax, 12, y, letter, 10.7, bold=True, color=HIGHLIGHT)
    label(ax, 29, y, title, 10.5, bold=True)


def make_scale(ax, xmin, xmax, y_ticks, bottom):
    for tick in (0, 25, 50, 75, 100):
        x = scale(tick, 0, 100, xmin, xmax)
        is_midline = tick == study_value('four_th_in_neun_figure_20261128.l62c29')
        label(ax, x, y_ticks, f"{tick}%", 7.3, ha="center", color=MUTED)
        line(ax, x, x, y_ticks+8, bottom, REF if is_midline else RULE,
             .95 if is_midline else .5, (0, (3, 2)) if is_midline else "-")

    def position(p):
        return scale(p, 0, 1, xmin, xmax)

    return position


def whole_soma_panel(ax, data):
    heading(ax, 223, study_value('four_th_in_neun_figure_20261128.l74c21'), study_value('four_th_in_neun_figure_20261128.l74c27'))
    label(ax, 12, 239, study_value('four_th_in_neun_figure_20261128.l75c23'), 8.2)
    marker(ax, 16, 256, "o", TEAL, TEAL, 5.1)
    label(ax, 25, 256, study_value('four_th_in_neun_figure_20261128.l77c23'), 7.95)
    marker(ax, 255, 256, "D", "white", OCHRE, 4.8)
    label(ax, 264, 256, study_value('four_th_in_neun_figure_20261128.l79c24'), 7.95)
    pos = make_scale(ax, 61, 235, 280, 422)
    label(ax, 12, 280, study_value('four_th_in_neun_figure_20261128.l81c23'), 7.9, bold=True)
    label(ax, 272, 280, study_value('four_th_in_neun_figure_20261128.l82c24'), 7.7, ha="center", bold=True)
    label(ax, 361, 273, study_value('four_th_in_neun_figure_20261128.l83c24'), 7.75, ha="center", bold=True)
    line(ax, 307, 411, 279, 279)
    for x, caption in ((333, study_value('four_th_in_neun_figure_20261128.l85c29')), (389, study_value('four_th_in_neun_figure_20261128.l85c53'))):
        label(ax, x, 286, caption, 7.35, ha="center")
    label(ax, 448, 280, study_value('four_th_in_neun_figure_20261128.l87c24'), 7.6, bold=True, ha="center")
    label(ax, 485, 280, "CZI", 7.6, bold=True, ha="center")

    for i, week in enumerate(WEEKS):
        top = 301 + 34*i
        label(ax, 12, top+6, (f'{week}' + study_value('four_th_in_neun_figure_20261128.l92c29part1')), 8.6)
        for j, (key, shape, color) in enumerate((("zero", "o", TEAL), ("not_qualified", "D", OCHRE))):
            y = top + j*12
            row = data[week, key]
            prob = proportion(row, "p_net")
            marker(ax, pos(prob), y, shape, color if j == 0 else "white", color, 4.95)
            label(ax, 272, y, fmt(100*prob), 8.5, bold=j == 0, color=color, ha="center")
            for x, k in ((333, "n_qualified"), (389, "n_reference"), (448, "fields"), (485, "czi")):
                label(ax, x, y, row[k], 8.1, ha="center")
        if i < len(WEEKS)-1:
            line(ax, 12, 498, top+22.5, top+22.5, width=.38)
    label(ax, 12, 436, study_value('four_th_in_neun_figure_20261128.l103c23'), 7.8, color=MUTED)


def compartment_panel(ax, data):
    heading(ax, 465, study_value('four_th_in_neun_figure_20261128.l107c21'), study_value('four_th_in_neun_figure_20261128.l107c27'))
    label(ax, 12, 482, study_value('four_th_in_neun_figure_20261128.l108c23'), 8.1)
    marker(ax, 16, 499, "s", SLATE, SLATE, 5.1)
    label(ax, 25, 499, study_value('four_th_in_neun_figure_20261128.l110c23'), 8.0)
    marker(ax, 161, 499, "^", "white", SLATE, 5.1)
    label(ax, 170, 499, study_value('four_th_in_neun_figure_20261128.l112c24'), 8.0)
    pos = make_scale(ax, 61, 293, 520, 617)
    label(ax, 12, 520, study_value('four_th_in_neun_figure_20261128.l114c23'), 7.95, bold=True)
    label(ax, 396, 514, study_value('four_th_in_neun_figure_20261128.l115c24'), 7.7, ha="center", bold=True)
    label(ax, 348, 526, study_value('four_th_in_neun_figure_20261128.l116c24'), 7.7, ha="center")
    label(ax, 443, 526, study_value('four_th_in_neun_figure_20261128.l117c24'), 7.7, ha="center")
    for i, week in enumerate(WEEKS):
        row = data[week, "zero"]
        center = proportion(row, "p_core_qualified_gt_reference")
        rim = proportion(row, "p_rim_qualified_gt_reference")
        y = 541 + 22*i
        label(ax, 12, y, (f'{week}' + study_value('four_th_in_neun_figure_20261128.l123c25part1')), 8.6)
        line(ax, pos(center), pos(rim), y-3, y+3, SLATE, 1.05)
        marker(ax, pos(center), y-3, "s", SLATE, SLATE, 4.8)
        marker(ax, pos(rim), y+3, "^", "white", SLATE, 5.1)
        label(ax, 348, y, fmt(100*center), 8.5, ha="center")
        label(ax, 443, y, fmt(100*rim), 8.5, ha="center")
    line(ax, 12, 498, 624, 624)
    label(ax, 12, 637, study_value('four_th_in_neun_figure_20261128.l130c23'), 7.5, color=MUTED)
    label(ax, 12, 649, study_value('four_th_in_neun_figure_20261128.l131c23'), 7.5, color=MUTED)


def figure():
    whole, regional = study_data()
    info = json.loads((DATA / RADIAL / "example.json").read_text())
    fig, ax = new_page(660, STEM)
    plt.rcParams["image.composite_image"] = False
    title = study_value('four_th_in_neun_figure_20261128.l139c12')
    label(ax, 12, 15, title, 13.5, bold=True)
    label(ax, 12, 32, study_value('four_th_in_neun_figure_20261128.l141c22'), 8.1, color=MUTED)
    example_panel(ax, info)
    line(ax, 12, 498, 208, 208)
    whole_soma_panel(ax, whole)
    line(ax, 12, 498, 450, 450)
    compartment_panel(ax, regional)
    return fig, title


if __name__ == "__main__":
    save(figure, STEM)
