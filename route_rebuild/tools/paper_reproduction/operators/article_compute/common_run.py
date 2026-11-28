"""Bounded BASE/W inference with exact input hashes, G0 and per-ID XY logit evidence."""
from study_inputs import study_value
import argparse
import fcntl
import os
import shutil
import signal
import time
from pathlib import Path
import numpy as np
import tifffile
from czi_route.core import TARGETS,MODEL_SHA256,atomic_json,file_hash
from czi_route.remote_contracts import digest
from czi_route import xy_backend,xy_protocol,xy_volume_input as XV,xy_volume_project as XP
from czi_route.server import qualification,resources
from czi_route.training_plan import explicit_normalization
from intake import SOURCE,EARLY,read,checked
from check_prepare import npz
from check_run import g0

STOP=False

def stop(*args):
    global STOP
    STOP=True


def boundary(run):
    if STOP or (run/'PAUSE').exists() or time.time()>=read(run/'receipts/lease.json')['unix_deadline']-study_value('common_run.l28c103'):
        raise SystemExit(75)
    if shutil.disk_usage(run).free<study_value('common_run.l30c35')*study_value('common_run.l30c37')**3:raise RuntimeError('COMMON_DISK_FLOOR_6GiB')


def load_image(row):
    path=checked(Path(row['image_manifest']),row['image_manifest_sha256']);manifest=read(path)
    if row['recover']:
        r=row['recover'];p=checked(Path(r['path']),r['sha256']);a=tifffile.imread(p)
        assert a.dtype==np.float32 and a.shape==(3,len(r['observed_z']),study_value('common_run.l37c72'),study_value('common_run.l37c76')) and np.isfinite(a).all()
        image=a[TARGETS.index(row['target']),[r['observed_z'].index(z) for z in row['grid']['source_z']]]
        lo,hi=np.percentile(image.astype(np.float64),[1,99.8],method='linear');n=r['normalization']
        assert float(lo)==n['low'] and float(hi)==n['high'] and n['clip'] and n['method']=='linear'
        image=explicit_normalization(image,float(lo),float(hi),clip=True)
        proof=dict(kind='RESTORED_EXACT_W_HISTORICAL_NORMALIZATION',W_file_sha256=r['sha256'],limits=[float(lo),float(hi)],
            method='linear_float64_P1_P99.8_CONTEXT_CLIP_FLOAT32',native_P05_qualified=r['native_P05_qualified'])
    else:
        actual,image=XP.read_image(path);assert actual==manifest
        proof=dict(kind='ARCHIVED_EXACT_NORMALIZED_IMAGE',image_file_sha256=manifest['file_sha256'],
            method='CANONICAL_PREPARE_PROJECT_LINEAR_FLOAT64_P1_P99.8_CONTEXT_CLIP_FLOAT32')
    assert manifest['grid']==row['grid'] and XV.image_hash(image)==row['image_sha256']
    return image,proof


def reuse_index(run):
    cases={r['case']:r for r in read(run/'check/inputs.json')['cases']};found={}
    for marker in sorted((run/'check/units').glob('*/result.json')):
        r=read(marker)
        if r['logical']['model']!='BASE' or r['logical']['input']!='W':continue
        assert r['input']['weights_sha256']==MODEL_SHA256
        c=cases[r['case']];t=r['target']
        with np.load(checked(run/'check/inputs'/c['case']/'arrays.npz',c['arrays_sha256']),allow_pickle=False) as a:image=a['W_'+t]
        key=t,XV.image_hash(image)
        found[key]=dict(marker=str(marker),marker_sha256=file_hash(marker),masks_sha256=r['masks_sha256'],
            grid=XV.grid(list(image.shape),c['source_z'],c['spacing'],[c['source_z'].index(z) for z in c['core_z']]),
            CZI_SHA256=c['CZI_SHA256'],operator=r['operator_sha256'],origin=r['origin'])
    return found


def logit_statistics(unit,labels,threshold):
    records={int(n):[] for n in np.unique(labels) if n};planes=[]
    for i in range(len(labels)):
        p=unit/'planes'/f'z{i:03d}.npz';meta=read(p.with_suffix('.json'));checked(p,meta['sha256'])
        assert meta.get('cellprob_threshold')==threshold
        with np.load(p,allow_pickle=False) as a:
            x=a['cellprob'];assert x.dtype==np.float32 and x.shape==labels[i].shape and np.isfinite(x).all()
            for n in np.unique(labels[i]):
                if n:records[int(n)].append(x[labels[i]==n])
        planes.append(dict(plane=i,source_z=meta['source_z'],sha256=meta['sha256']))
    out={}
    for n,parts in records.items():
        x=np.concatenate(parts).astype(np.float64);q=np.percentile(x-float(threshold),[10,50,90],method='linear');median=float(q[1]+threshold);above=int(np.count_nonzero(x>threshold))
        from czi_route.analysis_xy_qc import support as canonical_support
        _,canonical=canonical_support(dict(id=1,observed_complete=True),np.ones((1,1,len(x)),np.uint32),x.reshape(1,1,-1),threshold)
        assert canonical['cp_fg_support']==above/int(x.size) and canonical['logit_minus_threshold_median']==float(q[1])
        out[str(n)]=dict(n=int(x.size),above_threshold=above,cp_fg_support=above/int(x.size),
            logit_median=median,logit_minus_threshold_P10=float(q[0]),logit_minus_threshold_median=float(q[1]),logit_minus_threshold_P90=float(q[2]),
            logit_min=float(x.min()),logit_max=float(x.max()),logit_mean=float(x.mean(dtype=np.float64)))
    result=dict(schema='article.common-id-logit-statistics/1',state='OBSERVED',threshold=threshold,
        canonical_XY_QC_scalar_equivalence=True,rule='EXACT_MEDIAN_OVER_FINAL_G0_CONTEXT_OBJECT_VOXELS',objects=out,planes=planes,
        temporary_full_logits='REMOVED_ONLY_AFTER_COMMITTED_SCALARS_AND_MASKS',flow='NOT_CAPTURED')
    result['id']=digest(result);return result


def dependencies(run):
    return all(read(run/'check'/f'queue-{s}.json').get('state')=='COMPLETE' for s in (1,2))


def worker(run,slot,cache_only=False,sample=None):
    assert qualification.code_identity()==SOURCE
    plan=read(checked(run/'common/plan.json',read(run/'common/ready.json')['sha256']))
    assert plan['weights_sha256']==MODEL_SHA256 and file_hash(Path(__file__))==plan['operators'][Path(__file__).name]
    assert plan['inference_profile']==xy_protocol.PROFILE
    checked(Path(plan['weights']),MODEL_SHA256)
    reuse=reuse_index(run);backend=None;lease=None;runtime=None
    ds=run/'common/dataset';ds.mkdir(exist_ok=True)
    if not (ds/'dataset.json').exists():atomic_json(ds/'dataset.json',dict(targets={},sources=[],input_sha256=plan['id']))
    accepted=0;count=0
    try:
        for row in plan['roster']:
            group=dict(animal=row['animal'],scene=row['scene'])
            if int(digest(group)[:study_value('common_run.l109c34')],study_value('common_run.l109c37'))%2!=slot-1 and not cache_only:continue
            boundary(run);unit=run/'common/units'/row['key'];marker=unit/'result.json'
            if marker.exists():
                result=read(marker);assert result['plan_id']==plan['id'];checked(unit/'masks.npz',result['masks_sha256']);accepted+=1;continue
            unit.mkdir(parents=True,exist_ok=True)
            with (unit/'writer.lock').open('ab') as lock:
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:continue
                if row['recover'] and not Path(row['recover']['path']).exists():continue
                image,normalization=load_image(row)
                cached=reuse.get((row['target'],row['image_sha256']));xy=None
                if cached and cached['grid']==row['grid'] and cached['CZI_SHA256']==row['catalog']['source_sha']:
                    checked(Path(cached['marker']),cached['marker_sha256'])
                    with np.load(checked(Path(cached['marker']).parent/'masks.npz',cached['masks_sha256']),allow_pickle=False) as a:xy=a['XY']
                    origin=dict(kind='EXACT_CHECK_BASE_W_XY_REUSE',**cached)
                    stats=dict(state='MISSING',reason='REUSED_XY_HAS_NO_BOUND_PER_ID_LOGITS',objects={})
                if xy is None:
                    if cache_only:continue
                    assert dependencies(run),'COMMON_CHECK_DEPENDENCY_NOT_COMPLETE'
                    if backend is None:
                        profile=next(p for p in read(EARLY[study_value('common_run.l129c59')]/'execution/profiles.json') if p['id']==f'a10-1w-{slot}')
                        os.environ.update(CUDA_VISIBLE_DEVICES=profile['gpu_uuid'],CUBLAS_WORKSPACE_CONFIG=':4096:8')
                        qualification.require_qualification(EARLY[study_value('common_run.l131c66')]/'execution',profile,'CHECK_XY_2D')
                        lease,admission=resources.admit(run,profile,'CHECK_XY_2D');runtime=qualification.runtime_inventory(profile)
                        atomic_json(run/'common'/f'runtime-{slot}.json',dict(profile=profile,runtime=runtime,admission=admission,scope='COMMON_BASE_PROJECT_NO_TRAINING'))
                        backend=xy_backend.FullBackend(Path(plan['weights']),ds,row['target'],runtime,profile=profile,boundary=lambda:boundary(run))
                        backend.open_weights(Path(plan['weights']),MODEL_SHA256)
                    # BASE has the identical frozen network for every semantic channel;
                    # target changes only the plane-provenance field, not inference arguments.
                    backend.target=row['target']
                    xy=backend.prediction(image,unit/'planes',dict(common_row=row['key'],image=row['image_sha256']),
                        source_z=row['grid']['source_z'],capture_logits=True)
                    origin=dict(kind='NEW_BASE_W_XY',runtime=runtime,profile_sha256=digest(xy_protocol.PROFILE))
                c=dict(source_z=row['grid']['source_z'],core_z=[row['grid']['source_z'][i] for i in row['grid']['core_indices']],spacing=row['grid']['spacing_zyx_um'])
                labels,assembly=g0(xy,c,run)
                assert xy.dtype==np.uint32 and xy.shape==image.shape and np.array_equal(xy>0,labels>0)
                if origin['kind']=='NEW_BASE_W_XY':stats=logit_statistics(unit,labels,xy_protocol.PROFILE['inference']['cellprob_threshold'])
                npz(unit/'masks.npz',XY=xy,labels3D=labels,source_Z=np.array(c['source_z']),core_Z=np.array(c['core_z']))
                atomic_json(unit/'logit-statistics.json',stats)
                result=dict(schema='article.common-base-field/1',plan_id=plan['id'],key=row['key'],animal=row['animal'],scene=row['scene'],target=row['target'],
                    image_sha256=row['image_sha256'],weights_sha256=MODEL_SHA256,inference_profile_sha256=digest(xy_protocol.PROFILE),
                    preparation_sha256=row['preparation_sha256'],normalization=normalization,grid=row['grid'],
                    support='REGISTERED_FINITE_FULL_W_RECTANGLE',support_voxels=int(image.size),assembly=assembly,origin=origin,
                    masks_sha256=file_hash(unit/'masks.npz'),logit_statistics_sha256=file_hash(unit/'logit-statistics.json'),
                    foreground_voxels=int(np.count_nonzero(labels)),scientific_qualification=False,CHECK_used_for_selection=False)
                atomic_json(marker,result)
                # The committed masks and exact per-ID median/support statistics are
                # sufficient for the declared LOW_MARGIN rule. Full logits are temporary.
                if (unit/'planes').exists():shutil.rmtree(unit/'planes')
                accepted+=1;count+=1;print('COMMON_ACCEPTED',row['animal'],row['scene'],row['target'],origin['kind'],flush=True)
                if sample and count>=sample:break
        if not cache_only and not sample:
            assert accepted==sum(int(digest(dict(animal=r['animal'],scene=r['scene']))[:study_value('common_run.l161c88')],study_value('common_run.l161c91'))%2==slot-1 for r in plan['roster']),'COMMON_FIELDS_NOT_ALL_ACCEPTED'
        atomic_json(run/'common'/('cache-progress.json' if cache_only else f'progress-{slot}.json'),
            dict(state='CACHE_COMPLETE' if cache_only else 'COMPLETE' if not sample else 'SAMPLE_COMPLETE',accepted=accepted,new=count,utc=time.time(),plan_id=plan['id']))
    finally:
        if backend:backend.close()
        if lease:lease.close()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('--slot',type=int,choices=[1,2],default=1);p.add_argument('--cache-only',action='store_true');p.add_argument('--sample',type=int)
    a=p.parse_args();signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop);worker(a.run,a.slot,a.cache_only,a.sample)
