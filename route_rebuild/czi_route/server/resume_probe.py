"""Full-model portable-resume characterization; run explicitly on free GPUs.

Reference/verify use two non-product updates of a fixed synthetic fixture.
Original checkpoints are immutable; probe outputs cannot become training states.
"""
import argparse,copy,json,math,os,signal,subprocess,sys,time,traceback
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import digest,new_id,read_json,require
from .resume_compatibility import SCHEMA,runtime_class
from .qualification import code_identity,require_qualification
from .checkpoints import load_checkpoint

def tolerance(value):
    require(value.get('schema')=='compass.resume-tolerance/1' and value.get('source_role')=='CALIBRATION' and value.get('frozen_before_CHECK') is True,'INCONCLUSIVE_TOLERANCE_UNREGISTERED','Нужен заранее объявленный calibration tolerance profile.')
    for key,bound in (('rtol',1e-3),('atol',1e-4)):
        x=value.get(key);require(type(x) in (int,float) and math.isfinite(x) and 0<=x<=bound,'INCONCLUSIVE_TOLERANCE_UNREGISTERED','Некорректный numerical tolerance.')
    return value

def compare_states(reference,actual,profile):
    import torch
    tolerance(profile);different=[];exact=True;maximum=0.;tensors=0
    def visit(a,b,path):
        nonlocal exact,maximum,tensors
        if isinstance(a,torch.Tensor):
            require(isinstance(b,torch.Tensor) and a.shape==b.shape and a.dtype==b.dtype,'RESUME_PROBE_LAYOUT','Изменились tensor shapes/dtypes.')
            tensors+=1;same=torch.equal(a,b);exact=exact and same
            if a.is_floating_point():
                delta=float((a-b).abs().max()) if a.numel() else 0.;maximum=max(maximum,delta)
                if not torch.allclose(a,b,rtol=profile['rtol'],atol=profile['atol']):different.append(path)
            elif not same:different.append(path)
        elif isinstance(a,dict):
            require(isinstance(b,dict) and set(a)==set(b),'RESUME_PROBE_LAYOUT','Изменились checkpoint keys.')
            for k in a:visit(a[k],b[k],path+'/'+str(k))
        elif isinstance(a,(list,tuple)):
            require(type(a)==type(b) and len(a)==len(b),'RESUME_PROBE_LAYOUT','Изменилась структура checkpoint.')
            for i,(x,y) in enumerate(zip(a,b)):visit(x,y,path+'/'+str(i))
        else:
            if a!=b:different.append(path);exact=False
    for name in ('model','optimizer','cpu_rng','active_cuda_rng'):visit(reference[name],actual[name],name)
    return dict(state='PASS' if not different else 'FAIL',mode='BITWISE_IDENTICAL' if exact else 'WITHIN_PREREGISTERED_TOLERANCE',tensors=tensors,max_absolute_difference=maximum,different=different,scientific_qualification=False)

def _updates(req):
    import torch
    from .qualification import load_model
    from .training import update_model
    from .preflight import fixture
    from ..real_training_protocol import protocols,protocol_identity
    from ..real_training import learning_rate
    state=load_checkpoint(req['checkpoint'],req['checkpoint_sha256'])
    require(state.get('schema')==SCHEMA and state['protocol_sha256']==protocol_identity(),'GPU_RESUME_IDENTITY','Нужен v2 checkpoint того же тренировочного протокола; legacy state1 не конвертируется.')
    model,runtime=load_model(req['base_checkpoint'],req['profile'],training=True);net=model.net
    if req['mode']=='reference':require(state['runtime']==runtime,'GPU_RESUME_IDENTITY','Reference должен выполняться на исходном runtime.')
    else:
        for key in ('torch','cellpose','CUDA','cuDNN','python','distributions','dtype','AMP','TF32','compile','relative_position_backend','source_hash','runtime_lock_sha256'):
            require(state['runtime'].get(key)==runtime.get(key),'GPU_RESUME_IDENTITY','Изменился software/numerical contract.',field=key)
    cfg=protocols()['P08']['optimizer']
    optimizer=torch.optim.AdamW(net.parameters(),lr=cfg['warmup_start_lr'],betas=tuple(cfg['betas']),eps=cfg['eps'],weight_decay=cfg['weight_decay'],foreach=False,fused=False)
    net.load_state_dict(state['model']);optimizer.load_state_dict(state['optimizer']);torch.set_rng_state(state['cpu_rng']);torch.cuda.set_rng_state(state['active_cuda_rng'],0)
    steps=[min(state['update']+i,2499) for i in range(2)]
    for update in steps:update_model(net,optimizer,fixture(),learning_rate(update),cfg,model.device)
    optimizer.zero_grad(set_to_none=True)
    result=dict(model=net.state_dict(),optimizer=optimizer.state_dict(),cpu_rng=torch.get_rng_state(),active_cuda_rng=torch.cuda.get_rng_state(0))
    return result,runtime,dict(source_checkpoint_sha256=file_hash(req['checkpoint']),semantic_sha256=state['semantic_sha256'],training_protocol_sha256=state['protocol_sha256'],old_runtime=state['runtime'],source_update=state['update'],probe_steps=steps,source_checkpoint_unchanged=True)

def _probe(req,folder):
    import torch
    from .training import durable_torch_save
    folder=Path(folder);before=file_hash(req['checkpoint']);result,runtime,metadata=_updates(req)
    require(file_hash(req['checkpoint'])==before,'CHECKPOINT_CHANGED','Исходный checkpoint изменился во время probe.')
    if req['mode']=='reference':
        gold=folder/'reference-state.pt';durable_torch_save(gold,dict(schema='compass.resume-reference/1',model_kind='QUALIFICATION_ONLY_NOT_TRAINING',**result))
        info=dict(schema='compass.resume-reference/1',gold_file=gold.name,gold_sha256=file_hash(gold),runtime=runtime,source_hash=code_identity(),fixture='PINNED_PREFLIGHT_SYNTHETIC_256',tolerance=req['tolerance'],**metadata)
        atomic_json(folder/'reference.json',info);return dict(state='REFERENCE_CAPTURED',reference=str(folder/'reference.json'),source_checkpoint_unchanged=True,GPU_executed=True,product_training=False)
    reference_path=Path(req['reference']);reference=read_json(reference_path)
    require(reference['source_hash']==code_identity() and reference['source_checkpoint_sha256']==before and reference['semantic_sha256']==metadata['semantic_sha256'] and reference['training_protocol_sha256']==metadata['training_protocol_sha256'] and reference['tolerance']==req['tolerance'],'GPU_RESUME_IDENTITY','Reference относится к другому checkpoint/source/acceptance.')
    gold=reference_path.parent/reference['gold_file'];require(gold.resolve().is_relative_to(reference_path.parent.resolve()) and file_hash(gold)==reference['gold_sha256'],'GPU_RESUME_IDENTITY','Повреждён reference state.')
    saved=load_checkpoint(gold,reference['gold_sha256'])
    cpu=dict(model={k:v.detach().cpu() for k,v in result['model'].items()},optimizer=copy.deepcopy(result['optimizer']),cpu_rng=result['cpu_rng'],active_cuda_rng=result['active_cuda_rng'])
    for state in cpu['optimizer']['state'].values():
        for k,v in state.items():
            if isinstance(v,torch.Tensor):state[k]=v.detach().cpu()
    comparison=compare_states(saved,cpu,req['tolerance'])
    return dict(state=comparison['state'],comparison=comparison,old_runtime=reference['runtime'],new_runtime=runtime,
                training_protocol_sha256=metadata['training_protocol_sha256'],reference_sha256=file_hash(reference_path),source_checkpoint_unchanged=True,GPU_executed=True,product_training=False)

def main():
    p=argparse.ArgumentParser(description='Explicit full-CPSAM runtime-class resume probe, no production updates')
    p.add_argument('mode',choices=['reference','verify']);p.add_argument('--workspace',type=Path,required=True);p.add_argument('--profile');p.add_argument('--checkpoint',type=Path);p.add_argument('--base-checkpoint',type=Path);p.add_argument('--tolerance',type=Path);p.add_argument('--reference',type=Path);p.add_argument('--seconds',type=int,default=900);p.add_argument('--_probe',type=Path,help=argparse.SUPPRESS)
    a=p.parse_args();os.environ['CUBLAS_WORKSPACE_CONFIG']=':4096:8'
    if a._probe:
        try:atomic_json(a._probe.parent/'probe.json',_probe(read_json(a._probe),a._probe.parent));return 0
        except BaseException as e:atomic_json(a._probe.parent/'probe.json',dict(state='FAIL',error=e.as_dict() if hasattr(e,'as_dict') else dict(code=type(e).__name__,message=str(e)),traceback=traceback.format_exc()));return 1
    require(a.profile and a.checkpoint and a.base_checkpoint and a.tolerance and 30<=a.seconds<=1800,'QUALIFICATION_ARGUMENTS','Нужны профиль, immutable v2 checkpoint, base weights, frozen tolerance и бюджет.')
    profile=next((p for p in read_json(a.workspace/'profiles.json') if p['id']==a.profile),None);require(profile is not None,'PROFILE_NOT_CONFIGURED','Нет выбранного профиля.')
    require_qualification(a.workspace,profile,'FINETUNE_FIXED_50');tol=tolerance(read_json(a.tolerance))
    require(a.mode!='verify' or a.reference,'QUALIFICATION_ARGUMENTS','Нужен исходный reference.')
    from .resources import admit
    lease,_=admit(a.workspace,profile,'FINETUNE_FIXED_50');id_=new_id();folder=a.workspace/'resume-qualification-evidence'/id_;folder.mkdir(parents=True)
    req=dict(mode=a.mode,profile=profile,checkpoint=str(a.checkpoint.resolve()),checkpoint_sha256=file_hash(a.checkpoint),base_checkpoint=str(a.base_checkpoint.resolve()),reference=str(a.reference.resolve()) if a.reference else None,tolerance=tol)
    atomic_json(folder/'request.json',req)
    try:
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[2]),PYTHONNOUSERSITE='1',CUDA_VISIBLE_DEVICES=profile['gpu_uuid'],OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1')
        with (folder/'probe.log').open('w') as log:
            child=subprocess.Popen([profile['python'],'-B','-m','czi_route.server.resume_probe',a.mode,'--workspace',str(a.workspace),'--_probe',str(folder/'request.json')],env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,pass_fds=(lease.fileno(),))
            try:code=child.wait(timeout=a.seconds)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid,signal.SIGTERM)
                try:child.wait(timeout=15)
                except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=5)
                raise RuntimeError('Resume probe exceeded its bounded budget')
        result=read_json(folder/'probe.json');require(code==0 and result['state'] in ('PASS','REFERENCE_CAPTURED'),'GPU_RESUME_PROBE_FAILED','Не подтверждена переносимость; исходный результат сохранён.',evidence_id=id_)
        if a.mode=='verify':
            old,new=result['old_runtime'],result['new_runtime'];receipt=dict(id=id_,state='QUALIFIED_FOR_DECLARED_SCOPE',source_hash=code_identity(),old_runtime_sha256=digest(old),new_runtime_sha256=digest(new),
                old_runtime_class_sha256=runtime_class(old),new_runtime_class_sha256=runtime_class(new),checkpoint_schema=SCHEMA,training_protocol_sha256=result['training_protocol_sha256'],mode=result['comparison']['mode'],
                evidence_file=str((folder/'probe.json').relative_to(a.workspace)),evidence_sha256=file_hash(folder/'probe.json'),engineering_only=True,scientific_qualification=False)
            atomic_json(a.workspace/'resume-class-qualifications'/(runtime_class(old)+'-'+runtime_class(new)+'.json'),receipt)
            atomic_json(a.workspace/'resume-qualifications'/(digest(old)+'-'+digest(new)+'.json'),receipt)
            result['qualification']=receipt
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0
    finally:lease.close()

if __name__=='__main__':raise SystemExit(main())
