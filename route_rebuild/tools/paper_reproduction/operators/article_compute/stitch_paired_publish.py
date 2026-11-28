"""Publish paired local-weight CHECK endpoints for default G0 and the frozen TRAIN selection."""
from study_inputs import study_value
import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from window_publish import table, checksum
from stitch_guard_publish import ANIMALS, TARGETS


def materialize(source, guards, paper):
    data=json.loads(source.read_text())
    if data["TRAIN_replay_sha256"]!=checksum(guards) or data["verified_fields"]!=study_value('stitch_paired_publish.l13c81') or data["method_selection_uses_CHECK"]:
        raise ValueError("Paired method report is not bound to the TRAIN decision")
    folder=paper/"07_tables/data/four_stitch_paired";folder.mkdir(exist_ok=True)
    marker=folder/"receipt.json";sig=checksum(source)
    if marker.exists():
        m=json.loads(marker.read_text())
        if m["source_sha256"]==sig and all((paper/k).is_file() and checksum(paper/k)==v for k,v in m["files"].items()):
            return False
    field_rows=[];summaries=[]
    arms=("default_G0","selected")
    for varying in data["fields"]:
        base={k:varying[k] for k in ("animal","case","scene","target","method","P10_volume_um3","P10_N_GT","XY_array_sha256")}
        base.update({k:json.dumps(v,sort_keys=True) if isinstance(v,dict) else v for k,v in varying["binding"].items()})
        base.update({"between_assemblies_"+k:v for k,v in varying["topology"].items()})
        base["source"]=varying["origin"]["kind"]
        for arm in arms:
            scores=varying[arm];truth=base["P10_N_GT"]
            field_rows.append(dict(**base,arm=arm,**scores,P10_error=scores["P10_N"]-truth,
                P10_density_error=(scores["P10_N"]-truth)*1e9/base["P10_volume_um3"]))
    for animal,week in ANIMALS:
        for target,label in TARGETS:
            result=dict(animal=animal,week=week,target=target,marker=label)
            for arm in arms:
                rows=[r for r in field_rows if (r["animal"],r["target"],r["arm"])==(animal,target,arm)]
                assert len({r["scene"] for r in rows})==len(rows)==study_value('stitch_paired_publish.l37c67') and len({r["method"] for r in rows})==1
                result["method"]=rows[0]["method"]
                v=sum(r["P10_volume_um3"] for r in rows)
                assert v>0
                result["P10_volume_um3"]=v
                values={}
                for ap in ("AP50","AP75"):
                    t,f,n=[sum(r[ap+"_"+metric] for r in rows) for metric in ("TP","FP","FN")]
                    values[ap+"_micro"]=t/(t+f+n) if t+f+n else None
                    for metric,val in zip(("TP","FP","FN"),(t,f,n)):
                        values[ap+"_"+metric]=val
                for k in ("N_GT","N_pred","count_error","absolute_count_error","split_candidates","merge_candidates","P10_N","P10_N_GT"):
                    values[k]=sum(r[k] for r in rows)
                values.update(P10_signed_error_density=sum(r["P10_error"] for r in rows)*1e9/v,
                              P10_absolute_error_density=sum(abs(r["P10_error"]) for r in rows)*1e9/v)
                result.update({arm+"_"+k:value for k,value in values.items()})
            for k in ("AP50_micro","AP75_micro","N_pred","count_error","absolute_count_error","P10_N","P10_signed_error_density","P10_absolute_error_density"):
                old=result["default_G0_"+k];new=result["selected_"+k]
                result["delta_"+k]=new-old if new is not None and old is not None else None
            summaries.append(result)
    files=[folder/"fields.csv",folder/"animals.csv"];table(files[0],field_rows);table(files[1],summaries)
    features=[("AP50_micro",study_value('stitch_paired_publish.l58c28')),("count_error",study_value('stitch_paired_publish.l58c86')),
              ("P10_absolute_error_density",study_value('stitch_paired_publish.l59c44'))]
    with plt.rc_context({"font.size":9,"svg.fonttype":"none","axes.spines.top":False,"axes.spines.right":False}):
        fig,axes=plt.subplots(3,3,figsize=(10.4,7.9),layout="constrained")
        for i,(target,label) in enumerate(TARGETS):
            for j,(key,title) in enumerate(features):
                ax=axes[i,j]
                if i==0:ax.set_title(title)
                if j==0:ax.set_ylabel(label)
                if key=="count_error":ax.axhline(0,color="#aaa",linewidth=.7)
                for k,r in enumerate(s for s in summaries if s["target"]==target):
                    y=[r["default_G0_"+key],r["selected_"+key]]
                    if None in y:continue
                    ax.plot([k-.13,k+.13],y,color="#888",linewidth=1)
                    ax.scatter(k-.13,y[0],s=25,color="#3a5364",marker="o")
                    ax.scatter(k+.13,y[1],s=28,color="#bd652f",marker="s")
                ax.set_xticks(range(4),[str(w) for _,w in ANIMALS])
                if i==2:ax.set_xlabel(study_value('stitch_paired_publish.l75c38'))
                if key=="AP50_micro":ax.set_ylim(-.02,1.02)
        fig.suptitle(study_value('stitch_paired_publish.l77c21'),fontsize=13)
        for ext in ("svg","png"):
            dest=paper/"06_figures/export"/("four_stitch_paired_CHECK."+ext)
            tmp=dest.with_suffix(".partial");fig.savefig(tmp,format=ext,dpi=180);tmp.replace(dest);files.append(dest)
        plt.close(fig)
    m=dict(source_sha256=sig,TRAIN_replay_sha256=data["TRAIN_replay_sha256"],fields=study_value('stitch_paired_publish.l82c84'),animals_targets=study_value('stitch_paired_publish.l82c103'),
           method_selection_uses_CHECK=False,origins=data["origins"],files={str(f.relative_to(paper)):checksum(f) for f in files})
    tmp=marker.with_suffix(".writing");tmp.write_text(json.dumps(m,indent=2)+"\n");tmp.replace(marker)
    return True
