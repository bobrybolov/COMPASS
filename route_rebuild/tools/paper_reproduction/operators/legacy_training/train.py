"""Separate, real D04 pooled XY computation, using the existing COMPASS training engine."""
from study_inputs import study_value
from collections import Counter
from functools import lru_cache
from pathlib import Path
from uuid import UUID, uuid5
import os
import shutil
import signal
import subprocess
import sys
import time

import numpy as np

from czi_route import experiment_manager as objects, learning_backend, learning_data, learning_models
from czi_route import learning_protocol, learning_resources
from czi_route.core import MODEL_SHA256,TARGETS,atomic_json,file_hash,RouteError
from czi_route.learning_engine import Engine
from czi_route.remote_contracts import digest,read_json
from czi_route.server import qualification,resources
from czi_route.server.control import Boundary
from czi_route.training_plan import explicit_normalization

EXPERIMENT=study_value('legacy_training/train.l24c11')
RECIPE=learning_protocol.MULTIPROJECT_RECIPE
SIX=Path(study_value('legacy_training/train.l26c9'))
BASE=Path(study_value('legacy_training/train.l27c10'))
PHASE='FINETUNE_XY_FIXED_100'
ROOT=Path(__file__).resolve().parent
JOB=ROOT/'run'
INPUT=ROOT/'train-intake'
STOP={'value':False}
START=time.time()


def boundary():
    if STOP['value'] or (ROOT/'PAUSE').is_file():
        raise Boundary('PAUSED')
    if shutil.disk_usage(ROOT).free < 2*study_value('legacy_training/train.l39c40')**3:
        raise Boundary('PAUSED_DISK')


def source_spec(row):
    a=Path(row['W']['path'])
    assert a.resolve().is_relative_to(study_value('legacy_training/train.l45c38')) or a.resolve().is_relative_to(study_value('legacy_training/train.l45c93'))
    assert file_hash(a)==row['W']['sha256']
    # P05 publishes one full acquired W volume on the physical XY512 grid.
    with np.load(a,allow_pickle=False) as data:
        stack=data['W_'+row['target']]
    assert stack.dtype==np.float32 and stack.shape==(len(row['native_z']),study_value('legacy_training/train.l50c74'),study_value('legacy_training/train.l50c78')) and np.isfinite(stack).all()
    z=row['z']
    context=[v for v in row['native_z'] if z[0]-2<=v<=z[-1]+2]
    context_image=stack[[row['native_z'].index(v) for v in context]]
    lo,hi=np.percentile(context_image.astype(np.float64),[1.,99.8],method='linear')
    assert lo<hi
    context_image=explicit_normalization(context_image,float(lo),float(hi),clip=True)
    ix=[context.index(v) for v in z]
    image=context_image[ix]
    t=INPUT/row['GT_array_file']
    assert file_hash(t)==row['GT_array_sha256']
    with np.load(t,allow_pickle=False) as h:
        labels,support=h['labels'],h['support']
    assert np.count_nonzero(labels)==row['foreground_voxels'] and int(support.min())==1
    project={'project_id':row['project_id'],'biological_unit_id':row['animal']}
    prov=dict(**row['GT'], W_sha256=row['W']['sha256'],
              preparation_sha256=row['W']['publication_sha256'], model_input='CANONICAL_PROCESSED_W',
              physical_selector=row['select'],CZI_sha256=row['source_sha256'],
              normalization=dict(P1=float(lo),P99_8=float(hi),source_Z=context))
    s=learning_data.write_source(JOB/'pool',project,row['scene'],row['target'],'TRAIN',
           image,labels,support,environment='REAL',
           geometry=dict(source_z=z,spacing_zyx_um=row['spacing'],context_source_z=context,core_indices=ix),
           native_identity=digest(dict(CZI_sha256=row['source_sha256'],physical_selector=row['select'])),
           provenance=prov,context_image=context_image)
    s['id']=digest(s)
    s['case']=row['animal']+' '+row['name']
    return s


def make_plan(inventory, profile, runtime):
    p=JOB/'plan.json'
    train_sha=file_hash(INPUT/'TRAIN.json')
    if p.exists():
        plan=read_json(p)
        assert plan['train_intake_sha256']==train_sha and plan['execution_profile']==profile
        assert plan['runtime']==runtime and plan['recipe']==RECIPE and plan['source_hash']==qualification.code_identity()
        for a in plan['sources']:
            objects.checked(JOB/'pool',a['data'])
        for b in plan['initializations'].values():
            objects.checked(JOB/'pool',b[0]['weights'])
        return plan
    source_rows=inventory['rows']
    assert len(source_rows)==study_value('legacy_training/train.l92c29') and all(s['role']=='TRAIN' for s in source_rows)
    assert all(Counter(s['animal'] for s in source_rows if s['target']==t)=={study_value('legacy_training/train.l93c77'):2,study_value('legacy_training/train.l93c90'):2} for t in TARGETS)
    estimate=learning_resources.estimate(BASE.stat().st_size,len(TARGETS),
                    source_bytes=1024**3)
    atomic_json(JOB/'disk-estimate.json',learning_resources.preflight(JOB,estimate))
    sources=[source_spec(row) for row in source_rows]
    assert len({s['id'] for s in sources})==study_value('legacy_training/train.l98c44') and len({s['native_identity'] for s in sources})==study_value('legacy_training/train.l98c97')
    a=objects.capture(JOB/'pool',BASE,expected_sha256=MODEL_SHA256)
    initializations={t:[dict(model_id=None,weights=a,
                             ancestry=dict(source_identities=[],biological_units=[],history_known=True),
                             trained_biological_units=[])] for t in TARGETS}
    plan=dict(schema='compass.experiment-learning-run/2',experiment_id=EXPERIMENT,
              run_id=str(uuid5(UUID(EXPERIMENT),str(ROOT))),route='XY',mode='FIXED_100',
              seed=inventory['seed'],targets=list(TARGETS),model_engine='FULL_CPSAM',
              data_environment='REAL',source_hash=qualification.code_identity(),
              recipe=RECIPE,recipe_sha256=digest(RECIPE),sources=sources,initializations=initializations,
              folds={t:[] for t in TARGETS},runtime=runtime,execution_profile=profile,
              train_intake_sha256=train_sha,only_gradient_role='TRAIN',CHECK_used_for_selection=False,
              scientific_qualification=False,purpose='ISOLATED_JOINT_4_TRAIN_2_BIOLOGICAL_UNITS')
    for t in TARGETS:
        d=learning_protocol.dose([r for r in sources if r['target']==t],'XY',recipe=RECIPE)
        assert d['updates_per_epoch']==study_value('legacy_training/train.l113c39')
    atomic_json(p,plan)
    atomic_json(JOB/'plan-commit.json',dict(sha256=file_hash(p),plan_digest=digest(plan)))
    return plan


def run():
    assert ROOT.parent==Path(study_value('legacy_training/train.l120c29')) and ROOT.name.startswith('snc-pooled-4train-')
    assert file_hash(BASE)==MODEL_SHA256
    JOB.mkdir(exist_ok=True)
    inventory=read_json(INPUT/'TRAIN.json')
    parent=next(p for p in read_json(SIX/'execution/profiles.json') if p['id']=='a10-6w-1')
    assert PHASE in parent['operations'] and parent['python']==sys.executable
    dev,=resources.gpu_inventory()
    os.environ['CUDA_VISIBLE_DEVICES']=dev['uuid']
    os.environ['CUBLAS_WORKSPACE_CONFIG']=':4096:8'
    profile=dict(parent,id='snc-4train-pooled-a10',gpu_uuid=dev['uuid'],driver_version=dev['driver'],
                 operations=[PHASE])
    signal.signal(signal.SIGTERM,lambda *_: STOP.update(value=True))
    signal.signal(signal.SIGINT,lambda *_: STOP.update(value=True))
    if subprocess.check_output(['nvidia-smi','--query-compute-apps=pid','--format=csv,noheader']).strip():
        raise RuntimeError('GPU already has an active computation')
    lease,available=resources.admit(ROOT,profile,PHASE)
    with lease:
        runtime=qualification.runtime_inventory(profile)
        atomic_json(JOB/'runtime.json',dict(actual=runtime,resources=available,profile=profile))
        print('GPU_READY',dev['name'],available['actual'],flush=True)
        boundary()
        plan=make_plan(inventory,profile,runtime)

        last={'at':0.,'committed':dict.fromkeys(TARGETS,0)}
        def progress(**kw):
            t=kw['target']
            phase=kw['stage']
            if phase=='FINAL' and time.monotonic()-last['at']<study_value('legacy_training/train.l147c62') and kw.get('update',0)%36:
                return
            if phase=='CHECKPOINT_SAVED':
                last['committed'][t]=kw['update']
            if phase=='FINAL_MODEL_READY':
                last['committed'][t]=study_value('legacy_training/train.l152c37')
            last['at']=time.monotonic()
            value=dict(utc_timestamp=time.time(),elapsed=time.time()-START,**kw)
            atomic_json(JOB/'progress.json',value)
            atomic_json(JOB/'progress'/ (t+'.json'),value)
            update=kw.get('update',0)
            if (phase=='FINAL' and (update==1 or update%study_value('legacy_training/train.l158c56')==0)) or phase in ('FINAL_MODEL_READY','CHECKPOINT_SAVED'):
                print(phase,t,update,kw.get('total'),kw.get('loss'),round(time.time()-START,1),flush=True)

        training=learning_data.prepare(JOB/'pool',plan['sources'],JOB/'dataset','XY',
                                      boundary=boundary,progress=progress)
        assert training['CHECK_arrays_read']==0 and set(training['targets'])==set(TARGETS)
        study=JOB/'models.json'
        summary=read_json(study) if study.exists() else {}
        for target in TARGETS:
            boundary()
            folder=JOB/'targets'/target
            if (folder/'model-commit.json').exists():
                card=learning_models.accept(folder,plan)
            else:
                def factory(initial):
                    return learning_backend.FullBackend(objects.checked(JOB/'pool',initial['weights']),
                            initial['weights']['sha256'],JOB/'pool',JOB/'dataset',target,'XY',runtime,
                            execution_profile=profile,boundary=boundary,progress=progress,recipe=RECIPE)
                e=Engine(folder,plan,target,factory,intent=lambda:'PAUSED' if STOP['value'] or (ROOT/'PAUSE').exists() else None,
                         progress=progress)
                out=e.run()
                assert out['state']=='FINAL_MODEL_READY'
                card=learning_models.accept(folder,plan)
            assert card['epochs']==study_value('legacy_training/train.l181c35') and card['updates']==study_value('legacy_training/train.l181c60') and len(card['source_TRAIN'])==study_value('legacy_training/train.l181c96')
            summary[target]=dict(card_file=str((folder/'model-card.json').relative_to(JOB)),
                                 card_sha256=file_hash(folder/'model-card.json'),weights_sha256=card['sha256'],
                                 epochs=card['epochs'], updates=card['updates'])
            atomic_json(study,summary)
        atomic_json(ROOT/'TRAIN_COMPLETE.json',dict(models=summary,plan_sha256=file_hash(JOB/'plan.json'),
                    CHECK_arrays_read=0,models_complete=len(summary),duration_seconds=time.time()-START))
        print('THREE_POOLED_MODELS_VERIFIED',flush=True)


if __name__=='__main__':
    try:
        run()
    except Boundary as err:
        atomic_json(ROOT/'TRAIN_HELD.json',dict(state=str(err),time=time.time()))
        raise
    except BaseException as err:
        atomic_json(ROOT/'TRAIN_ERROR.json',dict(error_type=type(err).__name__,error=str(err),time=time.time(),
                    errno=getattr(err,'errno',None),code=getattr(err,'code',None)))
        raise
