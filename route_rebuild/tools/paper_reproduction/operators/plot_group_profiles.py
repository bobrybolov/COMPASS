"""Plot NeuN and DAPI profiles and compare measured NeuN cross-sections at four Z planes."""
from study_inputs import study_value
from collections import defaultdict
from pathlib import Path
from statistics import median
import csv
import gzip
import json
import math

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

from four_dominance_20261128 import ELIGIBLE, tally_assignments
from plot_results_profiles import WEEKS, read_profiles

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / study_value('plot_group_profiles.l19c13')
STEM = "F04_group_profiles"
WIDTH, HEIGHT = 510, 365
INK = "#16363B"
MUTED = "#46595D"
RULE = "#D7DFDF"
PROFILE_COLORS = ("#235E66", "#72ADA6", "#CFA46E", "#E7ECEB")
MOUSE_MARKERS = (("o", False), ("s", True), ("^", False), ("D", True))


def verified_profiles():
    rows = read_profiles()
    split = json.loads((RAW / "field-split.json").read_text())
    source, held_out = tally_assignments(RAW / "assignments.csv.gz", set(split["excludes_check_CZI"]))
    for (marker, week, comp), row in rows.items():
        channel = "647_soma" if marker == "NeuN" else "DAPI_nucleus"
        key = channel, row["features"], row["mouse"]
        source_counts = list(source[key].values())
        actual = (sum(c[comp] for c in source_counts), sum(c[ELIGIBLE] for c in source_counts),
                  held_out[key][comp], held_out[key][ELIGIBLE])
        expected = tuple(int(row[col]) for col in ("N", "eligible", "heldout_N", "heldout_eligible"))
        if actual != expected:
            raise ValueError(f"Count discrepancy for {marker}, {week}, component {comp}: {actual} vs {expected}")
    return rows


def read_xy_sections():
    """Check the four-plane summaries against their archived per-object pixel areas."""
    source = ROOT / "07_tables/data/four_neun_xy_sections"
    areas = defaultdict(list)
    ids = defaultdict(set)
    with gzip.open(source / "objects.csv.gz", "rt", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["acquired_z"] != "4" or row["component"] == "unassigned":
                continue
            if any(row[flag] != "True" for flag in ("inner", "strict", "complete", "eligible")):
                continue
            key = int(row["week"]), int(row["component"])
            measured = int(row["max_xy_pixels"]) * float(row["pitch_x_um"]) * float(row["pitch_y_um"])
            if not math.isclose(measured, float(row["max_xy_area_um2"])):
                raise ValueError(f"XY area does not agree with physical pixel area: {row['key']}")
            areas[key].append(measured)
            ids[key].add(row["czi"])
    summaries = {}
    with (source / "animal.csv").open(newline="") as stream:
        for row in csv.DictReader(stream):
            if row["component"] == "unassigned":
                continue
            key = int(row["week"]), int(row["component"])
            n, n_czi = int(row["n"]), int(row["czi"])
            area = float(row["median_max_xy_area_um2"])
            if len(areas[key]) != n or len(ids[key]) != n_czi or not math.isclose(median(areas[key]), area):
                raise ValueError(f"XY summaries disagree for week {key[0]}, component C{key[1]}")
            summaries[key] = (area, n, n_czi)
    if set(summaries) != {(week, c) for week in WEEKS for c in range(3)}:
        raise ValueError("Expected every profile in all four mice")
    return summaries


def percentage(n, total):
    return 100 * n / total


def fmt(value):
    return f"{value:.1f}".replace(".", ",")


def build(rows, xy):
    plt.rcParams.update({"font.family": "DejaVu Sans", "svg.fonttype": "none",
                         "svg.hashsalt": STEM, "pdf.fonttype": 42, "hatch.linewidth": .35})
    figure = plt.figure(figsize=(WIDTH/72, HEIGHT/72), facecolor="white")
    ax = figure.add_axes([0, 0, 1, 1], xlim=(0, WIDTH), ylim=(HEIGHT, 0))
    ax.set_axis_off()

    def label(x, y, value, size=8, weight="normal", color=INK, ha="left"):
        return ax.text(x, y, value, fontsize=size, fontweight=weight, color=color,
                       va="center", ha=ha)

    def line(x0, x1, y0, y1, color=RULE, width=.55, linestyle="-"):
        ax.plot([x0, x1], [y0, y1], color=color, linewidth=width, linestyle=linestyle,
                solid_capstyle="butt", zorder=1)

    def symbol(x, y, mouse):
        marker, filled = MOUSE_MARKERS[mouse]
        ax.scatter([x], [y], s=19, marker=marker, linewidths=1.05,
                   edgecolors=INK, facecolors=INK if filled else "white", zorder=3)

    label(8, 13, study_value('plot_group_profiles.l106c17'), 14, "bold")
    label(8, 31, study_value('plot_group_profiles.l107c17'), 8.4, color=MUTED)
    line(8, 502, 43, 43)
    label(8, 55, study_value('plot_group_profiles.l109c17'), 11, "bold", "#1D6F73")
    label(24, 55, study_value('plot_group_profiles.l110c18'), 9.8, "bold")
    legends = [(9, study_value('plot_group_profiles.l111c19')), (141, study_value('plot_group_profiles.l111c62')),
               (273, study_value('plot_group_profiles.l112c21')), (385, study_value('plot_group_profiles.l112c57'))]
    for j, (x, title) in enumerate(legends):
        ax.add_patch(Rectangle((x, 66), 9, 9, facecolor=PROFILE_COLORS[j], linewidth=.4,
                               edgecolor=MUTED, hatch="//" if j == 3 else None))
        label(x+13, 70.5, title, 7.6)
    # The denominator is all eligible cells, including objects without a confident assignment.
    left, right = 74, 413
    for tick in (0, 25, 50, 75, 100):
        x = left + (right-left)*tick/100
        label(x, 85, str(tick)+"%", 6.9, color=MUTED, ha="center")
        line(x, x, 91, 174)
    label(439, 85, study_value('plot_group_profiles.l123c19'), 7.1, "bold")
    label(439, 94, study_value('plot_group_profiles.l124c19'), 6.8, color=MUTED)
    for j, week in enumerate(WEEKS):
        y = 104+j*20
        symbol(13, y, j)
        label(22, y, (f'{week}' + study_value('plot_group_profiles.l128c21part1')), 8.0, "bold")
        records = [rows["NeuN", week, c] for c in (0, 1, 2)]
        counts = [int(r["N"]) for r in records]
        eligible = int(records[0]["eligible"])
        assigned = sum(counts)
        counts.append(eligible-assigned)
        x = left
        for k, n in enumerate(counts):
            size = (right-left)*n/eligible
            ax.add_patch(Rectangle((x, y-6.5), size, 13, facecolor=PROFILE_COLORS[k],
                                   hatch="//" if k == 3 else None, edgecolor="#88989B" if k == 3 else "white",
                                   linewidth=.45, zorder=2))
            # Shield the digit shapes from the hatch in the unassigned segment.
            item = label(x + size/2, y, fmt(percentage(n, eligible))+"%", 7.7, "bold",
                         "white" if k == 0 else INK, "center")
            item.set_zorder(4)
            if k == 3:
                item.set_bbox({"facecolor": PROFILE_COLORS[3], "edgecolor": "none", "pad": .5})
            x += size
        label(439, y, f"{assigned} / {eligible}", 8, "bold")
    rates = [percentage(int(rows["NeuN", w, 0]["assigned"]), int(rows["NeuN", w, 0]["eligible"]))
             for w in WEEKS]
    medians = [median(float(rows["NeuN", w, c]["percent_eligible"]) for w in WEEKS) for c in range(3)]
    label(8, 183, study_value('plot_group_profiles.l151c18') + " / ".join(fmt(v)+"%" for v in medians)
          + (study_value('plot_group_profiles.l152c12part0') + f'{fmt(median(rates))}' + '% (' + f'{fmt(min(rates))}' + '–' + f'{fmt(max(rates))}' + '%).'), 8.0)
    line(8, 502, 197, 197)

    label(8, 209, study_value('plot_group_profiles.l155c18'), 11, "bold", "#1D6F73")
    label(24, 209, study_value('plot_group_profiles.l156c19'), 9.2, "bold")
    label(252, 209, study_value('plot_group_profiles.l157c20'), 11, "bold", "#1D6F73")
    label(268, 209, study_value('plot_group_profiles.l158c20'), 9.2, "bold")
    label(8, 223, study_value('plot_group_profiles.l159c18'), 7.9, color=MUTED)
    label(252, 223, study_value('plot_group_profiles.l160c20'), 7.8, color=MUTED)
    x0, x1, count_x = 50, 156, 171
    for tick in (0, 50, 100):
        x = x0 + (x1-x0)*tick/100
        line(x, x, 242, 306)
        label(x, 237, f"{tick}%", 6.8, color=MUTED, ha="center")
    label(count_x, 237, "n / N", 7.0, "bold")
    columns = (294, 360, 426)
    for comp, x in enumerate(columns):
        label(x, 237, f"C{comp}", 7.5, "bold")
    values = []
    for j, week in enumerate(WEEKS):
        row = rows["DAPI", week, 2]
        n, total = int(row["N"]), int(row["eligible"])
        value = percentage(n,total)
        values.append(value)
        y = 251+16*j
        label(8, y, (f'{week}' + study_value('plot_group_profiles.l177c20part1')), 7.6, "bold")
        line(x0, x1, y, y, color="#EBEFEF", width=.45)
        symbol(x0 + (x1-x0)*value/100, y, j)
        suffix = " *" if int(row["n_rank1_ties"]) > 1 else ""
        label(count_x, y, f"{n} / {total}{suffix}", 7.7)
        label(252, y, (f'{week}' + study_value('plot_group_profiles.l182c22part1')), 7.6, "bold")
        for comp, x in enumerate(columns):
            area, _, _ = xy[week, comp]
            label(x, y-1.5, fmt(area), 7.9, "bold" if comp==2 else "normal")
            # An identical area scale applies to all twelve strips.
            line(x, x+57, y+4.8, y+4.8, color="#E7ECEB", width=2)
            ax.plot([x,x+57*area/220], [y+4.8,y+4.8], color=PROFILE_COLORS[comp],
                    linewidth=2.2, solid_capstyle="butt")
    label(x0, 315, (study_value('plot_group_profiles.l190c19part0') + f'{fmt(median(values))}' + '%'), 8.0, "bold", "#6B5486")
    _, n_small, czi_small = xy[study_value('plot_group_profiles.l191c31'),2]
    label(252, 315, (study_value('plot_group_profiles.l192c20part0') + f'{n_small}' + study_value('plot_group_profiles.l192c20part2') + f'{czi_small}' + ' CZI'), 8.0, "bold")
    line(8, 502, 328, 328)
    label(8, 338, study_value('plot_group_profiles.l194c18'), 7.1)
    tie = rows["DAPI", study_value('plot_group_profiles.l195c23'), 2]
    label(8, 348, (study_value('plot_group_profiles.l196c18part0') + f"{tie['N']}" + study_value('plot_group_profiles.l196c18part2') + f"{tie['eligible']}" + study_value('plot_group_profiles.l196c18part4')), 7.1)
    label(8, 358, study_value('plot_group_profiles.l197c18'), 7.1)
    return figure


def main():
    figure = build(verified_profiles(), read_xy_sections())
    for target in (ROOT/f"06_figures/export/{STEM}.svg", ROOT/f"build/{STEM}.pdf"):
        target.parent.mkdir(parents=True, exist_ok=True)
        metadata = {"Date": None} if target.suffix == ".svg" else {"CreationDate": None}
        figure.savefig(target, facecolor="white", metadata={"Title": study_value('plot_group_profiles.l206c69'), **metadata})
    plt.close(figure)


if __name__ == "__main__":
    main()
