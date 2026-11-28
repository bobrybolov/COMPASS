"""Rebuild six full-cohort supplementary plates directly from published measurement tables."""
from study_inputs import study_value
import csv
import json
import math
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
import xml.etree.ElementTree as ET

import matplotlib as mpl
mpl.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.patches import Rectangle
from figure_style_a import GUIDE, INK, LABEL, Plate

ROOT=Path(__file__).resolve().parents[1]
BASE=Path("07_tables/data")
OUT=ROOT/"build/figure_style_series/supplement_dense"
MICE=(study_value('style_a_extra_dense.l19c6'),study_value('style_a_extra_dense.l19c15'),study_value('style_a_extra_dense.l19c24'),study_value('style_a_extra_dense.l19c35'))
WEEKS=(1,4,6,8)
MARKERS=("TH","NeuN","DAPI")
FIELDS=(191,155,198,170)
SPACES=("MORPHOLOGY","MORPHOLOGY_PLUS_RELATIVE_PERCENTILE")


@lru_cache(None)
def table(rel):
    with (ROOT/rel).open(encoding="utf-8",newline="") as f:
        return list(csv.DictReader(f))


def number(v,d=0):
    return f"{float(v):,.{d}f}".replace(","," ").replace(".",",")


def make(height,title,subtitle):
    p=Plate()
    p.fig.set_size_inches(180/25.4,height/25.4)
    p.ax.set_ylim(height,0)
    p.text(5,5.5,title,bold=True)
    p.text(5,12.2,subtitle,color=LABEL)
    p.numeric_labels={}
    return p


def observed(p,x,y,display,id,**opts):
    assert id not in p.numeric_labels
    p.text(x,y,display,align="center",**opts).set_gid("data-"+id)
    p.numeric_labels[id]=display


def finish(p,stem,title,caption,sources,qa):
    original=Path("06_figures/export")/(stem+".svg")
    assert (ROOT/original).is_file() and all((ROOT/k).is_file() for k in sources)
    for ext in ("svg","pdf"):
        meta={"Title":title,"Description":caption,"Date":None} if ext=="svg" else {"Title":title,"Subject":caption,"CreationDate":None}
        p.fig.savefig(OUT/(stem+"."+ext),metadata=meta)
    tree=ET.parse(OUT/(stem+".svg")).getroot()
    for k,label in p.numeric_labels.items():
        el=tree.find(f'.//*[@id="data-{k}"]')
        assert el is not None and "".join(el.itertext()).strip()==label,(k,label)
    assert (OUT/(stem+".pdf")).read_bytes().startswith(b"%PDF")
    plt.close(p.fig)
    return {"id":"dense-"+stem,"title":title,"svg":stem+".svg","pdf":stem+".pdf","original":str(original),"caption":caption,
            "sources":[str(k) for k in sources],"qa":{"verified_cell_labels":len(p.numeric_labels),**qa}}


def shade(v,scale):
    # Light neutral fills leave both contour and printed numeric values readable in grayscale.
    return str(1-.36*min(abs(v)/scale,1))


def dominance():
    folder=BASE/"four_dominance_20261128"
    cols=folder/"animal_components.csv"; covpath=folder/"animal_coverage.csv"
    components={(r["marker"],r["features"],r["branch"],r["mouse"],int(r["component"])):r for r in table(cols)}
    coverage={(r["marker"],r["features"],r["branch"],r["mouse"]):r for r in table(covpath)}
    title=study_value('style_a_extra_dense.l78c10')
    p=make(251,title,study_value('style_a_extra_dense.l79c21'))
    evaluable=missing=leaders=0
    for it,marker in enumerate(MARKERS):
        for dim,space in enumerate(SPACES):
            line=it*2+dim
            for ix,br in enumerate(("BASE","LOCAL")):
                x,y=5+ix*87,22+36*line
                c0=coverage[(marker,space,br,MICE[0])]
                k=int(c0["fitted_components"])
                title_short=f"{marker} · "+(study_value('style_a_extra_dense.l88c45') if dim==0 else study_value('style_a_extra_dense.l88c73'))+f" · {br}"
                p.panel(x,y,chr(97+line*2+ix),title_short)
                p.text(x,y+5.3,study_value('style_a_extra_dense.l90c31'),color=LABEL)
                p.text(x+79.5,y+5.3,study_value('style_a_extra_dense.l91c36'),align="center",color=LABEL)
                right=x+73
                cw=60/max(k,1)
                for ci in range(k):
                    p.text(x+13+cw*(ci+.5),y+5.3,f"C{ci}",align="center",color=LABEL)
                for i,(a,w) in enumerate(zip(MICE,WEEKS)):
                    cy=y+10.6+i*5.4
                    c=coverage[(marker,space,br,a)]
                    den=int(c["eligible"])
                    assert int(c["fitted_components"])==k
                    p.text(x,cy,(f'{w}' + study_value('style_a_extra_dense.l101c32part1')))
                    observed(p,x+79.5,cy,str(den),f"{it}-{dim}-{ix}-{i}-den")
                    if not k:
                        assert den==0 and c["fit_state"]=="INSUFFICIENT_SUPPORT"
                        if i==1:p.text((x+13+right)/2,cy+2.5,study_value('style_a_extra_dense.l105c61'),align="center",color=LABEL)
                        continue
                    records=[components[(marker,space,br,a,ci)] for ci in range(k)]
                    assert sum(int(r["N"] or 0) for r in records)==int(c["assigned"])
                    maximum=max(int(r["N"] or 0) for r in records)
                    for ci,r in enumerate(records):
                        cx=x+13+cw*(ci+.5)
                        if den:
                            val=float(r["percent_eligible"])
                            assert math.isclose(val,study_value('style_a_extra_dense.l114c52')*int(r["N"])/den)
                            displayed=number(val,1)
                            leader=r["rank"]=="1"; assert leader==(int(r["N"])==maximum and maximum>0)
                            evaluable+=1;leaders+=int(leader)
                            patch=Rectangle((cx-cw*.47,cy-2.35),cw*.94,4.7,facecolor=shade(val,100),
                                            edgecolor=INK if leader else "none",lw=1,zorder=0)
                            p.ax.add_patch(patch)
                        else:
                            assert not r["percent_eligible"]
                            displayed="—";missing+=1
                        observed(p,cx,cy,displayed,f"{it}-{dim}-{ix}-{i}-{ci}")
    p.text(5,237,study_value('style_a_extra_dense.l125c17'),color=LABEL)
    p.text(5,243,study_value('style_a_extra_dense.l126c17'),color=LABEL)
    caption=study_value('style_a_extra_dense.l127c12')
    return finish(p,"four_dominance_synthesis_20261128",title,caption,[cols,covpath],
                  {"panels":12,"observed_component_percentages":evaluable,"component_values_unavailable":missing,"leader_cells_including_ties":leaders})


def technical():
    folder=BASE/"four_technical_synthesis_20261128"
    tables=[folder/"animal-marker.csv",folder/"field-volume-coverage.csv",folder/"matched-volumes.csv"]
    rows={(int(r["week"]),r["marker"]):r for r in table(tables[0])}
    coverage=defaultdict(list)
    for r in table(tables[1]):coverage[(int(r["week"]),r["marker"],r["branch"])].append(r)
    assert len(rows)==study_value('style_a_extra_dense.l138c22')
    for key,rs in coverage.items():
        assert len(rs)==study_value('style_a_extra_dense.l140c24') and len({r["field"] for r in rs})==study_value('style_a_extra_dense.l140c61')
        for col in ("N_GT","N_matched"):
            assert sum(int(r[col]) for r in rs)==int(rows[key[:2]][key[2]+"_"+col])
    title=study_value('style_a_extra_dense.l143c10')
    p=make(218,title,study_value('style_a_extra_dense.l144c21'))
    tall=81
    labels=((study_value('style_a_extra_dense.l146c13'),study_value('style_a_extra_dense.l146c22'),study_value('style_a_extra_dense.l146c35')),(study_value('style_a_extra_dense.l146c52'),study_value('style_a_extra_dense.l146c65'),study_value('style_a_extra_dense.l146c78'),study_value('style_a_extra_dense.l146c93')),(study_value('style_a_extra_dense.l146c110'),study_value('style_a_extra_dense.l146c122'),study_value('style_a_extra_dense.l146c134'),study_value('style_a_extra_dense.l146c146')),("B3600−A","C−D","B7200−B3600"))
    titles=(study_value('style_a_extra_dense.l147c12'),study_value('style_a_extra_dense.l147c41'),study_value('style_a_extra_dense.l147c80'),study_value('style_a_extra_dense.l147c105'))
    for j in range(4):
        x,y=5+(j%2)*87,22+(j//2)*tall
        labs=labels[j];cw=63/len(labs)
        p.panel(x,y,chr(97+j),titles[j]);p.text(x,y+6,study_value('style_a_extra_dense.l151c54'),color=LABEL)
        for h,lab in enumerate(labs):p.text(x+18+cw*(h+.5),y+6,lab,align="center",color=LABEL)
        for wi,w in enumerate(WEEKS):
            for ti,t in enumerate(MARKERS):
                r=rows[(w,t)];cy=y+12+wi*15.5+ti*4.8
                p.text(x,cy,str(w) if ti==0 else "",color=LABEL)
                p.text(x+5,cy,t,color=LABEL)
                if j==0: values=[float(r[k]) for k in ("delta_local_base","delta_W_RAW_local","delta_stitch")]
                elif j==1: values=[100*int(r[b+"_count_abs"])/int(r[b+"_N_GT"]) for b in ("BASE","LOCAL")]+[float(r[b+"_median_abs_volume_error_pct"]) for b in ("BASE","LOCAL")]
                elif j==2: values=[None if wk==w else float(r[f"transfer_from_{wk}_minus_own"]) for wk in WEEKS]
                else: values=[float(r[k]) for k in ("delta_four_pair_base","delta_four_pair_continue","delta_double_dose")]
                for h,val in enumerate(values):
                    cx=x+18+cw*(h+.5)
                    if val is None:
                        disp="—"
                    else:
                        disp=number(val,1) if j==1 else (f"{val:+.3f}".replace(".",",").replace("-","−") if abs(val)>=.0005 else "≈0")
                        color=shade(val,100 if j==1 else .3)
                        p.ax.add_patch(Rectangle((cx-cw*.47,cy-2.15),cw*.94,4.3,facecolor=color,edgecolor="none",zorder=0))
                    observed(p,cx,cy,disp,f"t{j}-{wi}-{ti}-{h}")
            if wi<3:p.line(x,y+24.7+wi*15.5,x+82,y+24.7+wi*15.5,color=GUIDE)
    notes=[
        study_value('style_a_extra_dense.l173c8'),
        study_value('style_a_extra_dense.l174c8'),
        study_value('style_a_extra_dense.l175c8'),
        study_value('style_a_extra_dense.l176c8'),
        study_value('style_a_extra_dense.l177c8'),
        study_value('style_a_extra_dense.l178c8'),
    ]
    for i,line in enumerate(notes):p.text(5,181+i*5.2,line,color=LABEL)
    return finish(p,"four_technical_synthesis_20261128",title,study_value('style_a_extra_dense.l181c62')+" ".join(notes),tables,
                  {"panels":4,"mice":4,"fields_per_mouse":4,"dose_branches":["A","B3600","B7200","C","D"],"reference_diagonal_cells":12})

class Domains:
    def __init__(self,branch):
        folder=BASE/f"four_domains_{branch}_714"
        self.dompath=folder/"animal-domains.csv"
        self.overpath=folder/"overlap-animal.csv"
        self.field_overlap=folder/"overlap-fields.csv"
        self.rows={}
        for r in table(self.dompath):
            if r["min_z"]!="3":continue
            key=tuple(r[k] for k in ("animal","channel","domain","zone","qc","donor_qc"))
            assert key not in self.rows
            self.rows[key]=r
        self.over={r["animal"]:r for r in table(self.overpath)}
        inputs=table(self.field_overlap)
        for a,fields in zip(MICE,FIELDS):
            r=self.over[a]
            rr=[t for t in inputs if t["animal"]==a and (t["zone"],t["qc"],t["donor_qc"])==("inner","UNION_4","ALL_IDS")]
            assert len(rr)==int(r["fields"])==fields
            assert int(r["no_overlap"])==sum(int(t["no_common_core_voxel"]) for t in rr)
            assert int(r["nuclei"])==sum(int(t["nuclei"]) for t in rr)
            assert math.isclose(float(r["fraction"]),int(r["no_overlap"])/int(r["nuclei"]))
    def at(self,animal,marker,domain,zone="whole",qc="UNION_4",donor=None):
        if donor is None:
            donor=qc if domain=="DONOR_MASK" else "ALL_IDS"
        row=self.rows[(animal,marker,domain,zone,qc,donor)]
        assert int(row["fields_observed"])==FIELDS[MICE.index(animal)]
        assert math.isclose(float(row["density_mm3"]),int(row["N"])*study_value('style_a_extra_dense.l210c68')/float(row["V_um3"]))
        return row


def cellmatrix(p,idx,title,cols,values,unit,decimals,capt,tail=None):
    x,y=5+(idx%2)*87,22+(idx//2)*51
    p.panel(x,y,chr(97+idx),title)
    p.text(x,y+5.5,unit,color=LABEL)
    left=x+14
    width=68
    cw=width/len(cols)
    for j,col in enumerate(cols):
        p.text(left+cw*(j+.5),y+11,col,align="center",color=LABEL)
    maximum=max(v for row in values for v in row)
    step=10**math.floor(math.log10(maximum))
    hi=math.ceil(maximum/step)*step
    for i,row in enumerate(values):
        cy=y+16+i*6.1
        p.text(x,cy+1,str(WEEKS[i])+study_value('style_a_extra_dense.l228c36'))
        for j,val in enumerate(row):
            cx=left+cw*(j+.5)
            x0=cx-cw*.37
            x1=cx+cw*.37
            p.line(x0,cy+2.4,x1,cy+2.4,color=GUIDE)
            p.mark(x0+(x1-x0)*val/hi,cy+2.4,"o",INK,size=3)
            observed(p,cx,cy-.2,number(val,decimals),f"m{idx}-{i}-{j}")
        if tail is not None:
            p.text(x+58,cy-.2,tail[i],align="left",color=LABEL)
    p.text(x,y+41.5,capt,color=LABEL)
    p.text(x,y+46.3,(study_value('style_a_extra_dense.l239c20part0') + f'{number(hi, decimals)}'),color=LABEL)


def domain_sheet(data,branch,qc):
    stem=f"four_domains_{branch}_714_"+("qc" if qc else "domains")
    title=(study_value('style_a_extra_dense.l244c11') if qc else study_value('style_a_extra_dense.l244c112'))+f" · {branch}"
    p=make(189,title,study_value('style_a_extra_dense.l245c21'))
    if qc:
        columns=(study_value('style_a_extra_dense.l247c17'),study_value('style_a_extra_dense.l247c26'),study_value('style_a_extra_dense.l247c40'))
        opts=(("ALL_IDS","ALL_IDS"),("UNION_4","ALL_IDS"),("UNION_4","UNION_4"))
        for i,(t,d) in enumerate(zip(MARKERS[:2],MARKERS[1:])):
            for j,(key,div,unit,dec,quick) in enumerate([("N",1,study_value('style_a_extra_dense.l250c64'),0,study_value('style_a_extra_dense.l250c110')),("V_um3",1e9,study_value('style_a_extra_dense.l250c163'),7,study_value('style_a_extra_dense.l250c210')),("density_mm3",1000,study_value('style_a_extra_dense.l250c277'),1,study_value('style_a_extra_dense.l250c322'))]):
                n=i*3+j
                vals=[[float(data.at(a,t,"DONOR_MASK",qc=q,donor=dq)[key])/div for q,dq in opts] for a in MICE]
                cellmatrix(p,n,(f'{t}' + study_value('style_a_extra_dense.l253c31part1') + f'{d}'),columns,vals,unit,dec,quick)
        note=study_value('style_a_extra_dense.l254c13')
        meta=study_value('style_a_extra_dense.l255c13')
    else:
        for j,t in enumerate(MARKERS):
            vals=[[float(data.at(a,t,"GEOMETRIC",zone=z)["density_mm3"])/1000 for z in ("whole","inner","edge")] for a in MICE]
            cellmatrix(p,j,t,(study_value('style_a_extra_dense.l259c30'),"P10",study_value('style_a_extra_dense.l259c54')),vals,study_value('style_a_extra_dense.l259c71'),1,study_value('style_a_extra_dense.l259c116'))
        for j,(t,d) in enumerate(zip(MARKERS[:2],MARKERS[1:])):
            vals=[[float(data.at(a,t,domain)["density_mm3"])/1000 for domain in ("GEOMETRIC","DONOR_FRAME","DONOR_MASK")] for a in MICE]
            cellmatrix(p,3+j,(f'{t}' + study_value('style_a_extra_dense.l262c29part1') + f'{d}'),(study_value('style_a_extra_dense.l262c59'),study_value('style_a_extra_dense.l262c77'),study_value('style_a_extra_dense.l262c90')),vals,study_value('style_a_extra_dense.l262c109'),1,(study_value('style_a_extra_dense.l262c154part0') + f'{d}' + study_value('style_a_extra_dense.l262c154part2')))
        x,y=92,124
        p.panel(x,y,"f",study_value('style_a_extra_dense.l264c24'))
        p.text(x,y+5.5,study_value('style_a_extra_dense.l265c23'),color=LABEL)
        p.text(x+52,y+11,study_value('style_a_extra_dense.l266c25'),align="center",color=LABEL)
        p.text(x+82,y+11,study_value('style_a_extra_dense.l267c25'),align="right",color=LABEL)
        for i,a in enumerate(MICE):
            r=data.over[a];pct=100*float(r["fraction"]);cy=y+16+i*6.1
            p.text(x,cy,str(WEEKS[i])+study_value('style_a_extra_dense.l270c38'))
            p.line(x+15,cy,x+39,cy,color=GUIDE)
            p.mark(x+15+24*pct/100,cy,"o",INK,size=3)
            observed(p,x+52,cy,number(pct,1),f"over-{a}")
            p.text(x+82,cy,f"{r['no_overlap']} / {r['nuclei']}",align="right")
        p.text(x,y+41.5,study_value('style_a_extra_dense.l275c24'),color=LABEL)
        p.text(x,y+46.3,study_value('style_a_extra_dense.l276c24'),color=LABEL)
        note=study_value('style_a_extra_dense.l277c13')
        meta=study_value('style_a_extra_dense.l278c13')
    p.text(5,179,note,color=LABEL)
    sources=[data.dompath] if qc else [data.dompath,data.overpath,data.field_overlap]
    return finish(p,stem,title,meta+" "+note+study_value('style_a_extra_dense.l281c45'),sources,
                  {"panels":6,"mice":4,"fields_per_mouse":list(FIELDS),"branch":branch})


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    with mpl.rc_context({"font.family":"Arial","font.size":8,"svg.fonttype":"none","svg.hashsalt":"compass-dense-style-A","pdf.fonttype":42}):
        cards=[dominance(),technical()]
        for branch in ("LOCAL","BASE"):
            data=Domains(branch)
            cards.extend(domain_sheet(data,branch,qc) for qc in (False,True))
    assert len(cards)==study_value('style_a_extra_dense.l292c23') and len({c["original"] for c in cards})==study_value('style_a_extra_dense.l292c66')
    (OUT/"manifest.json").write_text(json.dumps(cards,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print([(r["id"],r["qa"]) for r in cards])


if __name__=="__main__":
    main()
