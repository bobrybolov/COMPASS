"""Plot target soma counts per geometric or labelled volume of a second channel."""
from study_inputs import study_value
import csv
from math import isclose
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from plot_results_cohort import point_offsets

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / study_value('plot_group_donor_density.l14c16')
STEM = "F03_group_donor_density"
WEEKS = (1, 4, 6, 8)
PAIRS = (("TH", "NeuN"), ("NeuN", "DAPI"))
DOMAINS = ("DONOR_FRAME", "DONOR_MASK")
COUNTS = {1: study_value('plot_group_donor_density.l19c13'), study_value('plot_group_donor_density.l19c18'): study_value('plot_group_donor_density.l19c21'), study_value('plot_group_donor_density.l19c26'): study_value('plot_group_donor_density.l19c29'), study_value('plot_group_donor_density.l19c34'): study_value('plot_group_donor_density.l19c37')}
SYMBOLS = ("o", "s", "^", "D")
WIDTH, HEIGHT = 510, 400
INK, ACCENT, MUTED, RULE = "#182e35", "#176467", "#465d65", "#d7e0e0"


def values():
    result = {}
    with SOURCE.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            pair = row["channel"], row["donor"]
            domain = row["domain"]
            if pair not in PAIRS or domain not in DOMAINS:
                continue
            donor_qc = "UNION_4" if domain == "DONOR_MASK" else "ALL_IDS"
            if (row["zone"], row["min_z"], row["qc"], row["donor_qc"]) != ("whole", "3", "UNION_4", donor_qc):
                continue
            week = int(row["week"])
            key = domain, pair, week
            assert key not in result and row["state"] == "OBSERVED"
            assert int(row["fields_observed"]) == int(row["fields_expected"]) == COUNTS[week]
            volume = float(row["V_um3"]) / 1e9
            count = int(row["N"])
            density = count / volume
            assert volume > 0 and count >= 0 and isclose(density, float(row["density_mm3"]))
            result[key] = count, volume, density
    assert set(result) == {(d, p, w) for d in DOMAINS for p in PAIRS for w in WEEKS}
    return result


def fmt(value, digits=0):
    return f"{value:,.{digits}f}".replace(",", "\u202f").replace(".", ",")


def build(data):
    plt.rcParams.update({"font.family": "DejaVu Sans", "text.color": INK,
                         "pdf.fonttype": 42, "svg.fonttype": "none", "svg.hashsalt": STEM})
    fig = plt.figure(figsize=(WIDTH/72, HEIGHT/72), facecolor="white")
    ax = fig.add_axes([0, 0, 1, 1], xlim=[0, WIDTH], ylim=[HEIGHT, 0])
    ax.set_axis_off()

    def text(x, y, txt, size=8.2, *, ha="left", color=INK, bold=False):
        ax.text(x, y, txt, ha=ha, va="center", fontsize=size, color=color,
                weight="bold" if bold else "normal")

    def line(x, y, x1, y1, width=.7, color=RULE):
        ax.plot([x,x1], [y,y1], lw=width, color=color, solid_capstyle="butt")

    def dot(x, y, index):
        ax.plot(x,y,ls="none",marker=SYMBOLS[index],ms=4.4,mec=ACCENT,mew=1,
                mfc="white" if index in (0,2) else ACCENT,zorder=4)

    text(10, 14, study_value('plot_group_donor_density.l71c17'), 14, bold=True)
    text(10, 32, study_value('plot_group_donor_density.l72c17'), 8.2, color=MUTED)
    for i, week in enumerate(WEEKS):
        x = 13 + i*60
        dot(x, 49, i)
        text(x+7, 49, (f'{week}' + study_value('plot_group_donor_density.l76c22part1')), 8)
    line(254,49,276,49,1,"#7d9293")
    line(265,46,265,52,1.5,INK)
    text(282,49,study_value('plot_group_donor_density.l79c16'),8)
    line(10,60,500,60)

    for domain, top, title, ticks in (
        ("DONOR_FRAME",72,study_value('plot_group_donor_density.l83c26'),(0,study_value('plot_group_donor_density.l83c89'),study_value('plot_group_donor_density.l83c96'),study_value('plot_group_donor_density.l83c103'),study_value('plot_group_donor_density.l83c110'))),
        ("DONOR_MASK",157,study_value('plot_group_donor_density.l84c26'),(0,study_value('plot_group_donor_density.l84c100'),study_value('plot_group_donor_density.l84c108'),study_value('plot_group_donor_density.l84c116'),1_000_000)),
    ):
        text(10,top,title,10.7,bold=True)
        text(10,top+15,study_value('plot_group_donor_density.l87c23'),7.4,color=MUTED)
        text(406,top+15,study_value('plot_group_donor_density.l88c24'),7.5,ha="right",bold=True)
        text(500,top+15,study_value('plot_group_donor_density.l89c24'),7.5,ha="right",bold=True)
        left,right=125,315
        def position(value):
            return left + value/ticks[-1]*(right-left)
        for tick in ticks:
            x=position(tick)
            text(x,top+15,fmt(tick),6.85,ha="center",color=MUTED)
            line(x,top+22,x,top+65,.45)
        for i,pair in enumerate(PAIRS):
            target,donor=pair
            y=top+32+22*i
            text(10,y,(f'{target}' + study_value('plot_group_donor_density.l100c22part1') + f'{donor}'),8.4,bold=True)
            dens=[data[domain,pair,w][2] for w in WEEKS]
            xs=[position(v) for v in dens]
            assert min(xs)>=left and max(xs)<=right
            offsets=point_offsets(xs)
            for j,(x,dy) in enumerate(zip(xs,offsets)):
                dot(x,y+dy,j)
            ybar=y+max(5,max(offsets)+4)
            middle=median(dens)
            line(min(xs),ybar,max(xs),ybar,.85,"#7d9293")
            mx=position(middle)
            line(mx,ybar-2,mx,ybar+2,1.6,INK)
            text(406,y,fmt(middle),9.1,ha="right",bold=True)
            text(500,y,f"{fmt(min(dens))} – {fmt(max(dens))}",8.2,ha="right")
        line(10,top+70,500,top+70)

    text(10,241,study_value('plot_group_donor_density.l116c16'),10.5,bold=True)
    text(10,255,study_value('plot_group_donor_density.l117c16'),7.8,color=MUTED)
    cols=(145,239,359,453)
    text(193,271,study_value('plot_group_donor_density.l119c17'),8.7,ha="center",bold=True)
    text(406,271,study_value('plot_group_donor_density.l120c17'),8.7,ha="center",bold=True)
    line(101,279,282,279)
    line(315,279,495,279)
    for x,t in zip(cols,(study_value('plot_group_donor_density.l123c25'),study_value('plot_group_donor_density.l123c38'),study_value('plot_group_donor_density.l123c51'),study_value('plot_group_donor_density.l123c64'))):
        text(x,288,t,7.6,ha="center",color=MUTED,bold=True)
    for i,w in enumerate(WEEKS):
        y=301+i*13
        dot(14,y,i); text(22,y,(f'{w}' + study_value('plot_group_donor_density.l127c31part1')),7.9)
        for j,(p,d) in enumerate((p,d) for p in PAIRS for d in DOMAINS):
            n,v,_ = data[d,p,w]
            text(cols[j],y,f"{fmt(n)} / {fmt(v*1000,3)}",7.8,ha="center")
    line(10,352,500,352)
    text(10,364,study_value('plot_group_donor_density.l132c16'),7.15,color=MUTED)
    text(10,376,study_value('plot_group_donor_density.l133c16'),7.15,color=MUTED)
    text(10,388,study_value('plot_group_donor_density.l134c16'),7.15,color=MUTED)
    return fig


def render():
    figure = build(values())
    for folder, ext, date_key in (("06_figures/export","svg","Date"),("build","pdf","CreationDate")):
        figure.savefig(ROOT/folder/f"{STEM}.{ext}",metadata={"Title":study_value('plot_group_donor_density.l141c69'),date_key:None})
    plt.close(figure)


if __name__ == "__main__":
    render()
