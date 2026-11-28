"""Draw the 14 annotated plates from the underlying animal, field and plane tables."""
from study_inputs import study_value
import csv
import json
from collections import Counter
from functools import lru_cache
from pathlib import Path
from statistics import median

import matplotlib as mpl
mpl.use("Agg")
from matplotlib import font_manager, pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter, MaxNLocator
from gallery_observations import MARKERS, SHAPES, METHODS

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build/figure_style_series/support"
DATA = "07_tables/data/"
IDS = (study_value('style_a_support.l19c7'), study_value('style_a_support.l19c17'), study_value('style_a_support.l19c27'), study_value('style_a_support.l19c39'))
W = (1, 4, 6, 8)
MARK = ("TH", "NeuN", "DAPI")
Y = (3, 2, 1, 0)
BLACK, GRAY, TEAL = "#222222", "#777777", "#3F696E"
OPEN, SOLID, SQUARE, DISTINCT = ("o", "white", BLACK), ("o", BLACK, BLACK), ("s", "white", TEAL), ("s", "white", BLACK)
PROFILE = (OPEN, SOLID, SQUARE)
MS = (OPEN, SOLID, DISTINCT)
FEATURE = ("volume_um3", "axis_ratio_L1_L2")
KEYS = (study_value('style_a_support.l28c8'), study_value('style_a_support.l28c22'))
NOTES = MARKERS + SHAPES + METHODS
manifest = []


@lru_cache(None)
def rows(name):
    with (ROOT / DATA / name).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def subset(name, **criteria):
    return [r for r in rows(name) if all(r[k] == str(v) for k, v in criteria.items())]


def one(name, **criteria):
    items = subset(name, **criteria)
    if len(items) != 1:
        raise ValueError((name, criteria, len(items)))
    return items[0]


def nums(x, decimals=0):
    return f"{x:,.{decimals}f}".replace(",", " ").replace(".", ",")


def key(marker):
    shape, face, edge = marker
    return Line2D([], [], lw=0, marker=shape, markerfacecolor=face,
                  markeredgecolor=edge, markersize=5, markeredgewidth=1.05)


def pt(ax, x, y, marker=SOLID):
    shape, face, edge = marker
    ax.plot(x, y, marker=shape, linestyle="none", markerfacecolor=face,
            markeredgecolor=edge, markeredgewidth=1.05, markersize=5.0, zorder=4)


def plate(widths, height=74, width=180):
    fig, axes = plt.subplots(1, len(widths), squeeze=False, figsize=(width/25.4, height/25.4),
                             gridspec_kw={"width_ratios": widths}, layout="constrained")
    fig.get_layout_engine().set(w_pad=.07, h_pad=.08, wspace=.11)
    return fig, list(axes[0])


def head(ax, title):
    ax.set_title(title, fontweight="bold", fontsize=8, loc="left", pad=8)


def line(ax, x, style="--"):
    ax.axvline(x, color=GRAY, lw=.95, ls=style, zorder=1)


def axes4(ax, title, label, ticks=None, lim=None, left=True):
    head(ax, title)
    if ticks is not None:
        ax.set_xticks(ticks)
    if lim is not None:
        ax.set_xlim(*lim)
    ax.set_yticks(Y, [(f'{w}' + study_value('style_a_support.l87c22part1')) for w in W] if left else [""]*4)
    ax.set_ylim(-.55, 3.55)
    ax.set_xlabel(label)
    ax.xaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:g}".replace(".", ",")))
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#e6e6e6", lw=.8)
    ax.spines[["right", "top", "left"]].set_visible(False)
    ax.tick_params(axis="y", length=0)
    if ticks is None:
        ax.xaxis.set_major_locator(MaxNLocator(5))
    for side in ax.spines.values():
        side.set_color(GRAY)


def legend(ax, markers, labels, ncol=2):
    ax.legend([key(k) for k in markers], labels, loc="upper left", bbox_to_anchor=(0, -.36),
              borderaxespad=0, frameon=False, ncol=ncol, handlelength=1, columnspacing=1.0,
              handletextpad=.35)


def tab(ax, title, texts, align="left"):
    head(ax, title)
    ax.set_ylim(-.55, 3.55)
    ax.set_xlim(0, 1)
    ax.axis("off")
    for y, value in zip(Y, texts):
        ax.text(0 if align == "left" else 1, y, value, ha=align, va="center", linespacing=1.16)


def pair(ax, a, b, y, connect=True):
    if connect:
        ax.plot([a,b], [y,y], color="#9b9b9b", lw=1, zorder=2)
    # Distinct rows prevent one symbol hiding the other when the two estimates coincide.
    offset = .075 if abs(a-b) < (ax.get_xlim()[1]-ax.get_xlim()[0])*.033 else 0
    pt(ax, a, y+offset, OPEN)
    pt(ax, b, y-offset, SOLID)


def emit(fig, annotations, title, caption, extra=()):
    ident = f"support-{min(annotations):02d}"
    local_notes = [n for n in NOTES if set(n[0]) & set(annotations)]
    assert len({n[1] for n in local_notes}) == 1
    original = local_notes[0][1]
    paths = [ROOT/"06_figures/export"/(original+".svg"), *sorted((ROOT/"build/full_gallery_ru/assets").glob(original+".*"))]
    linked = [str(p.relative_to(ROOT)) for p in paths if p.is_file()]
    assert linked, original
    sources = list(dict.fromkeys([x for n in local_notes for x in n[study_value('style_a_support.l133c68')]] + list(extra) + linked[:1]))
    assert all((ROOT/s).is_file() for s in sources)
    for ext in ("svg", "pdf"):
        fig.savefig(OUT / f"{ident}.{ext}", metadata={"Title":title, **({"Date":None} if ext=="svg" else {})})
    plt.close(fig)
    manifest.append(dict(id=ident,title=title,svg=f"{ident}.svg",pdf=f"{ident}.pdf",
                         caption=caption,notes=list(annotations),sources=sources))


def density(w):
    return one(study_value('style_a_support.l143c15'), week=w, channel="NeuN",
               domain="GEOMETRIC", min_z=3, qc="UNION_4", zone="whole",donor_qc="ALL_IDS")


def volume(w, channel):
    return one("four_measurement_synthesis_20261128/physical-shape.csv", week=w,
               channel=channel, zone="inner_complete", qc="UNION_4", z=3, feature="volume_um3",
               branch="LOCAL")


def association(i, channel, strict=True):
    stage = "strict_anchors_all_partners" if strict else "all_anchors_all_partners"
    return one(study_value('style_a_support.l155c15'), animal=IDS[i], measure=channel+"_to_NeuN",
               state="qualified", zone="inner",stage=stage)


def fraction(row):
    return nums(int(row["n"]))+"/"+nums(int(row["n_anchor"]))


def sizes():
    f,(a,t,b,u)=plate([2.2,1.4,2.1,.53],68)
    axes4(a,study_value('style_a_support.l165c12'),study_value('style_a_support.l165c41'),[study_value('style_a_support.l165c74'),study_value('style_a_support.l165c80'),study_value('style_a_support.l165c86'),study_value('style_a_support.l165c92')],(study_value('style_a_support.l165c100'),study_value('style_a_support.l165c106')))
    a.xaxis.set_major_formatter(FuncFormatter(lambda val, _: nums(val)))
    axes4(b,study_value('style_a_support.l167c12'),study_value('style_a_support.l167c33'),[100,200,300,400],(60,440),False)
    counts=[]; sizes=[]
    for w,y in zip(W,Y):
        r=density(w); q=volume(w,"DAPI")
        pt(a,float(r["density_mm3"]),y)
        a.annotate(nums(float(r["density_mm3"])),(float(r["density_mm3"]),y),(0,6),textcoords="offset points",ha="center")
        counts.append(nums(int(r["N"]))+" / "+nums(float(r["V_um3"])*1e-9,5))
        b.hlines(y,float(q["q25"]),float(q["q75"]),color=GRAY, lw=1.35)
        pt(b,float(q["median"]),y)
        b.annotate(nums(float(q["median"])),(float(q["median"]),y),(0,6),textcoords="offset points",ha="center")
        sizes.append(nums(int(q["N"])))
    tab(t,study_value('style_a_support.l178c10'),counts)
    tab(u,study_value('style_a_support.l179c10'),sizes)
    emit(f,[1,2],study_value('style_a_support.l180c17'),
         study_value('style_a_support.l181c9'))


def dapi():
    f,ax=plate([1,1],82)
    for i,(a,feat) in enumerate(zip(ax,FEATURE)):
        axes4(a,(study_value('style_a_support.l187c17'),study_value('style_a_support.l187c55'))[i],
              study_value('style_a_support.l188c14'),[25,40,50,60,75],(23,77),i==0)
        line(a,50)
        for w,y in zip(W,Y):
            r=[one("four_dapi_three_z_20261128/animal.csv",week=w,feature=feat,scope=s)
               for s in ("ge3_matched","eq3_matched")]
            z3=100*float(r[1]["concordance"]); ge=100*float(r[0]["concordance"])
            a.plot([ge,z3],[y+.11,y-.11],color="#aaa",lw=1)
            a.hlines(y-.11,100*float(r[1]["leave_czi_out_min"]),100*float(r[1]["leave_czi_out_max"]),color=GRAY,lw=1.4)
            pt(a,ge,y+.11,OPEN);pt(a,z3,y-.11,SOLID)
            a.annotate(nums(ge,1), (ge,y+.11), (0,5), textcoords="offset points",ha="center")
            a.annotate(nums(z3,1), (z3,y-.11), (0,-6), textcoords="offset points",ha="center",va="top")
        if i==0: legend(a,[OPEN,SOLID],["≥3 Z",study_value('style_a_support.l199c49')])
    emit(f,[3,4],study_value('style_a_support.l200c17'),
         study_value('style_a_support.l201c9'))


def associations():
    f,(a,ta,b,tb)=plate([2.4,1.13,2.4,1.17],64)
    for i,(chart,table,ch) in enumerate(((a,ta,"TH"),(b,tb,"DAPI"))):
        axes4(chart,("a  TH → NeuN","b  DAPI → NeuN")[i],study_value('style_a_support.l207c61'),[0,25,50,75,100],(-3,103),i==0)
        data=[association(j,ch) for j in range(4)]
        for row,y in zip(data,Y):
            pt(chart,float(row["fraction"])*100,y)
        tab(table,study_value('style_a_support.l211c18'),[fraction(row) for row in data])
    emit(f,[5,6],study_value('style_a_support.l212c17'),
         study_value('style_a_support.l213c9'))


def volumes():
    f,axes=plate([1,1,1],70)
    for i,(a,c) in enumerate(zip(axes,MARK)):
        axes4(a,chr(97+i)+"  "+c,study_value('style_a_support.l219c33'),[0,500,1000,study_value('style_a_support.l219c68')],(-80,study_value('style_a_support.l219c79')),i==0)
        for y,w in zip(Y,W):
            r=volume(w,c)
            a.hlines(y,float(r["q25"]),float(r["q75"]),color=GRAY,lw=1.35)
            m=float(r["median"]); pt(a,m,y,MS[i])
            a.annotate(nums(m)+" · "+nums(int(r["N"])),(m,y),(0,6),textcoords="offset points",ha="center")
    emit(f,[7],study_value('style_a_support.l225c15'),
         study_value('style_a_support.l226c9'))


def donor():
    f,(a,b,t)=plate([1.65,1.65,1.45],72)
    tabrows=[]
    for j,dom in enumerate(("DONOR_FRAME","DONOR_MASK")):
        chart=(a,b)[j]
        ticks=([40,50,60,70,80] if j==0 else [0,250,500,750,1000,study_value('style_a_support.l234c65')])
        rws=[one("four_donor_density_20261128/animal.csv",branch="LOCAL",week=w,domain=dom,
                 target="NeuN",donor="DAPI",donor_qc="ALL_IDS",min_z=3,zone="whole") for w in W]
        vals=[float(r["density_per_mm3"])/1000 for r in rws]
        if j==1 and max(vals)>ticks[-1]: ticks=[0,500,1000,study_value('style_a_support.l238c59'),study_value('style_a_support.l238c64')]
        axes4(chart,(study_value('style_a_support.l239c21'),study_value('style_a_support.l239c42'))[j],study_value('style_a_support.l239c67'),ticks,(ticks[0]-1,ticks[-1]+5),j==0)
        for y,x in zip(Y,vals):
            pt(chart,x,y);chart.annotate(nums(x,1),(x,y),(0,6),textcoords="offset points",ha="center")
        tabrows.append([nums(int(r["target_N"]))+" / "+nums(float(r["domain_mm3"]),5) for r in rws])
    tab(t,study_value('style_a_support.l243c10'),[study_value('style_a_support.l243c29')+ra+study_value('style_a_support.l243c40')+ma for ra,ma in zip(*tabrows)])
    emit(f,[8],study_value('style_a_support.l244c15'),
         study_value('style_a_support.l245c9'))


def xy():
    f,axs=plt.subplots(2,2,figsize=(180/25.4,128/25.4),layout="constrained")
    f.get_layout_engine().set(w_pad=.08,h_pad=.09,wspace=.1,hspace=.16)
    a,b,c,d=axs.flat
    for i,(ax,p,lab,ticks) in enumerate(((a,"median_max_xy_area_um2",study_value('style_a_support.l252c69'),[50,100,150,200,250]),
                                         (b,"median_xy_axis_ratio",study_value('style_a_support.l253c67'),[1,1.3,1.6,1.9,2.2]))):
        axes4(ax,(study_value('style_a_support.l254c18'),study_value('style_a_support.l254c66'))[i],lab,ticks,(ticks[0]-.02,ticks[-1]+.02),i==0)
        for j,m in enumerate(PROFILE):
            for y,w in zip(Y,W):
                r=one("four_neun_xy_sections/animal.csv",week=w,component=j)
                pt(ax,float(r[p]),y+(1-j)*.18,m)
        if i==0: legend(ax,PROFILE,["C0","C1","C2"],3)
    axes4(c,study_value('style_a_support.l260c12'),study_value('style_a_support.l260c88'),[0,25,50,75,100],(-4,104))
    axes4(d,study_value('style_a_support.l261c12'),study_value('style_a_support.l261c88'),[0,25,50,75,100],(-4,104),False)
    for y,w in zip(Y,W):
        for j,(fn,k,v) in enumerate((("animal.csv","variant","no_z"),("animal.csv","variant","xy_only"),
                                     ("exploratory_xy_pair.csv","component_set","union"))):
            r=one("four_neun_z_ablation/"+fn,week=w,domain="all",depth=4,**{k:v})
            for axis,metric in ((c,"retention"),(d,"purity")):
                pt(axis,100*float(r[metric]),y+(1-j)*.18,(OPEN,SOLID,DISTINCT)[j])
    legend(c,(OPEN,SOLID,DISTINCT),[study_value('style_a_support.l268c36'),study_value('style_a_support.l268c58'),study_value('style_a_support.l268c76')],2)
    emit(f,[9],study_value('style_a_support.l269c15'),
         study_value('style_a_support.l270c9'))


def brightness(w,marker,feature):
    return one(study_value('style_a_support.l274c15'),week=w,
               marker=marker,feature=feature,zone="whole")


def shape_brightness(by_czi):
    fig,axes=plt.subplots(2,3,figsize=(180/25.4,119/25.4),layout="constrained")
    fig.get_layout_engine().set(w_pad=.08,h_pad=.09,wspace=.1,hspace=.16)
    for i,feat in enumerate(FEATURE):
        for j,m in enumerate(MARK):
            a=axes[i,j]
            title=(study_value('style_a_support.l284c19') if i==0 else study_value('style_a_support.l284c60'))
            axes4(a,chr(97+i*3+j)+"  "+m+" · "+title, study_value('style_a_support.l285c55') if i else "",
                  [0,25,50,75,100] if by_czi else [25,40,50,60,75],
                  (-3,103) if by_czi else (23,77),j==0)
            line(a,50)
            values=[]
            for w,y in zip(W,Y):
                r=brightness(w,m,feat)
                x=100*float(r["concordance"]);values.append(x)
                if by_czi:
                    czi=subset(study_value('style_a_support.l294c31'),week=w,
                               marker=m,feature=feat,zone="whole")
                    values_czi=sorted(100*float(q["concordance"]) for q in czi if q["concordance"])
                    assert len(values_czi)==int(r["czi_evaluable"])
                    # Alternating offsets separate nearby CZI estimates while preserving each x.
                    for k,v in enumerate(values_czi):
                        a.plot(v,y+(k%3-1)*.08,marker="o",ms=2.5,color="#aaa",lw=0,zorder=2)
                    pt(a,x,y)
                else:
                    a.hlines(y,100*float(r["leave_czi_out_min"]),100*float(r["leave_czi_out_max"]),
                             color=GRAY,lw=1.3)
                    pt(a,x,y)
                    a.annotate(nums(x,1),(x,y),(0,5),textcoords="offset points",ha="center")
            if not by_czi:
                head(a,a.get_title(loc="left")+study_value('style_a_support.l308c47')+nums(median(values),1)+"%")
    if by_czi:
        emit(fig,[16],study_value('style_a_support.l310c22'),
             study_value('style_a_support.l311c13'))
    else:
        emit(fig,[10],study_value('style_a_support.l313c22'),
             study_value('style_a_support.l314c13'))


def radial():
    f,(a,b)=plate([2,1.2],80)
    axes4(a,study_value('style_a_support.l319c12'),study_value('style_a_support.l319c71'),[60,70,80,90,100],(58,105))
    info=[]
    for y,w in zip(Y,W):
        r=one("four_th_neun_radial/animal.csv",week=w,comparator="zero",scope="ge3")
        v1=100*float(r["fraction_both_above_bg_reference"])
        v2=100*float(r["fraction_both_above_bg_qualified"])
        pair(a,v1,v2,y)
        info.append(nums(v1,1)+" / "+nums(v2,1)+"%\n"+nums(int(r["n_reference"]))+" / "+nums(int(r["n_qualified"]))+study_value('style_a_support.l326c116'))
    tab(b,study_value('style_a_support.l327c10'),info)
    legend(a,[OPEN,SOLID],[study_value('style_a_support.l328c27'),study_value('style_a_support.l328c62')])
    emit(f,[11],study_value('style_a_support.l329c16'),
         study_value('style_a_support.l330c9'))


def cohort():
    f,ax=plate([1,1,1],77)
    axes4(ax[0],study_value('style_a_support.l335c16'),study_value('style_a_support.l335c51'),[40,50,60,70,80],(37,82))
    for i,title in ((1,study_value('style_a_support.l336c23')),(2,study_value('style_a_support.l336c63'))):
        axes4(ax[i],title,study_value('style_a_support.l337c26'),[0,25,50,75,100],(-5,105),False)
    for i,(w,y) in enumerate(zip(W,Y)):
        d=density(w); r=one("four_dominance_20261128/animal_coverage.csv",week=w,branch="BASE",
                             marker="NeuN",features="MORPHOLOGY_PLUS_RELATIVE_PERCENTILE")
        q=association(i,"TH")
        vals=[float(d["density_mm3"])/1000,100*int(r["assigned"])/int(r["eligible"]),100*float(q["fraction"])]
        text=[nums(float(d["density_mm3"])/1000,1),nums(int(r["assigned"]))+"/"+nums(int(r["eligible"])),fraction(q)]
        for a,x,label in zip(ax,vals,text):
            pt(a,x,y)
            a.annotate(label,(x,y),(-1,6),textcoords="offset points",ha="right" if a!=ax[0] else "center")
    emit(f,[12,13,14],study_value('style_a_support.l347c22'),
         study_value('style_a_support.l348c9'))


def prepost():
    f,(a,b,c)=plate([2.4,1,1],79)
    axes4(a,study_value('style_a_support.l353c12'),study_value('style_a_support.l353c61'),[0,25,50,75,100],(-3,103))
    tmp=[[],[]]
    for i,y in enumerate(Y):
        rs=[association(i,"TH",strict=p) for p in (False,True)]
        pair(a,100*float(rs[0]["fraction"]),100*float(rs[1]["fraction"]),y)
        for j,r in enumerate(rs):tmp[j].append(fraction(r)+"\n"+nums(100*float(r["fraction"]),1)+"%")
    tab(b,study_value('style_a_support.l359c10'),tmp[0]);tab(c,study_value('style_a_support.l359c44'),tmp[1])
    legend(a,[OPEN,SOLID],[study_value('style_a_support.l360c27'),study_value('style_a_support.l360c47')])
    emit(f,[15],study_value('style_a_support.l361c16'),
         study_value('style_a_support.l362c9'))


def windows_group():
    f,axs=plt.subplots(1,3,figsize=(180/25.4,81/25.4),layout="constrained")
    f.get_layout_engine().set(w_pad=.075,h_pad=.08,wspace=.1)
    earlier=Counter(); end=Counter(); peak=Counter()
    for j,(a,m) in enumerate(zip(axs,MARK)):
        axes4(a,chr(97+j)+"  "+m,study_value('style_a_support.l370c33'),[0,25,50,75,100],(-4,104),j==0)
        for i,(w,y) in enumerate(zip(W,Y)):
            old=one("four_window_photometry/gain-summary.csv",animal=IDS[i],channel=m,
                    extra="False",contrast="delta_central")
            now=one(study_value('style_a_support.l374c20'),week=w,channel=m,contrast="delta_central")
            avg=one("four_window_photometry/gain-summary.csv",animal=IDS[i],channel=m,
                    extra="False",contrast="delta_mean")
            earlier[m]+=int(old["better"]);end[m]+=int(now["better"]);peak[m]+=int(avg["better"])
            old_frac=100*int(old["better"])/int(old["observed"]); final_frac=100*float(now["better_fraction"])
            pt(a,old_frac,y+.10,OPEN);pt(a,final_frac,y-.10,SOLID)
            a.annotate(now["better"]+"/"+now["observed"],(final_frac,y-.10),(0,-6),
                       textcoords="offset points",ha="center",va="top")
        if j==0:legend(a,[OPEN,SOLID],[study_value('style_a_support.l382c39'),study_value('style_a_support.l382c54')])
    assert list(earlier.values())==[study_value('style_a_support.l383c36'),study_value('style_a_support.l383c40'),study_value('style_a_support.l383c44')] and list(end.values())==[study_value('style_a_support.l383c74'),study_value('style_a_support.l383c78'),study_value('style_a_support.l383c82')]
    assert list(peak.values())==[study_value('style_a_support.l384c33'),study_value('style_a_support.l384c37'),study_value('style_a_support.l384c41')]
    emit(f,[17],study_value('style_a_support.l385c16'),
         study_value('style_a_support.l386c9'))


def window_example():
    scene=study_value('style_a_support.l390c10')
    planes="four_window_photometry/planes.csv"; win="four_window_photometry/windows.csv"
    f,(a,b)=plate([1.35,1],75)
    head(a,study_value('style_a_support.l393c11'))
    head(b,study_value('style_a_support.l394c11'))
    a.axvspan(3.5,16.5,color="#f0f0f0",lw=0);a.axvspan(5.5,14.5,color="#dedede",lw=0)
    for m,mstyle,ls in zip(MARK,(OPEN,SOLID,DISTINCT),("-","--",":")):
        r=sorted(subset(planes,scene=scene,channel=m),key=lambda q:int(q["source_z"]))
        assert len(r)==study_value('style_a_support.l398c23')
        x=[int(q["source_z"])+1 for q in r]; v=[float(q["P"]) for q in r]
        a.plot(x,v,lw=1,ls=ls,color=BLACK)
        for xi,vi in zip(x,v):pt(a,xi,vi,mstyle)
    legend(a,(OPEN,SOLID,DISTINCT),MARK,3)
    a.set(xlim=(.4,18.6),ylim=(-.05,1.08),xticks=[1,3,6,9,12,15,18],
          xlabel=study_value('style_a_support.l404c17'),ylabel=study_value('style_a_support.l404c69'))
    opts=sorted(subset(win,scene=scene,channel="TH"),key=lambda q:int(q["start"]))
    xx=[int(r["start"])+1 for r in opts]; vv=[float(r["H"]) for r in opts]
    assert [x for x,r in zip(xx,opts) if r["selected"]=="True"]==[study_value('style_a_support.l407c66')]
    assert [x for x,v in zip(xx,vv) if max(vv)-v<=.02]==[study_value('style_a_support.l408c57'),study_value('style_a_support.l408c59'),study_value('style_a_support.l408c61')]
    b.axhspan(max(vv)-.02,max(vv),color="#e4e4e4",lw=0);b.plot(xx,vv,color=GRAY,lw=1)
    for x,v in zip(xx,vv):pt(b,x,v,SOLID if x==study_value('style_a_support.l410c47') else OPEN)
    b.set(xlabel=study_value('style_a_support.l411c17'),ylabel=study_value('style_a_support.l411c67'),
          xticks=xx,xlim=(2.6,8.4))
    for ax in (a,b):ax.spines[["top","right"]].set_visible(False)
    emit(f,[18],study_value('style_a_support.l414c16'),
         study_value('style_a_support.l415c9'),
         [DATA+planes,DATA+win])


def pooled():
    fig,axs=plt.subplots(1,4,figsize=(180/25.4,90/25.4),layout="constrained",
                         gridspec_kw={"width_ratios":[1.0,1,1,1.05]})
    fig.get_layout_engine().set(w_pad=.055,h_pad=.10,wspace=.07)
    full="four_technical_server_20261127_v2/check/metric_summary.csv"
    targets=("488_soma","647_soma","DAPI_nucleus")
    rws=[(w,m) for w in (6,8) for m in MARK]
    for i,(a,metric,title,xlab) in enumerate(zip(axs[:3],("mean_AP50_XY","mean_AP50_3D","count_error_pred_minus_GT"),
        ("a  XY",study_value('style_a_support.l427c17'),study_value('style_a_support.l427c50')),(study_value('style_a_support.l427c81'),study_value('style_a_support.l427c103'),study_value('style_a_support.l427c128')))):
        head(a,title);a.spines[["top","right","left"]].set_visible(False)
        a.set_ylim(-.5,5.55);a.set_yticks(range(5,-1,-1),[str(w)+" · "+m for w,m in rws] if i==0 else [""]*6)
        a.tick_params(axis="y",length=0);a.grid(axis="y",color="#e6e6e6",lw=.8)
        if i<2:a.set_xlim(-.025,.83);a.set_xticks([0,.4,.8])
        else:a.set_xlim(-95,55);a.set_xticks([-80,-40,0,40]);line(a,0)
        a.set_xlabel(xlab)
        gains=0
        for j,(w,m) in enumerate(rws):
            r=[one("T02b_compass_check.csv",week=w,channel=m,model=k) for k in ("LOCAL_ADAPTIVE","POOLED")]
            old,new=(float(q[metric]) for q in r);pair(a,old,new,5-j)
            assert a.get_xlim()[0]<=min(old,new) and max(old,new)<=a.get_xlim()[1]
            gains+=new>old
        if i<2: assert gains==(3,2)[i]
    legend(axs[0],[OPEN,SOLID],[study_value('style_a_support.l441c32'),study_value('style_a_support.l441c53')],1)
    # The four-mouse continuation C is a distinct experiment. Display each change on
    # its own axis in AP units so the paired historical comparison retains its own scale.
    a=axs[3];axes4(a,study_value('style_a_support.l444c21'),"Δ 3D AP50 (C − LOCAL)",[-.2,0,.2],(-.3,.3))
    line(a,0);diffs=[]
    for j,t in enumerate(targets):
        vals=[]
        for i,(w,y) in enumerate(zip(W,Y)):
            cond=dict(animal=IDS[i],target=t,input="W",space="3D",IoU_threshold="0.5")
            cur=one(full,**cond,model="C");old=one(full,**cond,model="LOCAL_"+IDS[i])
            diff=float(cur["AP_field_mean_full"])-float(old["AP_field_mean_full"])
            assert -.3<diff<.3
            vals.append(diff);pt(a,diff,y+(1-j)*.18,MS[j])
        diffs+=vals
    assert sum(d>0 for d in diffs)==study_value('style_a_support.l455c36')
    legend(a,MS,MARK,1)
    emit(fig,[19],study_value('style_a_support.l457c18'),
         study_value('style_a_support.l458c9'),
         [DATA+"T02b_compass_check.csv"])


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    assert Path(font_manager.findfont("Arial",fallback_to_default=False)).is_file()
    mpl.rcParams.update({"font.family":"Arial","font.size":8,"axes.labelsize":8,
                         "axes.titlesize":8,"xtick.labelsize":8,"ytick.labelsize":8,
                         "legend.fontsize":8,"text.color":BLACK,"axes.labelcolor":BLACK,
                         "pdf.fonttype":42,"svg.fonttype":"none","svg.hashsalt":"snc-style-a-support",
                         "figure.facecolor":"white","axes.linewidth":1})
    sizes();dapi();associations();volumes();donor();xy()
    shape_brightness(False);radial();cohort();prepost();shape_brightness(True)
    windows_group();window_example();pooled()
    assert len(manifest)==study_value('style_a_support.l473c26')
    assert Counter(n for item in manifest for n in item["notes"])==Counter(range(1,study_value('style_a_support.l474c83')))
    (OUT/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


if __name__=="__main__":
    main()
