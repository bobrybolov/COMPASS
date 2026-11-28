"""Draw the two-panel Results figure from the verified four-mouse component table."""
from study_inputs import study_value

import csv
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "07_tables/data/four_dominance_20261128/animal_components.csv"
NAME = "F04_results_profiles_20261128"
WEEKS = (1, 4, 6, 8)
TEAL = "#156D72"
VIOLET = "#665391"
INK = "#1F2C32"
SECONDARY = "#495961"
RULE = "#CED6D8"
TRACK = "#E3E8E9"

# Coordinates are typographic points at the exported physical dimensions.
WIDTH = 526
HEIGHT = 288


def read_profiles():
    rows = {}
    spaces = {"NeuN": "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE", "DAPI": "MORPHOLOGY"}
    with SOURCE.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if (row["branch"] != "BASE"
                or row["marker"] not in spaces
                or row["features"] != spaces[row["marker"]]):
                continue
            key = (row["marker"], int(row["week"]), int(row["component"]))
            assert key not in rows and row["profile_status"] == "OBSERVED"
            assert math.isclose(float(row["percent_eligible"]), study_value('plot_results_profiles.l40c64') * int(row["N"]) / int(row["eligible"]))
            rows[key] = row
    assert len(rows) == study_value('plot_results_profiles.l42c24')
    for week in WEEKS:
        for marker in spaces:
            group = [rows[marker, week, c] for c in (0, 1, 2)]
            assert len({r["eligible"] for r in group}) == 1
            assert sum(int(r["N"]) for r in group) == int(group[0]["assigned"])
            maximum = max(int(r["N"]) for r in group)
            assert all((int(r["rank"]) == 1) == (int(r["N"]) == maximum) for r in group)
    return rows


def median_range(rows, marker, component, feature):
    medians = [float(rows[marker, w, component][feature]) for w in WEEKS]
    return f"{min(medians):.0f}–{max(medians):.0f}"


def frequency(row):
    return f"{float(row['percent_eligible']):.1f}".replace(".", ",") + "%"


def draw(rows):
    plt.rcParams.update({
        "font.family": ["Arial", "DejaVu Sans"],
        "svg.fonttype": "none",
        "pdf.fonttype": 42,
        "svg.hashsalt": NAME,
    })
    fig = plt.figure(figsize=(WIDTH / 72, HEIGHT / 72), facecolor="white")
    ax = fig.add_axes((0, 0, 1, 1), xlim=(0, WIDTH), ylim=(HEIGHT, 0))
    ax.set_axis_off()

    def label(x, y, s, *, size=8, color=INK, weight="normal", ha="left"):
        return ax.text(x, y, s, fontsize=size, color=color, fontweight=weight,
                       ha=ha, va="center", linespacing=1.15)

    def line(x0, x1, y, color=RULE, width=.55):
        ax.plot([x0, x1], [y, y], color=color, linewidth=width, solid_capstyle="butt")

    def bar(x, y, width, fraction, color):
        ax.add_patch(Rectangle((x, y), width, 2.3, facecolor=TRACK, linewidth=0))
        ax.add_patch(Rectangle((x, y), fraction * width, 2.3, facecolor=color, linewidth=0))

    label(9, 14, study_value('plot_results_profiles.l84c17'),
          size=13, weight="bold")
    label(9, 30, study_value('plot_results_profiles.l86c17'),
          size=8.1, color=SECONDARY)

    label(9, 53, study_value('plot_results_profiles.l89c17'), size=11, color=TEAL, weight="bold")
    label(22, 53, study_value('plot_results_profiles.l90c18'), size=11, color=TEAL, weight="bold")
    label(93, 53, study_value('plot_results_profiles.l91c18'), size=8.4)
    label(350, 53, study_value('plot_results_profiles.l92c19'), size=11, color=VIOLET, weight="bold")
    label(363, 53, study_value('plot_results_profiles.l93c19'), size=11, color=VIOLET, weight="bold")
    label(430, 53, study_value('plot_results_profiles.l94c19'), size=8.4)
    line(9, 335, 63, TEAL, 1)
    line(350, 517, 63, VIOLET, 1)

    label(9, 78, study_value('plot_results_profiles.l98c17'), weight="bold", size=8.1)
    label(9, 94, study_value('plot_results_profiles.l99c17'), color=SECONDARY, size=7.6)
    label(45, 78, study_value('plot_results_profiles.l100c18'), weight="bold", size=8.1)
    label(45, 94, "N¹", color=SECONDARY, size=7.6)
    starts = (78, 169, 260)
    names = (study_value('plot_results_profiles.l103c13'), study_value('plot_results_profiles.l103c40'), study_value('plot_results_profiles.l103c67'))
    descriptors = (
        (study_value('plot_results_profiles.l105c8part0') + f"{median_range(rows, 'NeuN', 0, 'relative_q_net_percentile_median')}"),
        (study_value('plot_results_profiles.l106c8part0') + f"{median_range(rows, 'NeuN', 1, 'relative_q_net_percentile_median')}"),
        (study_value('plot_results_profiles.l107c8part0') + f"{median_range(rows, 'NeuN', 2, 'volume_um3_median')}" + study_value('plot_results_profiles.l107c8part2')),
    )
    for x, title, detail in zip(starts, names, descriptors):
        label(x, 78, title, size=8.3, weight="bold")
        label(x, 95, detail, size=7.5, color=SECONDARY)
    label(350, 78, study_value('plot_results_profiles.l112c19'), size=8.3, weight="bold")
    label(350, 95, (study_value('plot_results_profiles.l113c19part0') + f"{median_range(rows, 'DAPI', 2, 'volume_um3_median')}" + study_value('plot_results_profiles.l113c19part2')),
          size=7.5, color=SECONDARY)

    for index, week in enumerate(WEEKS):
        y = 119 + 30 * index
        line(9, 517, y - 12)
        label(9, y, (f'{week}' + study_value('plot_results_profiles.l119c20part1')), size=9.2, weight="bold")
        label(45, y, rows["NeuN", week, 0]["eligible"], size=8.6)
        for c, x in enumerate(starts):
            row = rows["NeuN", week, c]
            lead = int(row["rank"]) == 1
            label(x, y - 1, frequency(row), size=10.4,
                  color=TEAL if lead else INK, weight="bold" if lead else "normal")
            if lead:
                ax.scatter([x + 37], [y - 1.7], marker="D", s=10,
                           linewidths=0, color=TEAL, zorder=3)
            bar(x, y+7, 64, float(row["percent_eligible"])/100, TEAL)
        row = rows["DAPI", week, 2]
        label(350, y - 1, frequency(row), size=10.4, color=VIOLET, weight="bold")
        label(397, y - 1, f'{row["N"]}/{row["eligible"]}', size=8.7)
        if int(row["n_rank1_ties"]) == 2:
            assert int(rows["DAPI", week, 1]["N"]) == int(row["N"])
            label(446, y - 1, study_value('plot_results_profiles.l135c30'), color=SECONDARY, size=7.7)
        bar(350, y+7, 64, float(row["percent_eligible"])/100, VIOLET)
    line(9, 517, 228)
    ax.scatter([12], [242], marker="D", s=11, color=TEAL, linewidths=0)
    label(20, 242, study_value('plot_results_profiles.l139c19'), size=7.8)
    label(9, 256, study_value('plot_results_profiles.l140c18'), size=7.8)
    label(9, 268, study_value('plot_results_profiles.l141c18'), size=7.8)
    tie = rows["DAPI", study_value('plot_results_profiles.l142c23'), 2]
    label(9, 280, (study_value('plot_results_profiles.l143c18part0') + f"{tie['N']}" + study_value('plot_results_profiles.l143c18part2') + f"{tie['eligible']}" + study_value('plot_results_profiles.l143c18part4')),
          size=7.8)
    for relative in (f"06_figures/export/{NAME}.svg", f"build/{NAME}.pdf"):
        target = ROOT / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(target, facecolor="white", metadata={
            "Title": study_value('plot_results_profiles.l149c21'),
            **({"Date": None} if target.suffix == ".svg" else {"CreationDate": None}),
        })
    plt.close(fig)


if __name__ == "__main__":
    draw(read_profiles())
