"""Resumable article CHECK: fixed inputs/weights, G0 and common TRAIN P10.

No parameter/model selection, gradients, epoch selection or training mutation.
Each accepted field is atomic and checksum-bound. CUDA is admitted only after
both registered training queues report COMPLETE; cached XY can be scored on CPU.
"""
from study_inputs import study_value
import argparse
import fcntl
import os
import signal
import time
from pathlib import Path

import numpy as np
from czi_route.core import TARGETS,MODEL_SHA256,atomic_json,file_hash
from czi_route.remote_contracts import digest
from czi_route import xy_backend,xy_protocol,xy_volume_graph as graph,xy_volume_input as XV,xy_volume_profiles as profiles
from czi_route import learning_check_metrics as metrics
from czi_route.analysis_field_geometry import Channel,prepare
from czi_route.measurement_guard import point_inside
from czi_route.experiment_check_density import measure_reference,_acquired_grid
from czi_route.server import resources,qualification
from intake import read,checked,SOURCE,PAIR,EARLY
from check_prepare import ARCH,GUARD_ID,npz

STOP=False


def stop(*args):
    global STOP
    STOP=True


def boundary(run):
    if STOP or (run/'PAUSE').exists() or time.time()>=read(run/'receipts/lease.json')['unix_deadline']-study_value('check_run.l35c103'):
        raise SystemExit(75)
    if __import__('shutil').disk_usage(run).free<study_value('check_run.l37c49')*study_value('check_run.l37c51')**3:raise RuntimeError('CHECK_DISK_FLOOR')


def catalog(run,inputs):
    rows=[dict(key='BASE',target=t,**inputs['base']) for t in TARGETS]
    rows += [dict(key='LOCAL_'+r['animal'],target=r['target'],path=r['path'],sha256=r['sha256']) for r in inputs['local_models']]
    for t in TARGETS:
        card=read(PAIR/'run/targets'/t/'model-card.json')
        rows.append(dict(key='A',target=t,path=str(PAIR/'run/targets'/t/card['file']),sha256=card['sha256']))
        for branch,step,label in [('B',study_value('check_run.l46c39'),'B3600'),('B',study_value('check_run.l46c58'),'B7200'),('C',study_value('check_run.l46c77'),'C'),('D',study_value('check_run.l46c92'),'D')]:
            root=run/'training'/branch/t;manifest=root/f'model-{step}.json'
            if manifest.exists():
                m=read(manifest);assert m['branch']==branch and m['target']==t and m['update']==step and m['CHECK_arrays_read']==0
                rows.append(dict(key=label,target=t,path=str(root/m['weights_file']),sha256=m['weights_sha256'],card=str(manifest),card_sha256=file_hash(manifest)))
            else:rows.append(dict(key=label,target=t,path=None,sha256=None,reason='WAIT_COMMITTED_MODEL'))
    return rows


def roster(inputs):
    rows=[]
    models=['BASE',*['LOCAL_'+a for a in [study_value('check_run.l57c42'),study_value('check_run.l57c51'),study_value('check_run.l57c60'),study_value('check_run.l57c71')]],'A','B3600','B7200','C','D']
    for t in TARGETS:
        for mode in ('W','RAW'):
            for model in models:
                for c in inputs['cases']:
                    if mode=='RAW' and model not in ('BASE','LOCAL_'+c['animal']):continue
                    rows.append(dict(case=c['case'],animal=c['animal'],target=t,input=mode,model=model))
    assert len(rows)==study_value('check_run.l64c22') and len({digest(r) for r in rows})==study_value('check_run.l64c62')
    return rows


def reuse_pair(run,c,target,model,mode,image,weights):
    if mode=='W' and model=='LOCAL_'+c['animal'] and c['animal'] in EARLY:
        import tifffile
        matches=[r for r in read(run/'check/existing-xy.json')['rows'] if r['case']==c['case'] and r['target']==target]
        if matches:
            r,=matches;assert r['weights_sha256']==weights and r['profile_sha256']==digest(xy_protocol.PROFILE)
            assert np.array_equal(tifffile.imread(checked(Path(r['image']),r['image_sha256'])),image)
            labels=tifffile.imread(checked(Path(r['labels']),r['labels_sha256']))
            assert labels.shape==image.shape and labels.dtype==np.uint32
            return labels,dict(kind='VERIFIED_EXISTING_EARLY_PROJECT_XY',**r)
    old={study_value('check_run.l78c9'):'6w',study_value('check_run.l78c31'):'8w','BASE':'BASE'}.get(model)
    if old and c['animal'] in (study_value('check_run.l79c31'),study_value('check_run.l79c42')):
        root=ARCH/'forecasts'/mode/target/old/c['case'];marker=root/'result.json'
        if marker.exists():
            m=read(marker)
            expected=c['W_source_sha256'] if mode=='W' else c['RAW_source_sha256']
            assert m['source_sha256']==c['CZI_SHA256'] and m['artifact_sha256']==expected
            assert m['core_z']==c['core_z'] and m['spacing']==c['spacing'] and m['target']==target
            assert m['normalization']==c['normalization'][mode+'_'+target] and m['weights_sha256']==weights
            original=read(ARCH/(mode+'-GPU-RUNTIME.json'));assert original['profile']==xy_protocol.PROFILE
            path=checked(root/'labels.npz',m['labels_sha256'])
            with np.load(path,allow_pickle=False) as a:labels=a['labels'][[m['source_z'].index(z) for z in c['source_z']]]
            assert labels.dtype==np.uint32 and labels.shape==image.shape
            return labels,dict(kind='VERIFIED_ARCHIVED_XY',result=str(marker),result_sha256=file_hash(marker),labels_sha256=file_hash(path),runtime=original['actual'])
    if model=='A' and c['animal'] in (study_value('check_run.l92c38'),study_value('check_run.l92c49')) and mode=='W':
        root=PAIR/'evaluation/units'/target/'POOLED'/c['case'];marker=root/'result.json'
        if marker.exists():
            m=read(marker);p=m['input']
            assert p['weights_sha256']==weights and p['W_SHA256']==c['W_source_sha256'] and p['CZI_SHA256']==c['CZI_SHA256']
            assert p['normalization']==c['normalization']['W_'+target]
            path=checked(root/'masks.npz',m['mask_archive_sha256'])
            with np.load(path,allow_pickle=False) as a:
                assert a['source_Z'].tolist()==c['source_z'];labels=a['XY']
            assert labels.dtype==np.uint32 and labels.shape==image.shape
            return labels,dict(kind='VERIFIED_ARCHIVED_A_XY',result=str(marker),result_sha256=file_hash(marker),labels_sha256=file_hash(path))
    return None,None


def g0(xy,c,run):
    z=c['source_z'];g=XV.grid(list(xy.shape),z,c['spacing'],[z.index(i) for i in c['core_z']])
    params=profiles.profile('G0',c['spacing'],environment='REAL')['parameters']
    nodes,index=graph.components(xy,g);edges=graph.candidates(nodes,index,params,lambda:boundary(run))
    solution=graph.pairwise(nodes,edges,params,lambda:boundary(run));assert solution['state']=='COMPLETE'
    volume,_=graph.assign(nodes,index,edges,solution);assert np.array_equal(volume>0,xy>0)
    return volume,dict(method='G0',recipe_sha256=profiles.RECIPE_SHA,parameters=params,
        nodes=len(nodes),edges=len(edges),selected=len(solution['selected']),source_z=z,
        CHECK_used_for_selection=False)


def common_p10(labels,c,target,guard):
    # CHECK GT exists on nine acquired planes. Both operands are cropped to those
    # planes before complete-object tests; context-only completion is not inferred.
    support=np.ones(labels.shape,bool)
    geometry=dict(shape_zyx=list(labels.shape),source_z=c['core_z'],spacing_zyx_um=c['spacing'])
    grid=_acquired_grid(geometry)
    channels={}
    for t in TARGETS:
        u=dict(project_id=c['animal'],scene_id=c['scene'],target=t,unit_key=c['case']+'-'+t,grid=grid,
               native=dict(registration='VERIFIED_SAME_SOURCE_SCENE_AXES',spacing_zyx_um=c['native_pitch'][t],coordinate_error_xyz_um=[0.,0.,0.]))
        channels[t]=Channel(u,support,labels if t==target else np.zeros_like(labels))
    prepared=prepare(channels,guard)
    # prepare(details=False) deliberately omits the expensive parent projection.
    # All CHECK supports here are verified full rectangles: this is the same
    # intersection used by canonical _parent, with its analytic physical volume.
    assert prepared.registered and all(support.all() for support in [c.observed for c in channels.values()])
    frames=[g['frame'] for g in prepared.guards.values()];assert all(f is not None for f in frames)
    lo=np.max([f['lower_xyz_um'] for f in frames],axis=0);hi=np.min([f['upper_xyz_um'] for f in frames],axis=0)
    frame=dict(lower_xyz_um=lo.tolist(),upper_xyz_um=hi.tolist(),empty=bool(np.any(hi<=lo)))
    v=float(np.prod(np.maximum(hi-lo,0)))
    ids=[r['id'] for r in prepared.records[target] if r['guard']['eligible'] is True and point_inside(r['context']['anchor_xyz_um'],frame)]
    own=measure_reference(labels,support,geometry,c['native_pitch'][target],guard,target)
    assert v>0 and set(ids)<=set(own['IDs'])
    return dict(IDs=ids,N=len(ids),V_um3=v,frame=frame,guard_id=guard['id'],own_channel=own,
                scope='COMMON_THREE_CHANNEL_P10_ON_GT_NINE_ACQUIRED_PLANES')


def accept(run,inputs,logical,c,model,xy,origin,unit,key):
    boundary(run);target=logical['target'];indices=[c['source_z'].index(z) for z in c['core_z']]
    volume,assembly=g0(xy,c,run);core=volume[indices]
    arrays=checked(run/'check/inputs'/c['case']/'arrays.npz',c['arrays_sha256'])
    with np.load(arrays,allow_pickle=False) as a:truth=a['GT_'+target];support=a['SUPPORT_'+target]
    assert truth.dtype==np.uint32 and truth.shape==core.shape and support.all()
    scores2=metrics.evaluate(truth,xy[indices],support,c['spacing'],'XY')
    scores3=metrics.evaluate(truth,core,support,c['spacing'],'CHECK_3D')
    guard=read(run/'common-profile-verified.json');assert guard['id']==inputs['guard_id']==GUARD_ID
    truth_p=common_p10(truth,c,target,guard);pred_p=common_p10(core,c,target,guard)
    assert truth_p['frame']==pred_p['frame'] and truth_p['V_um3']==pred_p['V_um3']
    delta=pred_p['N']-truth_p['N'];v=truth_p['V_um3']
    unit.mkdir(parents=True,exist_ok=True);npz(unit/'masks.npz',XY=xy,labels3D=volume,source_Z=np.array(c['source_z']),core_Z=np.array(c['core_z']))
    result=dict(schema='article.check-field/1',key=key,logical=logical,intake_id=inputs['id'],source_sha256=SOURCE,
        case=c['case'],biological_unit_id=c['animal'],scene_id=c['scene'],target=target,variant=logical['model']+'_'+logical['input'],
        metric_xy=scores2,metric_3d=scores3,assembly=assembly,
        P10=dict(N_GT=truth_p['N'],N_prediction=pred_p['N'],signed_count_error=delta,absolute_count_error=abs(delta),
            V_um3=v,signed_density_error=1e9*delta/v,GT=truth_p,prediction=pred_p),
        input=dict(CZI_SHA256=c['CZI_SHA256'],arrays_sha256=c['arrays_sha256'],weights_sha256=model['sha256'],
            normalization=c['normalization'][logical['input']+'_'+target],GT_sha256=c['GT_source_sha256']),
        origin=origin,masks_sha256=file_hash(unit/'masks.npz'),CHECK_used_for_selection=False,
        reference_status='ARCHIVAL_MODEL_ASSISTED_NOT_INDEPENDENT_V03',scientific_qualification=False,
        operator_sha256=file_hash(Path(__file__)))
    atomic_json(unit/'result.json',result)
    print('CHECK_ACCEPTED',c['case'],target,logical['model'],logical['input'],origin['kind'],scores3['AP50'],flush=True)
    return result


def training_finished(run):
    return all((run/'receipts'/f'queue-{slot}.json').exists() and read(run/'receipts'/f'queue-{slot}.json').get('state')=='COMPLETE' for slot in (1,2))


def worker(run,slot,cache_only=False):
    inputs=read(checked(run/'check/inputs.json',read(run/'check/ready.json')['sha256']))
    assert inputs['source']==SOURCE and qualification.code_identity()==SOURCE
    spec=dict(schema='article.check-plan/1',inputs_id=inputs['id'],guard_id=inputs['guard_id'],
        operator_sha256=file_hash(Path(__file__)),assembly_recipe_sha256=profiles.RECIPE_SHA,
        existing_xy_index_sha256=file_hash(run/'check/existing-xy.json'),
        inference_profile=xy_protocol.PROFILE,roster=roster(inputs),CHECK_used_for_selection=False)
    spec['id']=digest(spec);plan=run/'check/plan.json'
    if plan.exists():assert read(plan)==spec,'Changed CHECK plan requires new generation'
    else:atomic_json(plan,spec)
    dataset=run/'check/inference-dataset';dataset.mkdir(exist_ok=True)
    if not (dataset/'dataset.json').exists():atomic_json(dataset/'dataset.json',dict(targets={},sources=[],input_sha256=inputs['id']))
    cases={c['case']:c for c in inputs['cases']};catalog_rows=catalog(run,inputs)
    models={(m['key'],m['target']):m for m in catalog_rows}
    profile=None;lease=None;backend=None;opened=None
    pending=[];accepted=[]
    try:
        for logical in spec['roster']:
            group={k:logical[k] for k in ('target','input','model')}
            if not cache_only and int(digest(group)[:study_value('check_run.l195c53')],study_value('check_run.l195c56'))%2!=slot-1:continue
            boundary(run);c=cases[logical['case']];model=models[logical['model'],logical['target']]
            if not model['sha256']:
                pending.append(dict(logical,reason='WAIT_COMMITTED_MODEL'));continue
            key=digest(dict(plan=spec['id'],logical=logical,weights=model['sha256'],input=c['arrays_sha256']))
            unit=run/'check/units'/key
            if (unit/'result.json').exists():
                r=read(unit/'result.json');assert r['key']==key and r['logical']==logical
                checked(unit/'masks.npz',r['masks_sha256']);accepted.append(key);continue
            unit.mkdir(parents=True,exist_ok=True)
            with (unit/'writer.lock').open('ab') as lock:
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:continue
                with np.load(checked(run/'check/inputs'/c['case']/'arrays.npz',c['arrays_sha256']),allow_pickle=False) as a:
                    image=a[logical['input']+'_'+logical['target']]
                xy,origin=reuse_pair(run,c,logical['target'],logical['model'],logical['input'],image,model['sha256'])
                if xy is None and cache_only:continue
                if xy is None:
                    if not training_finished(run):raise RuntimeError('CHECK_GPU_DEPENDENCY_NOT_TERMINAL')
                    if profile is None:
                        profile=next(p for p in read(EARLY[study_value('check_run.l215c59')]/'execution/profiles.json') if p['id']==f'a10-1w-{slot}')
                        os.environ.update(CUDA_VISIBLE_DEVICES=profile['gpu_uuid'],CUBLAS_WORKSPACE_CONFIG=':4096:8')
                        qualification.require_qualification(EARLY[study_value('check_run.l217c66')]/'execution',profile,'CHECK_XY_2D')
                        lease,admission=resources.admit(run,profile,'CHECK_XY_2D');runtime=qualification.runtime_inventory(profile)
                        atomic_json(run/'check'/f'runtime-{slot}.json',dict(profile=profile,runtime=runtime,admission=admission))
                    want=logical['target'],model['sha256']
                    if opened!=want:
                        if backend:backend.close()
                        backend=xy_backend.FullBackend(Path(inputs['base']['path']),dataset,logical['target'],runtime,
                            profile=profile,boundary=lambda:boundary(run))
                        backend.open_weights(checked(Path(model['path']),model['sha256']),model['sha256']);opened=want
                    xy=backend.prediction(image,unit/'planes',dict(case=c['case'],input=c['arrays_sha256'],kind=logical['input']),
                        source_z=c['source_z'],capture_logits=False)
                    origin=dict(kind='NEW_CHECK_XY_NO_GRADIENTS',runtime=runtime,profile_sha256=digest(profile))
                accept(run,inputs,logical,c,model,xy,origin,unit,key);accepted.append(key)
        state='CACHE_PASS_COMPLETE' if cache_only else 'COMPLETE' if not pending else 'WAIT_MODELS'
        atomic_json(run/'check'/('cache-progress.json' if cache_only else f'progress-{slot}.json'),
                    dict(state=state,accepted=len(accepted),pending=pending,plan_id=spec['id'],utc=time.time()))
    finally:
        if backend:backend.close()
        if lease:lease.close()


if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('run',type=Path);ap.add_argument('--slot',type=int,choices=[1,2],default=1);ap.add_argument('--cache-only',action='store_true')
    a=ap.parse_args();signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop);worker(a.run,a.slot,a.cache_only)
