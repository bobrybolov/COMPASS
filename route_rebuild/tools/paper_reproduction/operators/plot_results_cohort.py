"""Show four independent control mice and their equal-weight group median."""
from study_inputs import study_value
from math import hypot
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from plot_results_animals import load_measurements
from plot_results_profiles import read_profiles
from plot_results_summary import ANIMALS, QC, WEEKS, selected_values

ROOT = Path(__file__).resolve().parents[1]
STEM = "F06_results_cohort_20261128"
WIDTH, HEIGHT = 529, 388  # typographic points at full size
LEFT, RIGHT = 145, 338
MEDIAN_COL, RANGE_COL = 407, 515
INK, SECONDARY = "#172E36", "#42575D"
ACCENT, GRID, SPAN = "#216568", "#DCE3E3", "#798A8D"
SYMBOLS = ("o", "s", "^", "D")


def datasets():
    _, density, _ = load_measurements()
    profiles = read_profiles()
    associations, _ = selected_values()
    densities = [(name, [float(density[w, m]["density_mm3"]) for w in WEEKS])
                 for m, name in (("TH", study_value('plot_results_cohort.l29c40')), ("NeuN", study_value('plot_results_cohort.l29c65')), ("DAPI", study_value('plot_results_cohort.l29c92')))]
    components = [
        (study_value('plot_results_cohort.l31c9'), "NeuN", 0), (study_value('plot_results_cohort.l31c55'), "NeuN", 1),
        (study_value('plot_results_cohort.l32c9'), "NeuN", 2), (study_value('plot_results_cohort.l32c48'), "DAPI", 2),
    ]
    shares = [(name, [100 * int(profiles[m, w, c]["N"]) / int(profiles[m, w, c]["eligible"])
                      for w in WEEKS]) for name, m, c in components]
    neu_any = [100 * int(profiles["NeuN", w, 0]["assigned"]) /
               int(profiles["NeuN", w, 0]["eligible"]) for w in WEEKS]
    shares.insert(3, (study_value('plot_results_cohort.l38c22'), neu_any))
    matched = [(stage_name, [100 * int(associations[a, stage]["n"]) /
                             int(associations[a, stage]["n_anchor"]) for a in ANIMALS])
               for stage, stage_name in zip(QC, (study_value('plot_results_cohort.l41c49'), study_value('plot_results_cohort.l41c70')))]
    return densities, shares, matched


def point_offsets(xs):
    """Separate coincident symbols vertically while preserving every x coordinate."""
    plotted = []
    for x in xs:
        for dy in (-2.7, 2.3, -7.7, 7.3):
            if all(hypot(x - xx, dy - yy) >= study_value('plot_results_cohort.l50c45') for xx, yy in plotted):
                plotted.append((x, dy))
                break
        else:
            raise ValueError("Too many overlapping animal symbols in one row")
    return [dy for _, dy in plotted]


def number(value, percent):
    if percent:
        return f"{value:.1f}".replace(".", ",")
    return f"{value:,.0f}".replace(",", "\u202f")


def render():
    plt.rcParams.update({"font.family": "DejaVu Sans", "pdf.fonttype": 42,
                         "svg.fonttype": "none", "svg.hashsalt": STEM})
    fig = plt.figure(figsize=(WIDTH / 72, HEIGHT / 72), facecolor="white")
    ax = fig.add_axes((0, 0, 1, 1), xlim=(0, WIDTH), ylim=(HEIGHT, 0))
    ax.set_axis_off()

    def label(x, y, s, size=8, color=INK, weight="normal", ha="left"):
        ax.text(x, y, s, size=size, color=color, va="center", ha=ha, weight=weight,
                fontvariant="normal", zorder=5)

    def line(x0, x1, y0, y1, color, lw, zorder=1):
        ax.plot([x0, x1], [y0, y1], color=color, lw=lw,
                solid_capstyle="butt", zorder=zorder)

    def animal(x, y, index):
        # Individual identity is retained in monochrome and across all panels.
        ax.plot(x, y, marker=SYMBOLS[index], markersize=4.8, ls="",
                mec=ACCENT, mew=0.95, mfc="white" if index in (0, 2) else ACCENT, zorder=4)

    label(11, 13, study_value('plot_results_cohort.l84c18'), 14.5, weight="bold")
    label(11, 30, study_value('plot_results_cohort.l85c18'), 8.4, SECONDARY)
    positions = (17, 77, 137, 197)
    for index, (week, x) in enumerate(zip(WEEKS, positions)):
        animal(x, 45, index)
        label(x+7, 45, (f'{week}' + study_value('plot_results_cohort.l89c23part1')), 7.7)
    line(274, 300, 45, 45, SPAN, 1.0)
    line(287, 287, 41.5, 48.5, INK, 1.7)
    label(307, 45, study_value('plot_results_cohort.l92c19'), 7.7, SECONDARY)
    line(11, 518, 55, 55, GRID, 0.85)

    panels = (
        (study_value('plot_results_cohort.l96c9'), study_value('plot_results_cohort.l96c15'), study_value('plot_results_cohort.l96c80'), 68, 83, (102, 119, 136), False),
        (study_value('plot_results_cohort.l97c9'), study_value('plot_results_cohort.l97c15'), study_value('plot_results_cohort.l97c72'), 157, 173, (191, 208, 225, 242, 264), True),
        (study_value('plot_results_cohort.l98c9'), study_value('plot_results_cohort.l98c15'), study_value('plot_results_cohort.l98c72'), 286, 302, (320, 337), True),
    )
    for (letter, title, unit, header_y, tick_y, centers, percent), rows in zip(panels, datasets()):
        label(11, header_y, letter, size=10.4, color=ACCENT, weight="bold")
        label(27, header_y, title, size=10.1, weight="bold")
        label(11, tick_y, unit, size=7.5, color=SECONDARY)
        label(MEDIAN_COL, tick_y, study_value('plot_results_cohort.l104c34'), 7.9, SECONDARY, "bold", "right")
        label(RANGE_COL, tick_y, study_value('plot_results_cohort.l105c33'), 7.9, SECONDARY, "bold", "right")
        limit = 100 if percent else 100_000

        def pos(value):
            return LEFT + value * (RIGHT-LEFT) / limit

        ticks = (0, 25, 50, 75, 100) if percent else (0, study_value('plot_results_cohort.l111c57'), study_value('plot_results_cohort.l111c65'), study_value('plot_results_cohort.l111c73'), 100_000)
        for tick in ticks:
            x = pos(tick)
            label(x, tick_y, f"{tick:.0f}" if percent else number(tick, False),
                  size=6.9, color=SECONDARY, ha="center")
            line(x, x, tick_y+6, centers[-1]+8, GRID, .48, zorder=0)
        for (name, values), center in zip(rows, centers):
            assert len(values)==study_value('plot_results_cohort.l118c32') and all(0<=v<=limit for v in values)
            label(11, center, name, 8.15)
            xs = [pos(v) for v in values]
            mid = median(values)
            # Range and median occupy a separate baseline below the four symbols.
            offsets = point_offsets(xs)
            baseline = center + max(5.1, max(offsets) + 4.8)
            line(min(xs), max(xs), baseline, baseline, SPAN, .95)
            line(pos(mid), pos(mid), baseline-1.6, baseline+2.5, INK, 1.65)
            for index, (x, dy) in enumerate(zip(xs, offsets)):
                animal(x, center+dy, index)
            label(MEDIAN_COL, center, number(mid, percent), 9.0, INK, "bold", "right")
            label(RANGE_COL, center, f"{number(min(values), percent)} – {number(max(values), percent)}",
                  size=8.3, ha="right")

    line(11, 518, 349, 349, GRID, .85)
    label(11, 358, study_value('plot_results_cohort.l134c19'), 7.4, SECONDARY)
    label(11, 368, study_value('plot_results_cohort.l135c19'), 7.4, SECONDARY)
    label(11, 378, study_value('plot_results_cohort.l136c19'), 7.4, SECONDARY)
    for suffix, directory in (("svg", ROOT / "06_figures/export"), ("pdf", ROOT / "build")):
        metadata = {"Date": None} if suffix=="svg" else {"CreationDate": None}
        fig.savefig(directory / f"{STEM}.{suffix}", metadata={
            "Title": study_value('plot_results_cohort.l140c21'), **metadata,
        })
    plt.close(fig)


if __name__ == "__main__":
    render()
