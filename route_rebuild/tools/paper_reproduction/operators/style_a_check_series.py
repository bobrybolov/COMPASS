"""Redraw the thirteen final CHECK illustrations from the committed numerical report."""
from study_inputs import study_value
from collections import defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import mean
import xml.etree.ElementTree as ET

import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt

from figure_style_a import Plate, INK, LABEL, GUIDE


ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path("07_tables/data/four_technical_server_20261127_v2/check")
OLD = Path("06_figures/export/four_technical_check_runtime")
OUT = ROOT / "build/figure_style_series/supplement_check"
MICE = (study_value('style_a_check_series.l22c8'),study_value('style_a_check_series.l22c17'),study_value('style_a_check_series.l22c26'),study_value('style_a_check_series.l22c37'))
WEEKS = (study_value('style_a_check_series.l23c9'),study_value('style_a_check_series.l23c21'),study_value('style_a_check_series.l23c33'),study_value('style_a_check_series.l23c45'))
TARGETS = ("488_soma","647_soma","DAPI_nucleus")
MARKERS = ("TH","NeuN","DAPI")
MODELS = ("A","B3600","B7200","C","D")
COMBOS = (("XY",50),("XY",75),("3D",50),("3D",75))
MICRO, AVG = "AP_micro_full","AP_field_mean_full"
SIGNED = "P10_signed_density_error_available_mm3"
ABSOLUTE = "P10_absolute_density_error_available_mm3"
REFERENCE = study_value('style_a_check_series.l31c12')
FIELDS = study_value('style_a_check_series.l32c9')
FORMULA = study_value('style_a_check_series.l33c10')
BRANCHES = study_value('style_a_check_series.l34c11')


def read_json(rel):
    return json.loads((ROOT/rel).read_text())


def digest(p):
    return hashlib.sha256((ROOT/p).read_bytes()).hexdigest()


def near(a,b):
    if not math.isclose(float(a),float(b),rel_tol=2e-10,abs_tol=2e-12):
        raise ValueError((study_value('style_a_check_series.l47c25part0') + f'{a}' + study_value('style_a_check_series.l47c25part2') + f'{b}'))


def key(r):
    return (r["animal"],r["target"],r["model"],r["input"],r["space"],round(100*float(r["IoU_threshold"])))


class Source:
    def __init__(self):
        old = read_json(OLD/"manifest.json")
        commit = read_json(SOURCE/"report-commit.json")
        for name in ("report.json","metric_summary.csv","metric_fields.csv","model_exposure.csv"):
            assert digest(SOURCE/name) == commit["files"][name]
        assert digest(SOURCE/"report.json") == old["source_report_sha256"]
        assert digest(SOURCE/"report-commit.json") == old["publication_commit_sha256"]
        for name in (ROOT/OLD).glob("*.svg"):
            assert digest(name) == old["files"][name.name]
        report = read_json(SOURCE/"report.json")
        assert report["state"] == "COMPLETE" and report["completed"] == report["expected"] == study_value('style_a_check_series.l65c94')
        assert report["CHECK_used_for_selection"] is False
        self.metrics = {key(r):r for r in report["metric_summaries"]}
        assert len(self.metrics)==study_value('style_a_check_series.l68c34')
        self.doses = {(r["model"],r["target"]):r for r in report["model_exposure"]}
        field_rows = defaultdict(list)
        with (ROOT/SOURCE/"metric_fields.csv").open() as f:
            for row in csv.DictReader(f):
                field_rows[key(row)].append(row)
        assert set(field_rows)==set(self.metrics)
        for k, row in self.metrics.items():
            records=field_rows[k]
            assert len(records)==row["fields"]==study_value('style_a_check_series.l77c48') and len({a["case"] for a in records})==study_value('style_a_check_series.l77c89')
            denom=sum(int(a["denominator"]) for a in records)
            near(sum(int(a["TP"]) for a in records)/denom,row[MICRO])
            near(mean(float(a["AP"]) for a in records),row[AVG])
            if k[-2]=="3D":
                volume_mm3=sum(float(a["P10_volume_um3"]) for a in records)/1e9
                for name, count in [(SIGNED,"P10_count_error"),(ABSOLUTE,"P10_absolute_count_error")]:
                    near(sum(int(a[count]) for a in records)/volume_mm3,row[name])

    def value(self,animal,target,model,inp,space,k,metric):
        if model=="LOCAL":
            model="LOCAL_"+animal
        return self.metrics[(animal,target,model,inp,space,k)][metric]


def fnum(n, digits=3):
    return f"{n:,.{digits}f}".replace(","," ").replace(".",",")


class CheckPlate(Plate):
    def __init__(self, height):
        super().__init__()
        self.fig.set_size_inches(180/25.4,height/25.4)
        self.ax.set_ylim(height,0)
        self.height=height
        self.points={}

    def measured(self, i, x,y,shape,face,edge=INK,size=3.8):
        artist=self.ax.plot(x,y,marker=shape,mec=edge,mfc=face,ms=size,mew=1,ls="none",zorder=3)[0]
        ident=f"datum-{i}"
        assert ident not in self.points
        artist.set_gid(ident)
        self.points[ident]=(x,y)

    def header(self,title,sub):
        self.text(5,5.5,title,bold=True)
        self.text(5,12,sub,color=LABEL)

    def baseline(self,x0,x1,y,lo,hi):
        self.line(x0,y,x1,y,color="#BCBCBC",width=.7)
        if lo<0<hi:
            z=x0+(x1-x0)*(-lo)/(hi-lo)
            self.line(z,y-1.5,z,y+1.5,color="#898989",width=.8)


def matrix(p,*,top,letter,title,columns,animals,cells,domain,labels, paired=False,
           rightlabel="",rowlabel=study_value('style_a_check_series.l123c34'),fmt=None):
    """One row per mouse. Each cell uses the same physical numeric scale within the figure."""
    p.panel(5,top,letter,title)
    if rightlabel:
        p.text(175,top,rightlabel,align="right",color=LABEL)
    ncol=len(columns)
    xstart,xend=26,175
    cw=(xend-xstart)/ncol
    sub_y=top+5.6
    p.text(5,sub_y,rowlabel,color=LABEL)
    for j,col in enumerate(columns):
        p.text(xstart+(j+.5)*cw,sub_y,col,align="center",color=LABEL)
    lo,hi=domain
    fmt=fmt or (lambda v:fnum(v,3))
    for i,animal in enumerate(animals):
        y=top+11+i*8.7
        p.text(5,y+1.4,animal)
        for j,col in enumerate(columns):
            centre=xstart+(j+.5)*cw
            x0,x1=centre-cw*.39,centre+cw*.39
            values=cells[i][j]
            assert len(values)==(2 if paired else 1)
            txt=" / ".join(fmt(v) for v in values)
            p.text(centre,y-.1,txt,align="center")
            base=y+3.1
            p.baseline(x0,x1,base,lo,hi)
            for n,val in enumerate(values):
                assert lo<=val<=hi,(title,val,domain)
                xx=x0+(x1-x0)*(val-lo)/(hi-lo)
                shape,face=("o","white") if paired and n==0 else (("s",INK) if paired else ("o",INK))
                offset=((-0.38 if n==0 else .38) if paired else 0)
                p.measured(f"{letter}-{i}-{j}-{n}",xx,base+offset,shape,face)
    p.line(5,top+44,175,top+44,color=GUIDE)
    p.text(5,top+48.1,labels,color=LABEL)


def finish(p, stem, title, caption, tables, sample_count, extra=None):
    assert len(p.points)==sample_count,(stem,len(p.points),sample_count)
    for ext in ("svg","pdf"):
        metadata={"Title":title,"Description":caption,"Date":None} if ext=="svg" else {"Title":title,"Subject":caption,"CreationDate":None}
        p.fig.savefig(OUT/f"{stem}.{ext}",metadata=metadata)
    # Recover every point from the vector output, including the full field-mean series.
    ns={"s":"http://www.w3.org/2000/svg"}
    root=ET.parse(OUT/f"{stem}.svg").getroot()
    scale=float(root.get("viewBox").split()[2])/180
    for ident,(x,y) in p.points.items():
        el=root.find(f'.//*[@id="{ident}"]//s:use',ns)
        if el is None or abs(float(el.get("x"))/scale-x)>2e-5 or abs(float(el.get("y"))/scale-y)>2e-5:
            raise ValueError((study_value('style_a_check_series.l171c29part0') + f'{stem}' + '/' + f'{ident}'))
    assert (OUT/f"{stem}.pdf").read_bytes().startswith(b"%PDF")
    plt.close(p.fig)
    return {"id":"check-"+stem,"title":title,"caption":caption,"svg":stem+".svg","pdf":stem+".pdf","original":(OLD/(stem+".svg")).as_posix(),
            "sources":[(SOURCE/t).as_posix() for t in ("report.json",*tables)],
            "qa":{"individual_numeric_marks":sample_count,"svg_coordinates_verified":True,**(extra or {})}}


def raw_pair(source,metric):
    micro=metric==MICRO
    title=study_value('style_a_check_series.l181c10')
    label=study_value('style_a_check_series.l182c10') if micro else study_value('style_a_check_series.l182c74')
    p=CheckPlate(238)
    p.header(title,label+study_value('style_a_check_series.l184c25'))
    columns=[f"{marker} {m}" for marker in MARKERS for m in ("BASE","LOCAL")]
    for idx,(space,k) in enumerate(COMBOS):
        cells=[[[source.value(a,t,m,inp,space,k,metric) for inp in ("RAW","W")] for t in TARGETS for m in ("BASE","LOCAL")] for a in MICE]
        matrix(p,top=21+53.2*idx,letter=chr(97+idx),title=f"{space} AP{k}",columns=columns,animals=WEEKS,cells=cells,
               domain=(0,1),paired=True,rightlabel=study_value('style_a_check_series.l189c51'),labels=study_value('style_a_check_series.l189c83'))
    caption=(f'{label}' + study_value('style_a_check_series.l190c12part1') + f'{FORMULA}' + ' ' + f'{FIELDS}' + ' ' + f'{REFERENCE}')
    return finish(p,"raw-W-"+("micro" if micro else "field-mean"),title+" · "+label,caption,["metric_summary.csv","metric_fields.csv"],192)


def transfers(source,space,k):
    title=(study_value('style_a_check_series.l195c10part0') + f'{space}' + ' AP' + f'{k}')
    p=CheckPlate(185)
    p.header(title,study_value('style_a_check_series.l197c19'))
    for idx,(t,marker) in enumerate(zip(TARGETS,MARKERS)):
        cells=[[[source.value(dest,t,"LOCAL_"+donor,"W",space,k,metric) for metric in (MICRO,AVG)] for dest in MICE] for donor in MICE]
        matrix(p,top=21+53.2*idx,letter=chr(97+idx),title=marker,columns=WEEKS,animals=WEEKS,cells=cells,domain=(0,1),
               paired=True,rightlabel=study_value('style_a_check_series.l201c38'),rowlabel="TRAIN",
               labels=study_value('style_a_check_series.l202c22'))
    caption=(study_value('style_a_check_series.l203c12part0') + f'{FORMULA}' + ' ' + f'{REFERENCE}')
    return finish(p,f"transfer-{space}-{k}",title,caption,["metric_summary.csv","metric_fields.csv"],96)


def branches(source,space,k):
    title=(study_value('style_a_check_series.l208c10part0') + f'{space}' + ' AP' + f'{k}')
    p=CheckPlate(185)
    p.header(title,study_value('style_a_check_series.l210c19'))
    for idx,(t,marker) in enumerate(zip(TARGETS,MARKERS)):
        cells=[[[source.value(a,t,m,"W",space,k,MICRO)] for m in MODELS] for a in MICE]
        matrix(p,top=21+53.2*idx,letter=chr(97+idx),title=marker,columns=MODELS,animals=WEEKS,cells=cells,domain=(0,1),
               rightlabel=study_value('style_a_check_series.l214c26'),labels=study_value('style_a_check_series.l214c62'))
    caption=(study_value('style_a_check_series.l215c12part0') + f'{BRANCHES}' + study_value('style_a_check_series.l215c12part2') + f'{FORMULA}' + ' ' + f'{REFERENCE}')
    return finish(p,f"branches-{space}-{k}",title,caption,["metric_summary.csv","metric_fields.csv","model_exposure.csv"],60)


def density(source,signed):
    title=(study_value('style_a_check_series.l220c11') if signed else study_value('style_a_check_series.l220c45'))+study_value('style_a_check_series.l220c69')
    p=CheckPlate(185)
    p.header(title,study_value('style_a_check_series.l222c19'))
    key=SIGNED if signed else ABSOLUTE
    models=("BASE","LOCAL",*MODELS)
    limits=(-study_value('style_a_check_series.l225c13'),study_value('style_a_check_series.l225c20')) if signed else (0,study_value('style_a_check_series.l225c46'))
    for idx,(t,marker) in enumerate(zip(TARGETS,MARKERS)):
        cells=[[[source.value(a,t,m,"W","3D",50,key)] for m in models] for a in MICE]
        matrix(p,top=21+53.2*idx,letter=chr(97+idx),title=marker,columns=models,animals=WEEKS,cells=cells,domain=limits,
               fmt=lambda v:fnum(v,0),rightlabel=study_value('style_a_check_series.l229c49'),labels=(study_value('style_a_check_series.l229c86') if signed else study_value('style_a_check_series.l229c225')))
    calc=study_value('style_a_check_series.l230c9') if signed else study_value('style_a_check_series.l230c144')
    caption=(f'{calc}' + study_value('style_a_check_series.l231c12part1') + f'{FIELDS}' + ' ' + f'{REFERENCE}')
    return finish(p,"density-"+("signed" if signed else "absolute"),title,caption,["metric_summary.csv","metric_fields.csv"],84)


def dose(source):
    title=study_value('style_a_check_series.l236c10')
    p=CheckPlate(136)
    p.header(title,study_value('style_a_check_series.l238c19'))
    dose_rows=[source.doses[(m,TARGETS[0])] for m in MODELS]
    keys=("updates_per_animal_cumulative","initialization","current_stage_animals","additional_updates","cumulative_finetune_updates")
    for d in dose_rows:
        for t in TARGETS:
            assert all(d[key]==source.doses[(d["model"],t)][key] for key in keys)
        near(sum(d["updates_per_animal_cumulative"].values()),d["cumulative_finetune_updates"])
    cells=[[[d["updates_per_animal_cumulative"].get(a,0)] for d in dose_rows] for a in MICE]
    matrix(p,top=21,letter="a",title=study_value('style_a_check_series.l246c37'),columns=MODELS,animals=WEEKS,cells=cells,domain=(0,study_value('style_a_check_series.l246c141')),
           fmt=lambda v:fnum(v,0),rightlabel=study_value('style_a_check_series.l247c45'),labels=study_value('style_a_check_series.l247c75'))
    p.panel(5,77,"b",study_value('style_a_check_series.l248c21'))
    headings=(study_value('style_a_check_series.l249c14'),study_value('style_a_check_series.l249c27'),study_value('style_a_check_series.l249c57'),study_value('style_a_check_series.l249c97'),study_value('style_a_check_series.l249c118'))
    xpos=(5,40,93,138,166)
    for j,label in enumerate(headings):
        p.text(xpos[j],84,label,align="left" if j==0 else "center",color=LABEL)
    for i,d in enumerate(dose_rows):
        y=90+5.2*i
        weeks=", ".join(str([1,study_value('style_a_check_series.l255c31'),study_value('style_a_check_series.l255c33'),study_value('style_a_check_series.l255c35')][j]) for j,a in enumerate(MICE) if a in d["current_stage_animals"])
        cells=(d["model"],d["initialization"],weeks,fnum(d["additional_updates"],0),fnum(d["cumulative_finetune_updates"],0))
        for j,val in enumerate(cells):
            p.text(xpos[j],y,val,align="left" if j==0 else "center")
    p.line(5,115,175,115,color=GUIDE)
    p.text(5,121,study_value('style_a_check_series.l260c17'))
    p.text(5,128,study_value('style_a_check_series.l261c17'),color=LABEL)
    caption=(f'{BRANCHES}' + study_value('style_a_check_series.l262c12part1') + f'{FIELDS}')
    return finish(p,"training-exposure-dose",title,caption,["model_exposure.csv"],20,{"cross_channel_allocation_equal":True})


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    data=Source()
    with mpl.rc_context({"font.family":"Arial","font.size":8,"svg.fonttype":"none","svg.hashsalt":"compass-check-style-A","pdf.fonttype":42}):
        cards=[dose(data),raw_pair(data,MICRO),raw_pair(data,AVG)]
        cards.extend(transfers(data,space,k) for space,k in COMBOS)
        cards.extend(branches(data,space,k) for space,k in COMBOS)
        cards.extend([density(data,True),density(data,False)])
    assert len(cards)==study_value('style_a_check_series.l274c23')
    assert {c["original"] for c in cards}=={str(p.relative_to(ROOT)) for p in (ROOT/OLD).glob("*.svg")}
    (OUT/"manifest.json").write_text(json.dumps(cards,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print((f'{len(cards)}' + study_value('style_a_check_series.l277c10part1') + f"{sum((c['qa']['individual_numeric_marks'] for c in cards))}" + study_value('style_a_check_series.l277c10part3')))


if __name__=="__main__":
    main()
