"""Render group density and geometry from the verified four-mouse LOCAL tables."""
from study_inputs import study_value
from math import isclose
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from plot_results_animals import ANIMALS, DATA, WEEKS, load_measurements, records
from plot_results_cohort import point_offsets


ROOT = Path(__file__).resolve().parents[1]
STEM = "F03_group_cells"
WIDTH, HEIGHT = 510, 357
LEFT, RIGHT = 98, 325
INK, MUTED, TEAL, GRID = "#182e35", "#465d65", "#176467", "#d8e1e1"
NAMES = {"TH": study_value('plot_group_cells.l19c15'), "NeuN": study_value('plot_group_cells.l19c38'), "DAPI": study_value('plot_group_cells.l19c63')}
SYMBOLS = ("o", "s", "^", "D")


def measurements():
    survey, density, volume = load_measurements()
    shape_path = DATA / "four_measurement_synthesis_20261128/physical-shape.csv"
    sphere = {}
    for row in records(shape_path):
        if (row["branch"], row["zone"], row["qc"], row["z"], row["feature"]) != (
            "LOCAL", "inner_complete", "UNION_4", "3", "sphericity"
        ):
            continue
        key = int(row["week"]), row["channel"]
        assert key not in sphere and row["N"] == volume[key]["N"]
        assert 0 < float(row["median"]) <= 1
        sphere[key] = row
    assert len(sphere) == study_value('plot_group_cells.l36c26')

    group = {r["endpoint"]: r for r in records(DATA / "four_control_replicates_20261128.csv")}
    panels = {}
    for feature, source, value_key in (
        ("density", density, "density_mm3"),
        ("volume_um3", volume, "median"),
        ("sphericity", sphere, "median"),
    ):
        panels[feature] = {}
        for marker in NAMES:
            values = [float(source[week, marker][value_key]) for week in WEEKS]
            summary = group[feature + "_" + marker]
            assert int(summary["n_mice"]) == study_value('plot_group_cells.l49c45')
            for week, value in zip(WEEKS, values):
                assert isclose(value, float(summary[ANIMALS[week]]))
            assert all(isclose(v, float(summary[k])) for k, v in
                       (("median", median(values)), ("min", min(values)), ("max", max(values))))
            panels[feature][marker] = values
    return survey, panels


def number(value, digits=0):
    return f"{value:,.{digits}f}".replace(",", "\u202f").replace(".", ",")


def render():
    survey, panels = measurements()
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "text.color": INK,
        "pdf.fonttype": 42, "svg.fonttype": "none", "svg.hashsalt": STEM,
    })
    fig = plt.figure(figsize=(WIDTH/72, HEIGHT/72), facecolor="white")
    ax = fig.add_axes((0, 0, 1, 1), xlim=(0, WIDTH), ylim=(HEIGHT, 0))
    ax.set_axis_off()

    def label(x, y, value, size=8.2, *, color=INK, weight="normal", ha="left"):
        ax.text(x, y, value, fontsize=size, ha=ha, va="center", color=color, weight=weight)

    def line(x1, x2, y1, y2, color=GRID, width=.65):
        ax.plot((x1, x2), (y1, y2), color=color, lw=width, solid_capstyle="butt")

    def animal(x, y, index):
        ax.plot(x, y, marker=SYMBOLS[index], ms=4.5, mew=.95, mec=TEAL,
                mfc="white" if index in (0, 2) else TEAL, ls="none", zorder=4)

    label(10, 13, study_value('plot_group_cells.l82c18'), 14.2, weight="bold")
    for i, (week, x) in enumerate(zip(WEEKS, (13, 74, 137, 198))):
        animal(x, 34, i)
        label(x+7, 34, (f'{week}' + study_value('plot_group_cells.l85c23part1')), 7.9)
    line(268, 293, 34, 34, "#789090", 1)
    line(280.5, 280.5, 31, 37, INK, 1.7)
    label(300, 34, study_value('plot_group_cells.l88c19'), 8)
    line(10, 500, 45, 45, "#8fa4a3", .8)

    panel_info = (
        (study_value('plot_group_cells.l92c9'), study_value('plot_group_cells.l92c15'), study_value('plot_group_cells.l92c80'), "density",
         (0, study_value('plot_group_cells.l93c13'), study_value('plot_group_cells.l93c21'), study_value('plot_group_cells.l93c29'), 100_000), 0, 0),
        (study_value('plot_group_cells.l94c9'), study_value('plot_group_cells.l94c15'), study_value('plot_group_cells.l94c63'), "volume_um3",
         (0, 300, 600, 900, study_value('plot_group_cells.l95c28')), 0, 0),
        (study_value('plot_group_cells.l96c9'), study_value('plot_group_cells.l96c15'), study_value('plot_group_cells.l96c75'), "sphericity",
         (.60, .65, .70, .75, .80), 2, 3),
    )
    for y0, (letter, title, units, feature, ticks, tick_digits, digits) in zip((56, 145, 234), panel_info):
        label(10, y0, letter, 10.3, color=TEAL, weight="bold")
        label(25, y0, title, 10.3, weight="bold")
        label(10, y0+13, units, 7.3, color=MUTED)
        label(391, y0+13, study_value('plot_group_cells.l103c26'), 7.5, weight="bold", ha="right")
        label(500, y0+13, study_value('plot_group_cells.l104c26'), 7.5, ha="right", weight="bold")

        def xpos(value):
            return LEFT + (value-ticks[0])/(ticks[-1]-ticks[0])*(RIGHT-LEFT)

        for tick in ticks:
            x = xpos(tick)
            label(x, y0+13, number(tick, tick_digits), 6.9, color=MUTED, ha="center")
            line(x, x, y0+19, y0+76, width=.45)
        for (marker, title), dy in zip(NAMES.items(), (28, 49, 70)):
            y = y0+dy
            points = panels[feature][marker]
            assert min(points) >= ticks[0] and max(points) <= ticks[-1]
            xs = list(map(xpos, points))
            offsets = point_offsets(xs)
            ybar = y + max(4.6, max(offsets)+4.2)
            middle = median(points)
            line(min(xs), max(xs), ybar, ybar, "#819798", .82)
            line(xpos(middle), xpos(middle), ybar-1.9, ybar+1.9, INK, 1.5)
            for i, (x, offset) in enumerate(zip(xs, offsets)):
                animal(x, y+offset, i)
            label(10, y, title, weight="bold")
            label(391, y, number(middle, digits), 9.1, ha="right", weight="bold")
            label(500, y, f"{number(min(points), digits)} – {number(max(points), digits)}",
                  8.2, ha="right")
        line(10, 500, y0+81, y0+81)

    volumes = " / ".join(number(survey[week][2], 5) for week in WEEKS)
    label(10, 324, (study_value('plot_group_cells.l132c19part0') + f'{volumes}'), 7.7, color=MUTED)
    label(10, 336, study_value('plot_group_cells.l133c19'), 7.7, color=MUTED)
    label(10, 347, study_value('plot_group_cells.l134c19'), 7.6, color=MUTED)
    for ext, out in (("svg", ROOT/"06_figures/export"), ("pdf", ROOT/"build")):
        meta = {"Title": study_value('plot_group_cells.l136c25'),
                "Date" if ext == "svg" else "CreationDate": None}
        fig.savefig(out / f"{STEM}.{ext}", metadata=meta)
    plt.close(fig)


if __name__ == "__main__":
    render()
