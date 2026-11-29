"""Plot the same six spatial comparisons in four control mice, before and after QC."""
from study_inputs import study_value
import argparse
import csv
import json
from hashlib import sha256
from math import ceil, isclose, isfinite
from pathlib import Path

from figure_style_a import AXIS, C2_INK, GUIDE, INK, LABEL, Plate, plt
from matplotlib import rc_context
from matplotlib.ticker import MaxNLocator


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "07_tables/data/four_nearest_neighbors/animal.csv"
OUTPUT = ROOT / "06_figures/style_a/S_Nearest_neighbors"
WEEKS = (1, 4, 6, 8)
STAGES = ("ALL", "UNION_4")
PANELS = (
    ("TH_TH", study_value('current.plot_four_nearest_neighbors.l20c14')),
    ("NeuN_NeuN", study_value('current.plot_four_nearest_neighbors.l21c18')),
    ("DAPI_DAPI", study_value('current.plot_four_nearest_neighbors.l22c18')),
    ("pair_pair", study_value('current.plot_four_nearest_neighbors.l23c18')),
    ("TH_NeuN_other", study_value('current.plot_four_nearest_neighbors.l24c22')),
    ("NeuN_TH_other", study_value('current.plot_four_nearest_neighbors.l25c22')),
)


def load():
    rows = {}
    wanted = {key for key, _ in PANELS}
    with SOURCE.open(encoding="utf-8", newline="") as src:
        for row in csv.DictReader(src):
            if row["relation"] not in wanted or row["qc"] not in STAGES:
                continue
            key = (row["relation"], int(row["week"]), row["qc"])
            n, total = int(row["n_with_neighbor"]), int(row["n_anchor"])
            distance = float(row["median_um"]) if row["median_um"] else None
            if key in rows or not 0 <= n <= total or bool(n) != (distance is not None):
                raise ValueError(f"Invalid nearest-neighbour summary {key}")
            if distance is not None and (not isfinite(distance) or distance < 0):
                raise ValueError(f"Invalid physical distance {key}: {distance}")
            rows[key] = (distance, n, total)
    expected = {(k, w, s) for k in wanted for w in WEEKS for s in STAGES}
    if rows.keys() != expected:
        raise ValueError(f"Unexpected or missing animal summaries: {rows.keys() ^ expected}")
    return rows


def percent_range(rows):
    percentages = [100 * n / total for _, n, total in rows if total]
    if not percentages:
        return "—"
    lo, hi = (f"{v:.1f}".replace(".", ",") for v in (min(percentages), max(percentages)))
    return lo if lo == hi else f"{lo}–{hi}"


def draw(rows):
    plate = Plate()
    height = 157
    plate.fig.set_size_inches(180 / 25.4, height / 25.4)
    plate.ax.set_ylim(height, 0)
    plate.text(3, 5, study_value('current.plot_four_nearest_neighbors.l63c21'), bold=True)
    plate.text(3, 11, study_value('current.plot_four_nearest_neighbors.l64c22'), color=LABEL)
    plate.mark(5, 18, "o", "white")
    plate.text(8, 18, study_value('current.plot_four_nearest_neighbors.l66c22'))
    plate.mark(62, 18, "D", C2_INK, edge=C2_INK)
    plate.text(65, 18, study_value('current.plot_four_nearest_neighbors.l68c23'))
    plate.text(177, 18, study_value('current.plot_four_nearest_neighbors.l69c24'), align="right", color=LABEL)
    plate.line(3, 22, 177, 22, color=GUIDE)
    values = [distance for distance, _, _ in rows.values() if distance is not None]
    if not values:
        raise ValueError("No estimable distances in the animal table")
    ticks = MaxNLocator(nbins=4, steps=[1, 2, 2.5, 5, 10], integer=True).tick_values(0, max(values))
    upper = float(ticks[-1])
    ticks = [int(tick) for tick in ticks]

    for i, (relation, title) in enumerate(PANELS):
        col, row = i % 3, i // 3
        left = 3 + col * 59
        top = 28 + row * 49
        x0, x1 = left + 4, left + 51
        plate.panel(left, top, "abcdef"[i], title)
        for tick in ticks:
            x = x0 + (x1 - x0) * tick / upper
            plate.line(x, top + 4, x, top + 32, width=.55, color=GUIDE)
        for j, week in enumerate(WEEKS):
            y = top + 7 + j * 7.1
            if col == 0:
                plate.text(left + .1, y, week, align="center", color=LABEL)
            before, after = [rows[relation, week, stage][0] for stage in STAGES]
            x_before = None if before is None else x0 + (x1 - x0) * before / upper
            x_after = None if after is None else x0 + (x1 - x0) * after / upper
            if x_before is not None and x_after is not None:
                plate.line(x_before, y, x_after, y, color=AXIS)
            if x_before is not None:
                plate.mark(x_before, y, "o", "white", size=5.2, edge=INK)
            if x_after is not None:
                plate.mark(x_after, y, "D", C2_INK, size=3.5, edge=C2_INK)
        plate.scale(x0, x1, top + 32, ticks)
        coverage = [percent_range([rows[relation, w, s] for w in WEEKS]) for s in STAGES]
        plate.text(left + 1, top + 42, " / ".join(coverage) + " %", color=LABEL)
    plate.line(3, 124, 177, 124, color=GUIDE)
    plate.text(3, 130, study_value('current.plot_four_nearest_neighbors.l104c23'))
    plate.text(3, 136, study_value('current.plot_four_nearest_neighbors.l105c23'))
    plate.text(3, 142, study_value('current.plot_four_nearest_neighbors.l106c23'))
    plate.text(3, 149, study_value('current.plot_four_nearest_neighbors.l107c23'))
    return plate.fig


def draw_thinning():
    table = SOURCE.with_name("thinning.csv")
    receipt = json.loads(SOURCE.with_name("thinning_receipt.json").read_bytes())
    if sha256(table.read_bytes()).hexdigest() != receipt["file_sha256"]:
        raise ValueError("Thinning table differs from the simulation receipt")
    observed = load()
    summaries = {}
    with table.open(encoding="utf-8", newline="") as src:
        for r in csv.DictReader(src):
            key = r["relation"], int(r["week"])
            reference = float(r["random_median_um"])
            strict = float(r["observed_strict_median_um"])
            low = float(r["random_p025_um"]) - reference
            high = float(r["random_p975_um"]) - reference
            delta = strict - reference
            if (key in summaries or not low <= 0 <= high or
                    not isclose(delta, float(r["observed_minus_random_median_um"]), abs_tol=1e-10) or
                    not isclose(strict, observed[key + ("UNION_4",)][0], abs_tol=1e-10)):
                raise ValueError(f"Inconsistent thinning summary {key}")
            summaries[key] = (delta, low, high)
    panels = (("TH_TH", study_value('current.plot_four_nearest_neighbors.l131c24')), ("NeuN_NeuN", study_value('current.plot_four_nearest_neighbors.l131c54')),
              ("DAPI_DAPI", study_value('current.plot_four_nearest_neighbors.l132c28')), ("pair_pair", study_value('current.plot_four_nearest_neighbors.l132c60')))
    if summaries.keys() != {(key, w) for key, _ in panels for w in WEEKS}:
        raise ValueError("The thinning figure requires all four mice for each relation")
    extent = ceil(max(abs(v) for values in summaries.values() for v in values))
    limit = max(1, extent)
    tick_step = max(1, round(limit / 2.5))
    ticks = range(-(limit // tick_step) * tick_step, limit + 1, tick_step)

    plate = Plate()
    height = 149
    plate.fig.set_size_inches(180 / 25.4, height / 25.4)
    plate.ax.set_ylim(height, 0)
    plate.text(3, 5, study_value('current.plot_four_nearest_neighbors.l144c21'), bold=True)
    plate.text(3, 11, study_value('current.plot_four_nearest_neighbors.l145c22'), color=LABEL)
    plate.mark(5, 19, "D", C2_INK, edge=C2_INK)
    plate.text(8, 19, study_value('current.plot_four_nearest_neighbors.l147c22'))
    plate.line(62, 19, 70, 19, color=AXIS, width=1.2)
    for x in (62, 70):
        plate.line(x, 18, x, 20, color=AXIS)
    plate.text(73, 19, study_value('current.plot_four_nearest_neighbors.l151c23'))
    plate.line(3, 24, 177, 24, color=GUIDE)
    for i, (relation, title) in enumerate(panels):
        left, top = 3 + i % 2 * 89, 30 + i // 2 * 48
        x0, x1 = left + 10, left + 68
        zero = (x0 + x1) / 2
        scale = (x1 - x0) / (2 * limit)
        plate.panel(left, top, "abcd"[i], title)
        plate.text(left + 84, top, study_value('current.plot_four_nearest_neighbors.l159c35'), color=LABEL, align="right")
        plate.line(zero, top + 4, zero, top + 33, color=INK, style=(0, (2, 2)), width=.75)
        for j, week in enumerate(WEEKS):
            y = top + 7 + j * 7
            plate.text(left, y, (f'{week}' + study_value('current.plot_four_nearest_neighbors.l163c32part1')), color=LABEL)
            delta, low, high = summaries[relation, week]
            xl, xh = zero + low * scale, zero + high * scale
            plate.line(xl, y, xh, y, color=AXIS, width=1.2)
            for x in (xl, xh):
                plate.line(x, y - 1, x, y + 1, color=AXIS)
            plate.mark(zero + delta * scale, y, "D", C2_INK, size=4.1, edge=C2_INK)
            value = "0,00" if round(delta, 2) == 0 else f"{delta:+.2f}".replace("-", "−").replace(".", ",")
            plate.text(left + 84, y, value, align="right")
        plate.line(x0, top + 33, x1, top + 33)
        for tick in ticks:
            xp = zero + tick * scale
            plate.line(xp, top + 33, xp, top + 34.4)
            plate.text(xp, top + 37.3, str(tick).replace("-", "−"), align="center", color=LABEL)
    plate.line(3, 123, 177, 123, color=GUIDE)
    n = f'{receipt["replicates"]:,}'.replace(",", " ")
    plate.text(3, 129, (study_value('current.plot_four_nearest_neighbors.l179c23part0') + f'{n}' + study_value('current.plot_four_nearest_neighbors.l179c23part2')))
    plate.text(3, 135, study_value('current.plot_four_nearest_neighbors.l180c23'))
    plate.text(3, 141, study_value('current.plot_four_nearest_neighbors.l181c23'))
    return plate.fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--thinning", action="store_true", help="Plot the field-conditioned random-thinning comparison")
    args = parser.parse_args()
    with rc_context({"svg.fonttype": "none", "svg.hashsalt": "COMPASS-nearest-neighbors"}):
        fig = draw_thinning() if args.thinning else draw(load())
        output = OUTPUT.with_name("S_Nearest_thinning") if args.thinning else OUTPUT
        fig.savefig(output.with_suffix(".svg"), metadata={"Date": None})
        fig.savefig(output.with_suffix(".png"), dpi=300, facecolor="white")
        plt.close(fig)


if __name__ == "__main__":
    main()
