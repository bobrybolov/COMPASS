"""Figure 7. Compare four individual-mouse medians of observed 3D nearest distances."""
from study_inputs import study_value
import csv
import json
from hashlib import sha256
from math import isclose
from pathlib import Path
from statistics import median

from matplotlib import rc_context

from figure_style_a import AXIS, C2_INK, GUIDE, INK, LABEL, Plate, plt
from plot_four_nearest_neighbors import SOURCE, WEEKS
from plot_group_cells import SYMBOLS


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "06_figures/style_a/F07_nearest_between_mice"
WITHIN = (
    ("NeuN_NeuN", study_value('current.plot_nearest_between_mice.l19c18')),
    ("TH_TH", study_value('current.plot_nearest_between_mice.l20c14')),
    ("DAPI_DAPI", study_value('current.plot_nearest_between_mice.l21c18')),
    ("pair_pair", study_value('current.plot_nearest_between_mice.l22c18')),
)
CROSS = (
    ("TH_NeuN", study_value('current.plot_nearest_between_mice.l25c16')),
    ("NeuN_TH", study_value('current.plot_nearest_between_mice.l26c16')),
)
X_START, X_END, UPPER_UM = 50, 123.5, 35
ROW_OFFSETS = (-1.95, -.65, .65, 1.95)


def read_verified():
    folder = SOURCE.parent
    receipt = json.loads((folder / "receipt.json").read_bytes())
    required = {key for key, _ in WITHIN}
    required.update(f"{key}_{method}" for key, _ in CROSS for method in ("any", "other"))
    data, groups = {}, {}
    for name in ("animal.csv", "group.csv"):
        if sha256((folder / name).read_bytes()).hexdigest() != receipt["files"][name]:
            raise ValueError(f"The accepted spatial analysis differs from {name}")
        with (folder / name).open(encoding="utf-8", newline="") as src:
            for row in csv.DictReader(src):
                relation = row["relation"]
                if row["qc"] != "UNION_4" or relation not in required:
                    continue
                if name == "animal.csv":
                    key = (relation, int(row["week"]))
                    distance = float(row["median_um"])
                    n, total = int(row["n_with_neighbor"]), int(row["n_anchor"])
                    if key in data or not 0 <= distance <= UPPER_UM or not 0 < n <= total:
                        raise ValueError(f"Invalid individual measurement: {key}")
                    data[key] = distance, n, total
                else:
                    if relation in groups or int(row["mice"]) != len(WEEKS):
                        raise ValueError(f"Invalid group summary: {relation}")
                    groups[relation] = tuple(float(row[col]) for col in ("median_um", "min_um", "max_um"))
    if data.keys() != {(k, w) for k in required for w in WEEKS} or groups.keys() != required:
        raise ValueError("The figure requires all four mice and all eight spatial relationships")
    for key in required:
        values = [data[key, w][0] for w in WEEKS]
        expected = median(values), min(values), max(values)
        if not all(isclose(a, b, abs_tol=1e-10) for a, b in zip(expected, groups[key])):
            raise ValueError(f"Group median or range differs from animal medians: {key}")
    return data, groups


def fmt(value):
    return f"{value:.1f}".replace(".", ",")


def range_label(low, high):
    return f"{fmt(low)}–{fmt(high)}"


def x_um(value):
    return X_START + value * (X_END - X_START) / UPPER_UM


def mouse(plate, x, y, index):
    face = "white" if index in (0, 2) else C2_INK
    plate.mark(x, y, SYMBOLS[index], face, size=4.3, edge=C2_INK)


def ruler(plate, top, bottom):
    ticks = (0, 5, 10, 15, 20, 25, 30, 35)
    for tick in ticks:
        x = x_um(tick)
        plate.line(x, top, x, bottom, color=GUIDE, width=.55)
    plate.scale(X_START, X_END, bottom, ticks)


def labels(plate, y):
    plate.text(X_START, y, study_value('current.plot_nearest_between_mice.l93c27'), color=LABEL)
    plate.text(143.5, y, study_value('current.plot_nearest_between_mice.l94c25'), align="right", color=LABEL)
    plate.text(176, y, study_value('current.plot_nearest_between_mice.l95c23'), align="right", color=LABEL)


def measurements(plate, relation, y, data, groups, show_range=False):
    middle, low, high = groups[relation]
    if show_range:
        plate.line(x_um(low), y, x_um(high), y, color=AXIS, width=1.1)
        plate.line(x_um(middle), y - 2.4, x_um(middle), y + 2.4, color=INK, width=.85)
    for i, week in enumerate(WEEKS):
        mouse(plate, x_um(data[relation, week][0]), y + ROW_OFFSETS[i], i)
    plate.text(143.5, y, fmt(middle), align="right", bold=True)
    plate.text(176, y, range_label(low, high), align="right")


def coverage(data, relation):
    values = [100 * data[relation, w][1] / data[relation, w][2] for w in WEEKS]
    return range_label(min(values), max(values))


def draw(data, groups):
    plate = Plate()
    height = 177
    plate.fig.set_size_inches(180 / 25.4, height / 25.4)
    plate.ax.set_ylim(height, 0)
    plate.panel(3, 5, "a", study_value('current.plot_nearest_between_mice.l119c27'))
    plate.text(3, 13, study_value('current.plot_nearest_between_mice.l120c22'), color=LABEL)
    for i, (week, xx) in enumerate(zip(WEEKS, (20, 41.5, 63, 84.5))):
        mouse(plate, xx, 13, i)
        plate.text(xx + 3, 13, (f'{week}' + study_value('current.plot_nearest_between_mice.l123c31part1')))
    plate.line(110, 13, 120, 13, color=AXIS)
    plate.line(115, 11.4, 115, 14.6, color=INK)
    plate.text(123, 13, study_value('current.plot_nearest_between_mice.l126c24'))
    labels(plate, 22)
    ruler(plate, 26, 64)
    for i, (key, title) in enumerate(WITHIN):
        y = 30.5 + 9.35 * i
        plate.text(3, y, title)
        measurements(plate, key, y, data, groups, show_range=True)
    reference = [data["DAPI_DAPI", w][0] for w in WEEKS if w != study_value('current.plot_nearest_between_mice.l133c64')]
    plate.text(3, 74, (study_value('current.plot_nearest_between_mice.l134c22part0') + f"{fmt(data['DAPI_DAPI', 4][0])}" + study_value('current.plot_nearest_between_mice.l134c22part2') + f'{range_label(min(reference), max(reference))}' + study_value('current.plot_nearest_between_mice.l134c22part4')))
    plate.line(3, 79, 177, 79, color=GUIDE)

    plate.panel(3, 85.5, "b", study_value('current.plot_nearest_between_mice.l138c30'))
    labels(plate, 94)
    ruler(plate, 98, 148)
    for i, (key, title) in enumerate(CROSS):
        group_y = 99 + 26 * i
        plate.text(3, group_y, title, bold=True)
        ya, yb = group_y + 6.5, group_y + 16.8
        plate.text(5.5, ya, study_value('current.plot_nearest_between_mice.l145c28'))
        plate.text(5.5, yb, study_value('current.plot_nearest_between_mice.l146c28'))
        any_key, other_key = f"{key}_any", f"{key}_other"
        for j, week in enumerate(WEEKS):
            plate.line(x_um(data[any_key, week][0]), ya + ROW_OFFSETS[j],
                       x_um(data[other_key, week][0]), yb + ROW_OFFSETS[j], color="#B9BFBE", width=.65)
        measurements(plate, any_key, ya, data, groups)
        measurements(plate, other_key, yb, data, groups)
    plate.text(3, 158, (study_value('current.plot_nearest_between_mice.l153c23part0') + f"{coverage(data, 'TH_NeuN_other')}" + study_value('current.plot_nearest_between_mice.l153c23part2') + f"{coverage(data, 'NeuN_TH_other')}" + study_value('current.plot_nearest_between_mice.l153c23part4')))
    plate.line(3, 163, 177, 163, color=GUIDE)
    plate.text(3, 169, study_value('current.plot_nearest_between_mice.l156c23'))
    return plate.fig


def main():
    with rc_context({"svg.fonttype": "none", "svg.hashsalt": "COMPASS-mice-distances"}):
        fig = draw(*read_verified())
        fig.savefig(OUTPUT.with_suffix(".svg"), metadata={"Date": None})
        fig.savefig(OUTPUT.with_suffix(".png"), dpi=300, facecolor="white")
        plt.close(fig)


if __name__ == "__main__":
    main()
