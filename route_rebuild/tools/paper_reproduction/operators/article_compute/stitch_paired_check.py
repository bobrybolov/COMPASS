"""Compare default G0 and the previously selected method on each identical local CHECK XY stack."""
from study_inputs import study_value
from collections import Counter
from pathlib import Path
import tempfile
import hashlib
import sys

import numpy as np
import tifffile
from czi_route import learning_check_metrics as metrics
from czi_route import xy_volume_graph as graph, xy_volume_input as xv, xy_volume_runtime as runtime
from czi_route import xy_volume_useg as useg
from czi_route.core import atomic_json, file_hash
from czi_route.transfer_metrics import matching
from check_run import common_p10
from common_run import boundary
from intake import read, checked
from extra_gpu import USEG


def archived(row, case, profile_file_sha, weights, xy):
    folder=Path(row["label"]["path"]).parent
    unit=folder/"unit.json"
    if not unit.is_file():
        return None
    meta=read(unit)
    if (meta.get("scene_id")!=case["scene"] or meta.get("files",{}).get("profile.json")!=profile_file_sha
            or meta["grid"]["source_z"]!=case["source_z"] or "input/input.json" not in meta["files"]):
        return None
    commit=unit.with_name("commit.json")
    if not commit.is_file() or read(commit).get("sha256")!=file_hash(unit):
        return None
    inp=checked(folder/"input/input.json",meta["files"]["input/input.json"])
    source=read(inp)
    if (source["provenance"]["weights_sha256"]!=weights or source["scene_id"]!=case["scene"]
            or source["target"]!=row["target"] or source["grid"]["spacing_zyx_um"]!=case["spacing"]):
        return None
    labels=checked(inp.parent/"labels.ome.tif",source["files"]["labels.ome.tif"])
    if not np.array_equal(tifffile.imread(labels),xy):
        return None
    core=checked(folder/"labels_core.ome.tif",meta["files"]["labels_core.ome.tif"])
    return tifffile.imread(core),dict(kind="ARCHIVE_VERIFIED_IDENTICAL_XY",unit_sha256=file_hash(unit),
        xy_file_sha256=file_hash(labels),selected_core_sha256=file_hash(core))


def assemble(run, xy, case, profile, folder):
    tick=lambda:boundary(run)
    idx=[case["source_z"].index(z) for z in case["core_z"]]
    grid=xv.grid(list(xy.shape),case["source_z"],case["spacing"],idx)
    method=profile["method"]
    facts=runtime.runtime(method,USEG)
    p=profile["parameters"]
    if method=="U0":
        useg.verify_environment(USEG)
        with tempfile.TemporaryDirectory(dir=folder) as scratch:
            result,state=useg.execute(xy,profile,Path(scratch),USEG,tick)
        assert state["state"]=="COMPLETE"
    else:
        nodes,indices=graph.components(xy,grid)
        edges=graph.candidates(nodes,indices,p,tick)
        if method=="G0":
            solution=graph.pairwise(nodes,edges,p,tick)
        elif method=="G1":
            solution=graph.global_links(nodes,edges,p,tick)
        else:
            raise ValueError("Unsupported selected method "+method)
        assert solution["state"]=="COMPLETE",solution["state"]
        result,_=graph.assign(nodes,indices,edges,solution)
        assert np.array_equal(result>0,xy>0)
    return result[idx],dict(kind="ASSEMBLED_FROZEN_PROFILE_FROM_SAME_XY",runtime=facts)


def changes(before, after):
    src,ix=np.unique(before,return_inverse=True)
    dst,jx=np.unique(after,return_inverse=True)
    assert src[0]==dst[0]==0
    both=np.bincount(ix.ravel()*len(dst)+jx.ravel(),minlength=len(src)*len(dst)).reshape(len(src),len(dst))
    a=both.sum(axis=1)[1:,None]; b=both.sum(axis=0)[None,1:]; intersection=both[1:,1:]
    iou=intersection/(a+b-intersection)
    matched=matching(iou,.5) if intersection.size else []
    substantial=intersection>=.2*np.minimum(a,b)
    return dict(before=len(src)-1,after=len(dst)-1,matched_iou50=len(matched),
        unchanged_voxel_sets=sum(int(iou[i,j]==1) for i,j in matched),
        split_candidates=int((substantial.sum(1)>1).sum()),merge_candidates=int((substantial.sum(0)>1).sum()),
        removed_foreground_voxels=int(both[1:,0].sum()),added_foreground_voxels=int(both[0,1:].sum()))


def concise(score, n, volume):
    result={k:score[k] for k in ("N_GT","N_pred","count_error","absolute_count_error","split_candidates","merge_candidates")}
    for y in ("AP50","AP75"):
        result[y]=score[y]
        for key in ("TP","FP","FN"):
            result[y+"_"+key]=score["metrics"][y][key]
    result.update(P10_N=n,P10_density_mm3=n*1e9/volume)
    return result


def execute(run):
    plan=read(run/"check/plan.json")
    cases=read(run/"check/inputs.json")
    assert plan["inputs_id"]==cases["id"] and not cases["CHECK_used_for_selection"]
    guard=read(checked(run/"common-profile-verified.json",cases["guard_sha256"]))
    rows={(r["animal"],r["scene"],r["target"]):r for r in read(run/"catalog/catalog.json")}
    freeze=read(run/"check-methods/report.json")
    profiles={(r["animal"],r["target"]):r for r in freeze["choices"]}
    winners=read(run/"check-methods/train-guard-replay.json")
    assert winners["verified_choices"]==study_value('stitch_paired_check.l107c40') and not winners["CHECK_used"]
    local={}
    for receipt in (run/"check/units").glob("*/result.json"):
        unit=read(receipt);logical=unit["logical"]
        if logical["input"]=="W" and logical["model"]=="LOCAL_"+logical["animal"]:
            key=logical["case"],logical["target"]
            assert key not in local;local[key]=(unit,receipt)
    assert len(local)==study_value('stitch_paired_check.l114c23')
    folder=run/"check-methods/paired-units";folder.mkdir(exist_ok=True)
    out=[]
    source_sha=file_hash(Path(__file__))
    for case in cases["cases"]:
        for target in ("488_soma","647_soma","DAPI_nucleus"):
            boundary(run)
            selected=profiles[case["animal"],target]
            original,marker=local[case["case"],target]
            key=original["key"]
            f=folder/(key+".json")
            profile=read(checked(Path(selected["profile_file"]),selected["profile_file_sha256"]))
            assert (original["input"]["CZI_SHA256"]==case["CZI_SHA256"] and original["scene_id"]==case["scene"]
                    and selected["method"]==profile["method"] and profile["calibration"]["CHECK_used"] is False
                    and profile["calibration"]["target"]==target and profile["calibration"]["spacing_zyx_um"]==case["spacing"])
            bind=dict(baseline_source=file_hash(marker),mask_sha256=original["masks_sha256"],weights=original["input"]["weights_sha256"],
                      GT_SHA256=case["GT_source_sha256"],arrays=case["arrays_sha256"],guard=guard["id"],
                      selected_profile_sha256=selected["profile_file_sha256"],TRAIN_report_sha256=selected["selection_sha256"],
                      common_plan=plan["id"],operator_sha256=source_sha)
            if f.is_file():
                item=read(f);assert item["binding"]==bind;out.append(item);continue
            with np.load(checked(marker.parent/"masks.npz",original["masks_sha256"]),allow_pickle=False) as archive:
                xy=archive["XY"]; assert archive["source_Z"].tolist()==case["source_z"] and archive["core_Z"].tolist()==case["core_z"]
                core=archive["labels3D"][[case["source_z"].index(z) for z in case["core_z"]]]
            with np.load(checked(run/"check/inputs"/case["case"]/"arrays.npz",case["arrays_sha256"]),allow_pickle=False) as ref:
                truth=ref["GT_"+target];support=ref["SUPPORT_"+target]
            row=rows[case["animal"],case["scene"],target]
            assert row["model"]==bind["weights"] and row["method"]==selected["method"] and row["source_sha"]==case["CZI_SHA256"]
            v=archived(row,case,selected["profile_file_sha256"],bind["weights"],xy)
            alt,origin=v if v is not None else assemble(run,xy,case,profile,folder)
            assert alt.dtype==np.uint32 and alt.shape==core.shape==truth.shape and support.all()
            score=metrics.evaluate(truth,alt,support,case["spacing"],"CHECK_3D")
            new=common_p10(alt,case,target,guard);old=original["P10"]
            assert old["prediction"]["frame"]==new["frame"] and old["V_um3"]==new["V_um3"] and score["N_GT"]==original["metric_3d"]["N_GT"]
            item=dict(animal=case["animal"],case=case["case"],scene=case["scene"],target=target,method=selected["method"],
                binding=bind,origin=origin,core_z=case["core_z"],source_z=case["source_z"],XY_array_sha256=hashlib.sha256(xy.astype("<u4",copy=False).tobytes()).hexdigest(),
                P10_volume_um3=old["V_um3"],P10_N_GT=old["N_GT"],topology=changes(core,alt),
                default_G0=concise(original["metric_3d"],old["N_prediction"],old["V_um3"]),
                selected=concise(score,new["N"],new["V_um3"]))
            atomic_json(f,item);out.append(item)
    assert len(out)==study_value('stitch_paired_check.l154c21') and len({(r["case"],r["target"]) for r in out})==study_value('stitch_paired_check.l154c73')
    atomic_json(run/"check-methods/selected-local-comparison.json",dict(schema="article.check-local-assembly-pair/1",
        operator_sha256=source_sha,TRAIN_replay_sha256=file_hash(run/"check-methods/train-guard-replay.json"),fields=out,
        verified_fields=study_value('stitch_paired_check.l157c24'),method_selection_uses_CHECK=False,comparison="IDENTICAL_LOCAL_W_XY_ON_NINE_SHARED_GT_Z",
        origins=dict(Counter(v["origin"]["kind"] for v in out))))
    print("Paired CHECK assemblies",len(out),dict(Counter(v["origin"]["kind"] for v in out)),flush=True)


if __name__=="__main__":
    execute(Path(sys.argv[1]))
