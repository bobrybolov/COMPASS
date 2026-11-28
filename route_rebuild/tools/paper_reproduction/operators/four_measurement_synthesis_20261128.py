"""Summarize physical measurements per mouse from the signed field ledgers."""
from study_inputs import study_value
import csv
import gzip
import hashlib
import json
from argparse import ArgumentParser
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TABLES = ROOT / "07_tables/data"
OUT = TABLES / "four_measurement_synthesis_20261128"
WEEK = {study_value('four_measurement_synthesis_20261128.l15c8'): 1, study_value('four_measurement_synthesis_20261128.l15c21'): 4, study_value('four_measurement_synthesis_20261128.l15c34'): 6, study_value('four_measurement_synthesis_20261128.l15c49'): 8}
MARKER = {"488_soma": "TH", "647_soma": "NeuN", "DAPI_nucleus": "DAPI"}
FEATURES = ("volume_um3", "sphericity", "axis_ratio_L1_L2")
PROJECTS = {"LOCAL": "biology", "BASE": "common/biology"}


def table(path):
    with path.open() as stream:
        return list(csv.DictReader(stream))


def save(name, rows):
    OUT.mkdir(exist_ok=True)
    with (OUT / name).open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def collect(returned):
    summaries = []
    for branch, dirname in PROJECTS.items():
        ledger = TABLES / f"four_domains_{branch}_714"
        receipt = json.loads((ledger / "receipt.json").read_bytes())
        for file in ("animal-domains.csv", "field-sha256.csv"):
            assert hashlib.sha256((ledger/file).read_bytes()).hexdigest() == receipt["files"][file]
        fields = table(ledger/"field-sha256.csv")
        assert len({(r["animal"],r["scene"]) for r in fields}) == len(fields) == study_value('four_measurement_synthesis_20261128.l42c81')
        counts = Counter()
        values = defaultdict(list)
        for row in fields:
            animal = row["animal"]
            key = Path(animal) / (row["scene"]+".json.gz")
            path = returned / dirname / key
            if not path.exists():
                path = returned / "extra-biology" / branch / key
            data = path.read_bytes()
            assert hashlib.sha256(data).hexdigest() == row["sha256"]
            field = json.loads(gzip.decompress(data))
            assert (field["animal"],field["scene"]) == (animal,row["scene"])
            for target, channel in field["channels"].items():
                for obj in channel["objects"]:
                    if not obj["core"]:
                        continue
                    z = len(obj["z"])
                    flags = obj["rules"]
                    if z < 3 or any(flags[k] == "TRUE" for k in ("GEOMETRY_FRAGMENTED","LOW_CONTRAST","LOW_MARGIN")):
                        continue
                    c = MARKER[target]
                    counts[animal,c] += 1
                    if not (obj["complete"] and obj["inner"]):
                        continue
                    group = str(z) if z<=study_value('four_measurement_synthesis_20261128.l67c41') else "5+"
                    for feature in FEATURES:
                        x = obj[feature]
                        if x is not None and np.isfinite(x):
                            for axial in (group, "all"):
                                values[animal,c,axial,feature].append((field["source_sha256"],x))
        density_rows = [r for r in table(ledger / "animal-domains.csv")
                        if (r["domain"],r["zone"],r["qc"],r["min_z"])==("GEOMETRIC","whole","UNION_4","3")]
        assert len(density_rows) == study_value('four_measurement_synthesis_20261128.l75c36')
        for r in density_rows:
            assert counts[r["animal"],r["channel"]] == int(r["N"])
        for (animal,c,group,feature), records in sorted(values.items()):
            by_czi = defaultdict(list)
            for czi,x in records:
                by_czi[czi].append(x)
            arr = np.asarray([x for _,x in records])
            lo, med, hi = np.percentile(arr,[25,50,75])
            leave_out = [np.median([x for czi,x in records if czi!=excluded]) for excluded in by_czi] if len(by_czi)>1 else []
            summaries.append(dict(branch=branch,week=WEEK[animal],channel=c,zone="inner_complete",qc="UNION_4",
                                  z=group,feature=feature,N=len(arr),CZI=len(by_czi),q25=lo,median=med,q75=hi,
                                  leave_one_czi_min=min(leave_out,default=None),leave_one_czi_max=max(leave_out,default=None)))
    save("physical-shape.csv",summaries)


def draw():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    plt.rcParams.update({"font.family":"DejaVu Sans","svg.fonttype":"none","svg.hashsalt":"four-measurements-20261128","font.size":9})
    colors = ("#784783","#0d6374","#b95023","#516e35")
    markers = ("o","s","D","^")
    fig, axs = plt.subplots(2,2,figsize=(11.6,7.1),layout="constrained")
    weeks = (1,4,6,8)
    shape = table(OUT/"physical-shape.csv")
    def scatter(ax, labels, vals):
        for i, label in enumerate(labels):
            y = [vals[w,label] for w in weeks]
            ax.hlines(np.median(y),i-.33,i+.33,color="#24363d",linewidth=1.3,zorder=2)
            for j, v in enumerate(y):
                ax.scatter(i+(j-1.5)*.13,v,c=colors[j],marker=markers[j],s=47,zorder=3,edgecolor="white",linewidth=.65)
        ax.set_xticks(range(len(labels)),labels)
        ax.set_xlim(-.6,len(labels)-.4)
        ax.grid(axis="y",color="#e0e7e7")
        ax.spines[["top","right"]].set_visible(False)
        ax.tick_params(length=0)
    local = table(TABLES/study_value('four_measurement_synthesis_20261128.l113c25'))
    d={(int(r["week"]),r["channel"]):float(r["density_mm3"])/1000 for r in local
       if (r["domain"],r["zone"],r["qc"],r["min_z"])==("GEOMETRIC","whole","UNION_4","3")}
    ax=axs[0,0];scatter(ax,("TH","NeuN","DAPI"),d);ax.set(ylabel=study_value('four_measurement_synthesis_20261128.l116c65'),ylim=(0,108));ax.set_title(study_value('four_measurement_synthesis_20261128.l116c132'),loc="left",fontweight="bold")
    for ax,feature,title,unit,lim in ((axs[0,1],"volume_um3",study_value('four_measurement_synthesis_20261128.l117c61'),study_value('four_measurement_synthesis_20261128.l117c94'),(0,None)),
                                   (axs[1,0],"sphericity",study_value('four_measurement_synthesis_20261128.l118c58'),study_value('four_measurement_synthesis_20261128.l118c88'),(0.4,0.95))):
        v={(int(r["week"]),r["channel"]):float(r["median"]) for r in shape if (r["branch"],r["z"],r["feature"])==("LOCAL","3",feature)}
        scatter(ax,("TH","NeuN","DAPI"),v); ax.set(ylabel=unit,ylim=lim); ax.set_title(title+study_value('four_measurement_synthesis_20261128.l120c93'),loc="left",fontweight="bold")
    cc=table(TABLES/study_value('four_measurement_synthesis_20261128.l121c20'))
    labels={"volume_um3":study_value('four_measurement_synthesis_20261128.l122c25'),"axis_ratio_L1_L2":study_value('four_measurement_synthesis_20261128.l122c70')}
    v={(int(r["week"]),labels[r["feature"]]):100*float(r["concordance"]) for r in cc if r["marker"]=="DAPI" and r["zone"]=="whole"}
    ax=axs[1,1];scatter(ax,list(labels.values()),v);ax.axhline(50,color="#657984",ls=":",linewidth=1)
    ax.set(ylabel=study_value('four_measurement_synthesis_20261128.l125c18'),ylim=(20,73));ax.set_title(study_value('four_measurement_synthesis_20261128.l125c96'),loc="left",fontweight="bold")
    fig.suptitle(study_value('four_measurement_synthesis_20261128.l126c17'),fontweight="bold",fontsize=17)
    fig.legend(handles=[Line2D([],[],marker=m,color=c,ls="",label=(f'{w}' + study_value('four_measurement_synthesis_20261128.l127c66part1'))) for w,m,c in zip(weeks,markers,colors)]
                       +[Line2D([],[],color="#24363d",label=study_value('four_measurement_synthesis_20261128.l128c60'))],ncol=5,frameon=False,loc="lower center",bbox_to_anchor=(.5,-.062))
    fig.savefig(ROOT/"06_figures/export/four_measurement_synthesis_20261128.svg",bbox_inches="tight",metadata={"Date":None})
    plt.close(fig)

    # Fixed BASE components are shared across the four mouse-specific summaries.
    components=table(TABLES/"four_dominance_20261128/animal_components.csv")
    fig, axs = plt.subplots(1,2,figsize=(11.4,4.8),layout="constrained",
                            gridspec_kw={"width_ratios":(1.5,1)})
    for ax,marker,features,names in (
        (axs[0],"NeuN","MORPHOLOGY_PLUS_RELATIVE_PERCENTILE",
         {"0":study_value('four_measurement_synthesis_20261128.l138c14'),"1":study_value('four_measurement_synthesis_20261128.l138c54'),"2":study_value('four_measurement_synthesis_20261128.l138c94')}),
        (axs[1],"DAPI","MORPHOLOGY",{"2":study_value('four_measurement_synthesis_20261128.l139c41')})):
        selected=[r for r in components if (r["branch"],r["marker"],r["features"]) ==
                  ("BASE",marker,features) and r["component"] in names]
        vals={(int(r["week"]),names[r["component"]]):float(r["percent_eligible"]) for r in selected}
        scatter(ax,list(names.values()),vals)
        ax.set(ylim=(0,68),ylabel=study_value('four_measurement_synthesis_20261128.l144c34'))
        ax.set_title(study_value('four_measurement_synthesis_20261128.l145c21') if marker=="NeuN" else study_value('four_measurement_synthesis_20261128.l145c110'),
                     loc="left",fontweight="bold")
    fig.suptitle(study_value('four_measurement_synthesis_20261128.l147c17'),fontsize=16,fontweight="bold")
    fig.legend(handles=[Line2D([],[],marker=m,color=c,ls="",label=(f'{w}' + study_value('four_measurement_synthesis_20261128.l148c66part1'))) for w,m,c in zip(weeks,markers,colors)]
                       +[Line2D([],[],color="#24363d",label=study_value('four_measurement_synthesis_20261128.l149c60'))],ncol=5,frameon=False,loc="lower center",bbox_to_anchor=(.5,-.09))
    fig.savefig(ROOT/"06_figures/export/four_shared_profiles_20261128.svg",bbox_inches="tight",metadata={"Date":None})
    plt.close(fig)


if __name__ == "__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--returned",type=Path,default=Path(study_value('four_measurement_synthesis_20261128.l156c60')))
    args=parser.parse_args()
    collect(args.returned)
    draw()
