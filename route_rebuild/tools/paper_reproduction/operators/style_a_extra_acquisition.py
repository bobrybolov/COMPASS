"""Native journal figures for selecting a Z window and linking existing XY masks."""
from study_inputs import study_value
import hashlib
import json
from collections import defaultdict

import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap, ListedColormap
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle, Patch
import numpy as np

from style_a_extra_numeric import ANIMALS, DATA, MARKS, WEEKS, INK, STYLES, Tables, point, row_axis


def fig_mm(height):
    return plt.figure(figsize=(180/25.4,height/25.4),facecolor="white")


def caption(fig, text, y=.045):
    fig.text(.055,y,text,fontsize=8,color=INK,va="bottom",linespacing=1.25)


def train(db):
    coverage=db.read("four_stitch_decision/method-counts.csv")
    candidates=db.read("four_stitch_decision/candidates.csv")
    rows=[(a,t) for a in ANIMALS for t in MARKS.values()]
    labels=[f'{w} · {m}' for w in WEEKS for m in MARKS]
    methods=["G0","G1","U0"]
    f=fig_mm(136)
    a,b=f.subplots(1,2,gridspec_kw={"width_ratios":[3,4]})
    f.subplots_adjust(left=.135,right=.98,top=.82,bottom=.16,wspace=.14)
    reasons=("AP75","split","merge","count")
    for ax,headers,heading in ((a,methods,study_value('style_a_extra_acquisition.l34c42')),(b,["AP75",study_value('style_a_extra_acquisition.l34c99'),study_value('style_a_extra_acquisition.l34c122'),study_value('style_a_extra_acquisition.l34c139')],study_value('style_a_extra_acquisition.l34c151'))):
        ax.set_title(heading,loc="left",fontweight="bold",fontsize=8,pad=11)
        ax.set(xlim=(-.5,len(headers)-.5),ylim=(11.5,-.5),xticks=range(len(headers)),xticklabels=headers)
        ax.set_yticks(range(12), labels if ax is a else [""]*12); ax.xaxis.tick_top();ax.tick_params(length=0)
        for spine in ax.spines.values():spine.set_visible(False)
        for y in (2.5,5.5,8.5):ax.axhline(y,color="#999",lw=.8)
    for i,(ani,t) in enumerate(rows):
        for j,method in enumerate(methods):
            rec,=[r for r in coverage if (r['animal'],r['target'],r['method'])==(ani,t,method)]
            a.text(j,i,f"{rec['admitted']}/{rec['candidates']}",ha="center",va="center")
            if rec['winner']=="True":a.add_patch(Rectangle((j-.43,i-.36),.86,.72,lw=1,fill=False,color=INK))
        rr=[json.loads(r['failed']) for r in candidates if (r['animal'],r['target'])==(ani,t)]
        for j,reason in enumerate(reasons):
            v=sum(any(err.endswith("_"+reason) for err in failures) for failures in rr)
            b.text(j,i,str(v),ha="center",va="center")
    caption(f,study_value('style_a_extra_acquisition.l49c14'))
    return f


def paired(db):
    rr=db.read("four_stitch_paired/animals.csv");assert len(rr)==study_value('style_a_extra_acquisition.l54c65')
    f=fig_mm(152);axs=f.subplots(3,3,squeeze=False)
    f.subplots_adjust(left=.095,right=.976,top=.935,bottom=.15,hspace=.92,wspace=.58)
    specs=[("AP50_micro","3D AP50"),("count_error",study_value('style_a_extra_acquisition.l57c51')),("P10_absolute_error_density",study_value('style_a_extra_acquisition.l57c108'))]
    for i,m in enumerate(MARKS):
        for j,(metric,title) in enumerate(specs):
            ax=axs[i,j];row_axis(ax,f"{m} · {title}",chr(97+i*3+j))
            if j==0:ax.set(xlim=(-.02,1.02), xticks=(0,.5,1))
            if j==1:ax.axvline(0,color="#aaa",lw=.8,ls="--")
            for k,a in enumerate(ANIMALS):
                r,=[r for r in rr if r["animal"]==a and r["marker"]==m]
                v=[float(r[t+"_"+metric]) for t in ("default_G0","selected")]
                ax.plot(v,[k-.085,k+.085],lw=1,color="#888")
                point(ax,v[0],k-.085,"o","white");point(ax,v[1],k+.085,"s",INK)
            if j==2:ax.locator_params(axis="x",nbins=3)
    caption(f,study_value('style_a_extra_acquisition.l69c14'))
    return f


def mask_example(db):
    source=DATA/"four_stitch_transitions"
    receipt=json.loads((source/"receipt.json").read_text());example=receipt["example"]
    assert hashlib.sha256((source/"example.npz").read_bytes()).hexdigest()==receipt["files"]["example.npz"]
    row,=[r for r in db.read("four_stitch_transitions/fields.csv") if (r["case"],r["target"])==(example["case"],example["target"])]
    db.sources.extend(["07_tables/data/four_stitch_transitions/example.npz","07_tables/data/four_stitch_transitions/receipt.json"])
    with np.load(source/"example.npz",allow_pickle=False) as arrays:
        a,b,z,sp=(arrays[k] for k in ("G0","G1","source_z","spacing_zyx_um"))
    assert np.array_equal(a>0,b>0)
    for u in np.unique(a[a>0]):
        ids,nn=np.unique(b[a==u],return_counts=True)
        kids=[v for v,n in zip(ids,nn) if v and n>=.2*min(np.sum(a==u),np.sum(b==v))]
        if len(kids)>1:break
    assert len(kids)>1
    first=(a==u).astype(int);second=np.zeros_like(first)
    for j,v in enumerate(kids,2):second[b==v]=j
    coords=np.where((first>0)|(second>0));planes=np.unique(coords[0])
    y0,x0=np.maximum([min(coords[1]),min(coords[2])],5)-5
    y1,x1=np.minimum([max(coords[1])+6,max(coords[2])+6],a.shape[1:])
    assert len(kids)==2
    colors=ListedColormap(["#f5f5f5","#575757","#303030","#acacac"])
    f=fig_mm(85);axs=f.subplots(2,len(planes),squeeze=False)
    f.subplots_adjust(left=.10,right=.976,top=.80,bottom=.25,wspace=.09,hspace=.07)
    for j,k in enumerate(planes):
        for i,data in enumerate((first,second)):
            ax=axs[i,j];ax.imshow(data[k,y0:y1,x0:x1],cmap=colors,vmin=0,vmax=3,interpolation="nearest")
            ax.set(xticks=[],yticks=[]);[s.set_visible(False) for s in ax.spines.values()]
            if i==0:ax.set_title(f"Z {z[k]}",fontsize=8,pad=3)
            if j==0:ax.set_ylabel("G0" if i==0 else "G1",rotation=0,labelpad=12,fontweight="bold")
            if i==1 and j==len(planes)-1:
                px=5/sp[2];ax.plot([x1-x0-4-px,x1-x0-4],[y1-y0-5]*2,color="black",lw=1.4)
    f.text(.055,.91,study_value('style_a_extra_acquisition.l104c20'),fontsize=8,fontweight="bold")
    fmt=lambda v:f"{v:.1f}".replace(".",",")
    caption(f,(study_value('style_a_extra_acquisition.l106c14part0') + f"{example['case']}" + study_value('style_a_extra_acquisition.l106c14part2') + f'{fmt((x1 - x0) * sp[2])}' + ' × ' + f'{fmt((y1 - y0) * sp[1])}' + study_value('style_a_extra_acquisition.l106c14part6') + f'{fmt(sp[0])}' + study_value('style_a_extra_acquisition.l106c14part8') + f"{row['n_all_masks_before']}" + study_value('style_a_extra_acquisition.l106c14part10') + f"{row['n_all_masks_after']}" + study_value('style_a_extra_acquisition.l106c14part12') + f"{row['switched_profile']}" + study_value('style_a_extra_acquisition.l106c14part14') + f"{row['assigned_comparable']}" + study_value('style_a_extra_acquisition.l106c14part16')))
    return f


def window(db):
    summary=db.read(study_value('style_a_extra_acquisition.l111c20'))
    roster={(r["animal"],r["scene"],r["czi"]) for r in db.read(study_value('style_a_extra_acquisition.l112c63'))}
    heat=defaultdict(dict)
    for r in db.read("four_window_photometry/windows.csv"):
        k=(r["animal"],r["scene"],r["czi"])
        if k in roster and r["channel"]=="TH":
            z=int(r["start"]);assert z not in heat[k];heat[k][z]=float(r["H"])
    assert len(roster)==study_value('style_a_extra_acquisition.l118c24') and set(heat)==roster
    fields=sorted(roster,key=lambda k:(ANIMALS.index(k[0]),k[2],k[1]))
    starts=sorted({v for row in heat.values() for v in row})
    matrix=np.array([[heat[key].get(start,np.nan) for start in starts] for key in fields])
    f=fig_mm(178);axs=f.subplots(2,2)
    f.subplots_adjust(left=.145,right=.967,top=.94,bottom=.16,hspace=.62,wspace=.56)
    a,b=axs[0]; cmap=LinearSegmentedColormap.from_list("informativity",["#fcfcfc","#aaa","#222"])
    cmap.set_bad("#e6e6e6");img=a.imshow(matrix,aspect="auto",cmap=cmap,interpolation="nearest")
    a.set(xticks=range(len(starts)),xticklabels=starts,xlabel=study_value('style_a_extra_acquisition.l126c62'))
    counts=[sum(fld[0]==v for fld in fields) for v in ANIMALS]; edges=np.cumsum([0]+counts)
    a.set_yticks((edges[:-1]+edges[1:]-1)/2,[study_value('style_a_extra_acquisition.l128c45')%(w,n) for w,n in zip(WEEKS,counts)])
    for y in edges[1:-1]:a.axhline(y-.5,color="white",lw=.85)
    a.tick_params(length=2);a.set_title(study_value('style_a_extra_acquisition.l130c40'),fontsize=8,loc="left",weight="bold")
    cbar=f.colorbar(img,ax=a,pad=.02,fraction=.04);cbar.ax.tick_params(labelsize=8,length=2);cbar.set_label(study_value('style_a_extra_acquisition.l131c108'),fontsize=8)
    row_axis(b,study_value('style_a_extra_acquisition.l132c15'),"b");b.set(xticks=[0,50,100],xlim=(-3,103),xlabel=study_value('style_a_extra_acquisition.l132c113'))
    for k,(animal,m) in enumerate((a,m) for a in ANIMALS for m in MARKS):
        r,=[r for r in summary if r["animal"]==animal and r["channel"]==m and r["contrast"]=="delta_central"]
        j=k%3;point(b,100*int(r["at_channel_max"])/int(r["gap_observed"]),k//3+(j-1)*.21,["o","s","^"][j],["white",INK,"white"][j])
    b.legend(handles=[Line2D([],[],marker=shape,ls="",color=INK,mfc=color,label=m,ms=4) for shape,color,m in zip(["o","s","^"],["white",INK,"white"],MARKS)],loc="upper center",bbox_to_anchor=(.5,-.26),ncol=3,fontsize=8,frameon=False,columnspacing=.55,handletextpad=.2)
    for j,(c,t) in enumerate([("delta_central",study_value('style_a_extra_acquisition.l137c47')),("delta_mean",study_value('style_a_extra_acquisition.l137c101'))]):
        ax=axs[1,j];labels=[w+" · "+m for w in WEEKS for m in MARKS]
        row_axis(ax,t,chr(99+j),labels)
        for k,(ani,m) in enumerate((a,m) for a in ANIMALS for m in MARKS):
            row,=[r for r in summary if r["animal"]==ani and r["channel"]==m and r["contrast"]==c];left=0
            num=int(row["observed"]);assert sum(int(row[n]) for n in ("better","tied","worse"))==num
            for key,fc,hatch in zip(("better","tied","worse"),["#4b4b4b","white","#b4b4b4"],['','','///']):
                v=100*int(row[key])/num if num else 0
                ax.barh(k,v,left=left,height=.65,facecolor=fc,edgecolor="#555",lw=.43,hatch=hatch);left+=v
        ax.set(xlim=(0,100),xticks=[0,50,100],xlabel=study_value('style_a_extra_acquisition.l146c53'))
    f.legend(handles=[Patch(facecolor=c,edgecolor="#555",hatch=h,label=l) for c,h,l in zip(["#4b4b4b","white","#b4b4b4"],["","","///"],[study_value('style_a_extra_acquisition.l147c136'),study_value('style_a_extra_acquisition.l147c147'),study_value('style_a_extra_acquisition.l147c164')])],ncol=3,loc="lower center",bbox_to_anchor=(.5,.054),frameon=False)
    caption(f,study_value('style_a_extra_acquisition.l148c14'),y=.012)
    return f


FUNCTIONS={"four_stitch_train_guards":train,"four_stitch_paired_CHECK":paired,"four_stitch_ID_example":mask_example,study_value('style_a_extra_acquisition.l152c116'):window}


def render(stem,dest):
    db=Tables()
    with mpl.rc_context(STYLES):
        fig=FUNCTIONS[stem](db)
        for suffix in ("svg","pdf"):fig.savefig(dest.with_suffix("."+suffix))
        plt.close(fig)
    return db.sources
