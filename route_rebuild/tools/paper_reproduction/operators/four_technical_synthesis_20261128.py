"""Summarize archived CHECK outcomes, preserving field and animal denominators."""
from study_inputs import study_value
import argparse
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap, Normalize
from matplotlib.patches import Rectangle
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TABLES = ROOT / "07_tables/data"
CHECK = TABLES / "four_technical_server_20261127_v2/check"
OUTPUT = TABLES / "four_technical_synthesis_20261128"
FIGURE = ROOT / "06_figures/export/four_technical_synthesis_20261128.svg"
RETURNED = Path(study_value('four_technical_synthesis_20261128.l21c16'))
WEEKS = {study_value('four_technical_synthesis_20261128.l22c9'): 1, study_value('four_technical_synthesis_20261128.l22c22'): 4, study_value('four_technical_synthesis_20261128.l22c35'): 6, study_value('four_technical_synthesis_20261128.l22c50'): 8}
MARKERS = {"488_soma": "TH", "647_soma": "NeuN", "DAPI_nucleus": "DAPI"}


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write(name, rows):
    with (OUTPUT / name).open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def read_volumes(fields, returned):
    objects, coverage = [], []
    for r in fields:
        if r["input"] != "W" or r["model"] not in ("BASE", "LOCAL_" + r["animal"]):
            continue
        path = returned / "check/units" / r["unit_key"] / "result.json"
        raw = path.read_bytes()
        unit = json.loads(raw)
        assert unit["key"] == r["unit_key"]
        assert all(r[k] == unit["logical"][k] for k in ("animal", "case", "target", "model", "input"))
        metric = unit["metric_3d"]
        topo = metric["topology"]
        edges = {(e["GT_id"], e["prediction_id"]): e for e in topo["edges"]}
        voxel = float(np.prod(metric["spacing_zyx_um"]))
        branch = "BASE" if r["model"] == "BASE" else "LOCAL"
        prefix = {"week": WEEKS[r["animal"]], "marker": MARKERS[r["target"]], "field": r["case"], "branch": branch}
        matches = metric["metrics"]["AP50"]["matches"]
        assert len(matches) == int(r["3D_AP50_TP"])
        for match in matches:
            e = edges[match["GT_id"], match["prediction_id"]]
            g, p, i = e["GT_voxels"], e["prediction_voxels"], e["intersection_voxels"]
            assert abs(match["IoU"] - i / (g + p - i)) < 1e-10
            objects.append(dict(prefix, gt_id=match["GT_id"], prediction_id=match["prediction_id"],
                                IoU=match["IoU"], GT_um3=g*voxel, prediction_um3=p*voxel,
                                delta_um3=(p-g)*voxel, relative_error_pct=100*(p-g)/g))
        support = metric["support_voxels"]
        coverage.append(dict(prefix, N_GT=metric["N_GT"], N_pred=metric["N_pred"], N_matched=len(matches),
                             valid_volume_um3=support*voxel,
                             GT_union_um3=round(support*(1-topo["GT_background_fraction"]))*voxel,
                             pred_union_um3=round(support*(1-topo["prediction_background_fraction"]))*voxel,
                             N_split_GT=topo["N_split_GT"], N_merge_pred=topo["N_merge_pred"],
                             key=unit["key"], result_sha256=hashlib.sha256(raw).hexdigest()))
    assert len(coverage) == study_value('four_technical_synthesis_20261128.l70c28')
    return objects, coverage


def summarize(fields, objects, coverage):
    summary = [r for r in read(CHECK / "metric_summary.csv") if r["space"]=="3D" and r["IoU_threshold"]=="0.5"]
    by_arm = {(r["animal"],r["target"],r["model"],r["input"]):r for r in summary}
    assert len(fields)==study_value('four_technical_synthesis_20261128.l77c24') and len({r["unit_key"] for r in fields})==study_value('four_technical_synthesis_20261128.l77c70') and len(by_arm)==study_value('four_technical_synthesis_20261128.l77c91')
    stitch = {(r["animal"],r["target"]):r for r in read(TABLES/"four_stitch_paired/animals.csv")}
    observations = defaultdict(list)
    for r in objects:
        observations[r["week"],r["marker"],r["branch"]].append(r["relative_error_pct"])
    error_by_gt = defaultdict(dict)
    for obj in objects:
        key = obj["week"], obj["marker"], obj["branch"]
        error_by_gt[key][obj["field"], obj["gt_id"]] = abs(obj["relative_error_pct"])
    output = []
    for animal,week in WEEKS.items():
        for target,marker in MARKERS.items():
            def arm(model, image="W"):
                return by_arm[animal,target,model,image]
            def ap(model, image="W"):
                return float(arm(model,image)["AP_micro_full"])
            own = "LOCAL_"+animal
            selected=stitch[animal,target]
            row={"week":week,"marker":marker,"base_ap":ap("BASE"),"local_ap":ap(own),
                 "delta_local_base":ap(own)-ap("BASE"),"delta_W_RAW_local":ap(own)-ap(own,"RAW"),
                 "delta_W_RAW_base":ap("BASE")-ap("BASE","RAW"),
                 "selected_method":selected["method"],"delta_stitch":float(selected["delta_AP50_micro"]),
                 "delta_selected_count_abs":int(selected["delta_absolute_count_error"]),
                 "delta_selected_P10_count":int(selected["delta_P10_N"])}
            assert abs(float(selected["default_G0_AP50_micro"])-ap(own))<1e-10
            for branch,model in (("BASE","BASE"),("LOCAL",own)):
                a = arm(model)
                ff=[r for r in coverage if (r["week"],r["marker"],r["branch"])==(week,marker,branch)]
                pred_v=sum(r["pred_union_um3"] for r in ff)
                gt_v=sum(r["GT_union_um3"] for r in ff)
                obs=np.array(observations[week,marker,branch])
                assert len(ff)==study_value('four_technical_synthesis_20261128.l108c32') and sum(r["N_matched"] for r in ff)==len(obs)==int(a["TP_full"])
                row.update({branch+"_"+name: int(a[col]) for name,col in [
                    ("N_GT","N_GT_available"),("N_pred","N_pred_available"),("N_matched","TP_full"),
                    ("count_abs","count_absolute_error_sum"),("count_signed","count_signed_error_sum"),
                    ("P10_count_abs","P10_absolute_count_error_sum"),("P10_N_GT","P10_N_GT_available"),
                    ("P10_N_pred","P10_N_pred_available")]})
                row.update({branch+"_median_abs_volume_error_pct":float(np.median(abs(obs))),
                            branch+"_median_volume_error_pct":float(np.median(obs)),
                            branch+"_pred_minus_GT_union_pct":100*(pred_v-gt_v)/gt_v,
                            branch+"_P10_density_abs":float(a["P10_absolute_density_error_available_mm3"])})
            base_errors = error_by_gt[week,marker,"BASE"]
            local_errors = error_by_gt[week,marker,"LOCAL"]
            common_ids = sorted(base_errors.keys() & local_errors.keys())
            row["N_GT_matched_in_both"] = len(common_ids)
            row["BASE_common_median_abs_volume_error_pct"] = float(np.median([base_errors[k] for k in common_ids]))
            row["LOCAL_common_median_abs_volume_error_pct"] = float(np.median([local_errors[k] for k in common_ids]))
            for donor,donor_week in WEEKS.items():
                row["transfer_from_"+str(donor_week)+"_minus_own"]=ap("LOCAL_"+donor)-ap(own)
            row.update(delta_four_pair_base=ap("B3600")-ap("A"),delta_four_pair_continue=ap("C")-ap("D"),
                       delta_double_dose=ap("B7200")-ap("B3600"))
            output.append(row)
    return output


def plot(rows):
    plt.rcParams.update({"font.family":"DejaVu Sans","svg.fonttype":"none","svg.hashsalt":"four-article-tech"})
    fig=plt.figure(figsize=(14.8,8.2))
    gs=fig.add_gridspec(1,4,width_ratios=[4,4,4,3],left=.08,right=.985,bottom=.17,top=.77,wspace=.15)
    cmap=LinearSegmentedColormap.from_list("delta",["#a65635","#efded3","#fbfaf6","#d4e9e4","#438a7c"])
    def panel(ix,title,labels,values,delta,limit):
        ax=fig.add_subplot(gs[0,ix])
        x=np.array(values)
        palette = cmap if delta else plt.get_cmap("Blues")
        scale = Normalize(-limit if delta else 0, limit, clip=True)
        for i, row in enumerate(x):
            for j, value in enumerate(row):
                face = "#f0efea" if np.isnan(value) else palette(scale(value))
                ax.add_patch(Rectangle((j-.5,i-.5),1,1,facecolor=face,edgecolor="none"))
        ax.set(xlim=(-.5,len(labels)-.5), ylim=(len(x)-.5,-.5))
        ax.set_title(title,loc="left",pad=36,fontsize=12.2,fontweight="bold",color="#173435")
        ax.set_xticks(range(len(labels)),labels,fontsize=9);ax.xaxis.tick_top()
        if ix==0: ax.set_yticks(range(12),[f"{r['week']}   {r['marker']}" for r in rows],fontsize=9.4)
        else: ax.set_yticks([])
        ax.tick_params(length=0,pad=6)
        for i,row in enumerate(x):
            for j,num in enumerate(row):
                if np.isnan(num): val="·"
                elif delta: val=f"{num:+.2f}" if abs(num)>=.005 else "≈0"
                else: val=f"{num:.0f}"
                ax.text(j,i,val.replace(".",","),ha="center",va="center",fontsize=9.2,
                        color="white" if not delta and num>limit*.64 else "#192d35")
        for y in [2.5,5.5,8.5]:ax.axhline(y,color="white",lw=2.6)
        for sp in ax.spines.values():sp.set_visible(False)
    panel(0,study_value('four_technical_synthesis_20261128.l161c12'),[study_value('four_technical_synthesis_20261128.l161c46'),"W²",study_value('four_technical_synthesis_20261128.l161c63')],[[r[k] for k in ("delta_local_base","delta_W_RAW_local","delta_stitch")] for r in rows],True,.3)
    panel(1,study_value('four_technical_synthesis_20261128.l162c12'),[study_value('four_technical_synthesis_20261128.l162c35'),study_value('four_technical_synthesis_20261128.l162c56'),study_value('four_technical_synthesis_20261128.l162c76'),study_value('four_technical_synthesis_20261128.l162c99')],
          [[100*r["BASE_count_abs"]/r["BASE_N_GT"],100*r["LOCAL_count_abs"]/r["LOCAL_N_GT"],
            r["BASE_median_abs_volume_error_pct"],r["LOCAL_median_abs_volume_error_pct"]] for r in rows],False,100)
    panel(2,study_value('four_technical_synthesis_20261128.l165c12'),[study_value('four_technical_synthesis_20261128.l165c42'),study_value('four_technical_synthesis_20261128.l165c54'),study_value('four_technical_synthesis_20261128.l165c66'),study_value('four_technical_synthesis_20261128.l165c78')],
          [[np.nan if w==r["week"] else r["transfer_from_"+str(w)+"_minus_own"] for w in WEEKS.values()] for r in rows],True,.3)
    panel(3,study_value('four_technical_synthesis_20261128.l167c12'),["4/2⁴","4/2⁵","×2⁶"],[[r[k] for k in ("delta_four_pair_base","delta_four_pair_continue","delta_double_dose")] for r in rows],True,.3)
    fig.text(.035,.953,study_value('four_technical_synthesis_20261128.l168c23'),fontsize=20,fontweight="bold",color="#163838")
    fig.text(.035,.902,study_value('four_technical_synthesis_20261128.l169c23'),fontsize=11,color="#35474d")
    fig.text(.035,.104,study_value('four_technical_synthesis_20261128.l170c23'),fontsize=10)
    fig.text(.035,.072,study_value('four_technical_synthesis_20261128.l171c23'),fontsize=10)
    fig.text(.035,.040,study_value('four_technical_synthesis_20261128.l172c23'),fontsize=10)
    fig.savefig(FIGURE,metadata={"Date":None},facecolor="white");plt.close(fig)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--returned",type=Path,default=RETURNED)
    args=parser.parse_args()
    fields=read(CHECK/"fields.csv")
    objects,coverage=read_volumes(fields,args.returned)
    rows=summarize(fields,objects,coverage)
    OUTPUT.mkdir(parents=True,exist_ok=True)
    write("animal-marker.csv",rows)
    write("matched-volumes.csv",objects)
    write("field-volume-coverage.csv",coverage)
    plot(rows)


if __name__=="__main__":
    main()
