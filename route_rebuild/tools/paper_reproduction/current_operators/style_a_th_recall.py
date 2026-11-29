"""Main figure 6. Paired TH recall and signal strata on the same CHECK fields."""
from study_inputs import study_value
from collections import defaultdict
from math import isclose
from statistics import mean, median

from matplotlib.patches import Rectangle

from figure_style_a import C2_INK, GUIDE, INK, LABEL
from plot_four_three_z_20261128 import WEEKS, fmt, records
from plot_group_th_transitions import inputs
from style_a_manuscript_core import page


def field_rates():
    halves = defaultdict(dict)
    for row in records("four_th_check_signal", "field.csv"):
        if row["feature"] == "net_adu":
            key = (int(row["week"]), row["model"], row["half"])
            if row["case"] in halves[key]:
                raise ValueError(f"Duplicate TH signal stratum: {key}, {row['case']}")
            halves[key][row["case"]] = int(row["matched"]) / int(row["n"])
    summaries = {}
    for row in records("four_th_check_signal"):
        if row["feature"] != "net_adu":
            continue
        key = (int(row["week"]), row["model"], row["half"])
        fields = halves[key]
        if len(fields) != study_value('current.style_a_th_recall.l28c26') or fields.keys() != halves[key[0], "base", "low"].keys():
            raise ValueError(f"Unequal CHECK fields: {key}")
        rate = mean(fields.values())
        if not isclose(rate, float(row["mean_field_rate"]), abs_tol=1e-12):
            raise ValueError(f"Incorrect field weighting: {key}")
        summaries[key] = 100 * rate
    return summaries


def group_th_recall():
    mice, _ = inputs()
    audit, = [r for r in records("results_significance_audit", "mouse_contrasts.csv")
              if r["contrast"] == "TH_recall_LOCAL_minus_BASE"]
    p = page(157)
    p.panel(3, 4, "a", study_value('current.style_a_th_recall.l42c23'))
    p.text(3, 10, study_value('current.style_a_th_recall.l43c18'), color=LABEL)
    p.text(3, 17, study_value('current.style_a_th_recall.l44c18'), color=LABEL)
    p.text(23, 17, study_value('current.style_a_th_recall.l45c19'), color=LABEL)
    p.mark(54, 17, "o", "white")
    p.text(57, 17, "BASE")
    p.mark(73, 17, "D", C2_INK, edge=C2_INK)
    p.text(76, 17, "LOCAL")
    p.text(116, 10, study_value('current.style_a_th_recall.l50c20'), align="center", color=LABEL)
    p.text(105, 17, "BASE", align="center")
    p.text(127, 17, "LOCAL", align="center")
    p.text(174, 17, study_value('current.style_a_th_recall.l53c20'), align="right")
    p.line(3, 20.2, 176, 20.2, color=GUIDE)
    gains = []
    for i, week in enumerate(WEEKS):
        y = 25 + 6.5*i
        row = mice[week]
        total, base, local = (int(row[k]) for k in ("n_gt", "base_tp", "local_tp"))
        if (base, local) != tuple(int(row["both"]) + int(row[k]) for k in ("base_only", "local_only")):
            raise ValueError(f"Incorrect TH match count at {week} weeks")
        gain = 100 * (local - base) / total
        if not isclose(gain, float(audit[f"week_{week}"]), abs_tol=1e-10):
            raise ValueError(f"Disagreement with the paired recall analysis at {week} weeks")
        gains.append(gain)
        p.text(3, y, (f'{week}' + study_value('current.style_a_th_recall.l66c21part1')))
        xb, xl = (23 + 63*n/total for n in (base, local))
        p.line(xb, y, xl, y, color=LABEL)
        p.mark(xb, y, "o", "white")
        p.mark(xl, y, "D", C2_INK, edge=C2_INK)
        p.text(105, y, f"{base} / {total}", align="center")
        p.text(127, y, f"{local} / {total}", align="center")
        p.text(174, y, fmt(gain, signed=True), align="right", bold=True)
    p.scale(23, 86, 48.7, (0, 25, 50, 75, 100))
    p.text(174, 52.3, (study_value('current.style_a_th_recall.l75c22part0') + f'{fmt(median(gains), signed=True)}' + study_value('current.style_a_th_recall.l75c22part2')), align="right", bold=True)
    p.line(3, 57.8, 176, 57.8, color=GUIDE)

    p.panel(3, 63.4, "b", study_value('current.style_a_th_recall.l78c26'))
    p.text(126, 63.4, study_value('current.style_a_th_recall.l79c22'), align="center", color=LABEL)
    outcomes = (("both", study_value('current.style_a_th_recall.l80c25'), "#353535"), ("base_only", study_value('current.style_a_th_recall.l80c61'), "#9c9c9c"),
                ("local_only", study_value('current.style_a_th_recall.l81c31'), C2_INK), ("neither", study_value('current.style_a_th_recall.l81c74'), "#dddddd"))
    p.text(3, 71, study_value('current.style_a_th_recall.l82c18'), color=LABEL)
    p.text(23, 71, study_value('current.style_a_th_recall.l83c19'), color=LABEL)
    for x, (_, label, fill) in zip((85, 108, 139, 166), outcomes):
        p.ax.add_patch(Rectangle((x-2.7, 74.2), 5.4, 1.0, facecolor=fill, linewidth=0))
        p.text(x, 71, label, align="center")
    for i, week in enumerate(WEEKS):
        y = 79 + 5.3*i
        p.text(3, y, (f'{week}' + study_value('current.style_a_th_recall.l89c21part1')))
        row = mice[week]
        x0 = 23
        for x, (key, _, fill) in zip((85, 108, 139, 166), outcomes):
            n = int(row[key])
            width = 49*n/int(row["n_gt"])
            p.ax.add_patch(Rectangle((x0, y-1.55), width, 3.1,
                                     facecolor=fill, edgecolor="white", linewidth=.4))
            p.text(x, y, n, align="center")
            x0 += width
    p.scale(23, 72, 99, (0, 50, 100))
    p.line(3, 107.2, 176, 107.2, color=GUIDE)

    p.panel(3, 112.6, "c", study_value('current.style_a_th_recall.l102c27'))
    p.mark(4.5, 119, "o", "white")
    p.text(7.5, 119, study_value('current.style_a_th_recall.l104c21'))
    p.mark(65.5, 119, "o", INK)
    p.text(68.5, 119, study_value('current.style_a_th_recall.l106c22'))
    p.text(175, 119, study_value('current.style_a_th_recall.l107c21'), align="right", color=LABEL)
    p.text(3, 125.5, study_value('current.style_a_th_recall.l108c21'), color=LABEL)
    rates = field_rates()
    for x0, model in ((23, "base"), (104, "local")):
        p.text(x0, 125.5, model.upper(), bold=True)
        for i, week in enumerate(WEEKS):
            y = 130.8 + i*5.0
            if model == "base":
                p.text(3, y, (f'{week}' + study_value('current.style_a_th_recall.l115c29part1')))
            low, high = (rates[week, model, half] for half in ("low", "high"))
            xlo, xhi = (x0 + 45*v/100 for v in (low, high))
            p.line(xlo, y, xhi, y, color=LABEL)
            p.mark(xlo, y, "o", "white", size=3.8)
            p.mark(xhi, y, "o", INK, size=3.8)
            p.text(x0+70, y, f"{fmt(low)} / {fmt(high)}", align="right")
        p.scale(x0, x0+45, 149.2, (0, 50, 100))
    return p.fig
