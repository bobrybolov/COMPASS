"""Figure 5. Paired segmentation, count and coverage checks by mouse and marker."""
from study_inputs import study_value
from math import isclose
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

from plot_results_accuracy import MARKERS, WEEKS, sources
from plot_group_cells import GRID, INK, MUTED, SYMBOLS, TEAL, number


ROOT = Path(__file__).resolve().parents[1]
STEM = "F05_group_accuracy"
WIDTH, HEIGHT = 510, 311  # typographic points


def make_figure():
    records = sources()
    for row in records.values():
        assert isclose(float(row["delta_local_base"]), float(row["local_ap"])-float(row["base_ap"]))
        assert 0 <= int(row["LOCAL_N_matched"]) <= int(row["LOCAL_N_GT"])
        assert row["BASE_N_GT"] == row["LOCAL_N_GT"]

    plt.rcParams.update({
        "font.family": "DejaVu Sans", "text.color": INK, "svg.fonttype": "none",
        "svg.hashsalt": STEM, "pdf.fonttype": 42,
    })
    fig = plt.figure(figsize=(WIDTH/72, HEIGHT/72), facecolor="white")
    ax = fig.add_axes((0, 0, 1, 1), xlim=(0, WIDTH), ylim=(HEIGHT, 0))
    ax.set_axis_off()

    def label(x, y, text, size=8.4, *, color=INK, weight="normal", ha="left"):
        ax.text(x, y, text, fontsize=size, ha=ha, va="center", color=color, weight=weight)

    def line(x1, x2, y, *, color=GRID, width=.8):
        ax.plot((x1, x2), (y, y), color=color, lw=width, solid_capstyle="butt")

    label(10, 14, study_value('plot_group_accuracy.l40c18'), 14, weight="bold")
    label(10, 33, study_value('plot_group_accuracy.l41c18'), 8.1, color=MUTED)
    line(10, 500, 44, color="#8fa4a3")

    lefts = (49, 203, 357)
    cell_width = 46.5
    panel_headings = (
        (study_value('plot_group_accuracy.l47c9'), study_value('plot_group_accuracy.l47c15'), study_value('plot_group_accuracy.l47c45')),
        (study_value('plot_group_accuracy.l48c9'), study_value('plot_group_accuracy.l48c15'), study_value('plot_group_accuracy.l48c42')),
        (study_value('plot_group_accuracy.l49c9'), study_value('plot_group_accuracy.l49c15'), "LOCAL, IoU ≥ 0,50"),
    )
    for left, (letter, title, detail) in zip(lefts, panel_headings):
        label(left, 57, letter, 10.1, color=TEAL, weight="bold")
        label(left+13, 57, title, 9.8, weight="bold")
        label(left, 72, detail, 7.7, color=MUTED)
        line(left, left+3*cell_width, 81, color=TEAL, width=.8)
        for column, marker in enumerate(MARKERS):
            label(left+(column+.5)*cell_width, 92, marker, 8.25, weight="bold", ha="center")

    for i, week in enumerate(WEEKS):
        y = 114+i*24
        ax.plot(12, y, marker=SYMBOLS[i], ms=4.5, mew=.95, mec=TEAL,
                mfc="white" if i in (0, 2) else TEAL, ls="none")
        label(18, y, (f'{week}' + study_value('plot_group_accuracy.l63c21part1')), 7.4)
        for j, marker in enumerate(MARKERS):
            row = records[week, marker]
            delta = float(row["delta_local_base"])
            base = int(row["BASE_count_abs"])
            local = int(row["LOCAL_count_abs"])
            matched = int(row["LOCAL_N_matched"])
            reference = int(row["LOCAL_N_GT"])
            example = week==1 and marker=="TH"
            for panel, fill in enumerate((
                "#faebe5" if delta < 0 else "#edf4f3",
                "#f3f5f5",
                "#f8ebe2" if example else "#edf2f4",
            )):
                x = lefts[panel]+j*cell_width
                ax.add_patch(Rectangle((x, y-11), cell_width-1.15, 22.6, linewidth=0, facecolor=fill))
                center = x+cell_width/2
                if panel==0:
                    sign = "−" if delta<0 else "+"
                    label(center, y, sign+number(abs(delta), 3), 9.0, weight="bold", ha="center")
                elif panel==1:
                    label(center, y, f"{base} → {local}", 8.0, ha="center")
                else:
                    label(center, y-4.2, number(100*matched/reference, 1)+"%", 8.0, weight="bold", ha="center")
                    label(center, y+5.0, f"{matched}/{reference}", 6.9, color=MUTED, ha="center")

    wins = sum(float(r["delta_local_base"])>0 for r in records.values())
    base_error, local_error = (sum(int(r[b+"_count_abs"]) for r in records.values()) for b in ("BASE", "LOCAL"))
    matched, ref = (sum(int(r[k]) for r in records.values()) for k in ("LOCAL_N_matched", "LOCAL_N_GT"))
    for x, total, caption in zip(lefts,
                                 (f"{wins}/{len(records)}", f"{base_error} → {local_error}",
                                  f"{number(matched)} / {number(ref)}"),
                                 (study_value('plot_group_accuracy.l95c34'), study_value('plot_group_accuracy.l95c83'),
                                  study_value('plot_group_accuracy.l96c34'))):
        label(x, 211, total, 10.6, weight="bold", color=TEAL)
        label(x, 222, caption, 7.0, color=MUTED)

    line(10, 500, 233)
    example = records[1, "TH"]
    n, total = int(example["LOCAL_N_matched"]), int(example["LOCAL_N_GT"])
    deficit = -float(example["LOCAL_pred_minus_GT_union_pct"])
    error = float(example["LOCAL_median_abs_volume_error_pct"])
    assert deficit > 0
    label(10, 246, (study_value('plot_group_accuracy.l106c19part0') + f'{n}' + study_value('plot_group_accuracy.l106c19part2') + f'{total}' + study_value('plot_group_accuracy.l106c19part4')), 10, weight="bold")
    label(10, 261, (study_value('plot_group_accuracy.l107c19part0') + f'{number(deficit, 1)}' + '%.'), 8.3)
    label(10, 273, (study_value('plot_group_accuracy.l108c19part0') + f'{n}' + study_value('plot_group_accuracy.l108c19part2') + f'{number(error, 1)}' + '%.'), 8.3)
    line(10, 500, 283)
    label(10, 294, study_value('plot_group_accuracy.l110c19'), 7.2, color=MUTED)
    label(10, 304, study_value('plot_group_accuracy.l111c19'), 7.1, color=MUTED)
    return fig


def render():
    fig = make_figure()
    for ext, out in (("svg", ROOT/"06_figures/export"), ("pdf", ROOT/"build")):
        metadata = {"Title": study_value('plot_group_accuracy.l118c29'),
                    "Date" if ext == "svg" else "CreationDate": None}
        fig.savefig(out / f"{STEM}.{ext}", metadata=metadata)
    plt.close(fig)


if __name__ == "__main__":
    render()
