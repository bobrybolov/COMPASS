"Study-dependent module description is in the Dataset."
from study_inputs import study_value
import csv
import json
from pathlib import Path

import matplotlib as mpl
import numpy as np
import tifffile

from figure_style_a import AXIS, C2_INK, GUIDE, INK, LABEL, plt
from graphical_abstract_specimen import RGB_ORDER, specimen

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data"
OUT = ROOT / "06_figures/graphical_abstract"
ANIMALS = (study_value('current.build_graphical_abstract.l16c11'), study_value('current.build_graphical_abstract.l16c21'), study_value('current.build_graphical_abstract.l16c31'), study_value('current.build_graphical_abstract.l16c43'))
WEEKS = (1, 4, 6, 8)
SYMBOLS = ("o", "s", "^", "D")
EXAMPLE_FIELD = study_value('current.build_graphical_abstract.l19c16')
EXAMPLE_LABELS = (study_value('current.build_graphical_abstract.label_0'), study_value('current.build_graphical_abstract.label_1'), study_value('current.build_graphical_abstract.label_2'))
EXAMPLE_WIDTH_UM = 26
CHANNEL_LABELS = ("NeuN · R", "TH · G", "DAPI · B")
WIDTH, HEIGHT = 180, 142



def table(path, **filters):
    with (DATA / path).open() as fp:
        return [r for r in csv.DictReader(fp) if all(r[k] == v for k, v in filters.items())]


def per_mouse(rows, id_col, order, value):
    indexed = {r[id_col]: value(r) for r in rows}
    if len(rows) != study_value('current.build_graphical_abstract.l34c20') or set(indexed) != set(order):
        raise ValueError((study_value('current.build_graphical_abstract.l35c25part0') + f'{list(indexed)}'))
    return np.array([indexed[k] for k in order])


def measurements():
    profiles = table(study_value('current.build_graphical_abstract.l40c21'), target="647_soma",
                     space="MORPHOLOGY_PLUS_RELATIVE_PERCENTILE", zone="inner", qc="UNION_4")
    pairs = table(study_value('current.build_graphical_abstract.l42c18'), zone="inner", measure="TH_to_NeuN",
                  stage="strict_anchors_all_partners", state="qualified")
    dapi, = table("results_significance_audit/dapi_conditional.csv", analysis="field",
                  marker="DAPI", occupied_z="3", feature="volume_um3")
    assert (int(dapi["mice"]), int(dapi["fields"])) == (study_value('current.build_graphical_abstract.l46c56'), study_value('current.build_graphical_abstract.l46c59'))
    values = [
        per_mouse(profiles, "animal", ANIMALS, lambda r: 100*int(r["assigned"])/int(r["eligible"])),
        per_mouse(pairs, "animal", ANIMALS, lambda r: 100*int(r["n"])/int(r["n_anchor"])),
        np.array([100*float(dapi[f"fraction_{a}"]) for a in ANIMALS]),
    ]
    distances = [
        per_mouse(table("four_nearest_neighbors/animal.csv", qc="UNION_4", relation=key), "week",
                  list(map(str, WEEKS)), lambda r: float(r["median_um"]))
        for key in ("NeuN_NeuN", "TH_NeuN_other")
    ]
    assert sum(int(r["fields"]) for r in pairs) == study_value('current.build_graphical_abstract.l57c51')
    return values, distances


def native_crop():
    return specimen(EXAMPLE_FIELD, EXAMPLE_LABELS, EXAMPLE_WIDTH_UM, native_z=7)


def rgb_channel(image, component):
    layer = np.zeros((*image.shape, 3), dtype=image.dtype)
    layer[..., component] = image
    return layer


def export_micrograph(image_data):
    rgb, gray, _, width_um, meta, raw = image_data
    tifffile.imwrite(
        OUT / "GA01_native_crop.ome.tif", raw[list(RGB_ORDER)], photometric="minisblack", ome=True,
        metadata=dict(axes="CYX", PhysicalSizeX=meta["native_xy_um"], PhysicalSizeXUnit="µm",
                      PhysicalSizeY=meta["native_xy_um"], PhysicalSizeYUnit="µm",
                      Channel=dict(Name=["NeuN (AF647)", "TH (AF488)", "DAPI"],
                                   Color=[-study_value('current.build_graphical_abstract.l78c43'), study_value('current.build_graphical_abstract.l78c53'), 65535])),
    )
    fig, axes = plt.subplots(2,2,figsize=(4.4,4.45),facecolor="white")
    fig.subplots_adjust(left=.009,right=.991,bottom=.008,top=.955,wspace=.015,hspace=.115)
    layers = [rgb_channel(gray[original],i) for i,original in enumerate(RGB_ORDER)]
    for ax, image, name in zip(axes.flat, (rgb,*layers), ("RGB",*CHANNEL_LABELS)):
        ax.imshow(image,cmap="gray",vmin=0,vmax=1,extent=(0,width_um,width_um,0),interpolation="nearest")
        ax.set_axis_off()
        ax.set_title(name,loc="left",fontfamily="Arial",fontsize=9,color=INK,pad=2.5)
    left=axes.flat[0]
    start=width_um*.065
    y=width_um*.93
    for width, color in ((3.1,"black"),(1.7,"white")):
        left.plot([start,start+5],[y,y],color=color,lw=width,solid_capstyle="butt")
    left.text(start,y-width_um*.03,"5 µm",ha="left",va="bottom",color="white",
              fontsize=8,fontfamily="Arial",bbox=dict(facecolor=(0,0,0,.6),edgecolor="none",pad=.3))
    fig.savefig(OUT/"GA01_micrograph.png",dpi=300)
    plt.close(fig)


LABELS = {
    "ru": {
        "title": study_value('current.build_graphical_abstract.l100c17'),
        "cohort": study_value('current.build_graphical_abstract.l101c18'),
        "fields": study_value('current.build_graphical_abstract.l102c18'),
        "image": study_value('current.build_graphical_abstract.l103c17'), "group": study_value('current.build_graphical_abstract.l103c74'),
        "id": study_value('current.build_graphical_abstract.l104c14'), "week": study_value('current.build_graphical_abstract.l104c34'), "bar": study_value('current.build_graphical_abstract.l104c52'),
        "rows": (study_value('current.build_graphical_abstract.l105c17'), study_value('current.build_graphical_abstract.l105c47'), study_value('current.build_graphical_abstract.l105c119')),
        "details": ((study_value('current.build_graphical_abstract.l106c21'), study_value('current.build_graphical_abstract.l106c88')),
                    (study_value('current.build_graphical_abstract.l107c21'), study_value('current.build_graphical_abstract.l107c73')),
                    (study_value('current.build_graphical_abstract.l108c21'), study_value('current.build_graphical_abstract.l108c77'))),
        "note": study_value('current.build_graphical_abstract.l109c16'),
        "space": study_value('current.build_graphical_abstract.l110c17'),
        "from": (study_value('current.build_graphical_abstract.l111c17'), study_value('current.build_graphical_abstract.l111c39')), "units": study_value('current.build_graphical_abstract.l111c69'), "sp_note": study_value('current.build_graphical_abstract.l111c90'),
        "methods": (study_value('current.build_graphical_abstract.l112c20'), study_value('current.build_graphical_abstract.l112c68'), study_value('current.build_graphical_abstract.l112c135')),
        "bottom": study_value('current.build_graphical_abstract.l113c18'),
    },
    "en": {
        "title": study_value('current.build_graphical_abstract.l116c17'),
        "cohort": study_value('current.build_graphical_abstract.l117c18'),
        "fields": study_value('current.build_graphical_abstract.l118c18'),
        "image": study_value('current.build_graphical_abstract.l119c17'), "group": study_value('current.build_graphical_abstract.l119c49'),
        "id": "Mouse", "week": "wk", "bar": "5 µm",
        "rows": (study_value('current.build_graphical_abstract.l121c17'), study_value('current.build_graphical_abstract.l121c39'), study_value('current.build_graphical_abstract.l121c81')),
        "details": ((study_value('current.build_graphical_abstract.l122c21'), study_value('current.build_graphical_abstract.l122c69')),
                    (study_value('current.build_graphical_abstract.l123c21'), study_value('current.build_graphical_abstract.l123c60')),
                    (study_value('current.build_graphical_abstract.l124c21'), "in {v}% of within-field pairs.")),
        "note": study_value('current.build_graphical_abstract.l125c16'),
        "space": study_value('current.build_graphical_abstract.l126c17'),
        "from": (study_value('current.build_graphical_abstract.l127c17'), study_value('current.build_graphical_abstract.l127c37')), "units": "µm", "sp_note": study_value('current.build_graphical_abstract.l127c83'),
        "methods": (study_value('current.build_graphical_abstract.l128c20'), study_value('current.build_graphical_abstract.l128c59'), study_value('current.build_graphical_abstract.l128c92')),
        "bottom": study_value('current.build_graphical_abstract.l129c18'),
    },
}


def draw(lang, data, distances, image_data):
    t = LABELS[lang]
    fig = plt.figure(figsize=(WIDTH/25.4, HEIGHT/25.4), facecolor="white")
    ax = fig.add_axes([0, 0, 1, 1], xlim=(0, WIDTH), ylim=(HEIGHT, 0), aspect="equal")
    ax.set_axis_off()
    def text(x, y, content, size=8, weight="normal", color=INK, ha="left", **kwargs):
        return ax.text(x, y, content, fontsize=size, fontweight=weight, color=color,
                       ha=ha, va="center", zorder=6, **kwargs)
    def line(x0, y0, x1, y1, color=GUIDE, width=.65, **kwargs):
        ax.plot([x0,x1],[y0,y1], color=color, lw=width, solid_capstyle="butt", **kwargs)
    def mark(x, y, i, ms=3.8):
        ax.plot(x,y,SYMBOLS[i],ms=ms,mec=C2_INK,mew=.8,mfc="white" if i in (0,2) else C2_INK,zorder=5)
    def fmt(v):
        s=f"{v:.1f}"
        return s.replace(".",",") if lang=="ru" else s
    def span(arr):
        return f"{fmt(min(arr))}–{fmt(max(arr))}"
    # Top text, then microscopy and cohort results sharing a visual baseline.
    text(5,7.8,t["title"],14.7,"bold")
    text(5,15.5,t["cohort"],9.0)
    text(5,20.5,t["fields"],8,color=LABEL)
    line(5,25,175,25,color=AXIS)
    text(5,30.2,t["image"],9.6,"bold")
    text(67,30.2,t["group"],9.6,"bold")
    text(67,37.8,t["id"],7.7,color=LABEL)
    for i,(x,week) in enumerate(zip((83,101,119,137),WEEKS)):
        mark(x,37.8,i)
        text(x+2.5,37.8,f'{week} {t["week"]}',7.6,color=LABEL)

    rgb, gray, regions, size_um, _, _ = image_data
    left, top, side = 5,35,54
    ax.imshow(rgb, extent=(left,left+side,top+side,top), interpolation="nearest", zorder=0)
    bar = side*5/size_um
    # Plate coordinates set the scalebar; it does not depend on export resolution.
    line(7.5,86.3,7.5+bar,86.3,color="black",width=2.8,zorder=3)
    line(7.5,86.3,7.5+bar,86.3,color="white",width=1.65,zorder=4)
    text(7.5,83.4,t["bar"],7.3,"bold","white",
         bbox=dict(facecolor=(0,0,0,.56),edgecolor="none",pad=.7))
    tile, top_tile = 17.3,91.5
    for i,original in enumerate(RGB_ORDER):
        ch = CHANNEL_LABELS[i]
        mask = regions[original]
        layer = rgb_channel(gray[original],i)
        start = left+i*(side-tile)/2
        ax.imshow(layer,extent=(start,start+tile,top_tile+tile,top_tile),
                  cmap="gray",vmin=0,vmax=1,interpolation="nearest",zorder=0)
        coords=(np.arange(mask.shape[0])+.5)*tile/mask.shape[0]
        ax.contour(start+coords,top_tile+coords,mask.astype(int),levels=[.5],
                   colors=["#eeeeee"],linewidths=.5,zorder=3)
        text(start+tile/2,112.4,ch,8,"bold",ha="center")
    for j,phrase in enumerate(t["methods"]):
        text(5,118.5+4*j,phrase,7.7,color=LABEL)


    x0,x1=135,173
    for v in (0,50,100):
        x=x0+(x1-x0)*v/100
        line(x,45.5,x,85.4)
        text(x,43.7,str(v)+("%" if v==study_value('current.build_graphical_abstract.l192c38') else ""),6.9,color=LABEL,ha="center")
    for row,(points,y) in enumerate(zip(data,(50,65.5,81))):
        text(67,y-3.1,t["rows"][row],8.25,"bold")
        for i, phrase in enumerate(t["details"][row]):
            text(67, y+1.1+3.5*i, phrase.format(v=span(points)),7.55,
                 color=C2_INK if "{v}" in phrase else LABEL)
        for i,value in enumerate(points):
            mark(x0+(x1-x0)*value/100,y+(-2.6,-.9,.9,2.6)[i],i)
    text(67,90.8,t["note"],6.9,color=LABEL)
    line(67,96,175,96)
    text(67,102,t["space"],9.4,"bold")
    text(67,109.5,t["from"][0],7.9)
    text(67,116.3,t["from"][1],7.9)
    for points,y in zip(distances,(109.5,116.3)):
        text(108,y,f'{span(points)} {t["units"]}',8.1,"bold",C2_INK)
        # One physical scale for both directions. Vertical offsets identify mice.
        for i,value in enumerate(points):
            mark(x0+(x1-x0)*(value-10)/10,y+(-1.6,-.5,.5,1.6)[i],i,3.0)
    line(x0,120.1,x1,120.1,color=AXIS)
    for v in (10,15,20):
        x=x0+(x1-x0)*(v-10)/10
        line(x,120.1,x,121.0,color=AXIS)
        text(x,123.1,str(v)+(f' {t["units"]}' if v==study_value('current.build_graphical_abstract.l214c52') else ""),6.8,color=LABEL,ha="center")
    text(67,128.0,t["sp_note"],7.25,color=LABEL)
    line(5,132.3,175,132.3,color=AXIS)
    text(5,137.0,t["bottom"],9.0,"bold")
    return fig


def main():
    OUT.mkdir(exist_ok=True)
    image_data = native_crop()
    export_micrograph(image_data)
    data, distances = measurements()
    (OUT/"field.json").write_text(json.dumps(image_data[study_value('current.build_graphical_abstract.l226c56')], indent=2, ensure_ascii=False)+"\n")
    with mpl.rc_context({"font.family":"Arial", "svg.fonttype":"none", "svg.hashsalt":"GA01",
                         "pdf.fonttype":42, "image.composite_image":False}):
        for lang in LABELS:
            fig = draw(lang,data,distances,image_data)
            for ext in ("svg","pdf","png"):
                fig.savefig(OUT/f"GA01_{lang}.{ext}",dpi=300,facecolor="white")
            plt.close(fig)


if __name__ == "__main__":
    main()
