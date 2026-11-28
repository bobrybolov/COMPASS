"""Eight native technical figures for training histories, archived CHECK and stack extent."""
from study_inputs import study_value
from collections import Counter
import csv
from functools import lru_cache
import json
import math
from pathlib import Path
from statistics import mean
import xml.etree.ElementTree as ET

import matplotlib as mpl
mpl.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle
from matplotlib.ticker import FuncFormatter
import numpy as np

from figure_style_a import INK, LABEL, GUIDE, Plate


ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"build/figure_style_series/supplement_techplots"
DATA=Path("07_tables/data")
MICE=(study_value('style_a_extra_techplots.l25c6'),study_value('style_a_extra_techplots.l25c15'),study_value('style_a_extra_techplots.l25c24'),study_value('style_a_extra_techplots.l25c35'))
WEEKS=(1,4,6,8)
TARGETS=("488_soma","647_soma","DAPI_nucleus")
MARKERS=("TH","NeuN","DAPI")
SERIES=(
    dict(color=INK,ls="-",marker="o",mfc="white"),
    dict(color=INK,ls="--",marker="s",mfc=INK),
    dict(color="#666666",ls=":",marker="^",mfc="white"),
)


def filename(stem):
    return DATA/("four_technical_"+stem+".csv")


@lru_cache(None)
def records(stem):
    with (ROOT/filename(stem)).open(encoding="utf-8",newline="") as f:
        return list(csv.DictReader(f))


def decimal(v,d=2):
    return f"{v:.{d}f}".replace(".",",")


def ap_ticks(ax,which):
    apply=(ax.set_xticks if which=="x" else ax.set_yticks)
    apply([0,.5,1],["0","0,5","1"])
    (ax.set_xlim if which=="x" else ax.set_ylim)(-.025,1.025)


class Page(Plate):
    def __init__(self,h,title,subtitle):
        super().__init__()
        self.fig.set_size_inches(180/25.4,h/25.4)
        self.ax.set_ylim(h,0)
        self.h=h
        self.text(5,5.2,title,bold=True)
        self.text(5,11.7,subtitle,color=LABEL)
        self.encoded={}

    def graph(self,x,y,width,height):
        ax=self.fig.add_axes((x/180,1-(y+height)/self.h,width/180,height/self.h))
        ax.spines[["top","right"]].set_visible(False)
        ax.spines[["left","bottom"]].set_color("#797979")
        ax.tick_params(length=2.2,width=.8,pad=2,labelsize=8,colors=LABEL)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda z,p:f"{z:g}".replace(".",",")))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda z,p:f"{z:g}".replace(".",",")))
        return ax

    def plot(self,ax,x,y,name,style,**args):
        st=dict(SERIES[style]);st.update(lw=1.0,ms=3.2,mew=.9)
        st.update(args)
        line=ax.plot(x,y,**st)[0]
        gid="num-"+name
        assert gid not in self.encoded
        line.set_gid(gid)
        self.encoded[gid]=len(x)
        return line

    def measured_text(self,x,y,value,name):
        a=self.text(x,y,value,align="center");gid="num-"+name
        a.set_gid(gid);self.encoded[gid]=1

    def legend(self,columns,y=18):
        for x,label,ix in columns:
            st=SERIES[ix]
            self.line(x,y,x+7,y,color=st["color"],style=st["ls"])
            self.mark(x+3.5,y,st["marker"],st["mfc"],edge=st["color"],size=3.7)
            self.text(x+8.5,y,label)


def finish(p,short,title,caption,tables,qa):
    stem="four_technical_"+short
    original=Path("06_figures/export")/(stem+".svg")
    assert (ROOT/original).is_file() and all((ROOT/filename(t)).is_file() for t in tables)
    for ext in ("svg","pdf"):
        meta={"Title":title,"Description":caption,"Date":None} if ext=="svg" else {"Title":title,"Subject":caption,"CreationDate":None}
        p.fig.savefig(OUT/(stem+"."+ext),metadata=meta)
    tree=ET.parse(OUT/(stem+".svg")).getroot()
    ids={el.get("id") for el in tree.iter()}
    assert set(p.encoded)<=ids
    assert (OUT/(stem+".pdf")).read_bytes().startswith(b"%PDF")
    plt.close(p.fig)
    return dict(id="tech-"+short,title=title,svg=stem+".svg",pdf=stem+".pdf",original=str(original),caption=caption,
                sources=[str(filename(t)) for t in tables],qa=dict(plotted_values=sum(p.encoded.values()),**qa))


def training():
    title=study_value('style_a_extra_techplots.l114c10')
    p=Page(201,title,study_value('style_a_extra_techplots.l115c21'))
    p.legend([(5,study_value('style_a_extra_techplots.l116c17'),0),(53,study_value('style_a_extra_techplots.l116c43'),1)])
    p.line(112,18,119,18,style=":",color=LABEL)
    p.text(121,18,study_value('style_a_extra_techplots.l118c18'))
    ev=records("training_events"); sm=records("training_summary")
    for i,a in enumerate(MICE):
        for j,t in enumerate(TARGETS):
            idx=i*3+j;x=5+j*58;y=26+i*41.2
            p.panel(x,y,chr(97+idx),(f'{WEEKS[i]}' + study_value('style_a_extra_techplots.l123c36part1') + f'{MARKERS[j]}'))
            panel_rows=[r for r in sm if r["animal"]==a and r["target"]==t and int(r["controller_events"])>0]
            assert len(panel_rows)==1 and panel_rows[0]["CHECK_used"]=="False"
            summary=panel_rows[0]
            selected=int(summary["selected_epochs"]) if summary["selected_epochs"] else None
            p.text(x,y+5.2,(study_value('style_a_extra_techplots.l128c27part0') + f'{selected}') if selected else study_value('style_a_extra_techplots.l128c92'),color=LABEL)
            ax=p.graph(x+7,y+8.5,46,23.5)
            if selected:ax.axvline(selected,c=LABEL,ls=":",lw=1)
            for k,fold in enumerate(("A_to_B","B_to_A")):
                rs=sorted((r for r in ev if (r["animal"],r["target"],r["fold"])==(a,t,fold)),key=lambda r:int(r["epoch"]))
                assert len(rs)==int(summary["controller_events"]) and len(set(int(r["epoch"]) for r in rs))==len(rs)
                p.plot(ax,[int(r["epoch"]) for r in rs],[float(r["AP50"]) for r in rs],f"{i}-{j}-{k}",k)
            ax.set_xlim(0,103);ax.set_xticks([0,50,100]);ap_ticks(ax,"y")
    p.text(5,196,study_value('style_a_extra_techplots.l136c17'),color=LABEL)
    return finish(p,"training",title,study_value('style_a_extra_techplots.l137c37'),["training_events","training_summary"],{"panels":12,"fold_curves":24})


def loss():
    title=study_value('style_a_extra_techplots.l141c10')
    p=Page(165,title,study_value('style_a_extra_techplots.l142c21'))
    p.legend([(5,study_value('style_a_extra_techplots.l143c17'),0),(49,study_value('style_a_extra_techplots.l143c36'),1),(92,study_value('style_a_extra_techplots.l143c55'),2)])
    history=records("training_loss")
    names=(study_value('style_a_extra_techplots.l145c11'),study_value('style_a_extra_techplots.l145c20'),"POOLED_6w_8w")
    for j,t in enumerate(TARGETS):
        for i,(metric,label) in enumerate([("loss_mean",study_value('style_a_extra_techplots.l147c56')),("lr_last",study_value('style_a_extra_techplots.l147c98'))]):
            x=5+58*j;y=27+i*61
            p.panel(x,y,chr(97+i*3+j),MARKERS[j]);p.text(x,y+5,label,color=LABEL)
            ax=p.graph(x+9,y+10.5,43,37)
            for k,a in enumerate(names):
                rs=sorted((r for r in history if (r["animal"],r["target"],r["fold"])==(a,t,"FINAL")),key=lambda r:int(r["epoch"]))
                epochs=[int(r["epoch"]) for r in rs]; assert epochs==list(range(1,len(epochs)+1))
                vals=[float(r[metric])*(1e6 if i else 1) for r in rs]
                p.plot(ax,epochs,vals,f"{i}-{j}-{k}",k,markevery=max(1,len(epochs)//6),ms=2.9)
            ax.set_xlim(0,101);ax.set_xticks([0,50,100])
            if i:ax.set_ylim(0,10.4);ax.set_yticks([0,5,10])
            else:ax.set_ylim(0,.71);ax.set_yticks([0,.35,.7])
    p.text(5,151,study_value('style_a_extra_techplots.l159c17'),color=LABEL)
    p.text(5,157,study_value('style_a_extra_techplots.l160c17'),color=LABEL)
    return finish(p,"training_loss",title,study_value('style_a_extra_techplots.l161c42'),["training_loss"],{"panels":6,"series":18})


def check_native():
    title=study_value('style_a_extra_techplots.l165c10')
    p=Page(208,title,study_value('style_a_extra_techplots.l166c21'))
    p.legend([(5,"BASE",0),(50,"LOCAL",1)])
    p.text(94,18,study_value('style_a_extra_techplots.l168c17'),color=LABEL)
    src=records("check_native_fields")
    for i,a in enumerate(MICE):
        for j,t in enumerate(TARGETS):
            x=5+j*58;y=26+i*43.5;idx=i*3+j
            rs=[r for r in src if (r["animal"],r["target"],r["metric"])==(a,t,"AP50")]
            scenes=sorted({r["scene_id"] for r in rs})
            assert len(rs)==study_value('style_a_extra_techplots.l175c28') and len(scenes)==study_value('style_a_extra_techplots.l175c47') and len({r["method"] for r in rs})==1
            p.panel(x,y,chr(97+idx),(f'{WEEKS[i]}' + study_value('style_a_extra_techplots.l176c36part1') + f'{MARKERS[j]}' + ' · ' + f"{rs[0]['method']}"))
            ax=p.graph(x+9,y+4.8,43,29)
            ax.set_ylim(4.75,-.6);ax.set_yticks([0,1,2,3,4.35],["1","2","3","4",study_value('style_a_extra_techplots.l178c80')]);ap_ticks(ax,"x")
            vals=[]
            for k,arm in enumerate(("BASE","LOCAL")):
                rr={r["scene_id"]:r for r in rs if r["arm"]==arm}
                v=[float(rr[s]["value"]) for s in scenes]
                assert all(math.isclose(v[h],int(rr[s]["TP"])/int(rr[s]["denominator"])) for h,s in enumerate(scenes))
                vals.append(v+[mean(v)])
            ax.axhline(3.7,color=GUIDE,lw=.8)
            for h,y0 in enumerate((0,1,2,3,4.35)):
                ax.plot([vals[0][h],vals[1][h]],[y0-.08,y0+.08],c="#888",lw=.8)
            for k in (0,1):
                p.plot(ax,vals[k],np.array([0,1,2,3,4.35])+(k-.5)*.16,f"{i}-{j}-{k}",k,ls="none")
    p.text(5,201,study_value('style_a_extra_techplots.l190c17'),color=LABEL)
    return finish(p,"check_native",title,study_value('style_a_extra_techplots.l191c41'),["check_native_fields"],{"panels":12,"field_APs":96,"four_field_means":24})


def transfer():
    title=study_value('style_a_extra_techplots.l195c10')
    p=Page(157,title,study_value('style_a_extra_techplots.l196c21'))
    mat=records("transfer_matrix_coverage")
    cells={(r["donor"],r["recipient"],r["target"]):r for r in mat}
    assert len(cells)==study_value('style_a_extra_techplots.l199c23')
    for idx,t in enumerate(TARGETS):
        top=22+idx*40.1
        p.panel(5,top,chr(97+idx),MARKERS[idx]);p.text(5,top+5.5,study_value('style_a_extra_techplots.l202c65'),color=LABEL)
        for j,w in enumerate(WEEKS):p.text(45+35*j,top+5.5,str(w)+study_value('style_a_extra_techplots.l203c66'),align="center",color=LABEL)
        for i,a in enumerate(MICE):
            y=top+11.5+i*6.15
            p.text(5,y,str(WEEKS[i])+study_value('style_a_extra_techplots.l206c37'))
            for j,b in enumerate(MICE):
                r=cells[(a,b,t)];x=45+35*j
                if r["AP50_macro"]:
                    assert r["fields"]=="4"
                    v=float(r["AP50_macro"])
                    c=str(1-.42*v)
                    p.ax.add_patch(Rectangle((x-16.4,y-2.6),32.8,5.2,facecolor=c,edgecolor="none",zorder=0))
                    text=decimal(v,3)+" · "+r["method"]+" · 4/4"
                else:
                    assert r["fields"]=="0" and r["state"]=="NOT_RUN_LOCAL"
                    text="— · 0/4"
                p.measured_text(x,y,text,f"{idx}-{i}-{j}")
        p.line(5,top+33,174,top+33,color=GUIDE)
    p.text(5,144,study_value('style_a_extra_techplots.l220c17'),color=LABEL)
    p.text(5,150,study_value('style_a_extra_techplots.l221c17'),color=LABEL)
    return finish(p,"transfer_coverage",title,study_value('style_a_extra_techplots.l222c46'),["transfer_matrix_coverage"],{"panels":3,"observed":sum(bool(r["AP50_macro"]) for r in mat),"not_run":sum(not r["AP50_macro"] for r in mat)})

def pair(pooled):
    title=study_value('style_a_extra_techplots.l225c10') if pooled else study_value('style_a_extra_techplots.l225c116')
    table_name="pooled_pair_fields" if pooled else "pair_factorial_transfer_fields"
    arms=("BASE","LOCAL_ADAPTIVE","POOLED") if pooled else ("BASE_RAW","BASE_W","OWN_RAW","OWN_W","OTHER_W")
    labels=("BASE","LOCAL",study_value('style_a_extra_techplots.l228c27')) if pooled else ("BASE RAW","BASE W","LOCAL RAW","LOCAL W",study_value('style_a_extra_techplots.l228c100'))
    source=records(table_name)
    p=Page(196,title,study_value('style_a_extra_techplots.l230c21'))
    p.legend([(5,study_value('style_a_extra_techplots.l231c17'),0),(52,study_value('style_a_extra_techplots.l231c41'),1)])
    p.text(107,18,study_value('style_a_extra_techplots.l232c18'),color=LABEL)
    results={}
    for a in MICE[2:]:
        for t in TARGETS:
            for arm in arms:
                rs=[r for r in source if (r["animal"],r["target"],r["arm"])==(a,t,arm) and (pooled or r["method"]=="G0")]
                assert len(rs)==study_value('style_a_extra_techplots.l238c32') and len({r["case"] for r in rs})==study_value('style_a_extra_techplots.l238c68')
                if pooled:assert all(json.loads(r["input"])["assembly"]=="G0_FIXED" for r in rs)
                cn,vol=("count_error_P10","V_P10_um3") if pooled else ("signed_error_P10","V_um3")
                assert all(int(r[cn])==int(r["N_pred_P10"])-int(r["N_GT_P10"]) for r in rs)
                results[(a,t,arm)]=(mean(float(r["AP50"]) for r in rs),1e9*sum(int(r[cn]) for r in rs)/sum(float(r[vol]) for r in rs)/1000)
    max_k=max(abs(v[1]) for v in results.values())
    limit=math.ceil(max_k/20)*20
    for j,t in enumerate(TARGETS):
        for k in (0,1):
            x=5+k*90;y=27+j*49
            p.panel(x,y,chr(97+j*2+k),MARKERS[j]+" · "+("3D AP50" if not k else study_value('style_a_extra_techplots.l248c81')))
            ax=p.graph(x+21,y+5,59,33.2)
            yy=np.arange(len(arms))
            ax.set_ylim(len(arms)-.48,-.52);ax.set_yticks(yy,labels)
            if k:
                ax.set_xlim(-limit,limit);ax.set_xticks([-limit,0,limit]);ax.axvline(0,c=GUIDE,lw=1)
            else:ap_ticks(ax,"x")
            for i,a in enumerate(MICE[2:]):
                xx=[results[(a,t,arm)][k] for arm in arms]
                p.plot(ax,xx,yy+(i-.5)*.15,f"{j}-{k}-{i}",i)
    p.text(5,180,study_value('style_a_extra_techplots.l258c17'),color=LABEL)
    if pooled:
        foot=study_value('style_a_extra_techplots.l260c13')
    else:
        foot=study_value('style_a_extra_techplots.l262c13')
    p.text(5,187,foot,color=LABEL)
    caption=study_value('style_a_extra_techplots.l264c12')+foot
    return finish(p,"pooled_pair" if pooled else "pair_factorial",title,caption,[table_name],{"panels":6,"mice":2,"weeks":[6,8],"fields_per_mouse":4,"branches":list(arms)})


def stitch():
    title=study_value('style_a_extra_techplots.l269c10')
    p=Page(140,title,study_value('style_a_extra_techplots.l270c21'))
    p.legend([(5,study_value('style_a_extra_techplots.l271c17'),0),(72,study_value('style_a_extra_techplots.l271c58'),1)])
    settings=(("stitch_fields","N_P10_G0","N_P10_G1",study_value('style_a_extra_techplots.l272c53')),("z_sensitivity_fields","N9_P10","N18_same_P10",study_value('style_a_extra_techplots.l272c145')))
    body=[]
    for table_name,c1,c2,heading in settings:
        data=records(table_name);mapped={}
        for a in MICE[2:]:
            for t in TARGETS:
                rs=[r for r in data if r["animal"]==a and r["target"]==t]
                assert len(rs)==study_value('style_a_extra_techplots.l279c32') and len({r["case"] for r in rs})==study_value('style_a_extra_techplots.l279c68')
                mapped[(a,t)]=[sum(int(r[key]) for r in rs) for key in (c1,c2)]
        assert {r["animal"] for r in data}==set(MICE[2:])
        body.append(mapped)
    maxval=max(max(v) for mat in body for v in mat.values()); limit=math.ceil(maxval/50)*50
    for idx,(_,__,___,heading) in enumerate(settings):
        y=28+idx*49
        p.panel(5,y,chr(97+idx),heading)
        p.text(174,y,study_value('style_a_extra_techplots.l287c21'),align="right",color=LABEL)
        ax=p.graph(28,y+5,108,32)
        labels=[];pairs=list(body[idx].values())
        for i,(a,t) in enumerate(body[idx]):
            yy=i;line=pairs[i]
            labels.append(f"{WEEKS[MICE.index(a)]} · {MARKERS[TARGETS.index(t)]}")
            ax.plot(line,[yy-.12,yy+.12],c=LABEL,lw=1)
            p.measured_text(163,y+5+(i+.6)/6.2*32,f"{line[0]} / {line[1]}",f"read-{idx}-{i}")
        for j in (0,1):
            p.plot(ax,[v[j] for v in pairs],np.arange(6)+(j-.5)*.24,f"{idx}-{j}",j,ls="none")
        ax.set_ylim(5.6,-.6);ax.set_yticks(range(6),labels);ax.set_xlim(-limit*.015,limit);ax.set_xticks([0,limit/2,limit])
    p.text(5,128,study_value('style_a_extra_techplots.l298c17'),color=LABEL)
    p.text(5,134,study_value('style_a_extra_techplots.l299c17'),color=LABEL)
    return finish(p,"stitch_z",title,study_value('style_a_extra_techplots.l300c37'),[s[0] for s in settings],{"panels":2,"weeks":[6,8],"fields_per_mouse":4})


def extent():
    title=study_value('style_a_extra_techplots.l304c10')
    p=Page(165,title,study_value('style_a_extra_techplots.l305c21'))
    p.legend([(5,"TH",0),(51,"NeuN",1),(90,"DAPI",2)])
    rs=records("extent_fields")
    assert len(rs)==study_value('style_a_extra_techplots.l308c20') and all(r["state"]=="FULL_ACQUIRED_COMPARISON" and r["full_acquired_planes"]=="18" for r in rs)
    cases=[(a,c) for a in MICE for c in sorted({r["case"] for r in rs if r["animal"]==a})]
    assert len(cases)==study_value('style_a_extra_techplots.l310c23')
    rows={(r["animal"],r["case"],r["target"]):r for r in rs}
    assert len(rows)==study_value('style_a_extra_techplots.l312c22')
    for idx,(col,mult,topic) in enumerate([("delta_N_P10",1,study_value('style_a_extra_techplots.l313c60')),("mask_volume_outside_um3",.001,study_value('style_a_extra_techplots.l313c132'))]):
        x=5+idx*89
        p.panel(x,27,chr(97+idx),topic)
        p.text(x,33,study_value('style_a_extra_techplots.l316c20') if idx==0 else study_value('style_a_extra_techplots.l316c94'),color=LABEL)
        ax=p.graph(x+18,40,61,96)
        ax.set_ylim(15.7,-.7);ax.set_yticks(range(16),[case for a,case in cases])
        for h in (3.5,7.5,11.5):ax.axhline(h,c=GUIDE,lw=1)
        for j,t in enumerate(TARGETS):
            vals=[mult*float(rows[a,c,t][col]) for a,c in cases]
            p.plot(ax,vals,np.arange(16)+(j-1)*.19,f"{idx}-{j}",j,ls="none",ms=3.5)
        if idx:ax.set_xlim(-.65,31);ax.set_xticks([0,10,20,30])
        else:ax.set_xlim(-1,1);ax.set_xticks([-1,0,1]);ax.axvline(0,c=GUIDE,lw=.8)
    p.text(5,147,study_value('style_a_extra_techplots.l325c17'),color=LABEL)
    p.text(5,154,study_value('style_a_extra_techplots.l326c17'),color=LABEL)
    assert all(int(r["delta_N_P10"])==0 and float(r["delta_AP50_on_shared9"])==0 for r in rs)
    return finish(p,"acquired_extent",title,study_value('style_a_extra_techplots.l328c44'),["extent_fields"],{"panels":2,"fields_per_mouse":4,"mice":4,"field_channel_comparisons":48})


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    rc={"font.family":"Arial","font.size":8,"svg.fonttype":"none","svg.hashsalt":"compass-technical-study","pdf.fonttype":42,
        "axes.linewidth":.8,"axes.unicode_minus":False,"path.simplify":False}
    with mpl.rc_context(rc):
        cards=[training(),loss(),check_native(),transfer(),pair(False),pair(True),stitch(),extent()]
    assert len(cards)==study_value('style_a_extra_techplots.l337c23') and len({c["original"] for c in cards})==study_value('style_a_extra_techplots.l337c66')
    (OUT/"manifest.json").write_text(json.dumps(cards,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print([(r["id"],r["qa"]["plotted_values"]) for r in cards])


if __name__=="__main__":
    main()
