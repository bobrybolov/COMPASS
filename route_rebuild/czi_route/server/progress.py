"""Bounded metadata-only live progress, tied to the worker's attempt/fence."""
import time
from pathlib import Path
from ..core import TARGETS
from ..operation_progress import SCHEMA,work_row,legacy_snapshot,TRAINING,XY_TRAINING
from ..remote_contracts import read_json,require,identifier,digest

def identity(request,unit_key=None):
    return dict(job_id=request.get('job_id'),attempt_id=Path(request['attempt']).name if request.get('attempt') else None,
                fence=request.get('fence'),spec_hash=request.get('spec_hash'),unit_key=unit_key)

def _read(path,job,*,key=None):
    if not path.is_file() or path.is_symlink() or path.stat().st_size>256*1024:return None
    try:value=read_json(path)
    except (OSError,ValueError):return None
    if not isinstance(value,dict):return None
    binding=value.get('_identity')
    if binding:
        if job.get('spec') and binding.get('spec_hash')!=digest(job['spec']):return None
        if binding.get('job_id')!=job['id'] or binding.get('attempt_id')!=job.get('attempt') or binding.get('fence')!=job.get('fence') or binding.get('unit_key')!=key:return None
    elif job.get('fence',0)>1:return None
    return value

def snapshot(store,id_,*,kind='BATCH',after=-1,limit=32):
    identifier(id_);require(kind in ('BATCH','JOB') and type(after) is int and after>=-1 and type(limit) is int and 1<=limit<=64)
    if kind=='JOB':
        job=store.job(id_);progress=_read(store.root/'jobs'/id_/'progress.json',job);checkpoint=_read(store.root/'jobs'/id_/'checkpoint.json',job)
        clean=dict(job,progress=progress,checkpoint=checkpoint);value=legacy_snapshot(clean)
        value['rows']=[work_row(job['spec']['operation'],progress,checkpoint,state=job['state'],environment=job['spec']['environment_kind'])]
        value['detail']='ATTEMPT_BOUND' if progress and progress.get('_identity') else 'WAIT_FRESH_PROGRESS'
        return value
    from .batches import Batches
    batch=Batches(store).get(id_);op=batch['spec']['operation'];rows=[]
    dispatches={d['id']:d for d in batch['dispatches']};paged=[u for u in batch['units'] if u['ordinal']>after][:limit];selected=list(paged)
    if after==-1:
        seen={u['key'] for u in selected}
        selected += [u for u in batch['units'] if u['state'] in ('ASSIGNED','RUNNING','LAUNCHING','PAUSING') and u['key'] not in seen][:64]
    jobs={}
    for u in selected:
        args=u['definition']['request'];comparison=args.get('comparison',{});args=args.get('application',args);p=None;c=None;dispatch=dispatches.get(u['dispatch']);job=None
        if dispatch and dispatch['job']:
            if dispatch['job'] not in jobs:jobs[dispatch['job']]=store.job(dispatch['job'])
            job=jobs[dispatch['job']]
            folder=store.root/'jobs'/job['id']/'units'/u['key']
            p=_read(folder/'progress.json',job,key=u['key']);c=_read(folder/'checkpoint.json',job,key=u['key'])
        state={'ASSIGNED':job['state'] if job else 'QUEUED','DONE':'SUCCEEDED'}.get(u['state'],u['state'])
        row=work_row(op,p,c,key=u['key'],target=args.get('target'),scene=args.get('check_source_id',args.get('scene_id',args.get('scene',args.get('cases',[{}])[0].get('scene',{}).get('id')))),state=state,environment=batch['spec']['environment_kind'])
        row['arm_id']=comparison.get('arm_id');row['ordinal']=u['ordinal'];row['attempt_id']=job.get('attempt') if job else None;row['fence']=job.get('fence') if job else None
        row['profile']=dispatch.get('profile') if dispatch else None;row['error']=u.get('error')
        if u['state']=='DONE':row['result_ready']=True
        rows.append(row)
    counts=batch['progress'];model_count=sum(len(u.get('result',{}).get('models',[])) for u in batch['units'] if u['state']=='DONE' and u.get('result') and isinstance(u['result'].get('models'),list))
    no_gain=sum(any(v.get('state')=='NO_INNER_GAIN' for v in u.get('result',{}).get('target_outcomes',[])) for u in batch['units'] if u.get('result'))
    training=op in TRAINING or op in XY_TRAINING
    unit='models' if training else 'scenes' if op=='SUITABILITY_RANK3' else 'scene_channel_arms' if op=='COMPARE_ABC' else 'scene_channels'
    value=dict(schema=SCHEMA,id=id_,kind='BATCH',operation=op,state=batch['state'],environment_kind=batch['spec']['environment_kind'],
                server_id=store.identity['server_id'],workspace_id=store.identity['workspace_id'],source_hash=batch['spec']['source_hash'],
                scope=dict(done=model_count if training else counts['completed'],total=counts['total'],unit=unit,states=counts['states'],no_gain_targets=no_gain,registered_scene_total=len(batch['spec'].get('registered_scene_ids',[])) or None),rows=rows,
                observed_at=time.time(),detail='ATTEMPT_BOUND_UNITS',next_after=paged[-1]['ordinal'] if paged and paged[-1]['ordinal']<counts['total']-1 else None)
    if op=='ASSEMBLE_XY_3D':
        value['pipeline']=dict(schema='compass.xy-volume-progress/1',project_id=batch['spec']['project_id'],scope='SERVER_COMPUTE_ONLY',computed_units=counts['completed'],expected_units=counts['total'],
                               queued_units=sum(u['state'] in ('QUEUED','PENDING') for u in batch['units']),accepted_units=None,verified_on_receiver=None,
                               complete_three_channel_stacks=None,receiver_reason='CLIENT_RETURN_RECEIPTS_REQUIRED',observed_at=value['observed_at'],progress_is_acceptance=False)
    return value
