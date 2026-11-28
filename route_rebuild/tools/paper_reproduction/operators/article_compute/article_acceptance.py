"""Final local readback of manuscript endpoints, source bindings, and the complete returned file set."""
from study_inputs import study_value
from collections import Counter
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import time


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(2**20),b""):
            h.update(chunk)
    return h.hexdigest()


def rows(path):
    with path.open(encoding="utf-8",newline="") as stream:
        return list(csv.DictReader(stream))


def check(value,context):
    if not value:
        raise ValueError("Article acceptance failed at "+str(context))


def close(a,b,context):
    check(math.isclose(float(a),float(b),rel_tol=2e-8,abs_tol=2e-6),context)


def cohort(paper, branch, size):
    folder=paper/"07_tables/data"/("four_registered" if (branch,size)==("LOCAL",study_value('article_acceptance.l39c80')) else f"four_domains_{branch}_{size}")
    receipt=read(folder/"receipt.json")
    check(receipt["fields"]==receipt["roster"]==size,(branch,size))
    for name,expected in receipt["files"].items():
        check(sha(folder/name)==expected,(branch,size,name))
    field_rows=rows(folder/"field-sha256.csv")
    roster={(r["animal"],r["scene"]) for r in field_rows}
    expected_counts={study_value('article_acceptance.l46c21'):159+size-study_value('article_acceptance.l46c39'),study_value('article_acceptance.l46c43'):155,study_value('article_acceptance.l46c56'):198,study_value('article_acceptance.l46c71'):170}
    check(len(roster)==size and Counter(a for a,s in roster)==expected_counts,(branch,size,"roster"))
    phys=rows(folder/"raw-fields.csv")
    sources={(r["animal"],r["scene"],r["czi"]) for r in phys}
    check(len(sources)==size,(branch,size,"CZI and field mapping"))
    n_czi=len({s[2] for s in sources});check(n_czi==(study_value('article_acceptance.l51c53') if size==study_value('article_acceptance.l51c65') else study_value('article_acceptance.l51c74')),"CZI")
    animals=rows(folder/"animal-domains.csv");vectors={}
    for r in animals:
        dims=tuple(r[k] for k in ("animal","channel","domain","donor","min_z","qc","donor_qc"))
        expected=expected_counts[r["animal"]]
        check(int(r["fields_expected"])==expected,(dims,"field denominator"))
        if not r["N"]:
            check(int(r["fields_observed"])==0 and all(r[k]=="" for k in ("V_um3","density_mm3","N40","V40_um3")),(dims,"missing domain"))
            continue
        n=int(r["N"]);v=float(r["V_um3"])
        check(n>=0 and v>=0 and 0<int(r["fields_observed"])<=expected,(dims,"observed counts"))
        if v:
            close(r["density_mm3"],n*1e9/v,(dims,"density"))
        else:
            check(n==0 and r["density_mm3"]=="",(dims,"valid empty domain"))
        if r["domain"]=="GEOMETRIC":
            close(r["N40"],n*40/22.5,(dims,"N40"));close(r["V40_um3"],v*40/22.5,(dims,"V40"))
        vectors.setdefault(dims,{})[r["zone"]]=r
    tests=0
    for dims,zones in vectors.items():
        if {"whole","inner","edge"}<=set(zones):
            for key in ("N","V_um3","N40","V40_um3"):
                close(zones["whole"][key],float(zones["inner"][key])+float(zones["edge"][key]),(dims,key))
            tests+=1
    check(tests>0,(branch,size,"inner/edge conservation"))
    return sources,dict(fields=size,CZI=n_czi,animals=expected_counts,animal_rows=len(animals),
                        zone_partitions_verified=tests,domain_sha256=sha(folder/"receipt.json"))


def main(archive,paper):
    manifest=archive/"final-return-inventory.json";catalog=read(manifest)
    returned=archive/"returned";verified=read(archive/"verified-return.json")
    check(catalog["complete"] and verified["server_complete"] and verified["current_inventory_verified"],"final server inventory")
    end=archive/"article-final-acceptance.json"
    signature=sha(manifest)
    verifier=sha(Path(__file__).resolve())
    prior=read(end) if end.is_file() else {}
    if prior.get("server_manifest_sha256")==signature and prior.get("verifier_sha256")==verifier and (paper/"07_tables/data/four_article_acceptance.json").is_file():
        check(sha(end)==sha(paper/"07_tables/data/four_article_acceptance.json"),"accepted copy");return read(end)
    total=0
    for name,record in catalog["files"].items():
        rel=Path(name)
        check(not rel.is_absolute() and ".." not in rel.parts and name==rel.as_posix(),name)
        f=returned/rel
        check(f.is_file() and f.stat().st_size==record["bytes"] and verified["files"][name]["sha256"]==record["sha256"] and sha(f)==record["sha256"],name)
        total+=record["bytes"]
    def required(name):
        check(name in catalog["files"],name)
        return read(returned/name)
    cohorts={};sets={}
    for branch in ("LOCAL","BASE"):
        for size in (study_value('article_acceptance.l102c21'),study_value('article_acceptance.l102c25')):
            tag=f"{branch}-{size}";sources,data=cohort(paper,branch,size)
            record=required("receipts/tables-"+tag+".json");check(record["state"]=="COMPLETE" and record["fields"]==size,tag)
            summary=read(paper/"07_tables/data"/("four_profile_mask_"+tag)/"receipt.json")
            check(summary["fields"]==size and summary["domain_receipt_sha256"]==data["domain_sha256"],(tag,"mask profiles"))
            sets[branch,size]=sources;cohorts[tag]=data
    check(sets["LOCAL",study_value('article_acceptance.l108c23')]==sets["BASE",study_value('article_acceptance.l108c41')] and sets["LOCAL",study_value('article_acceptance.l108c63')]==sets["BASE",study_value('article_acceptance.l108c81')],"local and common field surfaces")
    check(sets["LOCAL",study_value('article_acceptance.l109c23')]<sets["LOCAL",study_value('article_acceptance.l109c41')] and len(sets["LOCAL",study_value('article_acceptance.l109c67')]-sets["LOCAL",study_value('article_acceptance.l109c85')])==study_value('article_acceptance.l109c92'),"additional sources")
    inputs=required("inputs-ready.json");check((inputs["distinct_train_CZI"],inputs["distinct_check_CZI"],inputs["overlap"])==(study_value('article_acceptance.l110c127'),study_value('article_acceptance.l110c129'),[]),"TRAIN/CHECK separation")
    common=required("common-tail/full-readback.json")
    check(common["verified"]==len(common["commits"])==study_value('article_acceptance.l112c54') and common["original_operators_unchanged"],"2046 frozen common outputs")
    for key,item in common["commits"].items():
        for fname,kind in (("result.json","result_sha256"),("masks.npz","mask_sha256"),("logit-statistics.json","logit_statistics_sha256")):
            check(catalog["files"]["common/units/"+key+"/"+fname]["sha256"]==item[kind],(key,fname))
    recoveries={}
    for name in catalog["files"]:
        if not (name.startswith("receipts/boot-recovery-") and name.endswith(".json")):continue
        record=required(name)
        prefix="boot-recovery/"+record["boot"]+"/"
        before=required(prefix+"before.json")
        check(catalog["files"][prefix+"before.json"]["sha256"]==record["before_sha256"],"prior boot inventory")
        check(len(before["accepted"])==record["unchanged_preexisting_commits"] and
              all(common["commits"][k]==v for k,v in before["accepted"].items()),"preserved masks during VM restart")
        for slot in (1,2):
            profile=required(prefix+f"qualification-{slot}.json")
            check(profile["state"]=="COMPLETE" and profile["boot"]==before["boot"]==record["boot"]
                  and profile["evidence"]["engineering_only"],"device qualification after reboot")
            for stage in ("base","xy"):
                evidence=required(prefix+f"a10-1w-{slot}-{stage}-verified.json")
                probe=required(prefix+"execution/"+evidence["evidence_file"])
                check(probe["state"]=="PASS" and catalog["files"][prefix+"execution/"+evidence["evidence_file"]]["sha256"]==evidence["evidence_sha256"],"fresh GPU probe")
        recoveries[record["boot"]]=len(before["accepted"])
    extra=required("receipts/extra-gpu-complete.json")
    check(extra["scenes"]==study_value('article_acceptance.l135c27') and extra["units"]==study_value('article_acceptance.l135c50') and extra["state"]=="COMPLETE","additional mask branches")
    tech=required("check/report-commit.json")
    check(tech["completed"]==tech["expected"]==study_value('article_acceptance.l137c47'),"paired and transfer CHECK conditions")
    extent=required("check-extent/report.json")
    extent_rows=extent["rows"]
    check(extent["full_acquired"]==len(extent_rows)==study_value('article_acceptance.l140c53') and all(r["state"]=="FULL_ACQUIRED_COMPARISON" for r in extent_rows),"acquired extent")
    pairs=Counter((r["animal"],r["case"]) for r in extent_rows)
    check(len(pairs)==study_value('article_acceptance.l142c22') and set(pairs.values())=={3},"16 full native stacks evaluated in three channels")
    extent_table=paper/"07_tables/data/four_technical_extent_fields.csv"
    extent_proof=read(paper/"07_tables/data/four_technical_extent_verification.json")
    check(extent_proof["source_report_sha256"]==catalog["files"]["check-extent/report.json"]["sha256"]
          and extent_proof["files"][str(extent_table.relative_to(paper))]==sha(extent_table),"acquired extent on the Mac")
    indexed={(r["animal"],r["case"],r["target"]):r for r in rows(extent_table)}
    check(len(indexed)==study_value('article_acceptance.l148c24'),"unique field and channel in depth table")
    outside=Counter();stable_n=0;stable_ap=0
    for joint in extent_rows:
        field=indexed[joint["animal"],joint["case"],joint["target"]]
        voxel=joint["observed"];shared=joint["metrics_on_shared_nine"];guard=joint["P10_on_shared_nine"]
        check(int(field["full_acquired_planes"])==len(joint["full_acquired_z"]) and
              int(field["N_outside_exclusive"])==voxel["N_outside_exclusive"] and not field["accuracy_outside"],"depth geometry and annotations")
        outside[joint["target"]]+=voxel["N_outside_exclusive"]
        stable_n+=guard["nine"]["N"]==guard["extended"]["N"]
        stable_ap+=shared["nine"]["AP50"] is not None and shared["nine"]["AP50"]==shared["extended"]["AP50"]
    check(stable_n==extent_proof["full_pairs_delta_P10_zero"] and stable_ap==extent_proof["all_pairs_AP50_unchanged"],"paired depth endpoints")
    stitches=required("check-methods/train-guard-replay.json");pairs=required("check-methods/selected-local-comparison.json")
    check(stitches["verified_choices"]==study_value('article_acceptance.l160c40') and not stitches["CHECK_used"] and pairs["verified_fields"]==study_value('article_acceptance.l160c104') and not pairs["method_selection_uses_CHECK"],"stitch selection and CHECK")
    training=0;weights=0
    for branch,steps in (("B",[study_value('article_acceptance.l162c31'),study_value('article_acceptance.l162c36')]),("C",[study_value('article_acceptance.l162c49')]),("D",[study_value('article_acceptance.l162c62')])):
        for target in ("488_soma","647_soma","DAPI_nucleus"):
            dest="training/"+branch+"/"+target+"/"
            run=required(dest+"complete.json");check(run["updates"]==max(steps),dest);training+=run["updates"]
            for step in steps:
                model=required(dest+f"model-{step}.json")
                check(model["CHECK_arrays_read"]==0 and model["update"]==step and catalog["files"][dest+model["weights_file"]]["sha256"]==model["weights_sha256"],dest+str(step))
                weights+=1
    check(training==study_value('article_acceptance.l170c20') and weights==study_value('article_acceptance.l170c39'),"training dose and returned weights")
    native=required("receipts/eight-native-status.json")
    check(len(native["files"])==study_value('article_acceptance.l172c32') and all(x["state"]=="MEASURED_AND_RELEASED" for x in native["files"]),"native 8-week receipt")
    native_scenes=set()
    for x in native["files"]:
        prefix="receipts/eight-raw/"+x["sha256"]
        measurement=required(prefix+".measured.json")
        check(required(prefix+".received.json")["sha256"]==measurement["sha256"]==x["sha256"] and
              measurement["state"]=="ALL_SCENES_THREE_NATIVE_CHANNELS_VERIFIED" and len(measurement["fields"])==x["fields"],x["name"])
        for scene,pins in measurement["fields"].items():
            check(scene not in native_scenes,"duplicate 8-week field across CZI")
            native_scenes.add(scene)
            unit=study_value('article_acceptance.l182c17')+scene
            check(catalog["files"][unit+".json.gz"]["sha256"]==pins["sha256"] and
                  catalog["files"][unit+".json.receipt.json"]["sha256"]==pins["receipt_sha256"],"native 8-week field "+scene)
    check(native_scenes=={scene for animal,scene,czi in sets["BASE",study_value('article_acceptance.l185c68')] if animal==study_value('article_acceptance.l185c84')},"native 8-week CZI and field roster")
    window=read(paper/"07_tables/data/four_window_photometry/receipt.json")
    check(window["sources"]==study_value('article_acceptance.l187c29') and window["expected_channel_fields"]==window["observed_channel_fields"]==study_value('article_acceptance.l187c106'),"Z and photometry coverage")
    windows=paper/study_value('article_acceptance.l188c18')
    zproof=read(windows/"receipt.json")
    check(zproof["inputs"]["window_report"]==sha(paper/"07_tables/data/four_window_photometry/receipt.json")
          and zproof["inputs"]["cohort"]==cohorts[study_value('article_acceptance.l191c50')]["domain_sha256"]
          and zproof["table_sha256"]==sha(windows/"animals.csv")
          and zproof["figure_sha256"]==sha(paper/study_value('article_acceptance.l193c49')),"published Z-window contrasts")
    zrows=rows(windows/"animals.csv")
    for name in ("delta_mean","delta_central"):
        candidates=[r for r in zrows if r["contrast"]==name]
        check(len(candidates)==len({(r["animal"],r["channel"]) for r in candidates})==study_value('article_acceptance.l197c86')
              and sum(int(r["observed"]) for r in candidates)==study_value('article_acceptance.l198c63'),"complete Z contrast "+name)
        for r in candidates:
            check(int(r["better"])+int(r["tied"])+int(r["worse"])==int(r["observed"]),"window sign counts")
    tissue=read(paper/study_value('article_acceptance.l201c22'))
    result=dict(schema="article.four-mouse-acceptance/2",state="VERIFIED",server_manifest_sha256=signature,verifier_sha256=verifier,
                files_separately_rehashed=len(catalog["files"]),returned_bytes=total,cohorts=cohorts,local_COMMON_same_roster=True,
                cumulative_updates=training,weights_verified=weights,CHECK_conditions=tech["completed"],acquired_Z_comparisons=len(indexed),
                shared_nine_AP50_identical=stable_ap,shared_nine_P10_count_identical=stable_n,full_only_detections=dict(outside),
                BASE_channel_fields_per_expanded_branch=study_value('article_acceptance.l206c56'),unique_common_originals=study_value('article_acceptance.l206c85'),extra_local_and_base=192,
                window_contrasts=len(zrows),window_channel_fields=zproof["channel_fields"],
                accepted_units_preserved_across_VM_reboots=recoveries,
                training_choices=stitches["verified_choices"],candidate_sets=stitches["evaluated_candidates"],
                selected_method_CHECK_fields=pairs["verified_fields"],native_8_week_sources=14,native_8_week_fields=len(native_scenes),
                tissue_fields_examined=tissue["registered"],tissue_fields_with_registered_support=tissue["tissue_observed"],
                fluorescence_amplitude=window["amplitude"],anchored_repeat_pairs=window["established_transfer_pairs"],
                biological_animals=study_value('article_acceptance.l213c35'),one_animal_per_time=True,scientific_qualification=False,utc=time.time())
    for dest in (end,paper/"07_tables/data/four_article_acceptance.json"):
        tmp=dest.with_suffix(".writing");tmp.write_text(json.dumps(result,indent=2)+"\n");os.replace(tmp,dest)
    return result


if __name__=="__main__":
    import sys
    main(Path(sys.argv[1]),Path(sys.argv[2]))
