"""Reapply one archived FIXED100 channel to one 13-plane CHECK W input (Linux/CUDA)."""
from argparse import ArgumentParser
import hashlib
import json
import os
import sys
from pathlib import Path
import numpy as np

def sha(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        while chunk:=f.read(4<<20):h.update(chunk)
    return h.hexdigest()
def main():
    arg=ArgumentParser(description=__doc__);arg.add_argument("data",type=Path)
    arg.add_argument("--case",required=True);arg.add_argument("--channel",required=True,choices=["488_soma","647_soma","DAPI_nucleus"])
    arg.add_argument("--out",type=Path);arg.add_argument("--verify-inputs",action="store_true")
    args=arg.parse_args();d=args.data;t=args.channel
    frame=next(r for r in json.loads((d/"check/intake.json").read_bytes())["frames"] if r["target"]==t and r["check_field"]==args.case)
    weights=d/"models"/t/"last_model.pt"
    want=json.loads((d/"models/TRAIN_COMPLETE.json").read_bytes())["weights"][t]
    case=d/"check"/frame["files"]["case"]
    if sha(weights)!=want or sha(case)!=frame["hashes"]["case"]:raise ValueError("Source digest mismatch")
    with np.load(case,allow_pickle=False) as data:image=data["W_"+t]
    ref_path=d/"check/fixed_xy"/t/(args.case+".npz")
    with np.load(ref_path,allow_pickle=False) as data:ref=data["labels"]
    if image.shape!=ref.shape or image.shape[0]!=13:raise ValueError("Unexpected stack/grid")
    flag={"case":args.case,"channel":t,"shape":image.shape,"weight_sha256":want,"W_member_sha256":sha(case)}
    if args.verify_inputs:print(json.dumps(flag));return
    if not args.out or args.out.exists():raise ValueError("Provide a new --out file")
    try:
        import czi_route
    except ImportError:
        sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
    from czi_route.server.learning_preflight import load_initial
    env=Path(__file__).parent/"environment"
    anchor=json.loads((env/"inference.json").read_bytes())
    policy=dict(relative_position_backend="CPU_FLOAT32_REFERENCE",inference_tile_batch=1,
                device_index=0,gpu_uuid=os.environ["CUDA_VISIBLE_DEVICES"],CPU_threads=2,
                runtime_lock=str(env/"gpu.lock"),driver_version=anchor["driver"])
    model,used=load_initial(weights,policy,want,training=False)
    for k in ("torch","cellpose","CUDA","dtype","AMP","TF32","relative_position_backend"):
        if used[k]!=anchor[k]:raise ValueError(f"Different {k}: {used[k]} vs {anchor[k]}")
    protocol=json.loads((d/"models"/t/"inference-profile.json").read_bytes())["inference"]
    model.net.eval()
    labels=[]
    for plane in image:
        rgb=np.zeros((*plane.shape,3),np.float32)
        rgb[...,0]=plane
        result,_,_=model.eval(rgb,**protocol)
        labels.append(np.asarray(result,np.uint32))
    result=np.stack(labels)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    with args.out.open("xb") as f:np.savez_compressed(f,labels=result)
    disagreements=int(np.count_nonzero(result!=ref))
    print(json.dumps(dict(flag,voxel_id_disagreements=disagreements,criterion="exact acquired-XY uint32 ID values")))
    if disagreements:raise SystemExit("Pixel identity differs from archived inference; inspect before downstream use")
if __name__=="__main__":main()
