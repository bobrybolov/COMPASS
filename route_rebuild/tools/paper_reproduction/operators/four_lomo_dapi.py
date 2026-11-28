"""Animal-held-out BASE DAPI morphology using the archived COMPASS fitting operator."""
from study_inputs import study_value
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
from statistics import median
import sys

from four_neun_z_ablation import check_model, digest, require, sha

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = Path(study_value('four_lomo_dapi.l16c15'))
COMPASS = Path(study_value('four_lomo_dapi.l17c15'))
OUT = ROOT/"07_tables/data/four_lomo_dapi"
TARGET = "DAPI_nucleus"
WEEKS = {study_value('four_lomo_dapi.l20c9'): 1, study_value('four_lomo_dapi.l20c22'): 4, study_value('four_lomo_dapi.l20c35'): 6, study_value('four_lomo_dapi.l20c50'): 8}
AXES = ("axis_ratio_L1_L2", "axis_ratio_L2_L3")
FEATURES = ("volume_um3", *AXES, "bbox_extent", "acquired_Z")
RULES = ("GEOMETRY_FRAGMENTED", "LOW_AXIAL_SUPPORT", "LOW_CONTRAST", "LOW_MARGIN")


def read_sources(archive, engine):
    profiles = archive/study_value('four_lomo_dapi.l27c23')
    card_name = TARGET+"-MORPHOLOGY.json"
    paths = [profiles/name for name in (card_name, "field-split.json", "assignments.csv.gz")]
    receipt = json.loads((profiles/"receipt.json").read_bytes())
    inputs = {str(p.relative_to(archive)):sha(p) for p in paths}
    require(all(inputs[str(p.relative_to(archive))] == receipt["artifacts"][p.name] for p in paths),
            "Changed frozen file")
    inputs[str((profiles/"receipt.json").relative_to(archive))] = sha(profiles/"receipt.json")
    card, split = (json.loads(p.read_bytes()) for p in paths[:2])
    require(sha(Path(engine.__file__)) == card["implementation"] == receipt["common_source"], "Wrong engine")
    require({name:version(name) for name in card["result"]["fitted_with"]} == card["result"]["fitted_with"],
            "Runtime differs from the reference")
    with gzip.open(paths[2], "rt") as f:
        source = {r["key"]:r for r in csv.DictReader(f) if r["target"] == TARGET and r["space"] == "MORPHOLOGY"}
    refs = {(g["animal"],g["mode"]):set(g["reference"]) for g in split["groups"] if g["target"]==TARGET}
    ref_czi = set.union(*refs.values())
    check_czi = set(split["excludes_check_CZI"])
    require(not ref_czi & check_czi and len(check_czi)==study_value('four_lomo_dapi.l44c56'), "CHECK overlaps the reference")
    seen, field_ids, rows = set(), set(), []
    for rec in receipt["field_files"]:
        animal, field = rec["animal"], rec["scene"]
        fn = Path(animal)/(field+".json.gz")
        files = [p/fn for p in (archive/"common/biology", archive/"extra-biology/BASE") if (p/fn).is_file()]
        require(len(files)==1 and sha(files[0])==rec["sha256"], "Measurement checksum differs")
        require(field not in field_ids, "Duplicate input field")
        field_ids.add(field)
        with gzip.open(files[0],"rt") as f:
            d=json.load(f)
        channel=d["channels"][TARGET]
        require(d["animal"]==animal and d["scene"]==field and channel["method"]=="G0" and channel["mode"]=="BASE",
                "Wrong field or segmentation branch")
        czi=d["source_sha256"]
        for o in channel["objects"]:
            if not o["core"]:
                continue
            key=o["key"]
            r=source[key]
            require(key not in seen and (r["animal"],r["field"],r["czi"])==(animal,field,czi),"Object identity differs")
            seen.add(key)
            vals={k:o[k] for k in FEATURES[:-1]}
            vals["acquired_Z"]=len(set(o["z"]))
            require(vals["acquired_Z"]==len(o["z"]), "Repeated acquired Z")
            flags=dict(o["rules"], LOW_AXIAL_SUPPORT="TRUE" if vals["acquired_Z"]<3 else "FALSE")
            strict=not any(flags.get(k)=="TRUE" for k in RULES)
            eligible = o["complete"] and engine.ready(vals,card["definitions"])
            require((eligible,strict,o["inner"]) == tuple(r[k]=="True" for k in ("eligible","strict","inner")),
                    "Archived exclusion/geometry mismatch")
            reference = czi in refs.get((animal,r["mode"]),set()) and r["extra"]=="False"
            require(reference==(r["reference_source"]=="True"), "Reference split mismatch")
            if eligible and strict and o["inner"]:
                rows.append(dict(key=key,field_key=field,animal=animal,czi=czi,mode=r["mode"],reference=reference,
                                 heldout_noncheck=czi not in (ref_czi|check_czi),check=czi in check_czi,values=vals,
                                 pooled=int(r["component"]) if r["component"] else None,
                                 pooled_reason=r["reason"] or None))
    require(seen==set(source) and len(field_ids)==study_value('four_lomo_dapi.l81c50'), "Missing input objects or fields")
    require(all(len({r["animal"] for r in rr})==1 for rr in groups(rows,"czi").values()),
            "CZI shared between animals")
    return rows,card,inputs,receipt


def groups(rows, key):
    parts=defaultdict(list)
    for r in rows:
        parts[r[key]].append(r)
    return parts


def training(rows, mice, cap=None):
    buckets=groups([r for r in rows if r["reference"] and r["animal"] in mice],"animal")
    require(set(buckets)==set(mice), "No reference for a training mouse")
    n=min(len(rr) for rr in buckets.values())
    if cap is not None:
        n=min(cap,n)
    return [r for a,rr in sorted(buckets.items()) for r in sorted(rr,key=lambda r:digest([study_value('four_lomo_dapi.l100c90'),r["key"]]))[:n]]


def component_summary(rows, k):
    parts=groups(rows,"component")
    counts=Counter(r["component"] for r in rows if r["component"] is not None)
    out=[]
    for c in range(k):
        rr=parts[c]
        counts_row=dict(component=c,n=len(rr),rank=1+sum(v>len(rr) for v in counts.values()) if rr else None,
                        fields=len({r["field_key"] for r in rr}),czi=len({r["czi"] for r in rr}),
                        mice=len({r["animal"] for r in rr}),z3=sum(r["values"]["acquired_Z"]==3 for r in rr))
        out.append(dict(counts_row,**{f:median([r["values"][f] for r in rr]) if rr else None for f in FEATURES}))
    return out


def profile_roles(centers):
    leads=[r for r in centers if r["rank"]==1]
    lead=leads[0]["component"] if len(leads)==1 else None
    z3=[r for r in centers if r["acquired_Z"]==3]
    if len([r for r in centers if r["n"]])<2:
        return lead,None,"NO_DISTINCT_COMPONENT"
    if not z3:
        return lead,None,"NO_THREE_PLANE_COMPONENT"
    if len(z3)==1:
        return lead,z3[0]["component"],"SINGLE_3Z_COMPONENT"
    matches=[r["component"] for r in z3 if all(r[k]==min(s[k] for s in z3) for k in AXES)]
    if len(matches)!=1:
        return lead,None,"AMBIGUOUS_AXIS_MINIMA"
    return lead,matches[0],"DISTINCT_3Z_COMPACT"


def fold(engine,train,test,week,variant):
    result=engine.fit(train,engine.MORPH)
    require(result["state"]=="FITTED", "Unsupported reference")
    k=result["model"]["components"]
    train_ids={r["key"] for r in train}
    require(len(train_ids)==len(train) and len(groups(train,"animal"))==3 and
            len({len(rr) for rr in groups(train,"animal").values()})==1 and not any(r["check"] for r in train),
            "Unbalanced/leaking training reference")
    require(not train_ids & {r["key"] for r in test} and not set(groups(train,"czi")) & set(groups(test,"czi"))
            and not set(groups(train,"animal")) & set(groups(test,"animal")), "Held-out animal leakage")
    fitted=engine.assign(result["model"],train)
    cf=component_summary(fitted,k)
    leader,phys,status=profile_roles(cf)
    predicted=engine.assign(result["model"],test)
    info=dict(week=week,variant=variant)
    spec=dict(**info,training_keys=sorted(train_ids),train_mice=sorted(groups(train,"animal")),
              training_czis=sorted(groups(train,"czi")),components=k,train_leader=leader,physical_component=phys,
              physical_status=status,model=result)
    component_rows=[dict(**info,domain="training",eligible=len(train),**r) for r in cf]
    summ=[]
    for domain,sample in (("all",predicted),("heldout_noncheck",[r for r in predicted if r["heldout_noncheck"]])):
        cs=component_summary(sample,k)
        component_rows.extend(dict(**info,domain=domain,eligible=len(sample),**r) for r in cs)
        sublead=[r["component"] for r in cs if r["rank"]==1]
        base=dict(**info,domain=domain,components=k,train_n=len(train),train_per_mouse=len(train)//3,
                  train_leader=leader,train_leader_n=cf[leader]["n"] if leader is not None else None,
                  train_assigned=sum(r["n"] for r in cf),test_leader_n=cs[leader]["n"] if leader is not None else None,
                  test_leader_rank=cs[leader]["rank"] if leader is not None else None,
                  test_top_components="|".join(map(str,sublead)),eligible=len(sample),
                  assigned=sum(r["n"] for r in cs),outside_range=sum(r["reason"]=="OUTSIDE_TRAIN_RANGE" for r in sample),
                  low_posterior=sum(r["reason"]=="POSTERIOR_BELOW_FROZEN_THRESHOLD" for r in sample),
                  fields=len(groups(sample,"field_key")),czi=len(groups(sample,"czi")),
                  physical_status=status,physical_component=phys,pooled_c2=sum(r["pooled"]==2 for r in sample))
        require(base["eligible"]==base["assigned"]+base["outside_range"]+base["low_posterior"], "Count conservation")
        for role,role_id in [("leader",leader),("physical",phys)]:
            for setname,centers in [("train",cf),("test",cs)]:
                for name in ("n","rank",*FEATURES):
                    base[f"{setname}_{role}_{name}"]=centers[role_id][name] if role_id is not None else None
        base["physical_n"]=base["test_physical_n"]
        base["physical_pooled_c2_overlap"]=sum(r["pooled"]==2 and r["component"]==phys for r in sample) if phys is not None else None
        base["leader_pooled_c2_overlap"]=sum(r["pooled"]==2 and r["component"]==leader for r in sample) if leader is not None else None
        summ.append(base)
    object_rows=[]
    for sample,rr in [("train",fitted),("test",predicted)]:
        for r in rr:
            object_rows.append(dict(**info,sample=sample,key=r["key"],animal=r["animal"],field=r["field_key"],czi=r["czi"],
                mode=r["mode"],heldout_noncheck=int(r["heldout_noncheck"]),check=int(r["check"]),pooled=r["pooled"],
                component=r["component"],reason=r["reason"],confidence=r["confidence"],**r["values"]))
    return spec,summ,component_rows,object_rows


def save_table(out,name,rr):
    with (out/name).open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rr[0]),lineterminator="\n")
        w.writeheader()
        w.writerows(rr)


def main(args):
    sys.path.insert(0,str(args.compass))
    from czi_route import experiment_cluster_model as engine
    rows,card,inputs,receipt=read_sources(args.archive,engine)
    pooled_train=training(rows,WEEKS)
    require(sorted(r["key"] for r in pooled_train)==card["fit"], "Pooled training keys diverge")
    base=engine.fit(pooled_train,engine.MORPH)
    baseline=check_model(card["result"],base)
    rerun=engine.assign(base["model"],rows)
    require(all(r["component"]==r["pooled"] and r["reason"]==r["pooled_reason"] for r in rerun), "Pooled assignments diverge")
    baseline.update(primary_assignments_and_reasons=len(rerun))
    dose=len(pooled_train)//4
    require(len(pooled_train)==study_value('four_lomo_dapi.l202c31')*dose and len(groups(rows,"animal"))==study_value('four_lomo_dapi.l202c70'),"Missing mouse")
    args.out.mkdir(exist_ok=True,parents=True)
    summaries=[]; comps=[]; objects=[]; models=[]
    for mouse,w in WEEKS.items():
        mice=set(WEEKS)-{mouse}
        train=training(rows,mice)
        tests=[r for r in rows if r["animal"]==mouse]
        designs=[("primary",train)]
        if len(train)>3*dose:
            designs.append(("fixed_dose",training(rows,mice,cap=dose)))
        for variant,fit in designs:
            model,result,cr,ob=fold(engine,fit,tests,w,variant)
            summaries.extend(result);comps.extend(cr);objects.extend(ob);models.append(model)
    paths=["folds.csv","components.csv","assignments.csv","models.json"]
    for name,data in zip(paths[:3],(summaries,comps,objects)):
        save_table(args.out,name,data)
    (args.out/"models.json").write_text(json.dumps(models,indent=2,sort_keys=True,allow_nan=False)+"\n")
    manifest=dict(version="DAPI-LOMO-1",archive=str(args.archive),model=study_value('four_lomo_dapi.l219c72'),
       inputs=inputs,engine=sha(Path(engine.__file__)),runtime=card["result"]["fitted_with"],
       operator=sha(Path(__file__)),baseline_comparison_utility=sha(Path(__file__).with_name("four_neun_z_ablation.py")),
       field_measurement_hashes_digest=digest(receipt["field_files"]),primary_total=len(rows),baseline=baseline,
       fit="Exclude the entire test animal. Frozen per-mouse/per-mode reference CZI, excluding extra fields and CHECK. Complete, strict inner anchors. Equal per-mouse minimum of three references; deterministic seed-42 key order.",
       test="All eligible complete, strict P10 DAPI anchors. Separate target-only sensitivity excludes all original reference and CHECK CZI.",
       roles="Training leader: largest confident component count on the balanced fit reference. Exploratory physical analog: uniquely smallest median L1/L2 and L2/L3 among >=2 components with median acquired_Z=3; one such component recorded separately as broad-only. All computed without opening target assignments.",
       comparison="Full-data pooled C2 overlap on identical target objects is supplementary agreement, not an independent biological reference.",
       sensitivity=f"Fixed {dose} nuclei/donor, calculated when training depth differs from primary.",
       outputs={name:sha(args.out/name) for name in paths})
    (args.out/"receipt.json").write_text(json.dumps(manifest,indent=2,sort_keys=True)+"\n")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive",type=Path,default=ARCHIVE)
    parser.add_argument("--compass",type=Path,default=COMPASS)
    parser.add_argument("--out",type=Path,default=OUT)
    main(parser.parse_args())
