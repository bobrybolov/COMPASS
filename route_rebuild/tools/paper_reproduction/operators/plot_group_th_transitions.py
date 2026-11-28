"""Draw paired TH reference-instance outcomes and the topology of discordant predictions."""
from study_inputs import study_value
from math import isclose, isfinite
from statistics import mean

from matplotlib.patches import Rectangle

from plot_four_three_z_20261128 import (
    HIGHLIGHT, INK, MUTED, TEAL, WEEKS, fmt, label, line, marker, new_page, records, save,
)


STEM = "F05_group_th_transitions"
DATA = "four_th_check_transitions"
OUTCOMES = (
    ("both", study_value('plot_group_th_transitions.l15c13'), "#285F67"),
    ("base_only", study_value('plot_group_th_transitions.l16c18'), "#CA955D"),
    ("local_only", study_value('plot_group_th_transitions.l17c19'), "#71AFAC"),
    ("neither", study_value('plot_group_th_transitions.l18c16'), "#DFE5E6"),
)
GEOMETRIES = (
    ("zero_voxel_overlap", study_value('plot_group_th_transitions.l21c27')),
    ("weak_overlap_only", study_value('plot_group_th_transitions.l22c26')),
    ("one_to_one", study_value('plot_group_th_transitions.l23c19')),
    ("split", study_value('plot_group_th_transitions.l24c14')),
    ("merge", study_value('plot_group_th_transitions.l25c14')),
    ("complex", study_value('plot_group_th_transitions.l26c16')),
)


def inputs():
    summaries = records(DATA)
    mice = {int(r["week"]): r for r in summaries}
    if len(summaries) != len(WEEKS) or set(mice) != set(WEEKS):
        raise ValueError("Expected a transition summary for every study mouse")
    details = {(int(r["week"]), r["model"], r["transition"]): r for r in records(DATA, "reasons.csv")}
    published = {int(r["week"]): r for r in records("four_technical_synthesis_20261128", "animal-marker.csv")
                 if r["marker"] == "TH"}
    for week, mouse in mice.items():
        if int(mouse["fields"]) != study_value('plot_group_th_transitions.l39c35') or sum(int(mouse[k]) for k, _, _ in OUTCOMES) != int(mouse["n_gt"]):
            raise ValueError(f"Unexpected field coverage or transition total for mouse {week}")
        both = int(mouse["both"])
        matches = (int(mouse["n_gt"]), both, both + int(mouse["base_only"]), both + int(mouse["local_only"]))
        existing = tuple(int(published[week][key]) for key in
                         ("BASE_N_GT", "N_GT_matched_in_both", "BASE_N_matched", "LOCAL_N_matched"))
        if matches != existing:
            raise ValueError(f"Transition counts disagree with the earlier coverage figure at {week}")
        for failed_model, outcome in (("BASE", "local_only"), ("LOCAL", "base_only")):
            row = details[week, failed_model, outcome]
            subtotal = sum(int(row[k]) for k, _ in GEOMETRIES)
            below = int(row["zero_voxel_overlap"]) + int(row["weak_overlap_only"])
            if below != int(row["no_edge"]) or subtotal != int(row["n_unmatched"]) or subtotal != int(mouse[outcome]):
                raise ValueError(f"Topology and paired-outcome totals disagree at {week}, {failed_model}")
    return mice, details


def signal_panel(ax, y0, mice):
    signal = "four_th_check_signal"
    fields = [r for r in records(signal, "field.csv") if r["feature"] == "net_adu"]
    by_group = {(int(r["week"]), r["model"], r["half"]): r for r in records(signal)
                if r["feature"] == "net_adu"}
    if len(by_group) != study_value('plot_group_th_transitions.l61c24'):
        raise ValueError("Missing or repeated model/half summary for TH photometry")
    objects = records(signal, "object.csv")
    expected = sum(int(r["n_gt"]) for r in mice.values())
    if (len(objects) != expected or len({(r["case"], r["gt_id"]) for r in objects}) != expected
            or not all(r["net_adu"] and isfinite(float(r["net_adu"])) for r in objects)):
        raise ValueError("Expected a finite net RAW signal for every unique reference soma")
    label(ax, 12, y0, study_value('plot_group_th_transitions.l68c22'), 10, bold=True, color=HIGHLIGHT)
    label(ax, 28, y0, study_value('plot_group_th_transitions.l69c22'), 10, bold=True)
    marker(ax, 15, y0+17, "o", "white", TEAL, size=4.4)
    label(ax, 24, y0+17, study_value('plot_group_th_transitions.l71c25'), 7.9)
    marker(ax, 182, y0+17, "D", TEAL, TEAL, size=4.1)
    label(ax, 192, y0+17, study_value('plot_group_th_transitions.l73c26'), 7.9)
    label(ax, 350, y0+17, study_value('plot_group_th_transitions.l74c26'), 7.7, color=MUTED)

    tied = expected
    for i, week in enumerate(WEEKS):
        x0 = 84 + 107*i
        width = 87
        center = x0 + width/2
        label(ax, center, y0+36, (f'{week}' + study_value('plot_group_th_transitions.l81c33part1')), 8.4, bold=True, ha="center")
        field_ids = None
        for j, model in enumerate(("base", "local")):
            y = y0 + 51 + 29*j
            if i == 0:
                label(ax, 12, y+5, model.upper(), 8.5, bold=True)
            rates = []
            for half in ("low", "high"):
                group = by_group[week, model, half]
                selected = [r for r in fields if int(r["week"]) == week and
                            r["model"] == model and r["half"] == half]
                keys = {row["case"] for row in selected}
                if len(selected) != study_value('plot_group_th_transitions.l93c36') or len(keys) != study_value('plot_group_th_transitions.l93c54') or (field_ids is not None and keys != field_ids):
                    raise ValueError(f"Different CHECK field set for mouse {week}")
                field_ids = keys
                rate = mean(int(r["matched"]) / int(r["n"]) for r in selected)
                if not isclose(rate, float(group["mean_field_rate"]), abs_tol=1e-12):
                    raise ValueError("Published animal rate differs from mean of four field rates")
                rates.append(rate)
                if model == "base":
                    tied -= int(group["n"])
            lo, hi = rates
            line(ax, x0, x0+width, y, y, color="#CBD8D8", width=.7)
            for x in (x0, center, x0+width):
                line(ax, x, x, y-2, y+2, color="#A5B5B7", width=.6)
            lo_x, hi_x = x0 + width*lo, x0 + width*hi
            line(ax, lo_x, hi_x, y, y, color=TEAL, width=1.45)
            marker(ax, lo_x, y, "o", "white", TEAL, size=4.4)
            marker(ax, hi_x, y, "D", TEAL, TEAL, size=4.1)
            label(ax, center, y+10, f"{fmt(100*lo)} / {fmt(100*hi)}", 7.6, ha="center")

    if tied < 0:
        raise ValueError("More signal comparisons than annotated somata")
    line(ax, 12, 498, y0+102, y0+102)
    label(ax, 12, y0+113, study_value('plot_group_th_transitions.l115c26'), 7.45)
    label(ax, 12, y0+126, (study_value('plot_group_th_transitions.l116c26part0') + f'{tied}' + study_value('plot_group_th_transitions.l116c26part2')), 7.5, color=MUTED)


def figure():
    mice, details = inputs()
    title = study_value('plot_group_th_transitions.l121c12')
    contrasts = (("BASE", "local_only"), ("LOCAL", "base_only"))
    weak = sum(int(details[w, model, transition]["weak_overlap_only"])
               for w in WEEKS for model, transition in contrasts)
    geometries = [(key, name) for key, name in GEOMETRIES if key != "weak_overlap_only" or weak]
    last_y = 293 + 15 * (len(geometries) - 1)
    panel_c = last_y + 71
    fig, ax = new_page(panel_c + 136, STEM)
    label(ax, 12, 16, title, 14, bold=True)
    total = sum(int(r["n_gt"]) for r in mice.values())
    label(ax, 12, 34, (study_value('plot_group_th_transitions.l131c22part0') + f'{total}' + study_value('plot_group_th_transitions.l131c22part2')), 8.3, color=MUTED)
    line(ax, 12, 498, 46, 46)

    label(ax, 12, 61, study_value('plot_group_th_transitions.l134c22'), 10, bold=True, color=HIGHLIGHT)
    label(ax, 28, 61, study_value('plot_group_th_transitions.l135c22'), 10, bold=True)
    label(ax, 12, 82, study_value('plot_group_th_transitions.l136c22'), 8, bold=True)
    bar_x, bar_w = 59, 178
    label(ax, bar_x, 82, study_value('plot_group_th_transitions.l138c25'), 8.4, bold=True)
    label(ax, 376, 82, study_value('plot_group_th_transitions.l139c23'), 8.4, bold=True, ha="center")
    for value in (0, 50, 100):
        x = bar_x + bar_w * value / 100
        label(ax, x, 97, str(value), 7, color=MUTED, ha="center")
        line(ax, x, x, 104, 179, width=.45)
    centers = (265, 314, 380, 439)
    for x, (_, name, color) in zip(centers, OUTCOMES):
        label(ax, x, 97, name, 7.6, ha="center")
        ax.add_patch(Rectangle((x-8, 103), 16, 2.4, facecolor=color, lw=0))
    label(ax, 487, 97, study_value('plot_group_th_transitions.l148c23'), 7.6, bold=True, ha="center")
    for i, week in enumerate(WEEKS):
        y = 116 + 19 * i
        row = mice[week]
        denom = int(row["n_gt"])
        label(ax, 12, y, (f'{week}' + study_value('plot_group_th_transitions.l153c25part1')), 8.4)
        left = bar_x
        for x, (key, _, color) in zip(centers, OUTCOMES):
            n = int(row[key])
            width = bar_w * n / denom
            ax.add_patch(Rectangle((left, y-4.5), width, 9, lw=.45, edgecolor="white", facecolor=color))
            left += width
            label(ax, x, y, str(n), 8.7, ha="center")
        label(ax, 487, y, str(denom), 8.7, bold=True, ha="center")

    line(ax, 12, 498, 188, 188)
    label(ax, 12, 203, study_value('plot_group_th_transitions.l164c23'), 10, bold=True, color=HIGHLIGHT)
    label(ax, 28, 203, study_value('plot_group_th_transitions.l165c23'), 10, bold=True)
    label(ax, 12, 221, study_value('plot_group_th_transitions.l166c23'), 7.95)
    col_groups = ((175, "BASE", "local_only", study_value('plot_group_th_transitions.l167c46')),
                  (345, "LOCAL", "base_only", study_value('plot_group_th_transitions.l168c46')))
    label(ax, 12, 266, study_value('plot_group_th_transitions.l169c23'), 8, bold=True)
    for x0, model, transition, heading in col_groups:
        xcenter = x0 + 76
        label(ax, xcenter, 242, heading, 9.3, bold=True, ha="center")
        label(ax, xcenter, 254, (study_value('plot_group_th_transitions.l173c32part0') + f'{model}'), 7.65, color=MUTED, ha="center")
        line(ax, x0, x0 + 152, 265, 265, color=TEAL, width=.65)
        for i, week in enumerate(WEEKS):
            x = x0 + 19 + 38 * i
            label(ax, x, 275, (f'{week}' + study_value('plot_group_th_transitions.l177c30part1')), 7.6, color=MUTED, ha="center")
            row = details[week, model, transition]
            for j, (key, _) in enumerate(geometries):
                n = int(row[key])
                y = 293 + 15 * j
                label(ax, x, y, str(n), 8.5, color=INK if n else "#677D80", ha="center")
            label(ax, x, last_y + 20, row["n_unmatched"], 8.5, bold=True, ha="center")
    for j, (_, text) in enumerate(geometries):
        y = 293 + 15 * j
        if j % 2 == 0:
            ax.add_patch(Rectangle((10, y-7), 488, 14, lw=0, facecolor="#F0F5F4", zorder=0))
        label(ax, 12, y, text, 8.25)
    line(ax, 12, 498, last_y + 10, last_y + 10)
    label(ax, 12, last_y + 20, study_value('plot_group_th_transitions.l190c31'), 8.2, bold=True)
    line(ax, 12, 498, last_y + 32, last_y + 32)
    note = study_value('plot_group_th_transitions.l192c11')
    if not weak:
        note += study_value('plot_group_th_transitions.l194c16')
    label(ax, 12, last_y + 44, note, 7.3)
    line(ax, 12, 498, panel_c-15, panel_c-15)
    signal_panel(ax, panel_c, mice)
    return fig, title


if __name__ == "__main__":
    save(figure, STEM)
