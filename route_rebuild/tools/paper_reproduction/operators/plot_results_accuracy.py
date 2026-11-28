"""Plot paired count errors and reference-mask coverage on the 16 four-mouse CHECK fields."""
from study_inputs import study_value
import csv
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle
from matplotlib.transforms import blended_transform_factory

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "07_tables/data/four_technical_synthesis_20261128"
STEM = "F05_results_accuracy_20261128"
MARKERS = ("TH", "NeuN", "DAPI")
WEEKS = (1, 4, 6, 8)
INK = "#203339"
MUTED = "#556268"
GRID = "#dce1e2"
TEAL = "#156D72"
COLORS = ("#A24527", TEAL, "#665391")


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def sources():
    rows = read_csv(DIRECTORY / "animal-marker.csv")
    records = {(int(r["week"]),r["marker"]): r for r in rows}
    fields = read_csv(DIRECTORY / "field-volume-coverage.csv")
    assert len(records) == len(rows) == study_value('plot_results_accuracy.l34c40') and len({f["field"] for f in fields}) == study_value('plot_results_accuracy.l34c84')
    for (week,marker), row in records.items():
        for branch in ("BASE","LOCAL"):
            group = [f for f in fields if (int(f["week"]),f["marker"],f["branch"]) ==
                     (week,marker,branch)]
            assert len(group) == len({f["field"] for f in group}) == study_value('plot_results_accuracy.l39c69')
            for key in ("N_GT","N_pred","N_matched"):
                assert sum(int(f[key]) for f in group) == int(row[branch+"_"+key])
            count_error = sum(abs(int(f["N_pred"])-int(f["N_GT"])) for f in group)
            assert count_error == int(row[branch+"_count_abs"])
            predicted = sum(float(f["pred_union_um3"]) for f in group)
            reference = sum(float(f["GT_union_um3"]) for f in group)
            assert math.isclose(study_value('plot_results_accuracy.l46c32')*(predicted-reference)/reference,
                                float(row[branch+"_pred_minus_GT_union_pct"]),abs_tol=1e-7)
    return records


def percent(value):
    return f"{value:.1f}".replace(".",",")


def make_plot():
    records = sources()
    plt.rcParams.update({"font.family":"DejaVu Sans","font.size":8,"text.color":INK,
                         "svg.fonttype":"none","pdf.fonttype":42,
                         "svg.hashsalt":"compass-accuracy-F05-v1"})
    fig=plt.figure(figsize=(7.28,5.0),facecolor="white")
    fig.text(.026,.96,study_value('plot_results_accuracy.l61c22'),fontsize=15,weight="bold",va="top")
    fig.text(.027,.881,study_value('plot_results_accuracy.l62c23'),
             fontsize=8.8,color=MUTED)
    fig.text(.026,.80,study_value('plot_results_accuracy.l64c22'),fontsize=10,weight="bold")
    fig.text(.605,.80,study_value('plot_results_accuracy.l65c22'),fontsize=10,weight="bold")
    grouping=((study_value('plot_results_accuracy.l66c15'),"count_abs",.116,.216,[0,150,300],310),
              (study_value('plot_results_accuracy.l67c15'),"P10_count_abs",.383,.171,[0,30,60],64))
    ax_for_labels=None
    for title,suffix,left,width,ticks,maximum in grouping:
        ax=fig.add_axes([left,.355,width,.332])
        ax_for_labels=ax
        ax.set_xlim(0,maximum)
        ax.set_ylim(3.5,-.5)
        ax.set_yticks([])
        ax.set_xticks(ticks)
        ax.tick_params(axis="x",labelsize=7.0,length=0,pad=4,colors=MUTED)
        ax.spines[:].set_visible(False)
        ax.spines["bottom"].set_visible(True)
        ax.spines["bottom"].set_color(GRID)
        ax.set_axisbelow(True)
        ax.grid(axis="x",color=GRID,lw=.55)
        fig.text(left+width/2,.725,title,ha="center",fontsize=8,weight="bold")
        for y,week in enumerate(WEEKS):
            totals=[sum(int(records[week,marker][branch+"_"+suffix]) for marker in MARKERS)
                    for branch in ("BASE","LOCAL")]
            ax.plot(totals,[y,y],color="#a5babd",lw=1.5,solid_capstyle="round",zorder=2)
            for index,(n,filled) in enumerate(zip(totals,(False,True))):
                ax.plot(n,y,marker="o",ms=5.4,mfc=TEAL if filled else "white",
                        mec=TEAL,mew=1.05,ls="",zorder=3)
                ax.annotate(str(n),(n,y),xytext=(0,5 if index==0 else -5.2),
                            textcoords="offset points",ha="center",va="bottom" if index==0 else "top",
                            fontsize=7.4,color=INK if index==0 else TEAL,weight="bold")
        for y in (.5,1.5,2.5):
            ax.axhline(y,color="#e5e9e9",lw=.54,zorder=0)
        base,local=(sum(int(r[branch+"_"+suffix]) for r in records.values())
                    for branch in ("BASE","LOCAL"))
        fig.text(left+width/2,.257,f"{base} → {local}",ha="center",va="center",fontsize=10,
                 color=TEAL,weight="bold")

    axis_transform=blended_transform_factory(fig.transFigure,ax_for_labels.transData)
    fig.text(.026,.725,study_value('plot_results_accuracy.l101c23'),fontsize=7.4,color=MUTED)
    for y,week in enumerate(WEEKS):
        fig.text(.026,y,(f'{week}' + study_value('plot_results_accuracy.l103c24part1')),fontsize=8.2,weight="bold",
                 transform=axis_transform,va="center")
    fig.text(.026,.257,study_value('plot_results_accuracy.l105c23'),fontsize=7.6,color=MUTED,weight="bold",va="center")

    matrix=fig.add_axes([.606,.355,.37,.332])
    matrix.set_xlim(-.5,2.5)
    matrix.set_ylim(3.5,-.5)
    matrix.axis("off")
    for column,(marker,color) in enumerate(zip(MARKERS,COLORS)):
        fig.text(.606+.37*(column+.5)/3,.725,marker,ha="center",fontsize=8.3,weight="bold",color=color)
        for y,week in enumerate(WEEKS):
            record=records[week,marker]
            n=int(record["LOCAL_N_matched"])
            reference=int(record["LOCAL_N_GT"])
            highlighted=week==1 and marker=="TH"
            shade="#f8ebe3" if highlighted else "#f1f4f4"
            matrix.add_patch(Rectangle((column-.48,y-.47),.96,.94,facecolor=shade,
                                       edgecolor="none"))
            matrix.text(column,y-.13,percent(100*n/reference)+"%",ha="center",va="center",
                        fontsize=8.2,color=COLORS[0] if highlighted else INK,weight="bold")
            matrix.text(column,y+.20,f"{n}/{reference}",fontsize=6.75,ha="center",va="center",color=MUTED)

    for x,fill,label in [(.100,"white",study_value('plot_results_accuracy.l125c39')),(.345,TEAL,study_value('plot_results_accuracy.l125c86'))]:
        fig.add_artist(Line2D([x],[.174],transform=fig.transFigure,ls="",marker="o",ms=5.6,
                              mfc=fill,mec=TEAL,mew=1.1))
        fig.text(x+.016,.174,label,fontsize=7.5,va="center")
    fig.text(.606,.32,study_value('plot_results_accuracy.l129c22'),fontsize=7.3,color=MUTED)
    example=records[1,"TH"]
    volume=percent(abs(float(example["LOCAL_pred_minus_GT_union_pct"])))
    fig.text(.606,.257,(study_value('plot_results_accuracy.l132c23part0') + f'{volume}' + '%'),color=COLORS[0],fontsize=8.0,
             weight="bold",va="center")
    fig.text(.606,.206,study_value('plot_results_accuracy.l134c23'),fontsize=7.1,
             color=MUTED,va="center")
    fig.add_artist(Line2D([.026,.976],[.132,.132],transform=fig.transFigure,color=GRID,lw=.7))
    fig.text(.026,.097,study_value('plot_results_accuracy.l137c23'),
             fontsize=7.15,color=MUTED,va="center")
    fig.text(.026,.058,study_value('plot_results_accuracy.l139c23'),
             fontsize=7.15,color=MUTED,va="center")
    for extension,directory in (("svg",ROOT / "06_figures/export"),("pdf",ROOT / "build")):
        directory.mkdir(exist_ok=True)
        metadata={"Date":None} if extension=="svg" else {"CreationDate":None}
        fig.savefig(directory/f"{STEM}.{extension}",metadata=metadata)
    plt.close(fig)


if __name__=="__main__":
    make_plot()
