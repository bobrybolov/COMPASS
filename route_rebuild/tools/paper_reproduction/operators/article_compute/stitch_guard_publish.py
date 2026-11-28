"""Publish the verified per-TRAIN rejection reasons and the frozen method at each channel."""
from study_inputs import study_value
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
import numpy as np
from window_publish import checksum, table

ANIMALS = ((study_value('stitch_guard_publish.l12c12'), 1), (study_value('stitch_guard_publish.l12c27'), 4), (study_value('stitch_guard_publish.l12c42'), 6), (study_value('stitch_guard_publish.l12c59'), 8))
TARGETS = (("488_soma", "TH"), ("647_soma", "NeuN"), ("DAPI_nucleus", "DAPI"))
METHODS = ("G0", "G1", "U0")
REASONS = ("AP75", "split", "merge", "count")


def materialize(source, paper):
    evidence=json.loads(source.read_text())
    if evidence["verified_choices"] != study_value('stitch_guard_publish.l20c39') or evidence["CHECK_used"] is not False:
        raise ValueError("Incomplete TRAIN-only choice evidence")
    out=paper/"07_tables/data/four_stitch_decision"
    figures=paper/"06_figures/export"
    out.mkdir(parents=True,exist_ok=True)
    mark=out/"receipt.json"
    sha=checksum(source)
    if mark.is_file():
        prior=json.loads(mark.read_text())
        if prior["source_sha256"]==sha and all((paper/f).is_file() and checksum(paper/f)==v for f,v in prior["files"].items()):
            return False
    def cell(value):
        return json.dumps(value,ensure_ascii=False,separators=(",",":")) if isinstance(value,(dict,list)) else value
    files=[]
    for name in ("choices", "candidates", "folds"):
        dest=out/(name+".csv")
        rows=[{k:cell(v) for k,v in r.items()} for r in evidence[name]]
        table(dest,rows)
        files.append(dest)
    choices={(r["animal"],r["target"]):r["winner"] for r in evidence["choices"]}
    keys=[(a,t) for a,_ in ANIMALS for t,_ in TARGETS]
    labels=[(f'{week}' + study_value('stitch_guard_publish.l41c12part1') + f'{marker}') for _,week in ANIMALS for _,marker in TARGETS]
    fractions=np.zeros((12,3))
    annotation={}
    fails=np.zeros((12,len(REASONS)),dtype=int)
    coverage=[]
    for i,(animal,target) in enumerate(keys):
        c=[r for r in evidence["candidates"] if (r["animal"],r["target"])==(animal,target)]
        for j,method in enumerate(METHODS):
            arm=[r for r in c if r["method"]==method]
            passed=sum(r["admitted"] for r in arm)
            if not arm:raise ValueError("Incomplete method grid")
            fractions[i,j]=passed/len(arm)
            annotation[i,j]=f"{passed}/{len(arm)}"
            coverage.append(dict(animal=animal,target=target,method=method,admitted=passed,candidates=len(arm),winner=choices[animal,target]==method))
        for j,reason in enumerate(REASONS):
            fails[i,j]=sum(any(r.endswith("_"+reason) for r in candidate["failed"]) for candidate in c)
    counts=out/"method-counts.csv";table(counts,coverage);files.append(counts)
    with plt.rc_context({"font.size":9,"svg.fonttype":"none"}):
        fig,axes=plt.subplots(1,2,figsize=(10.5,6.6),layout="constrained",gridspec_kw={"width_ratios":[1,1.15]})
        for ax in axes:
            ax.set_yticks(range(12))
            ax.tick_params(axis="both",length=0)
            ax.xaxis.tick_top()
            for cut in (2.5,5.5,8.5):ax.axhline(cut,color="#555",linewidth=.8)
            for side in ax.spines.values():side.set_visible(False)
        ax=axes[0];ax.imshow(fractions,aspect="auto",vmin=0,vmax=1,cmap="GnBu",interpolation="nearest")
        ax.set_yticklabels(labels);ax.set_xticks(range(3),METHODS)
        ax.set_title(study_value('stitch_guard_publish.l68c21'),pad=27)
        for (i,j),s in annotation.items():
            ax.text(j,i,s,ha="center",va="center",color="white" if fractions[i,j]>.55 else "#172829")
            if choices[keys[i]]==METHODS[j]:
                ax.add_patch(Rectangle((j-.47,i-.45),.94,.90,fill=False,linewidth=2,edgecolor="#111"))
        ax=axes[1];ax.imshow(fails,aspect="auto",vmin=0,vmax=max(1,int(fails.max())),cmap="Oranges",interpolation="nearest")
        ax.set_yticklabels([]);ax.set_xticks(range(4),["AP75",study_value('stitch_guard_publish.l74c62'),study_value('stitch_guard_publish.l74c85'),study_value('stitch_guard_publish.l74c102')])
        ax.set_title(study_value('stitch_guard_publish.l75c21'),pad=27)
        for (i,j),v in np.ndenumerate(fails):
            ax.text(j,i,str(v),ha="center",va="center",color="white" if v>.6*fails.max() else "#36271f")
        fig.suptitle(study_value('stitch_guard_publish.l78c21'),fontsize=13)
        for ext in ("svg","png"):
            dest=figures/("four_stitch_train_guards."+ext)
            tmp=dest.with_suffix(".partial")
            fig.savefig(tmp,format=ext,dpi=180);tmp.replace(dest);files.append(dest)
        plt.close(fig)
    receipt=dict(source_sha256=sha,policy_sha256=evidence["policy_sha256"],TRAIN_choices=len(choices),
                 candidates=len(evidence["candidates"]),admitted=evidence["admitted"],fold_rows=len(evidence["folds"]),
                 CHECK_used=False,files={str(f.relative_to(paper)):checksum(f) for f in files})
    temp=mark.with_suffix(".writing");temp.write_text(json.dumps(receipt,indent=2)+"\n");temp.replace(mark)
    return True


if __name__=="__main__":
    import sys
    materialize(Path(sys.argv[1]),Path(sys.argv[2]))
