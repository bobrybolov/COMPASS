"""Run fixed, GT-free forecasts on immutable sources with plane checkpoints."""
from study_inputs import study_value
import copy,json,os,platform,shutil,sys,time
from pathlib import Path
import subprocess
import numpy as np

from czi_route.core import MODEL_SHA256, TARGETS, atomic_json, file_hash
from czi_route import xy_backend, xy_protocol
from czi_route.server.resources import admit, gpu_inventory
from czi_route.server.qualification import runtime_inventory
from czi_route.training_plan import explicit_normalization

root=Path(sys.argv[1]).resolve()
mode=sys.argv[2]
assert root.parent==Path(study_value('legacy_paired/forecast.l15c25')) and root.name.startswith('snc-6w8w-20261124.')
assert mode in ('W','RAW')
base=Path(study_value('legacy_paired/forecast.l17c10'))
six=Path(study_value('legacy_paired/forecast.l18c9'))
cases=json.loads((root/'W_CASES.json').read_text())
poly=six/'execution/profiles.json'
profile=next(p for p in json.loads(poly.read_text()) if p['id']=='a10-6w-1-predict')
dev,=gpu_inventory()
assert 'A10' in dev['name']
assert not subprocess.check_output(['nvidia-smi','--query-compute-apps=pid','--format=csv,noheader']).strip()
os.environ['CUDA_VISIBLE_DEVICES']=dev['uuid']
os.environ['CUBLAS_WORKSPACE_CONFIG']=':4096:8'
assert Path(sys.executable).parent.name=='bin'
exec_profile=dict(profile,id='snc-6w8w-a10',python=sys.executable,gpu_uuid=dev['uuid'],driver_version=dev['driver'])
lease,resources=admit(root,exec_profile,'PREDICT_XY_FOR_ASSEMBLY')
start=time.monotonic()
def boundary():
    assert time.monotonic()-start<study_value('legacy_paired/forecast.l32c34'),'WALL_TIME_LIMIT'
    assert shutil.disk_usage(root).free>study_value('legacy_paired/forecast.l33c40')*study_value('legacy_paired/forecast.l33c42')**3,'DISK_LIMIT'

def load(path):
    return json.loads(path.read_text())

def arrays(case,target):
    assert case['shape']==[study_value('legacy_paired/forecast.l39c27'),study_value('legacy_paired/forecast.l39c29'),study_value('legacy_paired/forecast.l39c33')]
    context=[z for z in case['native_z'] if case['core_z'][0]-2<=z<=case['core_z'][-1]+2]
    assert set(case['core_z'])<=set(context)
    z_indices=[case['native_z'].index(z) for z in context]
    if mode=='W':
        if case['ready']:
            r=load(Path(case['ready']))
            assert r['CORE_source_z']==case['core_z']
            assert r['W_publication_sha256']==case['W_sha256']
            p=Path(r['result_path'])
            m=load(p.parent/'publication.json')['manifest']
            assert m['source_sha256']==case['source_sha256']
            assert m['source_z']==case['native_z']
        else:
            p=Path(case['W_path'])
        assert file_hash(p)==case['W_sha256']
        key='W_'+target
        expected=case['W_sha256']
        z=case['native_z']
    else:
        p=root/'check-native'/(case['id']+'.npz')
        r=load(p.with_suffix('.json'))
        assert r['source']['sha256']==case['source_sha256'] and r['w']['archive_sha']==case['W_sha256']
        assert r['core_z']==case['core_z'] and r['native_z']==case['native_z'] and r['spacing']==case['spacing']
        assert file_hash(p)==r['raw_sha']
        key=target
        expected=r['raw_sha']
        z=context  # retain equal local context for RAW and W estimates.
    with np.load(p,allow_pickle=False) as a:
        full=a[key]
    assert full.dtype==np.float32 and full.shape==(len(case['native_z']),study_value('legacy_paired/forecast.l69c73'),study_value('legacy_paired/forecast.l69c77')) and np.isfinite(full).all()
    lo,hi=np.percentile(full[z_indices].astype(np.float64),[1,99.8],method='linear')
    assert lo<hi
    image=explicit_normalization(full[[case['native_z'].index(k) for k in z]],float(lo),float(hi),clip=True)
    facts=dict(input_kind=mode,source_sha256=case['source_sha256'],artifact_sha256=expected,
        source_z=z,normalization=dict(percentile=[1.,99.8],limits=[float(lo),float(hi)],source_Z_for_normalization=context))
    return image,facts

def weights(target,model):
    if model=='BASE':
        return base/'kit/models/cpsam_v2',MODEL_SHA256
    if model=='6w':
        p=six/'six-week/models'
    elif model=='8w':
        p=base/'model-views'/target
    else:
        raise ValueError(model)
    c=load(p/'model-collection.json')
    row=c['models'][target]
    assert row['mode']=='FINETUNE_XY_ADAPTIVE'
    if model=='6w':
        assert c['project_id']==study_value('legacy_paired/forecast.l90c32')
    mp=p/row['manifest_file']
    assert file_hash(mp)==row['manifest_sha256']
    return p/row['checkpoint_file'],row['checkpoint_sha256']

def pack_result(folder,labels,facts):
    dest=folder/'labels.npz'
    tmp=dest.with_suffix('.part')
    with tmp.open('wb') as f:
        np.savez_compressed(f,labels=labels)
    tmp.replace(dest)
    atomic_json(folder/'result.json',dict(facts,labels_sha256=file_hash(dest)))

try:
    actual=runtime_inventory(exec_profile)
    dataset=root/'inference-dataset'
    dataset.mkdir(exist_ok=True)
    if not (dataset/'dataset.json').exists():
        atomic_json(dataset/'dataset.json',dict(targets={},sources=[]))
    atomic_json(root/(mode+'-GPU-RUNTIME.json'),dict(actual=actual,execution_profile=exec_profile,
        profile=xy_protocol.PROFILE,resources=resources,python=sys.version,platform=platform.platform()))
    n=0
    for target in ('647_soma','DAPI_nucleus','488_soma'):
        for model in ('6w','8w','BASE'):
            items=[c for c in cases if mode=='W' or model=='BASE' or c['id'].startswith(model+'-')]
            cp,digest=weights(target,model)
            assert file_hash(cp)==digest
            backend=None
            try:
                for c in items:
                    boundary()
                    folder=root/'forecasts'/mode/target/model/c['id']
                    result=folder/'result.json'
                    if result.exists():
                        f=load(result)
                        assert f['case']==c['id'] and f['weights_sha256']==digest and file_hash(folder/'labels.npz')==f['labels_sha256']
                    else:
                        if backend is None:
                            backend=xy_backend.FullBackend(base/'kit/models/cpsam_v2',dataset,target,actual,
                                profile=exec_profile,boundary=boundary)
                            backend.open_weights(cp,digest)
                        image,info=arrays(c,target)
                        info.update(case=c['id'],scene=c['scene'],target=target,weights=model,weights_sha256=digest,
                                    core_z=c['core_z'],spacing=c['spacing'])
                        labels=backend.prediction(image,folder/'planes',dict(case=c['id'],input=info['artifact_sha256']),
                            source_z=info['source_z'],capture_logits=False)
                        assert labels.dtype==np.uint32 and labels.shape==image.shape
                        pack_result(folder,labels,info)
                        del labels,image
                    n+=1
                    print(mode,n,target,model,c['id'],round(time.monotonic()-start,1),flush=True)
            finally:
                if backend is not None:
                    backend.close()
    assert n==(study_value('legacy_paired/forecast.l144c15') if mode=='W' else study_value('legacy_paired/forecast.l144c36'))
    atomic_json(root/(mode+'-COMPLETE.json'),dict(forecasts=n,elapsed=time.monotonic()-start))
finally:
    lease.close()
