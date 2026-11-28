"""Render the concluding Results panel from the four-mouse LOCAL exports."""
from study_inputs import study_value
import csv
import math
from pathlib import Path
from statistics import mean

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.transforms import blended_transform_factory

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data"
EXPORT = ROOT / "06_figures/export"
STEM = "F06_results_summary_20261128"
ANIMALS = (study_value('plot_results_summary.l17c11'), study_value('plot_results_summary.l17c21'), study_value('plot_results_summary.l17c31'), study_value('plot_results_summary.l17c43'))
WEEKS = (1, 4, 6, 8)
QC = ("all_anchors_all_partners", "strict_anchors_all_partners")
FEATURES = ("volume_um3", "axis_ratio_L1_L2")
INK = "#1e3035"
MUTED = "#515d61"
GRID = "#dce1e2"
TH = "#A24527"
DAPI = "#665391"


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def selected_values():
    rows = read_csv(DATA / study_value('plot_results_summary.l34c27'))
    observations = [row for row in rows if (row["zone"], row["measure"], row["state"]) ==
                    ("inner", "TH_to_NeuN", "qualified") and row["stage"] in QC]
    associations = {(row["animal"], row["stage"]): row for row in observations}
    assert len(associations) == len(observations) == study_value('plot_results_summary.l38c53')
    for row in associations.values():
        assert math.isclose(int(row["n"]) / int(row["n_anchor"]), float(row["fraction"]))

    directory = DATA / study_value('plot_results_summary.l42c23')
    observations = [r for r in read_csv(directory / "animal-concordance.csv")
                    if r["marker"] == "DAPI" and r["zone"] == "whole" and r["feature"] in FEATURES]
    concordance = {(r["animal"], r["feature"]): r for r in observations}
    assert len(concordance) == len(observations) == study_value('plot_results_summary.l46c52')
    evaluable = [r for r in read_csv(directory / "czi-concordance.csv")
                 if r["marker"] == "DAPI" and r["zone"] == "whole" and r["concordance"]]
    for (animal, feature), row in concordance.items():
        czi = [float(r["concordance"]) for r in evaluable
               if (r["animal"], r["feature"]) == (animal, feature)]
        assert len(czi) == int(row["czi_evaluable"])
        assert math.isclose(mean(czi), float(row["concordance"]))
        omitted = [mean(czi[:i]+czi[i+1:]) for i in range(len(czi))]
        assert math.isclose(min(omitted), float(row["leave_czi_out_min"]))
        assert math.isclose(max(omitted), float(row["leave_czi_out_max"]))
    return associations, concordance


def percent(x):
    return f"{100 * x:.1f}".replace(".", ",")


def count(x):
    return f"{int(x):,}".replace(",", "\u2009")


def panel_grid(ax, ticks, limits):
    ax.set_xlim(*limits)
    ax.set_ylim(3.47, -.49)
    ax.set_yticks([])
    ax.set_xticks(ticks)
    ax.tick_params(axis="x", labelsize=7.4, length=0, pad=4, colors=MUTED)
    ax.spines[:].set_visible(False)
    ax.spines["bottom"].set_visible(True)
    ax.spines["bottom"].set_color(GRID)
    ax.set_axisbelow(True)
    ax.grid(axis="x", color=GRID, linewidth=.50, zorder=0)
    for y in (.5,1.5,2.5):
        ax.axhline(y,color="#e6e9e9",linewidth=.55,zorder=0)


def draw():
    associations, concordance = selected_values()
    plt.rcParams.update({"font.family":"DejaVu Sans", "font.size":8, "text.color":INK,
                         "svg.fonttype":"none","pdf.fonttype":42,
                         "svg.hashsalt":"compass-summary-f06-v1"})
    fig = plt.figure(figsize=(7.28,4.88), facecolor="white")
    left=fig.add_axes([.134,.294,.37,.448])
    right=fig.add_axes([.57,.294,.392,.448])
    fig.text(.025,.95,study_value('plot_results_summary.l91c22'),fontsize=15,weight="bold",va="top")
    fig.text(.026,.874,study_value('plot_results_summary.l92c23'),fontsize=9,color=MUTED)
    fig.text(.132,.801,study_value('plot_results_summary.l93c23'),fontsize=9.4,weight="bold")
    fig.text(.568,.801,study_value('plot_results_summary.l94c23'),fontsize=9.4,weight="bold")
    fig.text(.026,.748,study_value('plot_results_summary.l95c23'), fontsize=7.5, weight="bold",va="center")
    panel_grid(left,(40,50,60,70,80,90,100),(36,101))
    panel_grid(right,(20,30,40,50,60,70,80),(20,80))
    right.axvline(50,color=MUTED,ls=(0,(3,2)),linewidth=.85,zorder=1)
    ordinate = blended_transform_factory(fig.transFigure, left.transData)
    for y,(animal,week) in enumerate(zip(ANIMALS,WEEKS)):
        fig.text(.026,y,(f'{week}' + study_value('plot_results_summary.l101c24part1')),fontsize=8.4, weight="bold", transform=ordinate,va="center")
        before,after = [associations[animal, stage] for stage in QC]
        points = [100*float(r["fraction"]) for r in (before,after)]
        left.plot(points,[y,y],color="#b39486",lw=1.45,solid_capstyle="round",zorder=2)
        for row,x,filled in zip((before,after),points,(False,True)):
            left.plot(x,y,marker="o",ms=6.1,markerfacecolor=TH if filled else "white",
                      markeredgecolor=TH,markeredgewidth=1.2,ls="",zorder=3)
            left.annotate(percent(float(row["fraction"])),(x,y),xytext=(0,6),
                          textcoords="offset points",ha="center",va="bottom",fontsize=7.6,
                          color=TH if filled else INK,weight="bold")
            left.annotate(f'{count(row["n"])}/{count(row["n_anchor"])}',(x,y),
                          xytext=(0,-6.5),textcoords="offset points",ha="center",
                          va="top",fontsize=6.8,color=MUTED)
        for feature,delta,marker in zip(FEATURES,(.105,-.105),("s","D")):
            row=concordance[animal,feature]
            point=float(row["concordance"])*100
            low=float(row["leave_czi_out_min"])*100
            high=float(row["leave_czi_out_max"])*100
            pos=y+delta
            right.plot((low,high),(pos,pos),color=DAPI,lw=1.35,solid_capstyle="round")
            right.vlines((low,high),pos-.055,pos+.055,color=DAPI,lw=.8)
            right.plot(point,pos,marker=marker,mfc="white" if feature==FEATURES[0] else DAPI,
                       mec=DAPI,mew=1.15,ms=5.1,ls="",zorder=3)
            toward_left=feature==FEATURES[0]
            right.annotate(percent(float(row["concordance"])),(low if toward_left else high,pos),
                           xytext=(-5 if toward_left else 5,0),textcoords="offset points",
                           ha="right" if toward_left else "left",va="center",
                           fontsize=7.5,weight="bold",color=INK)
    left.set_xlabel(study_value('plot_results_summary.l129c20'),fontsize=8.3,labelpad=6,weight="bold")
    right.set_xlabel(study_value('plot_results_summary.l130c21'),fontsize=8.3,labelpad=6,weight="bold")

    def legend_entry(x,y,marker,color,label,filled):
        fig.add_artist(Line2D([x],[y],transform=fig.transFigure,ls="",marker=marker,
                       mfc=color if filled else "white",mec=color,mew=1.1,ms=5.5))
        fig.text(x+.016,y,label,fontsize=7.6,va="center")
    legend_entry(.143,.159,"o",TH,study_value('plot_results_summary.l136c34'),False)
    legend_entry(.288,.159,"o",TH,study_value('plot_results_summary.l137c34'),True)
    legend_entry(.578,.159,"s",DAPI,study_value('plot_results_summary.l138c36'),False)
    legend_entry(.707,.159,"D",DAPI,study_value('plot_results_summary.l139c36'),True)
    fig.add_artist(Line2D([.026,.97],[.124,.124],transform=fig.transFigure,color=GRID,lw=.7))
    fig.text(.026,.095,study_value('plot_results_summary.l141c23'),
             fontsize=7.25,va="center",color=MUTED)
    fig.text(.026,.058,study_value('plot_results_summary.l143c23'),
             fontsize=7.25,va="center",color=MUTED)
    fig.text(.026,.025,study_value('plot_results_summary.l145c23'),
             fontsize=7.25,va="center",color=MUTED)
    for extension, directory in (("svg",EXPORT),("pdf",ROOT/"build")):
        directory.mkdir(exist_ok=True)
        metadata={"Date":None} if extension=="svg" else {"CreationDate":None}
        fig.savefig(directory / f"{STEM}.{extension}",metadata=metadata)
    plt.close(fig)


if __name__ == "__main__":
    draw()
