"""Reassemble saved XY masks with native G0. Test GT counts and AP at both IoUs."""
import argparse
import csv
import json
from pathlib import Path
import sys
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parents[2]))
from czi_route import xy_volume_graph as graph
from czi_route.xy_volume_input import grid
from czi_route.transfer_metrics import volume_metrics

TARGETS = {"488_soma":"TH","647_soma":"NeuN","DAPI_nucleus":"DAPI"}
def rows(path):
    with path.open(encoding="utf-8-sig",newline="") as stream:
        return list(csv.DictReader(stream))

def read(path):
    return json.loads(path.read_bytes())

def assemble(xy,native,core,spacing,profile):
    if profile["method"] != "G0":
        raise ValueError("This replay requires frozen G0")
    parameters=profile["parameters"]
    geometry=grid(list(xy.shape),native,spacing,core)
    nodes,index=graph.components(xy,geometry)
    edges=graph.candidates(nodes,index,parameters,lambda:None)
    solution=graph.pairwise(nodes,edges,parameters,lambda:None)
    if solution["state"]!="COMPLETE":
        raise ValueError("Incomplete G0 assignment")
    labels,_=graph.assign(nodes,index,edges,solution)
    return labels[core]

def main():
    arg=argparse.ArgumentParser(description=__doc__)
    arg.add_argument("data",type=Path)
    arg.add_argument("--out",type=Path,required=True)
    arg.add_argument("--case",help="Optional subset for a quick check, for example 1w-P20")
    args=arg.parse_args()
    base=args.data
    coords=read(base/"check/intake.json")["frames"]
    profiles=read(base/"profiles/frozen/selected-set.json")["profiles"]
    expected={(r["field"],r["marker"]):r for r in rows(base/"server/results/fields.csv")}
    original={(r["case"],r["target"]):dict(r,**r["volume"]) for r in read(base/"base_and_local/report.json")["fields"] if r["variant"]=="BASE_Z8"}
    output=[]
    for frame in coords:
        case,target=frame["check_field"],frame["target"]
        if args.case and case!=args.case:
            continue
        native=json.loads(frame["context_Z_0based"])
        core=[native.index(z) for z in json.loads(frame["core_Z_0based"])]
        spacing=json.loads(frame["spacing_zyx_um"])
        exp=expected[case,TARGETS[target]]
        with np.load(base/"biology/server/masks"/(case+".npz"),allow_pickle=False) as truth:
            gt=truth["GT_"+target]
            support=truth["support"]
            for branch in ("BASE","LOCAL","FIXED100"):
                key="base" if branch=="BASE" else "local"
                fp=base/"check"/frame["files"][key] if branch!="FIXED100" else base/"check/fixed_xy"/target/(case+".npz")
                with np.load(fp,allow_pickle=False) as pred:
                    xy=pred["XY" if branch!="FIXED100" else "labels"]
                labels=assemble(xy,native,core,spacing,profiles[target])
                if branch!="BASE" and not np.array_equal(labels,truth[("LOCAL_" if branch=="LOCAL" else "COMMON_")+target]):
                    raise ValueError(f"{case}/{target}/{branch}: 3D mask mismatch")
                m=volume_metrics(gt,labels,support,spacing)
                row=dict(field=case,week=frame["week"],marker=TARGETS[target],branch=branch,N_GT=m["N_GT"],N_pred=m["N_pred"])
                prefix="" if branch=="BASE" else ("local_" if branch=="LOCAL" else "fixed_")
                ref=original[case,target] if branch=="BASE" else exp
                for level in ("AP50","AP75"):
                    for kind in ("TP","FP","FN"):
                        k=level+"_"+kind
                        row[k]=m["metrics"][level][kind]
                for k in ("N_GT","N_pred","AP50_TP","AP50_FP","AP50_FN","AP75_TP","AP75_FP","AP75_FN"):
                    if int(ref[prefix+k])!=row[k]:
                        raise ValueError((case,target,branch,k,ref[prefix+k],row[k]))
                output.append(row)
        print(case,target,flush=True)
    if len(output)!=(9 if args.case else 144):
        raise ValueError(f"Unexpected number of rows: {len(output)}")
    args.out.parent.mkdir(parents=True,exist_ok=True)
    with args.out.open("w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=output[0])
        writer.writeheader();writer.writerows(output)
    print(f"PASS: {len(output)} site/channel/model rows.")
if __name__=="__main__":
    main()
