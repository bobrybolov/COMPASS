"""Plot RAW shape–brightness concordance for each mouse and its nested CZI files."""
from study_inputs import study_value
import csv
import hashlib
import json
from itertools import groupby
from pathlib import Path
from statistics import mean, median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / study_value('plot_group_fluorescence.l15c16')
STEM = "F06_group_fluorescence"
MARKERS = ("TH", "NeuN", "DAPI")
FEATURES = ("volume_um3", "axis_ratio_L1_L2")
WEEKS = (1, 4, 6, 8)
SYMBOLS = ("o", "s", "^", "D")
INK, MUTED, TEAL, PALE = "#20363b", "#475d64", "#11696e", "#b6c6c8"


def read_estimates():
    receipt = json.loads((SOURCE / "receipt.json").read_text())
    def read(filename):
        path = SOURCE / filename
        assert hashlib.sha256(path.read_bytes()).hexdigest() == receipt["artifacts"][filename]
        with path.open(encoding="utf-8", newline="") as stream:
            return [r for r in csv.DictReader(stream) if r["zone"] == "whole" and r["concordance"]]
    def key(row):
        return row["feature"], row["marker"], int(row["week"])

    czi = {k: list(group) for k, group in groupby(sorted(read("czi-concordance.csv"),key=key), key)}
    animal = {key(r): r for r in read("animal-concordance.csv")}
    assert set(animal) == set(czi) == {(f,m,w) for f in FEATURES for m in MARKERS for w in WEEKS}
    values = {}
    for k,r in animal.items():
        files = czi[k]
        fractions = np.array([float(x["concordance"]) for x in files])
        estimate = float(r["concordance"])
        assert len({x["czi"] for x in files}) == len(files) == int(r["czi_evaluable"])
        assert np.isclose(estimate, mean(fractions))
        loo = (fractions.sum()-fractions)/(len(fractions)-1)
        assert np.allclose([loo.min(),loo.max()],list(map(float,[r["leave_czi_out_min"], r["leave_czi_out_max"]])))
        if k[1] == "DAPI":
            expected_direction = loo < .5 if k[0] == FEATURES[0] else loo > .5
            assert expected_direction.all()
        values[k] = (estimate*100, np.sort(fractions)*100)
    return values


def percent(x):
    return f"{x:.1f}".replace(".",",")+"%"


def render():
    data = read_estimates()
    plt.rcParams.update({"font.family":"DejaVu Sans","font.size":8.3,"svg.fonttype":"none",
                         "pdf.fonttype":42,"svg.hashsalt":STEM,"text.color":INK})
    fig = plt.figure(figsize=(180/25.4,134/25.4))
    fig.text(.026,.951,study_value('plot_group_fluorescence.l62c23'),fontsize=14.0,weight="bold")
    fig.text(.026,.903,study_value('plot_group_fluorescence.l63c23'),fontsize=8.1)
    for i,marker in enumerate(MARKERS):
        fig.text(.236+.300*i,.82,marker,ha="center",fontsize=10.4,weight="bold",color=TEAL)
    for i,(feature,heading) in enumerate(zip(FEATURES,(study_value('plot_group_fluorescence.l66c55'),study_value('plot_group_fluorescence.l66c90')))):
        top=.747-.355*i
        fig.text(.025,top+.04,heading,fontsize=9.8,weight="bold")
        for j,marker in enumerate(MARKERS):
            ax=fig.add_axes([.113+.300*j,top-.20,.246,.19])
            ax.set(xlim=(-2,102),ylim=(3.54,-.53))
            ax.spines[:].set_visible(False)
            ax.set_xticks([0,25,50,75,100],labels=["0","","50","","100"])
            ax.tick_params(axis="x",length=0,labelsize=7,pad=2.5,colors=MUTED)
            ax.set_yticks(range(4),labels=[(f'{w}' + study_value('plot_group_fluorescence.l75c43part1')) for w in WEEKS] if j==0 else [])
            ax.tick_params(axis="y",length=0,labelsize=7.3,pad=5,colors=INK)
            ax.grid(axis="x",color="#e1e7e7",lw=.5)
            ax.axvline(50,color="#71898c",ls=(0,(3,2)),lw=.85)
            individual=[]
            for wi,week in enumerate(WEEKS):
                val,files=data[feature,marker,week]
                # Offset file markers vertically; horizontal positions are exact.
                levels=np.resize([-.17,.17,-.08,.08,0.],len(files))
                ax.scatter(files,wi+levels,s=10,c=PALE,edgecolors="none",zorder=2)
                ax.scatter(val,wi,s=26,marker=SYMBOLS[wi],linewidths=1.05,edgecolors=TEAL,
                           facecolors=("white" if wi%2==0 else TEAL),zorder=4)
                individual.append(val)
            fig.text(.236+.300*j,top-.267,study_value('plot_group_fluorescence.l88c42')+percent(median(individual)),ha="center",
                     fontsize=8.0,weight="bold",color=TEAL)
    fig.add_artist(plt.Line2D([.028,.975],[.112,.112],transform=fig.transFigure,color="#c8d4d5",lw=.75))
    fig.text(.028,.077,study_value('plot_group_fluorescence.l91c23'),fontsize=7.4)
    fig.text(.028,.047,study_value('plot_group_fluorescence.l92c23'),fontsize=7.4,color=MUTED)
    for folder,ext,meta in (("06_figures/export","svg",{"Date":None}),("build","pdf",{"CreationDate":None})):
        fig.savefig(ROOT/folder/f"{STEM}.{ext}",metadata={**meta,"Title":study_value('plot_group_fluorescence.l94c73')})
    plt.close(fig)


if __name__ == "__main__":
    render()
