"""Hold one mouse out of NeuN profile fitting and evaluate two fluorescence references."""
from study_inputs import study_value
import argparse
import csv
import gzip
import json
import sys
from collections import Counter, defaultdict
from importlib.metadata import version
from pathlib import Path
from statistics import median, mean

import numpy as np

from four_neun_z_ablation import (
    ARCHIVE, DEFAULT_COMPASS, FROZEN, MARKER, ROOT, SPACE, TARGET, WEEKS,
    digest, read_csv, read_json, require, sha,
)

OUTPUT = ROOT/"07_tables/data/four_lomo_neun"
SHAPES = ("volume_um3","axis_ratio_L1_L2","axis_ratio_L2_L3","bbox_extent","acquired_Z")


def write_rows(name, data):
    with (OUTPUT/name).open("w",newline="") as f:
        writer = csv.DictWriter(f, list(data[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(data)


def midrank(reference, x):
    left, right = np.searchsorted(reference,x,"left"), np.searchsorted(reference,x,"right")
    return float((left + right) * 50 / len(reference))


def load_sources(archive, cm):
    manifest = read_json(FROZEN/"receipt.json")
    card = read_json(FROZEN/(TARGET+"-"+SPACE+".json"))
    needed = ["field-split.json","assignments.csv.gz","rank-reference.json",TARGET+"-"+SPACE+".json"]
    for name in needed:
        require(sha(FROZEN/name) == manifest["artifacts"][name], "Broken link for "+name)
    require(sha(Path(cm.__file__))==card["implementation"]==manifest["common_source"],"Archive operator mismatch")
    require(all(version(p)==v for p,v in card["result"]["fitted_with"].items()),"Package version mismatch")
    split = read_json(FROZEN/"field-split.json")
    check = set(split["excludes_check_CZI"])
    groups = [r for r in split["groups"] if r["target"]==TARGET]
    ref_by_mode = {(g["animal"],g["mode"]):set(g["reference"]) for g in groups}
    ref_by_mouse = {a:set().union(*(rs for (b,_),rs in ref_by_mode.items() if b==a)) for a in WEEKS}
    all_ref = set().union(*ref_by_mouse.values())
    require(not check & all_ref, "CHECK contaminated reference")
    rank_meta = {(r["animal"],r["mode"]):r for r in read_json(FROZEN/"rank-reference.json")["groups"] if r["target"]==TARGET}
    archived = {r["key"]:r for r in read_csv(FROZEN/"assignments.csv.gz") if r["target"]==TARGET and r["space"]==SPACE}
    rows = []
    calibration = defaultdict(list)
    image_fields = []
    keys = set()
    owner = {}
    for rec in manifest["field_files"]:
        animal,field = rec["animal"],rec["scene"]
        rel = Path(animal)/(field+".json.gz")
        inputs = [p/rel for p in [archive/"common/biology",archive/"extra-biology/BASE"] if (p/rel).is_file()]
        require(len(inputs)==1 and sha(inputs[0])==rec["sha256"], "Input field hash: "+field)
        with gzip.open(inputs[0],"rt") as f:
            d=json.load(f)
        czi=d["source_sha256"]
        require(owner.setdefault(czi,animal)==animal,"Source belongs to more than one mouse")
        holdout = czi not in all_ref|check
        image_fields.append(dict(animal=animal,field=field,czi=czi,heldout=holdout))
        require((d["animal"],d["scene"],d["channels"][TARGET]["method"])==(animal,field,"G0"),"Input identity")
        for o in d["channels"][TARGET]["objects"]:
            if not o["core"]:
                continue
            key=o["key"]; s=archived[key]; mode=s["mode"]
            require(key not in keys and (s["animal"],s["field"],s["czi"])==(animal,field,czi),"Anchor identity")
            keys.add(key)
            ref=(czi in ref_by_mode.get((animal,mode),set()) and s["extra"]!="True")
            require(ref==(s["reference_source"]=="True"),"Reference differs")
            q=o["q_net"] if o["background"]["state"]=="OBSERVED" and o["digital_endpoint_fraction"]==0 else None
            strict=s["strict"]=="True"
            if ref and o["complete"] and strict and q is not None:
                calibration[animal,mode].append((key,field,czi,q))
            vals={k:o[k] for k in SHAPES[:-1]}
            vals["acquired_Z"]=len(o["z"])
            if not (o["complete"] and strict and o["inner"] and cm.ready(vals,cm.definitions(cm.MORPH))):
                continue
            rows.append(dict(animal=animal,field_key=field,czi=czi,key=key,mode=mode,values=vals,raw=q,
                             ref=ref,eval=holdout,archived_rank=float(s["rank"]) if s["rank"] else None,
                             pooled=s["component"]))
    require(keys==archived.keys() and len(image_fields)==study_value('four_lomo_neun.l88c57'),"Missing source masks/fields")
    ranks = {}
    for key,ref in rank_meta.items():
        values=calibration[key]
        require(digest(sorted(v[0] for v in values))==ref["object_keys_sha256"],"Reference population mismatch")
        nf=len({r[1] for r in values})
        qualified=len(values)>=study_value('four_lomo_neun.l94c31') and nf>=3
        require((len(values),nf,qualified)==(ref["n"],ref["fields"],ref["qualified"]),"Rank reference support mismatch")
        if qualified:
            arr=np.asarray(sorted(v[3] for v in values))
            require(np.array_equal(arr,np.asarray(ref["values"])),"Archived reference quantiles mismatch")
            ranks[key]=arr
    for r in rows:
        pop=ranks.get((r["animal"],r["mode"]))
        rank=midrank(pop,r["raw"]) if r["raw"] is not None and pop is not None else None
        require(rank==r["archived_rank"],"Local calibration differs from archive")
    return manifest, card, rows, image_fields, calibration, ranks, ref_by_mouse, check


def rank_row(r, rank):
    return dict(r,values={**r["values"],MARKER:rank})


def describe(a):
    return {k:median(r["values"][k] for r in a) if a else None for k in (*SHAPES,MARKER)}


def new_counts(test):
    return dict(fields=len({r["field_key"] for r in test}),czi=len({r["czi"] for r in test}), n=len(test))


def tag_components(centers):
    volumes=[p["volume_um3"] for p in centers.values() if p["volume_um3"] is not None]
    maximum=max(volumes,default=None)
    tags={}
    for k,r in centers.items():
        z,rank=r["acquired_Z"],r[MARKER]
        if z==3 and rank!=study_value('four_lomo_neun.l125c26'):
            tags[k]="shallow_dim" if rank<study_value('four_lomo_neun.l126c42') else "shallow_bright"
        elif z is not None and z>3 and r["volume_um3"]==maximum and len(centers)>1:
            tags[k]="deep_large"
        else:
            tags[k]="other"
    return tags


def paired_summary(week, comparison):
    def accepted(item, route):
        return item[route+"_component"] is not None

    assigned=[o for o in comparison if accepted(o,"strict") and accepted(o,"local")]
    neither=[o for o in comparison if not accepted(o,"strict") and not accepted(o,"local")]
    strict_only=sum(accepted(o,"strict") and not accepted(o,"local") for o in comparison)
    local_only=sum(accepted(o,"local") and not accepted(o,"strict") for o in comparison)
    require(len(neither)+len(assigned)+strict_only+local_only==len(comparison),"Inconsistent paired denominators")
    return dict(week=week,n_both_eligible=len(comparison),both_assigned_same=sum(o["strict_component"]==o["local_component"] for o in assigned),
                both_assigned_different=sum(o["strict_component"]!=o["local_component"] for o in assigned),strict_only=strict_only,local_only=local_only,
                both_unassigned=len(neither),both_unassigned_same_reason=sum(o["strict_reason"]==o["local_reason"] for o in neither),
                median_local_minus_external_rank=median(o["local_rank"]-o["strict_rank"] for o in comparison) if comparison else None)


def compare_fit_size(cm, fit, assigned_by_path, n_small):
    """Only the three remaining animals train this fold, identical validation somas and ranks."""
    donors={r["animal"] for r in fit}
    ordered=sorted(donors)
    small=[]
    for a in ordered:
        small.extend([r for r in fit if r["animal"]==a][:n_small])
    require(len(small)==len(donors)*n_small and all(r["animal"]!=study_value('four_lomo_neun.l156c65') for r in small),"Changed donors in size sensitivity")
    result=cm.fit(small,cm.JOINT)
    model=result["model"]; require(model is not None,"Fixed-size sensitivity fit failed")
    training=cm.assign(model,small)
    k=model["components"]
    centers={i:describe([r for r in training if r["component"]==i]) for i in range(k)}
    tags=tag_components(centers)
    summaries=[]
    test_by_path={domain:cm.assign(model,rr) for domain,rr in assigned_by_path.items()}
    for domain,rr in dict(train=training,**test_by_path).items():
        for i in range(k):
            selected=[r for r in rr if r["component"]==i]
            summaries.append(dict(week=4,domain=domain,train_per_mouse=n_small,k=k,component=i,profile=tags[i],
                            eligible=len(rr),assigned=sum(r["component"] is not None for r in rr),**new_counts(selected),**describe(selected)))
    return summaries,dict(result=result,keys=sorted(r["key"] for r in small),train_mice=ordered)


def run(args):
    sys.path.insert(0,str(args.compass))
    from czi_route import experiment_cluster_model as cm
    cm.SIGNAL=(MARKER,"percentile_0_100","identity",1.)
    manifest,card,rows,fields,cal,ranks,ref_by_mouse,check=load_sources(args.archive,cm)
    train_by_mouse={a:sorted([r for r in rows if r["animal"]==a and r["ref"] and r["archived_rank"] is not None],
                              key=lambda r:digest([42,r["key"]])) for a in WEEKS}
    n0=min(map(len,train_by_mouse.values()))
    require(sorted(r["key"] for a in WEEKS for r in train_by_mouse[a][:n0])==card["fit"],"Original fitted sample mismatch")
    summaries=[]; components=[]; test_objects=[]; support=[]; models={}; model_selections=[]; paired=[]; fixed_size=[]
    for held,week in WEEKS.items():
        trains=sorted(set(WEEKS)-{held})
        n=min(len(train_by_mouse[a]) for a in trains)
        fit=[rank_row(r,r["archived_rank"]) for a in trains for r in train_by_mouse[a][:n]]
        test=[r for r in rows if r["animal"]==held and r["eval"]]
        require({r["animal"] for r in fit}==set(trains) and len(fit)==3*n and
                not ({r["czi"] for r in fit} & ({r["czi"] for r in test}|ref_by_mouse[held]|check)), "Mouse or CZI leakage")
        result=cm.fit(fit,cm.JOINT)
        require(result["state"]=="FITTED" and result["fitted_with"]==card["result"]["fitted_with"],"Could not fit in archived runtime")
        model=result["model"]
        for candidate in result["candidates"]:
            model_selections.append(dict(week=week,k=candidate["components"],bic=candidate["bic"],
                                         reason=candidate["reason"],selected=int(candidate["components"]==model["components"])))
        models[held]=dict(train_mice=trains,keys=sorted(r["key"] for r in fit),result=result)
        trainer=cm.assign(model,fit)
        centers={}
        for k in range(model["components"]):
            selected=[r for r in trainer if r["component"]==k]
            centers[k]=describe(selected)
        tags=tag_components(centers)
        info=dict(week=week,animal=held,train_per_mouse=n,train_fields=len({r["field_key"] for r in fit}),
                  train_czi=len({r["czi"] for r in fit}),components=model["components"])
        eval_fields=[r for r in fields if r["animal"]==held and r["heldout"]]
        donors_by_mode={m:sorted(a for a in trains if (a,m) in ranks) for m in {r["mode"] for r in test}}
        modes_in_fit={r["mode"] for r in fit}
        require(all((m in modes_in_fit) == bool(donors) for m,donors in donors_by_mode.items()),"Train ranks vs models: mode coverage differs.")
        own_ref=[r for (a,m),rr in cal.items() if a==held and (a,m) in ranks for r in rr]
        used_modes={r["mode"] for r in test if r["raw"] is not None and (held,r["mode"]) in ranks}
        used_cal=[r for (a,m),rr in cal.items() if a==held and m in used_modes for r in rr]
        require(not ({r[2] for r in own_ref} & {r["czi"] for r in test}),"Calibration overlaps evaluation")
        records={}
        assigned_by_path={}
        for route in ["strict","local"]:
            candidates=[]
            for r in test:
                m=r["mode"];q=r["raw"];donors=donors_by_mode[m]
                rank=None;reason=None
                if q is None:
                    reason="RAW_OR_BACKGROUND_OR_SATURATION"
                elif route=="strict" and donors:
                    rank=mean(midrank(ranks[a,m],q) for a in donors)
                elif route=="local" and (held,m) in ranks:
                    rank=midrank(ranks[held,m],q)
                else:
                    reason="NO_QUALIFIED_EXACT_MODE_DONOR" if route=="strict" else "NO_QUALIFIED_LOCAL_REFERENCE"
                if rank is not None:
                    candidates.append(rank_row(r,rank))
                obj=records.setdefault(r["key"],dict(week=week,animal=held,key=r["key"],field=r["field_key"],czi=r["czi"],
                         mode=m,measurable=int(q is not None),q_net_adu=q,donors="|".join(donors),
                         local_reference=int((held,m) in ranks),pooled_component=r["pooled"],**r["values"]))
                obj.update({route+"_rank":rank,route+"_component":None,route+"_profile":None,
                            route+"_reason":reason,route+"_confidence":None})
            apply=cm.assign(model,candidates)
            assigned_by_path[route]=apply
            for r in apply:
                k=r["component"]
                records[r["key"]].update({route+"_component":k,route+"_profile":tags[k] if k is not None else None,
                     route+"_reason":r["reason"],route+"_confidence":r["confidence"]})
        meta={**info,"evaluation_fields":len(eval_fields),"evaluation_czi":len({r["czi"] for r in eval_fields}),
              "morphology":len(test),"morph_fields":len({r["field_key"] for r in test}),"morph_czi":len({r["czi"] for r in test}),
              "measurable":sum(r["raw"] is not None for r in test),"local_ref_all_fields":len({r[1] for r in own_ref}),
              "local_ref_all_czi":len({r[2] for r in own_ref}),"local_ref_used_n":len(used_cal),
              "local_ref_used_fields":len({r[1] for r in used_cal}),"local_ref_used_czi":len({r[2] for r in used_cal})}
        out=list(records.values())
        for route,apply in assigned_by_path.items():
            meta[route+"_eligible"]=len(apply)
            meta[route+"_assigned"]=sum(r["component"] is not None for r in apply)
            meta[route+"_range"]=sum(r["reason"]=="OUTSIDE_TRAIN_RANGE" for r in apply)
            meta[route+"_posterior"]=sum(r["reason"]=="POSTERIOR_BELOW_FROZEN_THRESHOLD" for r in apply)
            require(sum(meta[route+s] for s in ["_assigned","_range","_posterior"])==len(apply),"Censored counts")
        meta["both_eligible"]=sum(r["strict_rank"] is not None and r["local_rank"] is not None for r in out)
        for group,shared in [("local_shared",True),("local_new",False)]:
            sample=[r for r in out if bool(r["donors"])==shared and r["local_rank"] is not None]
            meta[group+"_eligible"]=len(sample)
            meta[group+"_assigned"]=sum(r["local_component"] is not None for r in sample)
        paired.append(paired_summary(week,[o for o in out if o["strict_rank"] is not None and o["local_rank"] is not None]))
        if n>n0:
            small_result,small_model=compare_fit_size(cm,fit,assigned_by_path,n0)
            fixed_size.extend(small_result)
            models[held+"_sensitivity_160"]=small_model
        summaries.append(meta)
        for m in sorted({r["mode"] for r in test}):
            donors=donors_by_mode[m]
            at=[r for r in out if r["mode"]==m]
            local_cal=cal[held,m]
            support.append(dict(week=week,mode=m,donor_weeks="|".join(str(WEEKS[a]) for a in donors),
                      donor_n=sum(len(ranks[a,m]) for a in donors),donor_fields=len({x[1] for a in donors for x in cal[a,m]}),
                      donor_czi=len({x[2] for a in donors for x in cal[a,m]}),local_calibration_n=len(local_cal),
                      local_calibration_fields=len({x[1] for x in local_cal}),local_calibration_czi=len({x[2] for x in local_cal}),
                      local_reference_qualified=int((held,m) in ranks),eval_n=len(at),eval_fields=len({r["field"] for r in at}),
                      eval_czi=len({r["czi"] for r in at}),raw=sum(r["measurable"] for r in at),
                      strict_eligible=sum(r["strict_rank"] is not None for r in at),local_eligible=sum(r["local_rank"] is not None for r in at),
                      strict_assigned=sum(r["strict_component"] is not None for r in at),local_assigned=sum(r["local_component"] is not None for r in at)))
        labels=Counter(tags[k] for k in centers)
        for domain,rr in dict(train=trainer,strict=assigned_by_path["strict"],local=assigned_by_path["local"],
                              local_shared=[r for r in assigned_by_path["local"] if donors_by_mode[r["mode"]]],
                              local_new=[r for r in assigned_by_path["local"] if not donors_by_mode[r["mode"]]]).items():
            for k in centers:
                picked=[r for r in rr if r["component"]==k]
                components.append(dict(week=week,domain=domain,component=k,profile=tags[k],train_components_with_profile=labels[tags[k]],
                               n_eligible=len(rr),n_assigned=sum(r["component"] is not None for r in rr),mice=len({r["animal"] for r in picked}),
                               **new_counts(picked),**describe(picked)))
        test_objects.extend(out)
    OUTPUT.mkdir(parents=True,exist_ok=True)
    output_rows=dict(animal=summaries,components=components,objects=test_objects,mode_support=support,model_selection=model_selections,paired=paired,fixed_size_sensitivity=fixed_size)
    for name,rr in output_rows.items():
        write_rows(name+".csv",rr)
    (OUTPUT/"models.json").write_text(json.dumps(models,sort_keys=True,allow_nan=False)+"\n")
    names=[name+".csv" for name in output_rows]+["models.json"]
    ref={"archive":str(args.archive),"branch":study_value('four_lomo_neun.l292c46'),"operator_sha256":sha(Path(__file__)),
         "common_engine":card["implementation"],"runtime":card["result"]["fitted_with"],
         "frozen_receipt_sha256":sha(FROZEN/"receipt.json"),"archive_cards_and_tables":manifest["artifacts"],"field_files_digest":digest(manifest["field_files"]),
         "object_unit":"NeuN soma, complete, strict, P10, core, five valid 3D morphology features",
         "source_binding":study_value('four_lomo_neun.l296c26'),
         "reference":"Rebuilt signed rank groups from complete strict core objects (inner or edge); >=50 unsaturated objects with q_net on >=3 fields of the same mouse/mode. Exact reference key digests and all values verified.",
         "train":"Each retained mouse uses its own qualified mode ECDF. Equal sample sizes within fold, seed 42; sort by digest([42,key]). Evaluate only nonreference nonCHECK CZI of the excluded animal. Reference CZI never intersects test CZI. Each fold fits all transformation + model parameters anew.",
         "strict":"Held-out RAW (q_net) mapped using only qualified ECDF(s) from trained mice in the exact archived acquisition mode, averaged with equal mouse weights. No tissue bridging, no confirmed across-mouse ADU calibration.",
         "local":"Holdout ranks are recalibrated from disjoint own-mouse frozen reference CZI. No held-out objects/observations used in fitting PCA/GMM. Split out shared vs new modes.",
         "train_only_physical_descriptor":"Shallow dim/bright: train median of 3 acquired planes with train median rank <50 / >50. Deep large: train median >3 planes and largest train median volume among >=2 components. Other components retained; multiple matches kept distinct.",
         "outputs":{name:sha(OUTPUT/name) for name in names}}
    (OUTPUT/"receipt.json").write_text(json.dumps(ref,indent=2,ensure_ascii=False)+"\n")
    for s in summaries:
        print(s["week"],s,flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive",type=Path,default=ARCHIVE)
    parser.add_argument("--compass",type=Path,default=DEFAULT_COMPASS)
    run(parser.parse_args())
