"""Pairwise NeuN profile composition for main figure 1."""
from study_inputs import study_value
import csv
from itertools import combinations
from math import isclose
from pathlib import Path

from figure_style_a import AXIS, C2_INK, GUIDE, INK, LABEL, PROFILE_SYMBOLS


DISTANCES = (Path(__file__).resolve().parents[1] / "07_tables/data"
             / "results_significance_audit/neun_profile_distances.csv")


def add_distances(plate, weeks, shares):
    """Cross-check the stored distances against the four compositions in panel a."""
    by_week = dict(zip(weeks, shares, strict=True))
    columns = ("C0", "C1", "C2", "unassigned")
    with DISTANCES.open(encoding="utf-8", newline="") as stream:
        records = list(csv.DictReader(stream))
    pairs = []
    for row in records:
        first, second = int(row["week_a"]), int(row["week_b"])
        differences = [a - b for a, b in zip(by_week[first], by_week[second], strict=True)]
        for name, delta in zip(columns, differences, strict=True):
            if not isclose(delta, float(row[f"{name}_a_minus_b_pp"]), abs_tol=1e-10):
                raise ValueError(f"Figure 1: source shares disagree for {first}, {second}, {name}")
        distance = sum(abs(value) for value in differences) / 2
        if not isclose(distance, float(row["total_variation_percent"]), abs_tol=1e-10):
            raise ValueError(f"Figure 1: inconsistent composition distance for {first}, {second}")
        pairs.append((first, second, distance, differences))
    if [(a, b) for a, b, _, _ in pairs] != list(combinations(weeks, 2)):
        raise ValueError("Figure 1 requires the six unique pairs of the four mice")

    def percent(value):
        return f"{value:.1f}".replace(".", ",")

    plate.panel(3, 54, "b", study_value('current.style_a_profile_distances.l37c28'))
    plate.text(3, 61, study_value('current.style_a_profile_distances.l38c22'), color=LABEL)
    plate.text(37, 61, study_value('current.style_a_profile_distances.l39c23'), color=LABEL)
    first, second, _, deltas = max(pairs, key=lambda item: item[2])
    plate.text(96, 61, (study_value('current.style_a_profile_distances.l41c23part0') + f'{first}' + study_value('current.style_a_profile_distances.l41c23part2') + f'{second}' + study_value('current.style_a_profile_distances.l41c23part4')), color=LABEL)
    x0, x1 = 38, 75
    for i, (a, b, distance, _) in enumerate(pairs):
        y = 66 + 4.8 * i
        if not 0 <= distance <= study_value('current.style_a_profile_distances.l45c32'):
            raise ValueError("Figure 1: pair distance outside the plotted scale")
        x = x0 + (x1 - x0) * distance / 20
        emphasized = (a, b) == (first, second)
        ink = C2_INK if emphasized else INK
        plate.text(3, y, (f'{a}' + study_value('current.style_a_profile_distances.l50c25part1') + f'{b}'), color=ink)
        plate.line(x0, y, x, y, color=AXIS, width=.65)
        plate.mark(x, y, "o", ink if emphasized else "white", edge=ink)
        plate.text(87, y, percent(distance), align="right", color=ink)
    plate.scale(x0, x1, 94, (0, 5, 10, 15, 20))

    # The signs compare category percentages of all eligible cells in the two mice.
    # The total variation on the left is half the sum of the absolute differences.
    mid, half_width = 145.5, 17.8
    plate.line(mid, 64, mid, 92.5, color=GUIDE, width=.8)
    for i, (name, delta, (shape, face, edge)) in enumerate(
            zip(("C0", "C1", "C2", study_value('current.style_a_profile_distances.l61c35')), deltas, PROFILE_SYMBOLS, strict=True)):
        if abs(delta) > study_value('current.style_a_profile_distances.l62c24'):
            raise ValueError("Figure 1: profile difference outside the plotted scale")
        y = 67 + 6.9 * i
        x = mid + half_width * delta / 20
        plate.text(96, y, name)
        plate.line(mid, y, x, y, color=edge, width=1)
        plate.mark(x, y, shape, face, edge=edge)
        signed = ("+" if delta >= 0 else "−") + percent(abs(delta))
        plate.text(177, y, signed, align="right")
    plate.scale(mid-half_width, mid+half_width, 94, (-20, 0, 20))
    plate.text(177, 98, study_value('current.style_a_profile_distances.l72c24'), align="right", color=LABEL)
    plate.line(3, 103, 177, 103, color=GUIDE)
