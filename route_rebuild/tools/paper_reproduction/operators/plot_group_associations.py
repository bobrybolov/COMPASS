"""Four biological replicates. Spatial associations from registered 3D masks."""
from study_inputs import study_value
import csv
from math import isclose
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from plot_results_association_examples import (CHANNELS, COLORS, NAMES, RETURNED,
                                                STYLES, read_plane, source, verify)
from plot_results_cohort import point_offsets

ROOT = Path(__file__).resolve().parents[1]
STEM = "F02_group_associations"
W, H = 510, 488
WEEKS = (1, 4, 6, 8)
ANIMALS = (study_value('plot_group_associations.l20c11'), study_value('plot_group_associations.l20c21'), study_value('plot_group_associations.l20c31'), study_value('plot_group_associations.l20c43'))
SYMBOLS = ("o", "s", "^", "D")
INK, MUTED, TEAL, LINE = "#18333A", "#405862", "#166768", "#D7E1E1"
STRICT, ALL = "strict_anchors_all_partners", "all_anchors_all_partners"

# Each row independently specifies the anchor, correspondence and denominator.
ROWS = (
    (study_value('plot_group_associations.l27c5'), ALL, "TH_to_NeuN", "qualified"),
    (study_value('plot_group_associations.l28c5'), STRICT, "TH_to_NeuN", "qualified"),
    (study_value('plot_group_associations.l29c5'), STRICT, "NeuN_to_TH", "qualified"),
    (study_value('plot_group_associations.l30c5'), STRICT, "DAPI_to_NeuN", "qualified"),
    (study_value('plot_group_associations.l31c5'), STRICT, "NeuN_TH_and_one_DAPI", "yes"),
    (study_value('plot_group_associations.l32c5'), STRICT, "DAPI_both", "qualified_both"),
    (study_value('plot_group_associations.l33c5'), STRICT, "DAPI_to_TH", "zero"),
    (study_value('plot_group_associations.l34c5'), STRICT, "DAPI_both", "zero_both"),
)


def matched_fractions():
    """Match every plotted n/N to the returned per-animal LOCAL aggregate."""
    local = ROOT / "07_tables/data/four_biology_20261128/spatial_associations.csv"
    server = RETURNED / study_value('plot_group_associations.l41c24')
    def entries(path):
        with path.open(newline="", encoding="utf-8") as data:
            records = [r for r in csv.DictReader(data)
                       if r["zone"] == "inner" and r.get("branch", "LOCAL") == "LOCAL"]
        by_key = {(r["animal"], r["stage"], r["measure"], r["state"]): r for r in records}
        assert len(records) == len(by_key)
        return by_key
    spatial, archived = entries(local), entries(server)
    fractions = []
    for _, stage, measure, state in ROWS:
        result = []
        for animal in ANIMALS:
            key = animal, stage, measure, state
            a, b = spatial[key], archived[key]
            assert (a["n"], a["n_anchor"]) == (b["n"], b["n_anchor"])
            n, total = int(a["n"]), int(a["n_anchor"])
            assert 0 <= n <= total and total > 0
            assert isclose(n / total, float(a["fraction"])) and isclose(n / total, float(b["fraction"]))
            result.append(100 * n / total)
        fractions.append(result)
    return fractions


def micrographs(fig):
    field, proof, masks, czi, channel_map = source()
    iou, enclosed = verify(field, proof, masks)
    assert masks[0].shape == (study_value('plot_group_associations.l68c30'), study_value('plot_group_associations.l68c34'), study_value('plot_group_associations.l68c39'))
    pitch = field["grid"]["spacing_zyx_um"][2]
    assert isclose(pitch, field["grid"]["spacing_zyx_um"][1])
    extent = 128 * pitch
    assert isclose(extent, study_value('plot_group_associations.l72c27'), abs_tol=.1)
    source_z = field["grid"]["context_source_z"]
    pair_z = int(np.argmax(((masks[0] == study_value('plot_group_associations.l74c41')) & (masks[1] == study_value('plot_group_associations.l74c60')) & (masks[2] == study_value('plot_group_associations.l74c79'))).sum(axis=(1, 2))))
    free_z = int(np.argmax((masks[2] == study_value('plot_group_associations.l75c40')).sum(axis=(1, 2))))
    pair_center = np.argwhere(masks[1][pair_z] == study_value('plot_group_associations.l76c50')).mean(axis=0).round().astype(int)
    free_center = np.argwhere(masks[2][free_z] == study_value('plot_group_associations.l77c50')).mean(axis=0).round().astype(int)
    specs = [(0, pair_z, pair_center, [(0,study_value('plot_group_associations.l78c42')), (1,study_value('plot_group_associations.l78c50'))]),
             (1, pair_z, pair_center, [(0,study_value('plot_group_associations.l79c42')), (1,study_value('plot_group_associations.l79c50'))]),
             (2, pair_z, pair_center, [(1,study_value('plot_group_associations.l80c42')), (2,study_value('plot_group_associations.l80c50'))]),
             (2, free_z, free_center, [(0,None), (1,None), (2,study_value('plot_group_associations.l81c62'))])]
    planes = [read_plane(czi, field, channel_map[CHANNELS[c]], source_z[z]) for c,z,_,_ in specs]
    # Use the same per-channel display window across all frames showing that channel.
    windows = {c: np.percentile(np.stack([plane for plane,(cc,*_) in zip(planes,specs) if c==cc]), (2,99.7))
               for c in range(3)}
    side = 99
    for k,(plane,(c,z,center,labels)) in enumerate(zip(planes,specs)):
        x = (study_value('plot_group_associations.l88c13'), study_value('plot_group_associations.l88c17'), study_value('plot_group_associations.l88c22'), study_value('plot_group_associations.l88c27'))[k]
        ax = fig.add_axes((x/W, (H-72-side)/H, side/W, side/H))
        y0,x0 = np.clip(center-64, 0, 384)
        cut = (slice(y0,y0+128), slice(x0,x0+128))
        ax.imshow(plane[2*y0:2*(y0+study_value('plot_group_associations.l92c35')), 2*x0:2*(x0+study_value('plot_group_associations.l92c52'))], cmap="gray",
                  vmin=windows[c][0], vmax=windows[c][1], extent=(0,extent,extent,0),
                  interpolation="nearest")
        loc = (np.arange(128)+.5)*pitch
        for ch, identity in labels:
            region = masks[ch][z][cut]
            binary = region > 0 if identity is None else region == identity
            if binary.any() and not binary.all():
                ax.contour(loc, loc, binary, levels=[.5], colors=[COLORS[ch]], linewidths=.78,
                           linestyles=STYLES[ch])
        ax.set(xlim=(0,extent), ylim=(extent,0))
        ax.set_axis_off()
        if k == 3:
            ax.plot([1,6], [3.3]*2, color="white", lw=1.7)
            ax.text(3.5, 2.7, study_value('plot_group_associations.l106c30'), fontsize=6.8, color="white",
                    ha="center", va="bottom")
    return iou, enclosed


def build_figure():
    values = matched_fractions()
    plt.rcParams.update({"font.family":"DejaVu Sans", "pdf.fonttype":42, "svg.fonttype":"none",
                         "svg.hashsalt":STEM})
    fig = plt.figure(figsize=(W/72,H/72), facecolor="white")
    ax = fig.add_axes((0,0,1,1), xlim=(0,W), ylim=(H,0))
    ax.set_axis_off()

    def label(x,y,s,size=8,weight="normal",color=INK,ha="left"):
        ax.text(x,y,s,fontsize=size,weight=weight,color=color,ha=ha,va="center")
    def line(x1,x2,y1,y2,color=LINE,lw=.6):
        ax.plot([x1,x2],[y1,y2],color=color,lw=lw,solid_capstyle="butt")
    def animal(x,y,k):
        ax.plot(x,y,marker=SYMBOLS[k],mfc="white" if k in (0,2) else TEAL,
                mec=TEAL,mew=.95,ms=4.0,ls="",zorder=5)
    label(11,13,study_value('plot_group_associations.l126c16'),13.5,"bold")
    label(11,36,study_value('plot_group_associations.l127c16'),10.6,"bold",TEAL)
    label(study_value('plot_group_associations.l128c10'),36,study_value('plot_group_associations.l128c16'),10,"bold")
    label(384,36,study_value('plot_group_associations.l129c17'),10,"bold")
    line(11,362,48,48); line(384,495,48,48)
    for x,name in zip((12,136,260,384),("RAW · TH","RAW · NeuN","RAW · DAPI","RAW · DAPI")):
        label(x,61,name,8.7,"bold")
    iou, enclosed = micrographs(fig)
    label(12,182,(study_value('plot_group_associations.l134c17part0') + f'{iou:.3f}').replace(".",","),7.6)
    label(260,182,(study_value('plot_group_associations.l135c18part0') + f'{100 * enclosed:.1f}' + study_value('plot_group_associations.l135c18part2')).replace(".",","),7.5)
    label(384,182,study_value('plot_group_associations.l136c18'),7.5)
    label(12,198,study_value('plot_group_associations.l137c17'),7.5,color=MUTED)
    for x,name,style,color in zip((54,101,163),NAMES,STYLES,("#A24527","#156D72","#665391")):
        ax.plot([x,x+12],[198,198],lw=1.6,ls=style,color=color)
        label(x+15,198,name,7.4)
    label(495,198,study_value('plot_group_associations.l141c18'),7.4,color=MUTED,ha="right")
    line(11,498,211,211)
    label(11,226,study_value('plot_group_associations.l143c17'),10.6,"bold",TEAL)
    label(study_value('plot_group_associations.l144c10'),226,study_value('plot_group_associations.l144c17'),10.2,"bold")
    for k,(x,w) in enumerate(zip((15,79,143,207),WEEKS)):
        animal(x,244,k); label(x+7,244,(f'{w}' + study_value('plot_group_associations.l146c39part1')),7.6)
    label(study_value('plot_group_associations.l147c10'),244,study_value('plot_group_associations.l147c18'),7.7,color=MUTED,ha="right")
    left,right = 186,377
    ticks = (0,25,50,75,100)
    line(11,498,254,254)
    label(11,266,study_value('plot_group_associations.l151c17'),8.1,"bold")
    label(435,266,study_value('plot_group_associations.l152c18'),7.8,"bold",ha="right")
    label(498,266,study_value('plot_group_associations.l153c18'),7.8,"bold",ha="right")
    row_y = (286,305,324,343,368,387,412,431)
    for tick in ticks:
        x=left+(right-left)*tick/100
        label(x,266,f"{tick}%",7.3,color=MUTED,ha="center")
        line(x,x,276,442)
    for y in (357,401):
        line(11,498,y,y)
    for center,(desc,*_),percentages in zip(row_y,ROWS,values):
        label(11,center,desc,7.75)
        xs = [left+(right-left)*v/100 for v in percentages]
        for k,(x,dy) in enumerate(zip(xs,point_offsets(xs))):
            animal(x,center+dy,k)
        label(435,center,f"{median(percentages):.1f}".replace(".",","),8.7,"bold",ha="right")
        spread=f"{min(percentages):.1f}–{max(percentages):.1f}".replace(".",",")
        label(498,center,spread,7.8,ha="right")
    line(11,498,447,447)
    label(11,458,study_value('plot_group_associations.l170c17'),7.65,color=MUTED)
    label(11,471,study_value('plot_group_associations.l171c17'),7.35,color=MUTED)
    return fig


def render():
    fig = build_figure()
    try:
        title = study_value('plot_group_associations.l178c16')
        fig.savefig(ROOT/"06_figures/export"/(STEM+".svg"),metadata={"Date":None,"Title":title})
        fig.savefig(ROOT/"build"/(STEM+".pdf"),metadata={"CreationDate":None,"Title":title})
    finally:
        plt.close(fig)


if __name__ == "__main__":
    render()
