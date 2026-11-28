"""Draw six supplemental biological plates directly from the verified four-mouse tables."""
from study_inputs import study_value
import csv
import json
from functools import lru_cache
from pathlib import Path
from statistics import median

import matplotlib as mpl
mpl.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.ticker import FuncFormatter

from style_a_support import BLACK, OPEN, SOLID, DISTINCT, SQUARE, MS, MARK, W, Y, key, nums, pt

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/"07_tables/data"
OUT=ROOT/"build/figure_style_series/supplement_biosheets"
PHOT=study_value('style_a_extra_biosheets.l18c5')
REGISTER=[]
TABLES=set()
STRICT="strict_anchors_all_partners"
BASE_SHAPE="four_dominance_20261128/animal_components.csv"


@lru_cache(None)
def read(path):
    with (DATA/path).open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def select(path, **keys):
    TABLES.add(path)
    return [r for r in read(path) if all(r[k]==str(v) for k,v in keys.items())]


def one(path,**keys):
    found=select(path,**keys)
    if len(found)!=1: raise ValueError((path,keys,len(found)))
    return found[0]


def number(row,key,factor=1):
    return factor*float(row[key]) if row[key] else None


def plate(nrows,ncols,height,*,gaps=(.20,.76),margins=(.081,.985,.90,.15),widths=None):
    fig,axes=plt.subplots(nrows,ncols,squeeze=False,figsize=(180/25.4,height/25.4),
                         gridspec_kw={"width_ratios":widths} if widths else {})
    l,r,t,b=margins
    fig.subplots_adjust(left=l,right=r,top=t,bottom=b,wspace=gaps[0],hspace=gaps[1])
    return fig,axes


def axis(a,title,unit,*,limits,ticks,first=True,extra=0):
    # Reserve a rail after the final plotted tick for denominators and sample coverage.
    lo,hi=limits
    a.set(xlim=(lo,hi+extra),ylim=(-.48,3.48),xticks=ticks,yticks=Y)
    a.set_yticklabels([(f'{w}' + study_value('style_a_extra_biosheets.l58c23part1')) for w in W] if first else [])
    a.set_title(title,loc="left",pad=8,fontweight="bold",fontsize=8,linespacing=1.18)
    a.set_xlabel(unit,labelpad=3,fontsize=8)
    a.spines[["left","right","top"]].set_visible(False)
    a.spines["bottom"].set_bounds(ticks[0],ticks[-1])
    a.spines["bottom"].set_color("#777777")
    a.tick_params(axis="both",length=2.8,pad=2)
    a.tick_params(axis="y",length=0)
    a.xaxis.set_major_formatter(FuncFormatter(lambda val,p:f"{val:g}".replace(".",",")))
    for y in Y:
        a.hlines(y,ticks[0],ticks[-1],color="#e5e5e5",lw=.8,zorder=0)


def divider(a,x,linestyle="--"):
    a.axvline(x,color="#868686",ls=linestyle,lw=1,zorder=1)


def rail(a,y,text):
    a.text(.995,y,text,transform=a.get_yaxis_transform(),ha="right",va="center",fontsize=8,color=BLACK)


def legend(fig,markers,labels,y=.06):
    fig.legend([key(m) for m in markers],labels,loc="lower center",bbox_to_anchor=(.5,y),ncol=len(markers),
               frameon=False,handletextpad=.35,columnspacing=1.5,handlelength=1.05)


def fig_note(fig,text,y=.012):
    fig.text(.081,y,text,ha="left",va="bottom",fontsize=8,color="#454545",linespacing=1.27)


def counted(row,n,total):
    return f'{nums(int(row[n]))}/{nums(int(row[total]))}'


def publish(fig,stem,title,caption):
    original=Path("06_figures/export")/(stem+".svg")
    assert (ROOT/original).is_file()
    for ext in ("svg","pdf"):
        md={"Title":title}
        if ext=="svg": md["Date"]=None
        fig.savefig(OUT/(stem+"."+ext),facecolor="white",metadata=md)
    plt.close(fig)
    REGISTER.append(dict(id="B-"+stem,title=title,original=str(original),caption=caption,svg=stem+".svg",
                         pdf=stem+".pdf",sources=[str((DATA/p).relative_to(ROOT)) for p in sorted(TABLES)],family="bio"))
    TABLES.clear()


def associations():
    path="four_biology_20261128/spatial_associations.csv"
    setup=[
        (study_value('style_a_extra_biosheets.l108c9'),"LOCAL","all_anchors_all_partners","TH_to_NeuN","qualified"),
        (study_value('style_a_extra_biosheets.l109c9'),"LOCAL",STRICT,"TH_to_NeuN","qualified"),
        (study_value('style_a_extra_biosheets.l110c9'),"BASE",STRICT,"TH_to_NeuN","qualified"),
        (study_value('style_a_extra_biosheets.l111c9'),"LOCAL",STRICT,"DAPI_to_TH","qualified"),
        (study_value('style_a_extra_biosheets.l112c9'),"LOCAL",STRICT,"DAPI_to_NeuN","qualified"),
        (study_value('style_a_extra_biosheets.l113c9'),"LOCAL",STRICT,"DAPI_both","qualified_both"),
        (study_value('style_a_extra_biosheets.l114c9'),"LOCAL",STRICT,"DAPI_both","zero_both"),
        (study_value('style_a_extra_biosheets.l115c9'),"LOCAL",STRICT,"DAPI_both","neither_qualified_but_overlap"),
        (study_value('style_a_extra_biosheets.l116c9'),"LOCAL","strict_anchors_qc_partners","DAPI_both","zero_both"),
        (study_value('style_a_extra_biosheets.l117c9'),"LOCAL",STRICT,"DAPI_both","qualified_both"),
        (study_value('style_a_extra_biosheets.l118c9'),"LOCAL",STRICT,"NeuN_TH_and_one_DAPI","yes")]
    fig,axes=plate(4,3,205,gaps=(.23,.98),margins=(.084,.985,.947,.106))
    for i,(ax,(title,branch,stage,measure,state)) in enumerate(zip(axes.flat,setup)):
        density=i>=study_value('style_a_extra_biosheets.l121c19')
        axis(ax,title,study_value('style_a_extra_biosheets.l122c22') if density else study_value('style_a_extra_biosheets.l122c82'),
             limits=(-.5,20) if density else (-3,100),ticks=[0,10,20] if density else [0,50,100],first=i%3==0,
             extra=15 if density else 93)
        for y,w in zip(Y,W):
            r=one(path,week=w,branch=branch,stage=stage,measure=measure,state=state,zone="inner")
            assert abs(float(r["density_mm3"])-int(r["n"])/float(r["volume_mm3"]))<1e-7
            x=float(r["density_mm3"])/1000 if density else float(r["fraction"])*100
            pt(ax,x,y)
            rail(ax,y,nums(float(r["density_mm3"]),0) if density else counted(r,"n","n_anchor"))
    a=axes.flat[-1]; a.axis("off")
    a.text(.00,.94,study_value('style_a_extra_biosheets.l132c19'),va="top",fontweight="bold",transform=a.transAxes)
    for ii,w in enumerate(W):
        r=one(path,week=w,branch="LOCAL",stage=STRICT,measure="DAPI_both",state="qualified_both",zone="inner")
        a.text(.0,.71-ii*.20,(f'{w}' + study_value('style_a_extra_biosheets.l135c29part1')),ha="left",transform=a.transAxes)
        a.text(.95,.71-ii*.20,nums(float(r["volume_mm3"]),6),ha="right",transform=a.transAxes)
    fig_note(fig,study_value('style_a_extra_biosheets.l137c17'))
    publish(fig,"four_association_synthesis_20261128",study_value('style_a_extra_biosheets.l138c54'),
            study_value('style_a_extra_biosheets.l139c12'))


def measurements():
    domain=study_value('style_a_extra_biosheets.l143c11')
    shape="four_measurement_synthesis_20261128/physical-shape.csv"
    fig,axes=plate(2,2,150,gaps=(.34,.66),margins=(.085,.975,.925,.18))
    specs=((study_value('style_a_extra_biosheets.l146c12'),study_value('style_a_extra_biosheets.l146c75'),[0,25,50,75,100],(-3,104)),
           (study_value('style_a_extra_biosheets.l147c12'),study_value('style_a_extra_biosheets.l147c67'),[0,250,500,750,1000],(-30,study_value('style_a_extra_biosheets.l147c116'))),
           (study_value('style_a_extra_biosheets.l148c12'),study_value('style_a_extra_biosheets.l148c77'),[.4,.6,.8,1],(.38,1.02)),
           (study_value('style_a_extra_biosheets.l149c12'),study_value('style_a_extra_biosheets.l149c71'),[0,25,50,75,100],(-3,103)))
    for i,(ax,(title,unit,ticks,limits)) in enumerate(zip(axes.flat,specs)):
        axis(ax,title,unit,limits=limits,ticks=ticks,first=i%2==0)
        if i==3:divider(ax,50)
        for j,mark in enumerate(MARK if i<3 else ("volume_um3","axis_ratio_L1_L2")):
            values=[]
            for w,y in zip(W,Y):
                if i==0:
                    r=one(domain,channel=mark,week=w,domain="GEOMETRIC",zone="whole",qc="UNION_4",min_z=3,donor_qc="ALL_IDS")
                    v=float(r["density_mm3"])/1000
                elif i<3:
                    feat=("volume_um3","sphericity")[i-1]
                    r=one(shape,week=w,branch="LOCAL",channel=mark,z=3,qc="UNION_4",zone="inner_complete",feature=feat)
                    v=float(r["median"])
                else:
                    r=one(PHOT+"animal-concordance.csv",week=w,marker="DAPI",zone="whole",feature=mark)
                    v=100*float(r["concordance"])
                values.append(v)
                pt(ax,v,y+(.145*(1-j) if i<3 else .09-.18*j),MS[j])
            med=median(values)
            # Median is located on an independent horizontal summary row.
            pt(ax,med,-.91+(.14*(1-j) if i<3 else .09-.18*j),MS[j])
        ax.set_ylim(-1.23,3.48);ax.set_yticks([*Y,-.91],[*((f'{w}' + study_value('style_a_extra_biosheets.l171c59part1')) for w in W),study_value('style_a_extra_biosheets.l171c86')] if i%2==0 else [""]*5)
        ax.hlines(-.47,ticks[0],ticks[-1],color="#aaa",lw=.8)
    fig_note(fig,study_value('style_a_extra_biosheets.l173c17'))
    publish(fig,"four_measurement_synthesis_20261128",study_value('style_a_extra_biosheets.l174c54'),
            study_value('style_a_extra_biosheets.l175c12'))


def shared():
    fig,axes=plate(2,2,122,gaps=(.31,.69),margins=(.086,.98,.92,.16))
    cfg=((study_value('style_a_extra_biosheets.l180c10'),"NeuN",0),(study_value('style_a_extra_biosheets.l180c70'),"NeuN",1),
         (study_value('style_a_extra_biosheets.l181c10'),"NeuN",2),(study_value('style_a_extra_biosheets.l181c61'),"DAPI",2))
    for i,(a,(title,mark,c)) in enumerate(zip(axes.flat,cfg)):
        feat="MORPHOLOGY" if mark=="DAPI" else "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE"
        axis(a,title,study_value('style_a_extra_biosheets.l184c21'),limits=(-2,70),ticks=[0,20,40,60,70],first=i%2==0,extra=35)
        rs=[one(BASE_SHAPE,branch="BASE",marker=mark,features=feat,component=c,week=w) for w in W]
        zz=[float(r["percent_eligible"]) for r in rs]
        divider(a,median(zz),":")
        symbol=(OPEN,SOLID,SQUARE)[c] if mark=="NeuN" else DISTINCT
        for r,z,y in zip(rs,zz,Y):
            pt(a,z,y,symbol); rail(a,y,counted(r,"N","eligible"))
        a.set_title(title+study_value('style_a_extra_biosheets.l191c26')+nums(median(zz),1)+"%",loc="left",fontweight="bold",fontsize=8,pad=7)
    fig_note(fig,study_value('style_a_extra_biosheets.l192c17'))
    publish(fig,"four_shared_profiles_20261128",study_value('style_a_extra_biosheets.l193c48'),
            study_value('style_a_extra_biosheets.l194c12'))


def within():
    fig,axes=plate(2,3,136,gaps=(.20,.68),margins=(.082,.982,.91,.16))
    for j,m in enumerate(MARK):
        for i,feat in enumerate(("volume_um3","axis_ratio_L1_L2")):
            a=axes[i,j]
            title=chr(97+3*i+j)+"  "+m+"\n"+(study_value('style_a_extra_biosheets.l202c45') if i==0 else study_value('style_a_extra_biosheets.l202c84'))
            axis(a,title,study_value('style_a_extra_biosheets.l203c25'),limits=(-3,104),ticks=[0,25,50,75,100],first=j==0)
            divider(a,50)
            for w,y in zip(W,Y):
                r=one(PHOT+"animal-concordance.csv",week=w,marker=m,feature=feat,zone="whole")
                members=select(PHOT+"czi-concordance.csv",week=w,marker=m,feature=feat,zone="whole")
                vals=sorted(float(g["concordance"])*100 for g in members if g["concordance"])
                assert len(vals)==int(r["czi_evaluable"])
                for k,v in enumerate(vals):
                    a.plot(v,y+(k%3-1)*.075,"o",ms=2.4,mfc="#AAAAAA",mec="#888888",mew=.35,zorder=2)
                x=number(r,"concordance",100)
                if x is None:
                    a.text(50,y,study_value('style_a_extra_biosheets.l214c32'),ha="center",va="center");continue
                pt(a,x,y,SOLID)
                a.annotate(nums(x,1),(x,y),(0,5),textcoords="offset points",ha="center",va="bottom",
                           bbox={"facecolor":"white","edgecolor":"none","pad":.32})
    fig_note(fig,study_value('style_a_extra_biosheets.l218c17'))
    publish(fig,study_value('style_a_extra_biosheets.l219c16'),study_value('style_a_extra_biosheets.l219c57'),
            study_value('style_a_extra_biosheets.l220c12'))


def coverage(w,m,threshold):
    return one(PHOT+"coverage.csv",week=w,marker=m,zone="whole",min_objects=threshold,
               target_min_z=3,reference_min_z=2)


def ranks():
    fig,axes=plate(3,2,164,gaps=(.34,.73),margins=(.10,.98,.943,.13),widths=[1.2,1.0])
    for j,m in enumerate(MARK):
        a,t=axes[j]
        axis(a,chr(97+j)+"  "+m+study_value('style_a_extra_biosheets.l232c32'),study_value('style_a_extra_biosheets.l232c78'),limits=(-3,104),ticks=[0,25,50,75,100])
        t.axis("off");t.set_xlim(0,1);t.set_ylim(-.48,3.48)
        headings=[study_value('style_a_extra_biosheets.l234c18'),study_value('style_a_extra_biosheets.l234c56'),"CZI",study_value('style_a_extra_biosheets.l234c75')];xs=[.03,.50,.69,.95]
        for x,header in zip(xs,headings):
            t.text(x,1.04,header,transform=t.transAxes,ha="left" if x==xs[0] else "center",va="bottom",fontweight="bold")
        for w,y in zip(W,Y):
            r=coverage(w,m,50)
            if r["median"]:
                vals=[float(r[k]) for k in ("p10","p25","median","p75","p90")]
                assert vals==sorted(vals)
                a.hlines(y,vals[0],vals[study_value('style_a_extra_biosheets.l242c40')],color=BLACK,lw=1)
                a.hlines(y,vals[1],vals[3],color=BLACK,lw=3.25)
                pt(a,vals[2],y,OPEN)
            else:
                a.text(50,y,study_value('style_a_extra_biosheets.l246c28'),ha="center",va="center")
            labels=[counted(r,"with_percentile","eligible"),r["fields"],r["czi"],r["modes"]]
            for x,label in zip(xs,labels):
                t.text(x,y,label,ha="left" if x==xs[0] else "center",va="center",fontsize=8)
    fig_note(fig,study_value('style_a_extra_biosheets.l250c17'))
    publish(fig,study_value('style_a_extra_biosheets.l251c16'),study_value('style_a_extra_biosheets.l251c56'),
            study_value('style_a_extra_biosheets.l252c12'))


def sensitivity():
    fig,axes=plate(2,3,138,gaps=(.24,.79),margins=(.08,.982,.914,.18))
    for j,m in enumerate(MARK):
        a,b=axes[0,j],axes[1,j]
        axis(a,chr(97+j)+"  "+m+study_value('style_a_extra_biosheets.l259c32'),study_value('style_a_extra_biosheets.l259c72'),
             limits=(-3,104),ticks=[0,25,50,75,100],first=j==0)
        axis(b,chr(100+j)+"  "+m+study_value('style_a_extra_biosheets.l261c33'),study_value('style_a_extra_biosheets.l261c95'),
             limits=(-1,40),ticks=[0,10,20,30,40],first=j==0)
        for w,y in zip(W,Y):
            rs=[coverage(w,m,k) for k in (50,20)]
            assert rs[0]["eligible"]==rs[1]["eligible"]
            vals=[number(r,"fraction",100) for r in rs]
            if None not in vals:
                # A small vertical offset retains both symbols even for exactly equal estimates.
                a.plot(vals,(y+.105,y-.105),color="#999999",lw=1,zorder=1)
                pt(a,vals[0],y+.105,SOLID);pt(a,vals[1],y-.105,OPEN)
            else: a.text(50,y,study_value('style_a_extra_biosheets.l271c30'),va="center",ha="center")
            s=one(PHOT+"sensitivity.csv",week=w,marker=m,reference_min_z=2,draw_min_objects=20,full_min_objects=50)
            assert s["draws"]=="500"
            r=number(s,"change_fraction",100)
            if r is None:
                b.text(20,y,study_value('style_a_extra_biosheets.l276c28'),va="center",ha="center");continue
            assert abs(r/study_value('style_a_extra_biosheets.l277c25')-int(s["tertile_changes"])/int(s["comparisons"]))<1e-10
            pt(b,r,y,SOLID)
            b.annotate(nums(r,1),(r,y),(0,5),textcoords="offset points",ha="center")
    legend(fig,[SOLID,OPEN],[study_value('style_a_extra_biosheets.l280c29'),study_value('style_a_extra_biosheets.l280c53')],y=.074)
    fig_note(fig,study_value('style_a_extra_biosheets.l281c17'))
    publish(fig,study_value('style_a_extra_biosheets.l282c16'),study_value('style_a_extra_biosheets.l282c62'),
            study_value('style_a_extra_biosheets.l283c12'))


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    with mpl.rc_context({"font.family":"Arial","font.size":8,"axes.titlesize":8,"axes.labelsize":8,
        "xtick.labelsize":8,"ytick.labelsize":8,"legend.fontsize":8,"pdf.fonttype":42,"svg.fonttype":"none",
        "svg.hashsalt":"compass-style-a-biosheets","axes.linewidth":1,"figure.facecolor":"white",
        "text.color":BLACK,"axes.labelcolor":BLACK}):
        associations();measurements();shared();within();sensitivity();ranks()
    assert len(REGISTER)==study_value('style_a_extra_biosheets.l293c26') and len({r["original"] for r in REGISTER})==study_value('style_a_extra_biosheets.l293c72')
    (OUT/"manifest.json").write_text(json.dumps(REGISTER,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


if __name__=="__main__":
    main()
