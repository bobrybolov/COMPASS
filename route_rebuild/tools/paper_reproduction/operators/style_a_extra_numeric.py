"""Render supplemental control-series measurements directly from the retained tables."""
from study_inputs import study_value
import csv
import gzip
from collections import defaultdict
from pathlib import Path

import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data"
ANIMALS = (study_value('style_a_extra_numeric.l16c11'), study_value('style_a_extra_numeric.l16c21'), study_value('style_a_extra_numeric.l16c31'), study_value('style_a_extra_numeric.l16c43'))
WEEKS = (study_value('style_a_extra_numeric.l17c9'), study_value('style_a_extra_numeric.l17c22'), study_value('style_a_extra_numeric.l17c35'), study_value('style_a_extra_numeric.l17c48'))
MARKS = {"TH": "488_soma", "NeuN": "647_soma", "DAPI": "DAPI_nucleus"}
INK = "#262626"
TEAL = "#3F696E"
PAPER = "#ffffff"
SILVER = "#a7a7a7"
SPACES = ("MORPHOLOGY", "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE")
ZONES = {"inner":"P10", "edge":study_value('style_a_extra_numeric.l24c31'), "whole":study_value('style_a_extra_numeric.l24c51')}
STYLES = dict(zip(("font.family", "font.size", "svg.fonttype", "pdf.fonttype", "axes.spines.top",
                   "axes.spines.right", "axes.spines.left", "axes.edgecolor", "text.color",
                   "axes.labelcolor", "xtick.color", "ytick.color", "hatch.linewidth"),
                  ("Arial",8,"none",42,False,False,False,"#797979",INK,INK,INK,INK,0.55)))


class Tables:
    def __init__(self):
        self.sources = []

    def read(self, name):
        p = DATA / name
        self.sources.append(str(p.relative_to(ROOT)))
        with (gzip.open(p, "rt") if p.suffix == ".gz" else p.open()) as src:
            return list(csv.DictReader(src))


def canvas(rows, cols, height):
    f, axes = plt.subplots(rows, cols, figsize=(180/25.4, height/25.4), squeeze=False)
    f.subplots_adjust(left=.097, right=.972, top=.925, bottom=.13, wspace=.37, hspace=.9)
    return f, axes


def row_axis(ax, title, letter, labels=WEEKS):
    ax.set_yticks(range(len(labels)), labels)
    ax.set_ylim(len(labels)-.48,-.55)
    ax.tick_params(axis="y",length=0,pad=3)
    ax.tick_params(axis="x",length=3,pad=2)
    ax.ticklabel_format(axis="x",useOffset=False)
    ax.set_title(f"({letter})  {title}", loc="left", fontsize=8, fontweight="bold", pad=8)
    ax.set_axisbelow(True)


def note(fig, s):
    fig.text(.097,.028,s,fontsize=8,va="bottom",linespacing=1.17)


def point(ax, x, y, marker="o", face=INK):
    ax.plot(x,y,marker=marker,ms=4,mew=.9,mec=INK,mfc=face,ls="none")


def profiles(db, branch, zones):
    key = (f'{branch}' + study_value('style_a_extra_numeric.l67c10part1'))
    cards = db.read(f"four_profile_estimates_{key}/components.csv")
    coverage = db.read(f"four_profiles_{key}/coverage.csv")
    counts = defaultdict(dict)
    for r in cards:
        if r["qc"] == "UNION_4":
            counts[r["target"],r["space"],r["animal"],r["zone"]][int(r["component"])] = int(r["assigned_count"])
    den = {(r["target"],r["space"],r["animal"],r["zone"]):r for r in coverage if r["qc"]=="UNION_4"}
    colors=["white","#595959","#aaaaaa","#dedede","#777777","#bfbfbf"]
    hatches=["","","","///","..","xx"]
    f,axs=canvas(3,2,224 if zones else 180)
    f.subplots_adjust(left=.125,right=.925,hspace=.61,wspace=.5,bottom=.14,top=.945)
    for i,(marker,t) in enumerate(MARKS.items()):
        for j,s in enumerate(SPACES):
            ax=axs[i,j]
            row_axis(ax,marker+(study_value('style_a_extra_numeric.l82c32') if j==0 else study_value('style_a_extra_numeric.l82c62')),chr(97+i*2+j))
            ax.set(xlim=(0,100),xticks=[0,50,100],xlabel=study_value('style_a_extra_numeric.l83c57'))
            for ai,a in enumerate(ANIMALS):
                for zi,z in enumerate(ZONES if zones else ["inner"]):
                    lookup=t,s,a,z
                    row=den[lookup]; total=int(row["eligible"]); assigned=int(row["assigned"])
                    assert sum(counts[lookup].values())==assigned<=total
                    y=ai+((zi-1)*.20 if zones else 0)
                    if row["fit_state"]=="INSUFFICIENT_SUPPORT":
                        if zi==0:
                            ax.text(3,ai,study_value('style_a_extra_numeric.l92c41'),fontsize=8,va="center")
                        continue
                    if not total:
                        ax.plot(1,y,marker='x',color=INK,ms=3)
                    left=0
                    for k,n in sorted(counts[lookup].items()):
                        size=100*n/total if total else 0
                        ax.barh(y,size,left=left,height=.16 if zones else .39,facecolor=TEAL if marker=="NeuN" and k==2 and s==SPACES[1] and branch=="BASE" else colors[k],edgecolor=INK,hatch=hatches[k],linewidth=.5)
                        left+=size
                    if total>assigned:
                        ax.barh(y,100-left,left=left,height=.16 if zones else .39,facecolor="white",edgecolor="#666666",hatch="//////",linewidth=.5)
                    if not zones:
                        ax.annotate(f"{assigned}/{total}",(100,y),xytext=(3,0),textcoords='offset points',va="center",fontsize=8,annotation_clip=False)
            ax.set_xlim(0,102 if zones else 128)
            ax.spines['bottom'].set_bounds(0,100)
    handles=[Patch(facecolor=c,edgecolor=INK,hatch=h,label=f"C{i}") for i,(c,h) in enumerate(zip(colors,hatches))]
    handles.append(Patch(facecolor="white",edgecolor=INK,hatch="//////",label=study_value('style_a_extra_numeric.l108c78')))
    if branch=="BASE":
        handles.append(Patch(facecolor=TEAL,edgecolor=INK,label="C2 NeuN¹"))
    f.legend(handles=handles,loc='lower center',bbox_to_anchor=(.5,.058),ncol=len(handles),fontsize=8,handlelength=1,frameon=False)
    note(f,(study_value('style_a_extra_numeric.l112c12') if zones else study_value('style_a_extra_numeric.l112c166'))+study_value('style_a_extra_numeric.l112c276')+(study_value('style_a_extra_numeric.l112c364') if branch=="BASE" else ""))
    return f


def th_shapes(db,branch):
    data=db.read(('four_profiles_' + f'{branch}' + study_value('style_a_extra_numeric.l117c17part2')))
    f,axs=canvas(1,3,81); f.subplots_adjust(bottom=.29,wspace=.42,top=.84)
    for j,(metric,title,unit) in enumerate([("volume_um3",study_value('style_a_extra_numeric.l119c58'),study_value('style_a_extra_numeric.l119c83')),("axis_ratio_L1_L2",study_value('style_a_extra_numeric.l119c115'),"L1/L2"),("bbox_extent",study_value('style_a_extra_numeric.l119c169'),study_value('style_a_extra_numeric.l119c203'))]):
        ax=axs[0,j]; row_axis(ax,title,chr(97+j)); ax.set_xlabel(unit)
        for i,a in enumerate(ANIMALS):
            for k,z in enumerate(("3","4","5+")):
                v=[float(r[metric]) for r in data if r["animal"]==a and r["z_group"]==z and r["zone"]=="inner" and r.get(metric)]
                if v:
                    lo,med,hi=np.percentile(v,[25,50,75]); y=i+(k-1)*.21
                    ax.plot([lo,hi],[y,y],color=INK,lw=1)
                    point(ax,med,y,["o","s","^"][k],["white",INK,"white"][k])
    note(f,study_value('style_a_extra_numeric.l128c11'))
    return f


def dapi_pairs(db):
    data=db.read(study_value('style_a_extra_numeric.l133c17'))
    lookup={(r["animal"],r["stage"]):r for r in data if r["measure"]=="DAPI_both" and r["zone"]=="inner" and r["state"]=="zero_both"}
    f,axs=canvas(1,2,87); f.subplots_adjust(bottom=.27,top=.84)
    for j,(metric,label,mul) in enumerate([("fraction",study_value('style_a_extra_numeric.l136c55'),100),("density_mm3",study_value('style_a_extra_numeric.l136c98'),1)]):
        ax=axs[0,j]; row_axis(ax,[study_value('style_a_extra_numeric.l137c34'),study_value('style_a_extra_numeric.l137c68')][j],chr(97+j));ax.set_xlabel(label)
        for i,a in enumerate(ANIMALS):
            vals=[float(lookup[a,stage][metric])*mul for stage in ["strict_anchors_all_partners","strict_anchors_qc_partners"]]
            ax.plot(vals,[i,i],lw=1,color=SILVER)
            point(ax,vals[0],i,"o","white");point(ax,vals[1],i,"s",INK)
        ax.set_xlim(0,100 if j==0 else None)
    note(f,study_value('style_a_extra_numeric.l143c11'))
    return f


def signal_or_spread(db,branch,signal):
    f,axs=canvas(1 if signal else 2,3,83 if signal else 147)
    f.subplots_adjust(bottom=.28 if signal else .19,top=.85 if signal else .92,hspace=.90)
    strata=db.read(f"four_strata_{branch}_714/"+("native-ADU-modes.csv" if signal else "strata.csv"))
    animal=[] if signal else db.read(f"four_domains_{branch}_714/animal-domains.csv")
    for j,m in enumerate(MARKS):
        for k,group in enumerate(["MODE"] if signal else ["CZI","MODE"]):
            ax=axs[k,j];row_axis(ax,m+" · "+(study_value('style_a_extra_numeric.l154c46') if group=="MODE" else "CZI"),chr(97+k*3+j))
            ax.set_xlabel(study_value('style_a_extra_numeric.l155c26') if signal else study_value('style_a_extra_numeric.l155c67'))
            for i,a in enumerate(ANIMALS):
                selected=[r for r in strata if r["animal"]==a and r["channel"]==m and r["qc"]=="UNION_4"]
                if signal: values=[float(r["mask_ADU"]) for r in selected if r["mask_ADU"]]
                else:
                    valid=lambda r:r["domain"]=="GEOMETRIC" and r["zone"]=="whole" and r["donor_qc"]=="ALL_IDS"
                    values=[float(r["density_mm3"])/1000 for r in selected if valid(r) and r["group"]==group and r["density_mm3"]]
                    v=next(r for r in animal if r["animal"]==a and r["channel"]==m and r["qc"]=="UNION_4" and r["min_z"]=="3" and valid(r))
                    if v["density_mm3"]:ax.plot(float(v["density_mm3"])/1000,i,marker="|",mew=1.7,ms=10,color=INK)
                for pos,x in enumerate(sorted(values)):
                    y=i+(.19*np.sin(pos*2.399) if len(values)>1 else 0)
                    ax.plot(x,y,"o",ms=3.0,mec="#666",mew=.5,mfc="#a5a5a5")
            ax.set_xlim(left=0)
    note(f,study_value('style_a_extra_numeric.l168c11') if signal else study_value('style_a_extra_numeric.l168c258'))
    return f


def diagnostic(db,branch):
    rows=db.read(f"four_domains_{branch}_714/animal-domains.csv")
    qs=["ALL_IDS","GEOMETRY_FRAGMENTED","LOW_AXIAL_SUPPORT","LOW_CONTRAST","LOW_MARGIN","UNION_4"]
    names=[study_value('style_a_extra_numeric.l175c11'),study_value('style_a_extra_numeric.l175c20'),study_value('style_a_extra_numeric.l175c34'),study_value('style_a_extra_numeric.l175c49'),study_value('style_a_extra_numeric.l175c68'),study_value('style_a_extra_numeric.l175c81')]
    f,axes=canvas(3,3,195);f.subplots_adjust(left=.125,bottom=.13,hspace=.79,wspace=.61)
    for j,(m,domain) in enumerate(zip(MARKS,["DONOR_MASK","DONOR_MASK","GEOMETRIC"])):
        for k,(metric,fac,label) in enumerate([("N",1,study_value('style_a_extra_numeric.l178c54')),("V_um3",1e9,study_value('style_a_extra_numeric.l178c93')),("density_mm3",1000,study_value('style_a_extra_numeric.l178c135'))]):
            ax=axes[k,j];row_axis(ax,m+" · "+label,chr(97+k*3+j),names)
            for i,a in enumerate(ANIMALS):
                pts=[]
                for q in qs:
                    r,=[r for r in rows if r['animal']==a and r['channel']==m and r['zone']=='whole' and r['qc']==q and r['domain']==domain and r['donor_qc']==(q if domain=='DONOR_MASK' else 'ALL_IDS') and r['min_z']=='3']
                    pts.append(float(r[metric])/fac if r[metric] else np.nan)
                ax.plot(pts,np.arange(6)+(i-1.5)*.085,color=INK,marker=["o","s","^","D"][i],mfc=["white",INK,"white",INK][i],ms=3,mew=.7,ls="none")
    note(f,study_value('style_a_extra_numeric.l186c11'))
    return f


def render(stem,dest):
    db=Tables()
    branch="BASE" if "BASE" in stem else "LOCAL"
    with mpl.rc_context(STYLES):
        if stem.startswith(("four_profile_domains_", "four_profiles_")): f=profiles(db,branch,stem.startswith("four_profile_domains_"))
        elif stem.startswith("four_TH_shape_"):f=th_shapes(db,branch)
        elif stem=="four_DAPI_without_soma":f=dapi_pairs(db)
        elif stem=="four_native_adu_modes" or stem.startswith("four_czi_mode_spread_"):f=signal_or_spread(db,branch,stem=="four_native_adu_modes")
        elif stem.startswith("four_qc_reasons_"): f=diagnostic(db,branch)
        else:return None
        for ext in ("svg","pdf"):f.savefig(dest.with_suffix("."+ext),facecolor="white")
        plt.close(f)
    return db.sources
