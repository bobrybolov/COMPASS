"""Paired-field sensitivity of TH-to-other-NeuN and NeuN-to-NeuN distances (S18)."""
from study_inputs import study_value
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from matplotlib import rc_context

from figure_style_a import AXIS, C2_INK, GUIDE, INK, LABEL, Plate, plt

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data/four_nearest_neighbors"
FIG = ROOT / "06_figures/style_a/S18_nearest_shared_fields"
TH = "TH_NeuN_other"
NEU = "NeuN_NeuN"
WEEKS = (1,4,6,8)


def checked(name, receipt):
    path = DATA/name
    if hashlib.sha256(path.read_bytes()).hexdigest()!=receipt["files"][name]:
        raise ValueError(f"Source differs from checked result: {name}")
    return pd.read_csv(path,float_precision="round_trip")


def estimate():
    receipt=json.loads((DATA/"receipt.json").read_bytes())
    distances=checked("distances.csv.gz",receipt)
    windows=checked("windows.csv",receipt)
    reference=checked("animal.csv",receipt).set_index(["week","relation","qc"])
    eligible=distances[(distances.qc=="UNION_4") & distances.relation.isin((TH,NEU))].copy()
    if eligible.duplicated(["field","relation","anchor_id"]).any():
        raise ValueError("Duplicate focal soma")
    measured=eligible.dropna(subset=["distance_um"])
    keys=["week","czi","field"]
    fields=measured.groupby(keys+["relation"]).distance_um.median().unstack()
    common=fields.dropna(subset=[TH,NEU]).copy()
    common["difference_um"]=common[TH]-common[NEU]
    usable=eligible.merge(common["difference_um"].reset_index()[keys],on=keys,validate="many_to_one")
    med=usable.groupby(["week","relation"]).distance_um.median()
    counts=usable.groupby(["week","relation"]).distance_um.agg(["count","size"])
    by_czi=common.groupby(["week","czi"]).agg(shared_fields=("difference_um","size"),mean_paired_field_difference_um=("difference_um","mean"))
    rows=[]
    for week in WEEKS:
        cohort=windows[windows.week==week]
        ss=common.loc[week]
        sections=by_czi.loc[week]
        cx=sections.mean_paired_field_difference_um
        if len(cx)<2:
            raise ValueError(f"Fewer than two CZI: {week}")
        pooled=measured.loc[measured.week==week]
        for rel in (TH,NEU):
            m=pooled.loc[pooled.relation==rel,"distance_um"]
            ref=reference.loc[week,rel,"UNION_4"]
            if len(m)!=int(ref.n_with_neighbor) or not np.isclose(m.median(),ref.median_um,rtol=0,atol=1e-12):
                raise ValueError(f"Unrestricted reference mismatch: {week}/{rel}")
        if counts.loc[week,TH]['count']<len(ss) or counts.loc[week,NEU]['count']<len(ss):
            raise ValueError("Each common field must contribute to both estimates")
        leave_out=[cx.drop(index=c).mean() for c in cx.index]
        # Independently regroup the constituent field medians with their analytical weights.
        weighted=ss.difference_um / ss.groupby(level="czi").difference_um.transform("size") / len(cx)
        if not np.isclose(weighted.sum(),cx.mean(),rtol=0,atol=1e-12):
            raise ValueError("CZI weighting differs from direct mean of cluster means")
        rows.append(dict(week=week,animal=cohort.animal.iloc[0],total_fields=len(cohort),total_czi=cohort.czi.nunique(),
                         th_fields_with_distance=fields.loc[week,TH].count(),neun_fields_with_distance=fields.loc[week,NEU].count(),
                         shared_fields=len(ss),shared_czi=len(cx),th_anchors=counts.loc[week,TH]["size"],
                         th_with_distance=counts.loc[week,TH]["count"],neun_anchors=counts.loc[week,NEU]["size"],
                         neun_with_distance=counts.loc[week,NEU]["count"],
                         pooled_all_fields_difference_um=reference.loc[week,TH,"UNION_4"].median_um-reference.loc[week,NEU,"UNION_4"].median_um,
                         shared_th_median_um=med.loc[week,TH],shared_neun_median_um=med.loc[week,NEU],
                         shared_pooled_difference_um=med.loc[week,TH]-med.loc[week,NEU],
                         mean_paired_field_difference_equal_czi_um=cx.mean(),
                         leave_one_czi_min_difference_um=min(leave_out),
                         leave_one_czi_max_difference_um=max(leave_out)))
    result=pd.DataFrame(rows)
    if len(result)!=study_value('current.nearest_shared_fields.l77c20') or result.total_fields.sum()!=study_value('current.nearest_shared_fields.l77c52'):
        raise ValueError("Incomplete cohort")
    return result


def draw(data):
    p=Plate()
    height=119
    p.fig.set_size_inches(180/25.4,height/25.4)
    p.ax.set_ylim(height,0)
    p.text(3,5,study_value('current.nearest_shared_fields.l87c15'),bold=True)
    p.line(3,9,177,9,color=GUIDE)
    p.panel(3,15,"a",study_value('current.nearest_shared_fields.l89c21'))
    p.panel(91,15,"b",study_value('current.nearest_shared_fields.l90c22'))
    p.mark(24,23,"o","white")
    p.text(27,23,"NeuN → NeuN")
    p.mark(55,23,"s",C2_INK,edge=C2_INK)
    p.text(58,23,study_value('current.nearest_shared_fields.l94c17'))
    p.mark(99,23,"o","white")
    p.text(102,23,study_value('current.nearest_shared_fields.l96c18'))
    p.mark(129,23,"D",C2_INK,edge=C2_INK)
    p.text(132,23,study_value('current.nearest_shared_fields.l98c18'))
    scale_a=lambda v:22+61*(v-15)/2.5
    scale_b=lambda v:99+74*(v+1)/3
    for tick in [15,15.5,16,16.5,17,17.5]:
        x=scale_a(tick);p.line(x,29,x,60,color=GUIDE,width=.48)
        p.text(x,65,f"{tick:g}".replace(".",","),align="center",color=LABEL)
    for tick in [-1,-.5,0,.5,1,1.5,2]:
        x=scale_b(tick);p.line(x,29,x,60,color=AXIS if not tick else GUIDE,width=.7 if not tick else .48,style="--" if not tick else "-")
        p.text(x,65,f"{tick:g}".replace(".",",").replace("-","−"),align="center",color=LABEL)
    p.line(22,61,83,61,color=AXIS,width=.65)
    p.line(99,61,173,61,color=AXIS,width=.65)
    for j,r in enumerate(data.itertuples()):
        y=32+8*j
        p.text(3,y,(f'{r.week}' + study_value('current.nearest_shared_fields.l111c19part1')))
        left,right=scale_a(r.shared_neun_median_um),scale_a(r.shared_th_median_um)
        p.line(left,y,right,y,color=AXIS)
        p.mark(left,y,"o","white")
        p.mark(right,y,"s",C2_INK,edge=C2_INK)
        p.mark(scale_b(r.shared_pooled_difference_um),y-1.5,"o","white")
        low,high=scale_b(r.leave_one_czi_min_difference_um),scale_b(r.leave_one_czi_max_difference_um)
        p.line(low,y+1.4,high,y+1.4,color=C2_INK,width=1)
        p.mark(scale_b(r.mean_paired_field_difference_equal_czi_um),y+1.4,"D",C2_INK,edge=C2_INK)
    p.line(3,72,177,72,color=GUIDE)
    p.text(3,77,study_value('current.nearest_shared_fields.l121c16'),bold=True)
    coverage="     ".join((f'{r.week}' + study_value('current.nearest_shared_fields.l122c26part1') + f'{r.shared_fields}' + '/' + f'{r.total_fields}') for r in data.itertuples())
    p.text(3,83,coverage)
    p.text(3,91,study_value('current.nearest_shared_fields.l124c16'))
    p.text(3,98,study_value('current.nearest_shared_fields.l125c16'))
    p.text(3,105,study_value('current.nearest_shared_fields.l126c17'))
    p.text(3,112,study_value('current.nearest_shared_fields.l127c17'),color=LABEL)
    return p.fig


def main():
    estimates=estimate()
    path=DATA/"shared_fields.csv"
    estimates.to_csv(path,index=False,float_format="%.17g")
    with rc_context({"svg.fonttype":"none","svg.hashsalt":"COMPASS-nearest-shared-S18"}):
        fig=draw(estimates)
        fig.savefig(FIG.with_suffix(".svg"),metadata={"Date":None})
        fig.savefig(FIG.with_suffix(".png"),dpi=300,facecolor="white")
        plt.close(fig)


if __name__=="__main__":
    main()
