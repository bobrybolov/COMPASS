"""Typed worker entrypoint. Synthetic transport fixtures cannot become real models."""
from __future__ import annotations
import json,math,os,sys,time,traceback
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import RemoteError,read_json,require
from .control import Boundary

class Context:
    def __init__(self,request):
        from .qualification import code_identity
        require(request['source_hash']==code_identity(),'SOURCE_BUILD_MISMATCH','Код worker не совпал с исходным заданием.')
        self.request=request;self.folder=Path(request['folder']);self.attempt=Path(request['attempt']);self.inputs=Path(request['inputs'])
    def intent(self):
        intent=read_json(self.folder/'intent.json')
        require(intent['fence']==self.request['fence'],'STALE_ATTEMPT','Fencing token изменился.')
        if time.time()>self.request['deadline'] or time.monotonic()>self.request['deadline_monotonic']:return 'PAUSED'
        return {'PAUSE':'PAUSED','CANCEL':'CANCELLED'}.get(intent['intent'])
    def boundary(self):
        state=self.intent()
        if state:raise Boundary(state)
    def progress(self,**value):
        from .progress import identity
        atomic_json(self.folder/'progress.json',dict(at=time.time(),**value,_identity=identity(self.request,value.get('unit_key'))))
    def checkpoint(self,value):
        from .progress import identity
        atomic_json(self.folder/'checkpoint.json',dict(value,_identity=identity(self.request,value.get('unit_key'))))
    def file(self,name):
        from ..remote_contracts import relative
        path=(self.inputs/relative(name)).resolve();require(path.is_relative_to(self.inputs.resolve()) and path.is_file() and not path.is_symlink());return path
    def output(self,path):return dict(file=str(Path(path).relative_to(self.folder)),sha256=file_hash(Path(path)))

def synthetic(ctx):
    """Real small numeric work on synthetic arrays, explicitly NOT full CPSAM/P08."""
    import numpy as np
    from ..rating import stability_from_masks
    operation=ctx.request['operation'];cfg=ctx.request['request'];steps=int(cfg.get('fixture_updates',8));require(2<=steps<=100)
    delay=float(cfg.get('fixture_delay',.03));require(0<=delay<=.2)
    old=read_json(ctx.folder/'checkpoint.json') if (ctx.folder/'checkpoint.json').exists() else {}
    done=int(old.get('completed',0));weights=np.asarray(old.get('weights',[.1,.2,.3]),float)
    total=3*steps if operation=='FINETUNE_FIXED_50' else 9
    z,y,x=np.mgrid[:3,:32,:32];volume=np.exp(-((x-16)**2+(y-16)**2+(z-1)**2*12)/45)
    require(not old or old.get('spec_hash')==ctx.request['spec_hash'],'CHECKPOINT_IDENTITY','Checkpoint принадлежит другому заданию.')
    result=dict(schema='compass.remote-result/1',operation=operation,environment_kind='SYNTHETIC',
                execution_scope='SYNTHETIC_CONTRACT_ONLY',P08_recipe_executed=False,full_CPSAM_executed=False,
                biological_n_added=0,scientific_model_C=False,quality_metrics=None,CHECK_training_arrays=0)
    while done<total:
        ctx.boundary()
        image=volume[done%3];truth=image>.4
        if operation=='FINETUNE_FIXED_50':
            channel=min(2,done//steps);prediction=1/(1+np.exp(-weights[channel]*image))
            gradient=float(np.mean((prediction-truth)*image));weights[channel]-=.05*gradient
            detail=dict(target=('488_soma','647_soma','DAPI_nucleus')[channel],loss=float(np.mean((prediction-truth)**2)),model_kind='SYNTHETIC_LINEAR_NOT_CPSAM')
        else:
            masks=np.where(truth,1,0).astype(np.uint32)
            observations=stability_from_masks(masks,[np.roll(masks,i%2,axis=i%2) for i in range(8)])
            detail=dict(scene='SYNTHETIC',target=('488_soma','647_soma','DAPI_nucleus')[done//3],source_z=done%3,objects=observations,admission='SYNTHETIC_NOT_SCIENTIFIC')
        time.sleep(delay);done+=1
        ctx.checkpoint(dict(schema='compass.synthetic-checkpoint/1',completed=done,total=total,weights=weights.tolist(),spec_hash=ctx.request['spec_hash']))
        ctx.progress(completed=done,total=total,committed=done,stage='SYNTHETIC_CONTRACT',**detail)
    outputs=[]
    if operation=='FINETUNE_FIXED_50':
        for i,t in enumerate(('488_soma','647_soma','DAPI_nucleus')):
            path=ctx.folder/(t+'-fixture-model.json');atomic_json(path,dict(model_kind='SYNTHETIC_LINEAR_NOT_CPSAM',weight=float(weights[i]),scientific_model_C=False));outputs.append(ctx.output(path))
        result['models']=3
    result.update(completed=done,total=total,output_files=outputs,fixture_weights=weights.tolist())
    path=ctx.folder/'result-report.json';atomic_json(path,{k:v for k,v in result.items() if k!='output_files'});outputs.append(ctx.output(path))
    return result

def main():
    request=read_json(Path(sys.argv[1]));ctx=None
    try:
        ctx=Context(request)
        ctx.boundary()
        from ..xy_volume_remote import OPERATIONS as VOLUME_OPS
        if request['operation'] in ('FINETUNE_EXPERIMENT','CHECK_EXPERIMENT','APPLY_EXPERIMENT','CHECK_EXPERIMENT_3D','ASSEMBLE_EXPERIMENT','CHECK_CHANNEL_DENSITY'):
            from .learning import execute
            result=execute(ctx,request['operation'])
        elif request['operation'] in VOLUME_OPS:
            from .xy_volume import execute
            result=execute(ctx,request['operation'])
        elif request['operation']=='EXECUTE_UNITS':
            from .unit_worker import execute
            result=execute(ctx)
        elif request['operation'] in ('FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D'):
            from .xy import execute
            result=execute(ctx,request['operation'])
        elif request['operation']=='FINETUNE_ADAPTIVE':
            from .adaptive import execute
            result=execute(ctx)
        elif request['environment_kind']=='SYNTHETIC':result=synthetic(ctx)
        elif request['operation']=='SUITABILITY_RANK3':
            from .scoring import execute
            result=execute(ctx)
        elif request['operation']=='FINETUNE_FIXED_50':
            from .training import execute
            result=execute(ctx)
        elif request['operation']=='APPLY_PROJECT_3D':
            from .application import execute
            result=execute(ctx)
        else:raise RemoteError('UNSUPPORTED_OPERATION','Неизвестная операция.')
        ctx.boundary();result['execution_binding']=request['execution_binding'];terminal=dict(state='SUCCEEDED',result=result)
    except Boundary as boundary:
        terminal=dict(state=boundary.state)
        if hasattr(boundary,'recovery_result'):
            terminal['result']=dict(boundary.recovery_result,execution_binding=request['execution_binding'])
    except BaseException as error:
        OOM=type(error).__name__=='OutOfMemoryError' and request['environment_kind']=='REAL'
        terminal=dict(state='PAUSED' if OOM else 'FAILED',error=error.as_dict() if hasattr(error,'as_dict') else dict(code='GPU_OOM' if OOM else type(error).__name__,message=str(error)),traceback=traceback.format_exc())
    terminal.update(fence=request['fence'],job_id=request['job_id'])
    atomic_json(Path(request['attempt'])/'worker_terminal.json',terminal)
    return 0

if __name__=='__main__':raise SystemExit(main())
