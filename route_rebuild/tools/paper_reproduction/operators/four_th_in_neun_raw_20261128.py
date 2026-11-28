"""Read registered native TH in strict P10 NeuN somas and verify archived partnerships."""
from study_inputs import study_value
import argparse
import csv
import gzip
import hashlib
import io
import json
import sys
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

import numpy as np
import tifffile
from aicspylibczi import CziFile
from scipy.ndimage import distance_transform_edt, find_objects

from four_neun_three_z_20261128 import DEFAULT_ARCHIVE, WEEKS, checked_bytes, iou_matrix, keep_anchor, partner, sha
from four_th_check_signal import ORIGINALS, write_csv

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "07_tables/data/four_th_in_neun_20261128"
STAGING = Path(study_value('four_th_in_neun_raw_20261128.l25c15'))
CACHE = Path(study_value('four_th_in_neun_raw_20261128.mask_cache'))
LABEL_DIRS = (Path(study_value('four_th_in_neun_raw_20261128.l27c19')),
              STAGING / "catalog/old-pair", CACHE)
TARGETS = ("488_soma", "647_soma", "DAPI_nucleus")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def identity(path, czi):
    s = path.stat()
    return dict(path=str(path), size_bytes=s.st_size, mtime_ns=s.st_mtime_ns, ctime_ns=s.st_ctime_ns,
                inode=s.st_ino, device=s.st_dev, sha256=czi)


def verify_native(path, czi):
    fingerprint = identity(path, czi)
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 << 20), b""):
            h.update(block)
    require(h.hexdigest() == czi and identity(path, czi) == fingerprint, str(path))
    return fingerprint


def label_path(digest):
    for base in LABEL_DIRS:
        path = base / (digest + ".tif")
        if path.is_file():
            return path
    return None


@lru_cache(maxsize=1)
def view_index():
    return json.loads((OUT/"view-cache-index.json").read_bytes())["sources"]


@lru_cache(maxsize=4)
def view_zip(path):
    return zipfile.ZipFile(path)


def tiff(digest):
    path=label_path(digest)
    if path is not None:
        data=checked_bytes(path,digest)
    else:
        item=view_index()[digest]
        data=view_zip(item["zip"]).read(item["member"])
        require(sha(data)==item["view_sha256"], "View-cache TIFF checksum mismatch " + digest)
    with tifffile.TiffFile(io.BytesIO(data)) as f:
        require(f.series[0].axes == "ZYX", "Expected registered ZYX TIFF")
        return f.asarray(maxworkers=1)


@lru_cache(maxsize=6)
def verify_full_support(digest):
    array = tiff(digest)
    require(array.shape == (study_value('four_th_in_neun_raw_20261128.l94c28'),study_value('four_th_in_neun_raw_20261128.l94c31'),study_value('four_th_in_neun_raw_20261128.l94c35')) and np.all(array), "Unexpected missing support")
    return True


def make_tasks(run):
    cat = json.loads((run / "catalog/catalog.json").read_bytes())
    meta = defaultdict(dict)
    for c in cat:
        meta[c["animal"], c["scene"]][c["target"]] = c
    roster = json.loads((run / "extra-prepared/roster.json").read_bytes())["rows"]
    extra = {r["scene"]: r for r in roster}
    scenes = {}
    for name in {r["source_file"] for r in roster}:
        alias = name if "_63x" in name else name.replace(".czi","_63x.czi")
        contents = json.loads((STAGING / "extra-czi" / (alias + ".intake.json")).read_bytes())
        for s in contents["scenes"]:
            require(s["source_sha256"] == contents["file"]["content_sha256"], "Extra CZI intake mismatch")
            scenes[s["id"]] = s
    measure = run / study_value('four_th_in_neun_raw_20261128.l112c20')
    metrics = {(r["animal"],r["scene"]): r["sha256"] for r in json.loads(measure.read_bytes())["field_files"]}
    refs = run / study_value('four_th_in_neun_raw_20261128.l114c17')
    proofs = json.loads(refs.read_bytes())["masks_and_measurements"]
    tasks = defaultdict(list)
    for tag, association_sha in proofs.items():
        animal, fieldfile = tag.split("/")
        field = Path(fieldfile).stem
        proof = dict(field=field, animal=animal, association_sha=association_sha, measurement_sha=metrics[animal,field])
        if (animal,field) in meta:
            ch = [meta[animal,field][t] for t in TARGETS]
            c = ch[0]
            require(all(x["capture"] == c["capture"] and x["grid"] == c["grid"]
                        and x["registration"] == "VERIFIED_SAME_SOURCE_SCENE_AXES" and x["selector"] == c["selector"]
                        and x["source_sha"] == c["source_sha"] for x in ch), field)
            sources = {x["support"]["sha256"] if x["support"] else None for x in ch}
            require(len(sources) == 1 and (None not in sources or c["authority"]=="EXACT_SHA_RECOVERED_NATIVE_RECTANGLE"), field)
            proof.update(extra=False, catalog_grid=c["grid"], capture=c["capture"], labels=[x["label"]["sha256"] for x in ch],
                         support=sources.pop(), source_name=Path(c["image_path"]).name, czi=c["source_sha"])
        else:
            rec = extra[field]; sc = scenes[field]
            require(animal==study_value('four_th_in_neun_raw_20261128.l133c28') and sc["source_sha256"]==rec["source"] and sc["selectors"]==rec["selectors"], field)
            proof.update(extra=True, capture={k:sc[k] for k in ("id","selectors","shape_yx","channel_map","spacing_xyz_um","source_z")},
                         source_name=rec["source_file"], measurement_name=sc["file_name"], czi=rec["source"], support=None, extra_core=rec["core_z"])
        tasks[animal,proof["source_name"],proof["czi"]].append(proof)
    require(len(proofs)==len(metrics)==study_value('four_th_in_neun_raw_20261128.l137c39') and len(tasks)==study_value('four_th_in_neun_raw_20261128.l137c59'), "Incomplete field/CZI cohort")
    return tasks


def masks(run, proof, grid, archived):
    if proof["extra"]:
        result = []
        for t,digest in zip(TARGETS,archived):
            p=run / "extra-units/LOCAL" / proof["field"] / t / "masks.npz"
            with np.load(io.BytesIO(checked_bytes(p,digest))) as f:
                require(list(f["source_Z"])==grid["context_source_z"] and list(f["core_Z"])==grid["core_source_z"],str(p))
                result.append(f["labels3D"])
    else:
        require(proof["labels"] == archived and proof["catalog_grid"]==grid, proof["field"])
        if proof["support"]: verify_full_support(proof["support"])
        result = [tiff(digest) for digest in archived]
    require(all(v.dtype.kind in "ui" and v.shape==(study_value('four_th_in_neun_raw_20261128.l153c51'),*grid["shape_yx"]) for v in result), "Mask grid mismatch")
    return result


def photos(native, capture, grid, occupied):
    from czi_route.geometry import area_resample
    pitch=np.array(grid["spacing_zyx_um"]); target=tuple(grid["shape_yx"]); native_yx=tuple(capture["shape_yx"])
    native_xyz=capture["spacing_xyz_um"]
    require(np.allclose(np.array(native_yx)*native_xyz[1::-1],np.array(target)*pitch[1:]) and
            np.isclose(native_xyz[2],pitch[0]) and not any(grid["origin_xyz_um"]), "Grid footprint mismatch")
    signal=np.zeros((13,*target),dtype=np.float32)
    clipped=np.zeros(signal.shape,dtype=bool)
    for i,z in enumerate(grid["context_source_z"]):
        if z not in occupied: continue
        arr,axes=native.read_image(**capture["selectors"], C=capture["channel_map"][TARGETS[0]], Z=z)
        require([k for k,n in axes if n>1]==["Y","X"], "Expected single native XY plane")
        arr=arr.squeeze()
        require(arr.shape==native_yx and arr.dtype==np.uint16,"Native support or dtype mismatch")
        signal[i]=area_resample(arr,target)
        saturated=arr==np.iinfo(np.uint16).max
        if saturated.any(): clipped[i]=area_resample(saturated,target)>0
    return signal,clipped


def measure_one(label,box,labels,signal,clipped,pitch):
    th,neun,dapi=labels
    margin=int(np.ceil(3/min(pitch[1:])))+1
    bounds=(box[0],)+tuple(slice(max(0,s.start-margin),min(n,s.stop+margin)) for s,n in zip(box[1:],neun.shape[1:]))
    nr=neun[bounds]
    inside=nr==label
    tr=th[bounds];dr=dapi[bounds];raw=signal[bounds]
    bg_values=[]; independent_values=[]
    for sl,tt,nn,dd,phot in zip(inside,tr,nr,dr,raw):
        if not sl.any(): continue
        dist=distance_transform_edt(~sl,sampling=pitch[1:])
        ring=(dist>=1)&(dist<=3)&(nn==0)&(dd==0)
        independent_values.append(phot[ring])
        bg_values.append(phot[ring&(tt==0)])
    b=np.concatenate(bg_values); ind=np.concatenate(independent_values); soma=raw[inside]
    mean=float(soma.mean(dtype=np.float64))
    background=float(np.median(b)) if len(b) else None
    independent=float(np.median(ind)) if len(ind) else None
    return dict(voxels=len(soma),raw_th_mean=mean,background=background,net_th=mean-background if len(b) else None,
                saturated_grid_pixels=int(np.count_nonzero(clipped[bounds][inside])),background_pixels=len(b),
                background_neun_dapi=independent,net_th_neun_dapi=mean-independent if len(ind) else None,
                background_pixels_neun_dapi=len(ind),background_state="observed" if len(b) else "empty_shell")


def one_field(run,proof,native):
    animal,field,czi=(proof[k] for k in ("animal","field","czi"))
    association=json.loads(checked_bytes(run/"association-fields/LOCAL"/animal/(field+".json"),proof["association_sha"]))
    sub="extra-biology/LOCAL" if proof["extra"] else "biology"
    data=json.loads(gzip.decompress(checked_bytes(run/sub/animal/(field+".json.gz"),proof["measurement_sha"])))
    require(association["measurement_sha256"]==proof["measurement_sha"] and data["source_sha256"]==czi and
            data["source_file"]==proof.get("measurement_name",proof["source_name"]) and data["scene"]==field and data["animal"]==animal and
            data["selectors"]==proof["capture"]["selectors"] and field==proof["capture"]["id"],field)
    grid=data["grid"]; pitch=grid["spacing_zyx_um"]; zs=grid["context_source_z"]; core=grid["core_source_z"]
    require(len(core)==study_value('four_th_in_neun_raw_20261128.l210c23') and len(zs)==study_value('four_th_in_neun_raw_20261128.l210c38') and set(zs)<=set(proof["capture"]["source_z"]) and np.all(np.diff(zs)==1),field)
    labels=masks(run,proof,grid,association["mask_sha256"])
    if proof["extra"]:require(core==proof["extra_core"],field)
    th,neun,_=labels
    nid,tid,iou=iou_matrix(neun,th); boxes=find_objects(neun)
    ch=data["channels"]; anchors=[o for o in ch[TARGETS[1]]["objects"] if keep_anchor(o)]
    occupied=set(core)
    for obj in anchors:occupied.update(obj["z"])
    sig,clipped=photos(native,proof["capture"],grid,occupied)
    mean=float(sig[[zs.index(z) for z in core]].mean(dtype=np.float64))
    ref=float(ch[TARGETS[0]]["raw"]["whole_core"]["mean"])
    require(np.isclose(mean,ref,rtol=1e-7,atol=.001), f"{field} whole RAW {mean} vs {ref}")
    rows=[];counts=Counter()
    for o in anchors:
        lab=o["id"]; k=int(np.searchsorted(nid,lab));require(nid[k]==lab, field)
        state,th_id,best=partner(k,iou,tid);counts[state]+=1
        box=boxes[lab-1];mask=neun[box]==lab
        source_zs=np.asarray(zs)[box[0]][mask.any(axis=(1,2))].tolist()
        measured=measure_one(lab,box,labels,sig,clipped,pitch)
        require(set(o["z"])==set(source_zs) and np.isclose(measured["voxels"]*np.prod(pitch),o["volume_um3"],rtol=1e-7),o["key"])
        rows.append(dict(week=WEEKS[animal],animal=animal,field=field,czi=czi,object_key=o["key"],neun_id=lab,
                         acquired_z=len(source_zs),state=state,th_id=th_id,best_iou=best,volume_um3=o["volume_um3"],**measured))
    saved={r["state"]:(r["n"],r["denominator"]) for r in association["rows"]
           if (r["measure"],r["stage"],r["zone"])==("NeuN_to_TH","strict_anchors_all_partners","inner")}
    require(saved=={s:(counts[s],len(anchors)) for s in ("qualified","weak","ambiguous","zero")},field)
    desc=dict(week=WEEKS[animal],animal=animal,field=field,czi=czi,source_name=proof["source_name"],
              selectors=json.dumps(proof["capture"]["selectors"],sort_keys=True),source_channel=proof["capture"]["channel_map"][TARGETS[0]],
              native_shape_yx=str(proof["capture"]["shape_yx"]),context_z=str(zs),core_z=str(core),native_core_TH_mean=mean,
              archived_core_TH_mean=ref,anchors=len(anchors),**{s:counts[s] for s in saved},
              association_sha256=proof["association_sha"],measurement_sha256=proof["measurement_sha"],
              th_mask_sha256=association["mask_sha256"][0],neun_mask_sha256=association["mask_sha256"][1],
              dapi_mask_sha256=association["mask_sha256"][2])
    return desc,rows


def process(job):
    run, cache, group, fields, compass, operator=job
    sys.path.insert(0,str(compass))
    animal,name,czi=group
    original=ORIGINALS/animal/name if fields[0]["extra"] else ORIGINALS/animal/"63x"/name
    identity_before=verify_native(original,czi)
    checkpoint=cache/(czi+".json")
    if checkpoint.exists():
        r=json.loads(checkpoint.read_bytes())
        if r["fingerprint"]==identity_before and r["operator"]==operator:return str(checkpoint)
    native=CziFile(original)
    output=[one_field(run,f,native) for f in fields]
    require(identity(original,czi)==identity_before,str(original))
    payload=dict(fingerprint=identity_before,operator=operator,results=output)
    tmp=checkpoint.with_suffix(".tmp");tmp.write_text(json.dumps(payload,allow_nan=False));tmp.replace(checkpoint)
    print(animal,name,len(fields),"fields, NeuN",sum(len(rows) for _,rows in output),flush=True)
    return str(checkpoint)


def main(args):
    run=args.archive
    tasks=make_tasks(run);op=sha(Path(__file__).read_bytes())
    cache=CACHE/"th-neun-checkpoints"/op[:study_value('four_th_in_neun_raw_20261128.l267c42')];cache.mkdir(exist_ok=True,parents=True)
    keys=[k for k in sorted(tasks,key=lambda x:(0 if x[0] in (study_value('four_th_in_neun_raw_20261128.l268c62'),study_value('four_th_in_neun_raw_20261128.l268c73')) else 1,x)) if not args.animal or k[0] in args.animal]
    jobs=[(run,cache,k,tasks[k],args.compass,op) for k in keys]
    with ProcessPoolExecutor(args.workers) as pool:
        stored=list(pool.map(process,jobs))
    if len(keys)!=len(tasks):return
    fields=[];objects=[];sources=[]
    for name in stored:
        data=json.loads(Path(name).read_bytes()); sources.append(data["fingerprint"])
        for f,object_rows in data["results"]:
            fields.append(f);objects.extend(object_rows)
    fields.sort(key=lambda r:(r["week"],r["czi"],r["field"]))
    objects.sort(key=lambda r:(r["week"],r["czi"],r["field"],r["neun_id"]))
    require(len(fields)==len({(r["animal"],r["field"]) for r in fields})==study_value('four_th_in_neun_raw_20261128.l280c74') and len(sources)==study_value('four_th_in_neun_raw_20261128.l280c96'), "Cohort mismatch")
    require(len(objects)==len({r["object_key"] for r in objects})==study_value('four_th_in_neun_raw_20261128.l281c67'),"Anchor denominator mismatch")
    OUT.mkdir(exist_ok=True,parents=True)
    for name,rows in [("object.csv",objects),("fields.csv",fields)]:
        tmp=OUT/(name+".tmp");write_csv(tmp,rows);tmp.replace(OUT/name)
    paths=[OUT/"view-cache-index.json",run/"catalog/catalog.json",run/study_value('four_th_in_neun_raw_20261128.l285c70'),run/study_value('four_th_in_neun_raw_20261128.l285c118'),
           run/"extra-prepared/roster.json",*sorted((STAGING/"extra-czi").glob("*.intake.json")),args.compass/"czi_route/geometry.py",
           Path(__file__).with_name("four_neun_three_z_20261128.py")]
    receipt=dict(operator_sha256=op,source_czi=sources,input_sha256={str(p):sha(p.read_bytes()) for p in paths},
                 definition="LOCAL. Full strict NeuN anchors in shared inner P10. TH partners from all 13-plane context masks. Native CZI AF488 in original ADU, area weighted onto registered grid. Each field reproduces archived core 9-plane full-frame TH mean. Each NeuN ID reproduces acquired Z and volume. Primary background = pooled median in occupied-plane 1–3 µm rings excluding TH, NeuN, DAPI labels, secondary omits only NeuN and DAPI. Digital high endpoint counts include any grid voxel touched by native 65535. Signed net ADU; empty shells are missing.",
                 fields=len(fields),animals=study_value('four_th_in_neun_raw_20261128.l290c44'),objects=len(objects),czi=len(sources),max_core_mean_error=max(abs(f["native_core_TH_mean"]-f["archived_core_TH_mean"]) for f in fields),
                 outputs={n:sha((OUT/n).read_bytes()) for n in ("object.csv","fields.csv")})
    target=OUT/"receipt_raw.json";tmp=target.with_suffix(".tmp");tmp.write_text(json.dumps(receipt,indent=2)+"\n");tmp.replace(target)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive",type=Path,default=DEFAULT_ARCHIVE)
    parser.add_argument("--compass",type=Path,default=STAGING/"rc3")
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--animal",choices=WEEKS,action="append")
    main(parser.parse_args())
