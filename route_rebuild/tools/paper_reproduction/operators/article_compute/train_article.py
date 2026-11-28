"Study-dependent module description is in the Dataset."
from study_inputs import study_value
import argparse
import fcntl
import json
import os
import shutil
import signal
import time
from pathlib import Path

from intake import EARLY, PAIR, PARENT_SHA, SOURCE, checked, read
from czi_route.core import MODEL_SHA256, TARGETS, atomic_json, file_hash
from czi_route.learning_backend import FullBackend
from czi_route.learning_protocol import MULTIPROJECT_RECIPE as RECIPE, dose, learning_rate, seed
from czi_route.remote_contracts import digest
from czi_route.server import qualification, resources

STOP = False
GIB = 1024**3


def stop(*_):
    global STOP
    STOP = True


def profile_for(slot):
    workspace = EARLY[study_value('train_article.l28c22')]/'execution'
    profile = next(p for p in read(workspace/'profiles.json') if p['id']==f'a10-1w-{slot}')
    os.environ.update(CUDA_VISIBLE_DEVICES=profile['gpu_uuid'], CUBLAS_WORKSPACE_CONFIG=':4096:8')
    qualification.require_qualification(workspace,profile,'FINETUNE_XY_FIXED_100')
    if qualification.code_identity()!=SOURCE:
        raise ValueError('Wrong COMPASS source')
    return profile


def proof(run, slot):
    from czi_route.learning_neural_probe import run as verify_warm_start
    import tempfile
    profile=profile_for(slot)
    lease,_=resources.admit(run,profile,'FINETUNE_XY_FIXED_100')
    base=PAIR/'run/pool/objects'/MODEL_SHA256
    with lease, tempfile.TemporaryDirectory(prefix=f'probe-{slot}-',dir=run) as tmp:
        result=verify_warm_start(Path(tmp)/'trial',base,execution_profile=profile,recipe=RECIPE)
        if not all(result.get(k) is True for k in ('custom_weights_loaded','optimizer_reset','full_state_restored','warm_update_finite')):
            raise RuntimeError('Warm start or exact resume failed')
        atomic_json(run/'receipts'/f'gpu-{slot}.json',dict(scope='ISOLATED_ARTICLE_XY',evidence=result,
            device=profile['gpu_uuid'],profile_sha256=digest(profile),code=SOURCE,
            boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            runtime=qualification.runtime_inventory(profile),recipe_sha256=digest(RECIPE)))


def limits(run):
    return read(run/'receipts/lease.json')['unix_deadline']


def save_state(backend, dest, step, key, target_seed, runtime, initial_sha):
    if shutil.disk_usage(dest).free < backend.checkpoint_bytes()+2*GIB:
        raise RuntimeError('Insufficient room to publish a verified checkpoint')
    staged=dest/'next-state.pt'
    meta=dict(schema='compass.learning-full-state/1',plan_sha256=key,fold='FINAL',update=step,
              seed=target_seed,runtime=runtime,initial_sha256=initial_sha,sampler=RECIPE['sampler'],
              recipe_sha256=digest(RECIPE),controller={})
    backend.save_checkpoint(staged,meta)
    path=dest/f'state-{step}.pt'
    staged.replace(path)
    receipt=dict(file=path.name,sha256=file_hash(path),update=step)
    atomic_json(dest/'history'/f'{step}.json',receipt)
    atomic_json(dest/'resume.json',receipt)
    for stale in dest.glob('state-*.pt'):
        if stale!=path:
            stale.unlink()
    return receipt


def publish_model(backend,dest,step,spec):
    tmp=dest/'next-model.pt'
    backend.save_weights(tmp)
    filename=f'model-{step}.pt'
    p=dest/filename
    tmp.replace(p)
    row=dict(**spec,update=step,weights_file=filename,weights_sha256=file_hash(p))
    atomic_json(dest/f'model-{step}.json',row)


def train_one(run,slot,branch,target):
    profile=profile_for(slot)
    keydata=read(run/'inputs.json')
    intake_id=keydata.pop('id')
    ready=read(run/'inputs-ready.json')
    if intake_id!=digest(keydata) or ready['id']!=intake_id:
        raise ValueError('Inputs do not match frozen cohort')
    checked(run/'dataset/dataset.json',ready['dataset_sha256'])
    receipt=read(run/'receipts'/f'gpu-{slot}.json')
    runtime=qualification.runtime_inventory(profile)
    if (receipt['profile_sha256'], receipt['runtime'], receipt['boot'])!=(digest(profile),runtime,Path('/proc/sys/kernel/random/boot_id').read_text().strip()):
        raise ValueError('Device proof is stale')
    parents={study_value('train_article.l98c13'),study_value('train_article.l98c24')}
    sources=[s for s in keydata['sources'] if s['target']==target and (branch!='D' or s['biological_unit_id'] in parents)]
    if len(sources)!=(study_value('train_article.l100c22') if branch=='D' else study_value('train_article.l100c44')) or any(s['role']!='TRAIN' for s in sources):
        raise ValueError('Wrong training cohort')
    initial_sha=MODEL_SHA256 if branch=='B' else PARENT_SHA[target]
    initial=checked(Path(keydata['base'] if branch=='B' else keydata['parents'][target]),initial_sha)
    ids=sorted(s['id'] for s in sources)
    n=dose(sources,'XY',recipe=RECIPE)['updates_per_epoch']
    end=study_value('train_article.l106c8') if branch=='B' else study_value('train_article.l106c33')
    target_seed=seed(42,target,'FINAL')
    spec=dict(branch=branch,target=target,initial_sha256=initial_sha,intake_id=intake_id,TRAIN=ids,
        source=SOURCE,article_operator=file_hash(Path(__file__)),recipe_sha256=digest(RECIPE),updates=end,
        updates_per_epoch=n,seed=target_seed,lr_schedule_updates_per_epoch=36,optimizer_restart=True,
        training_input='W',CHECK_arrays_read=0,runtime=runtime)
    key=digest(spec)
    dest=run/'training'/branch/target
    dest.mkdir(parents=True,exist_ok=True)
    with (dest/'writer.lock').open('ab') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (dest/'plan.json').exists() and read(dest/'plan.json')!=spec:
            raise ValueError('Existing job has different inputs, source or device')
        atomic_json(dest/'plan.json',spec)
        if (dest/'complete.json').exists():
            model=read(dest/f'model-{end}.json')
            checked(dest/model['weights_file'],model['weights_sha256'])
            return
        lease,_=resources.admit(run,profile,'FINETUNE_XY_FIXED_100')
        with lease:
            backend=FullBackend(initial,initial_sha,run/'pool',run/'dataset',target,'XY',runtime,execution_profile=profile,recipe=RECIPE)
            previous=read(dest/'resume.json') if (dest/'resume.json').exists() else None
            state=checked(dest/previous['file'],previous['sha256']) if previous else None
            start=previous['update'] if previous else 0
            backend.open('FINAL',state,target_seed,key)
            if backend.loaded_update!=start:
                raise ValueError('Unexpected resume step')
            try:
                # A crash between state commit and model export must also recover the named B midpoint.
                releases={study_value('train_article.l135c26'),end}
                if start in releases and not (dest/f'model-{start}.json').exists():
                    publish_model(backend,dest,start,spec)
                for k in range(start,end):
                    if STOP or time.time()>limits(run)-study_value('train_article.l139c55') or (run/'PAUSE').exists():
                        if k!=start and (not previous or k!=previous['update']):
                            save_state(backend,dest,k,key,target_seed,runtime,initial_sha)
                        atomic_json(dest/'progress.json',dict(state='PAUSED',update=k,total=end))
                        raise SystemExit(75)
                    lr=learning_rate(k,36,recipe=RECIPE)
                    result=backend.update(ids,k,target_seed,lr)
                    step=k+1
                    if step==1 or step%study_value('train_article.l147c39')==0:
                        atomic_json(dest/'progress.json',dict(state='TRAINING',update=step,total=end,lr=lr,
                              loss=result['loss'],timestamp=time.time(),GPU=profile['gpu_uuid']))
                    if step%(study_value('train_article.l150c29')*n)==0 or step in releases:
                        previous=save_state(backend,dest,step,key,target_seed,runtime,initial_sha)
                    if step in releases:
                        publish_model(backend,dest,step,spec)
                for k in releases:
                    model=read(dest/f'model-{k}.json')
                    checked(dest/model['weights_file'],model['weights_sha256'])
                atomic_json(dest/'complete.json',dict(plan_sha256=key,updates=end,milestones=sorted(releases)))
                atomic_json(dest/'progress.json',dict(state='COMPLETE',update=end,total=end))
                # The final inference weights and history are durable. This experiment
                # has no continuation from a terminal optimizer in its design.
                if previous and previous['update']==end:
                    atomic_json(dest/'terminal-state.json',dict(released=previous,
                        reason='ALL_PRESCRIBED_UPDATES_AND_INFERENCE_WEIGHTS_VERIFIED'))
                    (dest/previous['file']).unlink(missing_ok=True)
            finally:
                backend.close()


if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('run',type=Path)
    ap.add_argument('slot',type=int,choices=(1,2))
    ap.add_argument('operation',choices=('proof','B','C','D'))
    ap.add_argument('target',nargs='?',choices=TARGETS)
    a=ap.parse_args()
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    if time.time()>=limits(a.run) or (a.run/'PAUSE').exists():
        raise SystemExit(75)
    if a.operation=='proof':
        proof(a.run,a.slot)
    else:
        if a.target is None:
            ap.error('training requires a channel')
        train_one(a.run,a.slot,a.operation,a.target)
