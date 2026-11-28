"""Named progress values. A missing measurement is never a zero or completion."""
from __future__ import annotations
import math,time
from .core import TARGETS

SCHEMA='compass.operation-progress/1'
TRAINING=('FINETUNE_FIXED_50','FINETUNE_ADAPTIVE')
XY_TRAINING=('FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE')

def number(value):
    return value if type(value) in (int,float) and math.isfinite(value) and value>=0 else None

def work_row(operation,progress,checkpoint,*,key='',target=None,scene=None,state='RUNNING',environment='REAL',expected=None):
    p=progress or {};c=checkpoint or {};target=p.get('target') or target
    done,total=number(p.get('completed')),number(p.get('total'))
    stage=p.get('stage','WAITING_FOR_PROGRESS');unit='steps' if environment=='SYNTHETIC' else 'units'
    update=number(p.get('update'));committed=number(p.get('committed',c.get('completed')))
    epoch=number(p.get('epoch'));saved_epoch=None;sections=number(p.get('sections_per_epoch'))
    if operation in TRAINING and (environment=='REAL' or operation=='FINETUNE_ADAPTIVE'):
        unit='updates'
        if operation=='FINETUNE_FIXED_50':
            sections=50
            if update is None and done is not None:
                update=done-(2500*TARGETS.index(target) if total==7500 and target in TARGETS else 0)
            if committed is not None and total==7500 and target in TARGETS:committed=max(0,committed-2500*TARGETS.index(target))
            total=2500;done=update
        if sections and update is not None:epoch=update/sections
        if sections and committed is not None:saved_epoch=committed/sections
    elif operation in XY_TRAINING:
        unit='updates' if update is not None else 'planes';done=update if update is not None else done
        if sections and update is not None:epoch=update/sections
        if sections and committed is not None:saved_epoch=committed/sections
    elif operation=='SUITABILITY_RANK3':unit='planes'
    elif operation in ('APPLY_PROJECT_3D','COMPARE_ABC') and ('network_planes' in p or 'reused_planes' in p):
        unit='planes';done=(number(p.get('network_planes')) or 0)+(number(p.get('reused_planes')) or 0);total=number(p.get('planned_planes',expected))
    if operation in TRAINING and 'network_planes' in p:
        unit='planes';done=(number(p.get('network_planes')) or 0)+(number(p.get('reused_planes')) or 0);total=number(p.get('planned_planes'))
    if done is not None and total is not None and done>total:done=total=None
    at=number(p.get('at'));age=max(0,time.time()-at) if at is not None else None
    epoch_limit=number(p.get('epoch_limit',50 if operation=='FINETUNE_FIXED_50' and environment=='REAL' else None))
    if operation in XY_TRAINING and total and sections:epoch_limit=total/sections
    if operation=='FINETUNE_ADAPTIVE' and p.get('phase') in ('FINAL','DONE') and number(p.get('selected_epochs')):
        epoch_limit=p['selected_epochs']
    return dict(key=key,target=target,scene=scene,state=state,stage=stage,done=done,total=total,unit=unit,
                update=update,committed=committed,epoch=epoch,saved_epoch=saved_epoch,
                epoch_limit=epoch_limit,
                source_z=p.get('source_z'),orientation_index=p.get('orientation_index'),fold=p.get('fold'),fold_updates=p.get('fold_updates'),phase=p.get('phase'),selected_epochs=number(p.get('selected_epochs')),
                best_AP50=number(p.get('best_AP50')),last_AP50=number(p.get('last_AP50')),
                lr=number(p.get('lr')),cache_reused=p.get('cache_reused'),cache_key=p.get('cache_key'),
                native_read=number(p.get('native_planes_read')),native_total=number(p.get('native_planes_total')),
                reported_at=at,age_seconds=age,storage=p.get('storage'),reason=p.get('reason'),stop_reason=p.get('stop_reason'),
                step_seconds=number(p.get('seconds')),eta_seconds=None,
                precision='LEGACY_UNBOUND' if not p.get('_identity') else 'ATTEMPT_BOUND',method=p.get('method'),solver_state=p.get('solver_state'),gap=number(p.get('gap')),nodes=number(p.get('nodes')),edges=number(p.get('edges')))

def legacy_snapshot(job):
    op=job['spec']['operation'];p=job.get('progress') or {};kind=job.get('kind','JOB')
    rows=[] if kind=='BATCH' else [work_row(op,p,job.get('checkpoint'),target=p.get('target'),state=job['state'],environment=job['spec']['environment_kind'])]
    scope_done,scope_total=number(p.get('completed')),number(p.get('total'))
    scope_unit='models' if op in TRAINING and kind=='BATCH' else 'scenes' if op=='SUITABILITY_RANK3' and kind=='BATCH' else 'scene_channels' if kind=='BATCH' else 'updates'
    if kind=='JOB' and op not in TRAINING and rows:scope_done,scope_total,scope_unit=rows[0]['done'],rows[0]['total'],rows[0]['unit']
    return dict(schema=SCHEMA,id=job['id'],kind=kind,operation=op,state=job['state'],environment_kind=job['spec']['environment_kind'],
                scope=dict(done=scope_done,total=scope_total,unit=scope_unit,states=p.get('states',{})),
                rows=rows,observed_at=time.time(),detail='LEGACY_LIMITED',next_after=None)

class ETA:
    """Measured active segment; pauses/fences/stages reset the estimate."""
    def __init__(self):self.samples={}
    def update(self,row,*,now=None,fence=None):
        now=time.monotonic() if now is None else now
        if row.get('stage') in ('SOLVE_COMPONENT','USEG_RECONSTRUCTION'):return None
        key=(row.get('key'),row.get('target'),row.get('fold'),row.get('stage'),fence)
        done,total=row.get('done'),row.get('total')
        for previous in list(self.samples):
            if previous[:2]==key[:2] and previous!=key:del self.samples[previous]
        if row.get('state') not in ('RUNNING','LAUNCHING') or done is None or total is None or total<=0:
            self.samples.pop(key,None);return None
        old=self.samples.get(key);self.samples[key]=(now,done,old[2] if old else None,old[3] if old else 0)
        if not old or done<old[1]:return None
        if now<=old[0] or done==old[1]:return old[2] and (total-done)/old[2] if old and old[3]>=2 else None
        speed=(done-old[1])/(now-old[0]);speed=speed if old[2] is None else .3*speed+.7*old[2]
        count=old[3]+1;self.samples[key]=(now,done,speed,count)
        return (total-done)/speed if count>=2 and speed>0 else None
