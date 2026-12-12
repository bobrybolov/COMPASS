"""Reproduce the revision 18 figures or biological measurements in a fresh directory."""
from argparse import ArgumentParser
import csv
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

HERE=Path(__file__).resolve().parent
def run(script,*args):
    subprocess.run([sys.executable,str(script),*map(str,args)],check=True)

def same_csv(observed,expected):
    def records(p):
        with p.open(encoding="utf-8-sig",newline="") as f:return list(csv.reader(f))
    x,y=records(observed),records(expected)
    if len(x)!=len(y):raise ValueError((expected.name,len(x),len(y)))
    for i,(l,r) in enumerate(zip(x,y),1):
        if len(l)!=len(r):raise ValueError((expected.name,i,"columns"))
        for j,(a,b) in enumerate(zip(l,r),1):
            if a==b:continue
            try:equal=math.isclose(float(a),float(b),rel_tol=1e-9,abs_tol=1e-8)
            except ValueError:equal=False
            if not equal:raise ValueError((expected.name,i,j,a,b))
    return len(x)-1

def images_and_workbook(data,out):
    import numpy as np
    from PIL import Image
    from openpyxl import load_workbook
    out.mkdir(parents=True,exist_ok=False)
    m=out/"Fig1"; m.mkdir()
    shutil.copytree(data/"artwork/Fig1/data",m/"data")
    shutil.copy2(HERE/"artwork/Fig1/render.py",m)
    run(m/"render.py")
    s=HERE/"artwork/Supplement"
    run(s/"build_figures.py","--data",data/"artwork/Supplement/tables","--out",out/"supplement")
    run(s/"build_tables.py","--data",data/"artwork/Supplement/tables","--workbook",out/"tables_S17_S18.xlsx")
    pairs=[(m/"Fig1.png",data/"artwork/Fig1/Fig1.png")]
    for p in (data/"artwork/Supplement/figures").glob("*.png"):
        pairs.append((out/"supplement"/p.name,p))
    exact=[]
    for p,ref in pairs:
        with Image.open(p) as x,Image.open(ref) as y:
            if x.size==y.size and np.array_equal(np.asarray(x.convert("RGB")),np.asarray(y.convert("RGB"))):
                exact.append(p.name)
    wb=load_workbook(out/"tables_S17_S18.xlsx",read_only=True);ref=load_workbook(data/"artwork/tables_S17_S18.xlsx",read_only=True)
    if wb.sheetnames!=ref.sheetnames:raise ValueError("Workbook tab mismatch")
    for s in wb.sheetnames:
        if list(wb[s].values)!=list(ref[s].values):raise ValueError("Workbook mismatch: "+s)
    print(json.dumps({"workbook_sheets_verified":len(wb.sheetnames),"raster_pairs":len(pairs),"pixel_exact":exact,"other_renderings":[p.name for p,_ in pairs if p.name not in exact]},indent=2))
    if len(exact)!=len(pairs):print("Rendering varies with fonts or library environment. Inspect output; quantitative workbook equality verified.",file=sys.stderr)

def biological(data,out):
    out.mkdir(parents=True,exist_ok=False); root=out/"biology"; (root/"program").mkdir(parents=True)
    (root/"server").symlink_to(data.resolve()/"biology/server",target_is_directory=True)
    (out/"server").symlink_to(data.resolve()/"server",target_is_directory=True)
    for name in ("check_biology","summarize_biology","between_mice","mixed_sensitivity"):
        shutil.copy2(HERE/"operators"/(name+".py"),root/"program")
    for name in ("summarize_biology","between_mice","mixed_sensitivity"):
        run(root/"program"/(name+".py"))
    baseline=data/"expected/biology"
    counts={f.name:same_csv(root/f.name,f) for f in sorted(baseline.glob("*.csv"))}
    if len(counts)!=15:raise ValueError("All 15 export tables must be present")
    print(json.dumps({"tables":counts,"records":sum(counts.values()),"rtol":1e-9,"atol":1e-8},indent=2))

if __name__=="__main__":
    p=ArgumentParser(description=__doc__);p.add_argument("route",choices=["figures","biology"]);p.add_argument("data",type=Path);p.add_argument("--out",type=Path,required=True)
    opts=p.parse_args()
    (images_and_workbook if opts.route=="figures" else biological)(opts.data.resolve(),opts.out.resolve())
