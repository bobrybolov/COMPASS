"""Apply the already pinned COMPASS G0/G1 graphs in a paired technical study."""
from study_inputs import study_value
from pathlib import Path
import json,sys,time,shutil,fcntl
from hashlib import sha256

import numpy as np
from czi_route import xy_volume_graph as graph,xy_volume_profiles as profiles,xy_volume_input as XV
from czi_route.core import file_hash,atomic_json

root=Path(sys.argv[1]).resolve()
assert root.parent==Path(study_value('legacy_paired/assemble_check.l11c25')) and root.name.startswith('snc-6w8w-20261124.')
start=time.monotonic()
def boundary():
    assert time.monotonic()-start<study_value('legacy_paired/assemble_check.l14c34'),'WALL_TIME_LIMIT'
    assert shutil.disk_usage(root).free>study_value('legacy_paired/assemble_check.l15c40')*study_value('legacy_paired/assemble_check.l15c42')**3,'DISK_LIMIT'

def load(p):
    return json.loads(p.read_bytes())
def sha(a):
    return sha256(np.ascontiguousarray(a).tobytes()).hexdigest()
def produce(meta):
    f=load(meta); p=meta.parent/'labels.npz'
    output=root/'assembled'/f['input_kind']/f['target']/f['weights']/f['case']
    marker=output/'assembly.json'; outpath=output/'volumes.npz'
    binding=file_hash(meta)
    if marker.exists():
        x=load(marker)
        assert x['bound_forecast_sha']==binding and file_hash(outpath)==x['archive_sha']
        return False
    assert file_hash(p)==f['labels_sha256']
    own=f['case'].startswith(f['weights']+'-')
    z=f['source_z']; core=f['core_z']; extent=f['normalization']['source_Z_for_normalization']
    assert all(s in z for s in extent)
    with np.load(p,allow_pickle=False) as arrays:
        labels=arrays['labels']
    assert labels.shape==(len(z),study_value('legacy_paired/assemble_check.l36c33'),study_value('legacy_paired/assemble_check.l36c37')) and labels.dtype==np.uint32
    pieces={}; parameters={}; certificates={}
    # Context is ±2 acquired slices, shared by all factorial and transfer conditions.
    # For Z sensitivity, pair exactly the nine core XY masks with the wider W stack.
    jobs=[('G0',extent,'G0')]
    if own and f['input_kind']=='W':
        jobs.extend([('G1',extent,'G1'),('G0',core,'Z9'),('G0',z,'Z18')])
    for method,zs,key in jobs:
        boundary()
        xy=labels[[z.index(k) for k in zs]]
        topology=XV.grid(list(xy.shape),zs,f['spacing'],[zs.index(k) for k in core])
        p=profiles.profile(method,f['spacing'],environment='REAL')['parameters']
        nodes,index=graph.components(xy,topology)
        edges=graph.candidates(nodes,index,p,boundary)
        sol=graph.global_links(nodes,edges,p,boundary) if method=='G1' else graph.pairwise(nodes,edges,p,boundary)
        if sol['state']=='COMPLETE':
            v,_=graph.assign(nodes,index,edges,sol)
            assert np.array_equal(v>0,xy>0)
            pieces[key]=v
        parameters[key]=p
        certificates[key]=dict(state=sol['state'],selected_links=len(sol['selected']),
            nodes=len(nodes),edges=len(edges),uncertainties=len(sol['uncertainties']),z=zs,XY_sha256=sha(xy))
    if own and f['input_kind']=='W':
        assert certificates['G0']['XY_sha256']==certificates['G1']['XY_sha256']
        assert certificates['Z9']['XY_sha256']==sha(labels[[z.index(k) for k in core]])
    output.mkdir(parents=True,exist_ok=True)
    tmp=output/'volumes.part'
    with tmp.open('wb') as fobj:
        np.savez_compressed(fobj,**pieces)
    tmp.replace(outpath)
    atomic_json(marker,dict(f,bound_forecast_sha=binding,archive_sha=file_hash(outpath),certificates=certificates,
        parameter_source='PUBLISHED_XY_VOLUME_V0_1_DEFAULTS_FIXED_BEFORE_CHECK',parameters=parameters,
        xy_volume_recipe_sha256=profiles.RECIPE_SHA))
    print(f['input_kind'],f['target'],f['weights'],f['case'],{k:v['state'] for k,v in certificates.items()},flush=True)
    return True

with (root/'assembly.lock').open('a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    while True:
        boundary()
        done=0; total=0
        for m in sorted((root/'forecasts').glob('*/*/*/*/result.json')):
            done+=produce(m); total+=1
        if total==study_value('legacy_paired/assemble_check.l79c18') and all((root/(m+'-COMPLETE.json')).is_file() for m in ('W','RAW')):
            atomic_json(root/'ASSEMBLY-COMPLETE.json',dict(total=total,seconds=time.monotonic()-start));break
        if not done:
            time.sleep(8)
