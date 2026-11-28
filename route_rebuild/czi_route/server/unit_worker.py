"""A bounded group reuses model handles and commits each unit independently."""
from __future__ import annotations
import copy,os,time
from pathlib import Path
from ..core import atomic_json,file_hash,TARGETS
from ..remote_contracts import read_json,require,relative
from ..batch_contracts import execution_scope
from .control import Boundary

class UnitContext:
    def __init__(self,parent,key,args,operation,cache):
        self.parent=parent;self.key=key;self.folder=parent.folder/'units'/key;self.folder.mkdir(parents=True,exist_ok=True)
        self.attempt=parent.attempt;self.inputs=parent.inputs;self.model_cache=cache
        self.is_batch_unit=True
        self.request=dict(parent.request,request=args,operation=operation,semantic_unit_key=key)
    def boundary(self):return self.parent.boundary()
    def intent(self):return self.parent.intent()
    def file(self,name):return self.parent.file(name)
    def progress(self,**value):
        from .progress import identity
        atomic_json(self.folder/'progress.json',dict(at=time.time(),**value,_identity=identity(self.parent.request,self.key)))
        self.parent.progress(unit_key=self.key,**value)
    def checkpoint(self,value):
        from .progress import identity
        atomic_json(self.folder/'checkpoint.json',dict(value,_identity=identity(self.parent.request,self.key)))
        self.parent.checkpoint(dict(value,unit_key=self.key))
    def output(self,path):return dict(file=str(Path(path).relative_to(self.folder)),sha256=file_hash(path))

def synthetic_unit(ctx):
    """Small reproducible CPU work. Never a CPSAM/real-data/GPU substitute."""
    import numpy as np
    cfg=ctx.request['request'];op=ctx.request['operation'];steps=int(cfg.get('fixture_updates',8))
    delay=float(cfg.get('fixture_delay',.01));require(2<=steps<=100 and 0<=delay<=.2)
    target=cfg.get('target','488_soma');require(target in TARGETS)
    seed=42+1001*TARGETS.index(target)
    path=ctx.folder/'fixture-state.json'
    old=read_json(path) if path.exists() else dict(step=0,weight=float(np.random.default_rng(seed).uniform(.1,.3)))
    weight=old['weight'];done=old['step']
    while done<steps:
        ctx.boundary();weight-=.05*(weight-.7);done+=1;time.sleep(delay)
        atomic_json(path,dict(step=done,weight=weight))
        ctx.checkpoint(dict(completed=done,total=steps,weights=[weight],spec_hash=ctx.request['spec_hash']))
        ctx.progress(stage='SYNTHETIC_UNIT',completed=done,total=steps,committed=done,target=target)
    result=dict(environment_kind='SYNTHETIC',execution_scope='SYNTHETIC_CONTRACT_ONLY',full_CPSAM_executed=False,
                scientific_qualification=False,scientific_model_C=False,CHECK_training_arrays=0,biological_n_added=0,
                fixture_value=weight,completed=steps,total=steps,models=[])
    if op=='FINETUNE_TARGET_50':
        model=ctx.folder/'fixture-model.json';atomic_json(model,dict(target=target,weight=weight,model_kind='SYNTHETIC_LINEAR_NOT_CPSAM'))
        result['models']=[dict(target=target,model_kind='SYNTHETIC_LINEAR_NOT_CPSAM',sha256=file_hash(model),scientific_model_C=False)]
    elif op=='SUITABILITY_RANK3':
        from ..remote_contracts import digest
        scene=cfg.get('scene','SYN');z_values=[0,1,2]
        result['component_package']=dict(schema='czi-route.components/1',scenes=[dict(scene_key=scene,source_sha256=digest(dict(fixture=scene)),target=t,profile_id='SYNTHETIC_COMPONENT_FIXTURE',
            model_sha256='SYNTHETIC_NOT_CPSAM',candidate_hash=digest(dict(scene=scene,target=t)),probe_profile_hash='SYNTHETIC_NOT_FULL8',expected_z=z_values,core_source_z=z_values,
            admission='SYNTHETIC_DEMONSTRATION',planes=[dict(source_z=z,roster_complete=True,objects=[dict(id=1,S=weight,B=.5,C=.5,D=.9)]) for z in z_values]) for t in TARGETS])
        result['unscorable']=[];result['component_origin']='SYNTHETIC_TEST_COMPONENTS_NOT_P02_MEASUREMENTS'
    elif op=='APPLY_PROJECT_3D':
        from .application import synthetic_application
        return synthetic_application(ctx,result)
    report=ctx.folder/'unit-report.json';atomic_json(report,result)
    result['output_files']=[ctx.output(p) for p in sorted(ctx.folder.glob('*.json')) if p.name!='progress.json' and p.name!='checkpoint.json']
    return result

def execute(ctx):
    group=ctx.request['request'];execution_scope('EXECUTE_UNITS',group)
    cache={};results=[];outputs=[]
    try:
        for unit in group['units']:
            ctx.boundary();key=unit['key'];receipt=ctx.folder/'unit-results'/(key+'.json')
            if receipt.exists():
                old=read_json(receipt)
                require(old['unit_key']==key and old['job_id']==ctx.request['job_id'] and old['spec_hash']==ctx.request['spec_hash'],'UNIT_IDENTITY','Изменился сохранённый unit.')
                for output in old['result'].get('output_files',[]):
                    p=ctx.folder/relative(output['file']);require(p.resolve().is_relative_to(ctx.folder.resolve()) and file_hash(p)==output['sha256'],'RESULT_INTEGRITY','Повреждён завершённый unit.')
                value=old['result'];atomic_json(receipt,dict(old,fence=ctx.request['fence'],reused_from_fence=old['fence']))
            else:
                sub=UnitContext(ctx,key,unit['request'],group['operation'],cache);tick=time.monotonic()
                for name,logical in unit.get('resume_files',{}).items():
                    name=relative(name)
                    require(name.startswith(('training/','adaptive/','fields/','prediction/','scoring/','xy/')) or name=='fixture-state.json','HANDOFF_FILE_SCOPE','Запрещённый recovery path.')
                    source=ctx.file(logical);target=sub.folder/name;target.parent.mkdir(parents=True,exist_ok=True)
                    require(target.resolve().is_relative_to(sub.folder.resolve()) and not target.is_symlink(),'HANDOFF_FILE_SCOPE','Недопустимый путь восстановления.')
                    if target.exists():require(file_hash(target)==file_hash(source),'HANDOFF_FILE_CONFLICT','Уже существует другая recovery версия.')
                    else:os.link(source,target)
                try:
                    from ..xy_volume_remote import OPERATIONS as VOLUME_OPS
                    if group['operation'] in VOLUME_OPS:
                        from .xy_volume import execute as volume_execute
                        value=volume_execute(sub,group['operation'])
                    elif group['operation'] in ('FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D'):
                        from .xy import execute as xy_execute
                        value=xy_execute(sub,group['operation'])
                    elif group['operation']=='COMPARE_ABC':
                        from .comparison import execute as compare
                        value=compare(sub)
                    elif group['operation']=='FINETUNE_ADAPTIVE_TARGET':
                        from .adaptive import execute as train_adaptive
                        value=train_adaptive(sub,target=unit['request']['target'])
                    elif ctx.request['environment_kind']=='SYNTHETIC':value=synthetic_unit(sub)
                    elif group['operation']=='SUITABILITY_RANK3':
                        from .scoring import execute as score
                        value=score(sub)
                    elif group['operation']=='FINETUNE_TARGET_50':
                        from .training import execute as train
                        value=train(sub,target=unit['request']['target'])
                    else:
                        from .application import execute as apply
                        value=apply(sub)
                    converted=[]
                    for output in value.pop('output_files',[]):
                        p=sub.folder/relative(output['file']);require(p.resolve().is_relative_to(sub.folder.resolve()) and file_hash(p)==output['sha256'],'RESULT_INTEGRITY','Изменился unit output.')
                        converted.append(ctx.output(p))
                    value.update(output_files=converted,seconds=time.monotonic()-tick,unit_key=key)
                    atomic_json(receipt,dict(unit_key=key,job_id=ctx.request['job_id'],spec_hash=ctx.request['spec_hash'],fence=ctx.request['fence'],result=value))
                except Boundary:raise
                except Exception as error:
                    if type(error).__name__=='OutOfMemoryError' and ctx.request['environment_kind']=='REAL':raise
                    value=dict(unit_key=key,state='FAILED',error=error.as_dict() if hasattr(error,'as_dict') else dict(code=type(error).__name__,message=str(error)))
                    atomic_json(ctx.folder/'unit-errors'/(key+'.json'),dict(value,fence=ctx.request['fence']))
                    results.append(value);continue
            results.append(value);outputs.extend(value.get('output_files',[]))
        return dict(schema='compass.unit-group-result/1',environment_kind=ctx.request['environment_kind'],
                    units=results,output_files=outputs,models=[m for r in results for m in r.get('models',[])],
                    scientific_qualification=False,quality_metrics=None,model_cache_entries=len(cache))
    finally:cache.clear()
