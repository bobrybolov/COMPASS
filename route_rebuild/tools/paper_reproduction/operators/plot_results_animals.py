"""Render the four individual mouse measurements from the manuscript tables."""
from study_inputs import study_value
import csv
import json
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data"
NAME = "F03_results_animals_20261128"
WEEKS = (1, 4, 6, 8)
ANIMALS = {1: study_value('plot_results_animals.l15c14'), 4: study_value('plot_results_animals.l15c27'), 6: study_value('plot_results_animals.l15c40'), 8: study_value('plot_results_animals.l15c55')}
MARKERS = {
    "TH": ("#A24527", "o", study_value('plot_results_animals.l17c27')),
    "NeuN": ("#156D72", "s", study_value('plot_results_animals.l18c29')),
    "DAPI": ("#665391", "^", study_value('plot_results_animals.l19c29')),
}
INK = "#182F36"
SECONDARY = "#41565D"
GRID = "#D6DFE0"


def records(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def load_measurements():
    domains = records(DATA / study_value('plot_results_animals.l32c29'))
    shapes = records(DATA / "four_measurement_synthesis_20261128/physical-shape.csv")
    coverage = records(DATA / study_value('plot_results_animals.l34c30'))
    receipt = json.loads((DATA / "four_article_acceptance.json").read_bytes())
    cohort = receipt["cohorts"][study_value('plot_results_animals.l36c32')]

    density = {
        (int(r["week"]), r["channel"]): r for r in domains
        if (r["domain"], r["zone"], r["qc"], r["min_z"]) ==
           ("GEOMETRIC", "whole", "UNION_4", "3")
    }
    volume = {
        (int(r["week"]), r["channel"]): r for r in shapes
        if (r["branch"], r["zone"], r["qc"], r["z"], r["feature"]) ==
           ("LOCAL", "inner_complete", "UNION_4", "3", "volume_um3")
    }
    expected = {(week, marker) for week in WEEKS for marker in MARKERS}
    assert set(density) == set(volume) == expected
    survey = {}
    for week in WEEKS:
        rows = [density[week, ch] for ch in MARKERS]
        assert {r["animal"] for r in rows} == {ANIMALS[week]}
        fields = {int(r["fields_observed"]) for r in rows}
        field_counts = {int(r["fields_expected"]) for r in rows}
        assert fields == field_counts == {cohort["animals"][ANIMALS[week]]}
        surveyed_volumes = {float(r["V_um3"]) / 1e9 for r in rows}
        czi = {int(r["czi_total"]) for r in coverage if int(r["week"]) == week}
        assert len(surveyed_volumes) == len(czi) == 1
        v = surveyed_volumes.pop()
        for ch, r in zip(MARKERS, rows):
            assert math.isclose(int(r["N"]) / v, float(r["density_mm3"]))
            quantiles = [float(volume[week, ch][key]) for key in ("q25", "median", "q75")]
            assert 0 < quantiles[0] <= quantiles[1] <= quantiles[2]
        survey[week] = fields.pop(), czi.pop(), v
    assert sum(row[0] for row in survey.values()) == cohort["fields"] == study_value('plot_results_animals.l66c73')
    assert sum(row[1] for row in survey.values()) == cohort["CZI"] == study_value('plot_results_animals.l67c70')
    return survey, density, volume


def integer(x):
    return f"{x:,.0f}".replace(",", "\u202f")


def render():
    survey, density, volume = load_measurements()
    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "svg.fonttype": "none",
        "svg.hashsalt": NAME,
        "pdf.fonttype": 42,
        "text.color": INK,
    })
    fig = plt.figure(figsize=(7.35, 5.56), facecolor="white")
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set(xlim=(0, 1), ylim=(0, 1))
    ax.axis("off")

    def label(x, y, s, size=8.4, color=INK, **kwargs):
        ax.text(x, y, s, fontsize=size, color=color, va="center", **kwargs)

    def line(x0, x1, y, color=GRID, width=.6):
        ax.plot((x0, x1), (y, y), c=color, lw=width, solid_capstyle="butt")

    label(.045, .946, study_value('plot_results_animals.l95c22'), 15.3, weight="bold")
    label(.045, .892, study_value('plot_results_animals.l96c22'), 8.5, SECONDARY)
    for x, (color, marker, title) in zip((.048, .255, .484), MARKERS.values()):
        ax.scatter(x + .008, .832, marker=marker, color=color, s=28)
        label(x + .027, .832, title, 8.4)
    line(.045, .960, .795, "#839497", .8)

    left_density, right_density, density_number = .294, .506, .611
    left_volume, right_volume, volume_number = .662, .892, .959
    label(.045, .752, study_value('plot_results_animals.l104c22'), 10.5, weight="bold")
    label(left_density, .752, study_value('plot_results_animals.l105c30'), 10.5, weight="bold")
    label(left_volume, .752, study_value('plot_results_animals.l106c29'), 10.5, weight="bold")
    label(.045, .711, study_value('plot_results_animals.l107c22'), 7.7, SECONDARY)
    label(left_density, .711, study_value('plot_results_animals.l108c30'), 7.7, SECONDARY)
    label(left_volume, .711, study_value('plot_results_animals.l109c29'), 7.7, SECONDARY)

    row_top, row_height = .687, .127
    bottom = row_top - len(WEEKS) * row_height
    axes = (
        (left_density, right_density, 100_000, (0, study_value('plot_results_animals.l114c51'), 100_000)),
        (left_volume, right_volume, study_value('plot_results_animals.l115c36'), (0, 500, 1000, study_value('plot_results_animals.l115c57'))),
    )
    for start, stop, maximum, ticks in axes:
        for tick in ticks:
            x = start + tick / maximum * (stop - start)
            ax.plot((x, x), (bottom, row_top), color=GRID, lw=.6, zorder=0)
            label(x, bottom - .029, integer(tick), 6.9, SECONDARY, ha="center")
    for index, week in enumerate(WEEKS):
        y = row_top - (index + .5) * row_height
        fields, czi, v = survey[week]
        week_text = {1: study_value('plot_results_animals.l125c24'), study_value('plot_results_animals.l125c42'): study_value('plot_results_animals.l125c45'), study_value('plot_results_animals.l125c63'): study_value('plot_results_animals.l125c66'), study_value('plot_results_animals.l125c84'): study_value('plot_results_animals.l125c87')}[week]
        label(.045, y + .034, week_text, 10.1, weight="bold")
        field_label = study_value('plot_results_animals.l127c22') if fields % study_value('plot_results_animals.l127c45') == 1 and fields % study_value('plot_results_animals.l127c66') != study_value('plot_results_animals.l127c73') else study_value('plot_results_animals.l127c81')
        label(.045, y, f"{fields} {field_label} · {czi} CZI", 7.6, SECONDARY)
        label(.045, y - .030, f"{v:.6f}".replace(".", ",") + study_value('plot_results_animals.l129c61'), 7.6, SECONDARY)
        for dy, channel in zip((.033, 0, -.033), MARKERS):
            color, marker, _ = MARKERS[channel]
            yy = y + dy
            d = float(density[week, channel]["density_mm3"])
            x = left_density + d / 1e5 * (right_density - left_density)
            ax.scatter(x, yy, s=26, marker=marker, c=color, linewidths=0, zorder=3)
            label(density_number, yy, integer(d), 8.25, color, ha="right")
            q = volume[week, channel]
            q25, med, q75 = [float(q[k]) for k in ("q25", "median", "q75")]
            pos = [left_volume + val / study_value('plot_results_animals.l139c39') * (right_volume-left_volume) for val in (q25, med, q75)]
            line(pos[0], pos[2], yy, color, 1.45)
            ax.scatter(pos[1], yy, s=26, marker=marker, c=color, linewidths=0, zorder=3)
            label(volume_number, yy, integer(med), 8.25, color, ha="right")
        line(.045, .960, y-row_height/2)
    label(.045, .105, study_value('plot_results_animals.l144c22'), 7.4, SECONDARY)
    label(.045, .070, study_value('plot_results_animals.l145c22'), 7.4, SECONDARY)
    label(.045, .035, study_value('plot_results_animals.l146c22'), 7.4, SECONDARY)
    svg = ROOT / "06_figures/export" / (NAME+".svg")
    pdf = ROOT / "build" / (NAME+".pdf")
    svg.parent.mkdir(exist_ok=True, parents=True)
    pdf.parent.mkdir(exist_ok=True, parents=True)
    fig.savefig(svg, metadata={"Date": None, "Title": study_value('plot_results_animals.l151c54')})
    fig.savefig(pdf, metadata={"CreationDate": None, "Title": study_value('plot_results_animals.l152c62')})
    plt.close(fig)


if __name__ == "__main__":
    render()
