"""Main figure 3: within-field DAPI shape and brightness at matched Z depth."""
from study_inputs import study_value
import csv
import hashlib
import json
from math import isclose
from pathlib import Path
from statistics import median

from figure_style_a import AXIS, GUIDE, INK, LABEL
from style_a_manuscript_core import dec, page


DATA = Path(__file__).resolve().parents[1] / "07_tables/data/results_significance_audit"
MICE = (study_value('current.style_a_dapi_significance.l14c8'), study_value('current.style_a_dapi_significance.l14c18'), study_value('current.style_a_dapi_significance.l14c28'), study_value('current.style_a_dapi_significance.l14c40'))
CONDITIONS = ("field", "field_and_exact_plane_set")
FEATURES = ("volume_um3", "axis_ratio_L1_L2")


def comparisons():
    path = DATA / "dapi_conditional.csv"
    receipt = json.loads((DATA / "dapi_conditional.json").read_text(encoding="utf-8"))
    if hashlib.sha256(path.read_bytes()).hexdigest() != receipt["result_sha256"]:
        raise ValueError("DAPI results differ from the checked permutation analysis")
    with path.open(encoding="utf-8", newline="") as handle:
        data = list(csv.DictReader(handle))
    rows = {(r["analysis"], r["feature"]): r for r in data}
    if len(data) != study_value('current.style_a_dapi_significance.l27c20') or set(rows) != {(c, f) for c in CONDITIONS for f in FEATURES}:
        raise ValueError("Expected two DAPI features for both three-plane comparisons")
    for r in rows.values():
        values = [float(r["fraction_" + animal]) for animal in MICE]
        if (r["marker"], r["mice"], r["occupied_z"]) != ("DAPI", "4", "3"):
            raise ValueError("Unexpected DAPI comparison domain")
        if not isclose(median(values), float(r["median_fraction"]), abs_tol=1e-12, rel_tol=0):
            raise ValueError("DAPI median does not match the four individual estimates")
    return rows


def render_dapi():
    data = comparisons()
    p = page(100)
    headings = (study_value('current.style_a_dapi_significance.l41c16'), study_value('current.style_a_dapi_significance.l41c82'))
    plot_bounds = ((23, 67), (108, 152))
    value_centers = ((75, 86), (160, 171))
    symbols = (("o", INK), ("D", "white"))
    rows_y = (24, 33, 42, 51, 64)

    p.text(3, 16, study_value('current.style_a_dapi_significance.l47c18'), color=LABEL)
    for y, week in zip(rows_y, (1, 4, 6, 8)):
        p.text(3, y, (f'{week}' + study_value('current.style_a_dapi_significance.l49c21part1')))
    p.text(3, rows_y[-1], study_value('current.style_a_dapi_significance.l50c26'), bold=True)
    p.line(3, 57.5, 176.5, 57.5, color=GUIDE)
    for j, feature in enumerate(FEATURES):
        p.panel(3 if j == 0 else 94, 5, "ab"[j], headings[j])
        x0, x1 = plot_bounds[j]
        centers = value_centers[j]
        p.text(x0, 16, study_value('current.style_a_dapi_significance.l56c23'), color=LABEL)
        for (shape, face), x in zip(symbols, centers):
            p.mark(x, 16, shape, face, 4.2, edge=INK)
        p.line((x0 + x1) / 2, 20, (x0 + x1) / 2, 69, color=AXIS, style=(0, (2.4, 2.1)))
        p.scale(x0, x1, 70, (20, 35, 50, 65, 80))
        for i, condition in enumerate(CONDITIONS):
            record = data[condition, feature]
            values = [float(record["fraction_" + mouse]) for mouse in MICE]
            values.append(float(record["median_fraction"]))
            for y, fraction in zip(rows_y, values):
                percent = 100 * fraction
                if not study_value('current.style_a_dapi_significance.l67c23') <= percent <= study_value('current.style_a_dapi_significance.l67c40'):
                    raise ValueError(f"DAPI estimate outside common percent scale: {percent}")
                x = x0 + (x1 - x0) * (percent - 20) / 60
                shape, face = symbols[i]
                p.mark(x, y + (-1.4, 1.4)[i], shape, face, 4.4, edge=INK)
                p.text(centers[i], y, dec(percent), align="center", bold=y == rows_y[-1])

    p.mark(4, 81, "o", INK, 4.2)
    p.text(7, 81, study_value('current.style_a_dapi_significance.l75c18'))
    p.mark(89, 81, "D", "white", 4.2)
    p.text(92, 81, study_value('current.style_a_dapi_significance.l77c19'))
    p.text(3, 88.5, study_value('current.style_a_dapi_significance.l78c20'), color=LABEL)
    p_values = [float(data["field", feat]["p_holm_two_features"]) for feat in FEATURES]
    p_text = dec(p_values[0], 4) if p_values[0] == p_values[1] else " / ".join(dec(v, 4) for v in p_values)
    p.mark(4, 95, "o", INK, 4.2)
    p.text(7, 95, (study_value('current.style_a_dapi_significance.l82c18part0') + f'{p_text}' + '.'), color=LABEL)
    return p.fig
