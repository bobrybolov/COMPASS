"""Explicit full-CPSAM adaptive/3D device canary. No real TRAIN/CHECK is read."""
import argparse,os,signal,subprocess,time
from pathlib import Path
from ..core import MODEL_SHA256,TARGETS,atomic_json,file_hash
from ..remote_contracts import digest,new_id,read_json,require
from ..adaptive_protocol import OPERATION,protocol_identity,protocol
from .qualification import require_qualification,code_identity,load_model,runtime_inventory
from .store import boot_id

def require_profile(root,execution_profile,validation_profile):
    path=Path(root)/'adaptive-qualifications'/(digest(dict(execution=digest(execution_profile),validation=digest(validation_profile),protocol=protocol_identity()))+'.json')
    require(path.is_file(),'ADAPTIVE_ROUTE_NOT_QUALIFIED','Нет отдельной проверки адаптивного обучения с этим frozen3D профилем.')
    row=read_json(path)
    require(row['source_hash']==code_identity() and row['execution_profile_sha256']==digest(execution_profile) and row['validation_profile_sha256']==digest(validation_profile)
            and row['protocol_sha256']==protocol_identity() and row['boot_id']==boot_id() and row['state']=='QUALIFIED_FOR_DECLARED_SCOPE',
            'ADAPTIVE_ROUTE_NOT_QUALIFIED','Изменились код, P08, профиль или загрузка сервера.')
    evidence=(Path(root)/row['evidence_file']).resolve();require(evidence.is_relative_to(Path(root).resolve()) and evidence.is_file() and file_hash(evidence)==row['evidence_sha256'],'GPU_EVIDENCE_CHANGED','Повреждено подтверждение адаптивного устройства.')
    return row

def probe(value,folder):
    import numpy as np,torch
    from .preflight import fixture
    from .training import update_model,durable_torch_save
    from ..real_training_step import tensor_hash
    from ..frozen_inference import predict_volume
    execution=value['execution'];profile=value['validation'];base=Path(value['checkpoint']);require(file_hash(base)==MODEL_SHA256,'BASE_MODEL_HASH','Неверные базовые веса.')
    runtime=runtime_inventory(execution);model,actual=load_model(base,execution,training=True);require(actual==runtime,'GPU_RUNTIME_CHANGED','Изменился runtime.')
    cfg=protocol()['optimizer'];optimizer=torch.optim.AdamW(model.net.parameters(),lr=cfg['warmup_start_lr'],betas=tuple(cfg['betas']),eps=cfg['eps'],weight_decay=cfg['weight_decay'],foreach=False,fused=False)
    before=tensor_hash(model.net.state_dict());detail=update_model(model.net,optimizer,fixture(),cfg['peak_lr'],cfg,model.device);after=tensor_hash(model.net.state_dict());require(after!=before,'GPU_MODEL_NOT_UPDATED','Полные веса не изменились.')
    optimizer.zero_grad(set_to_none=True);state=folder/'full-state.pt';durable_torch_save(state,dict(model=model.net.state_dict(),optimizer=optimizer.state_dict(),cpu_rng=torch.get_rng_state(),cuda_rng=torch.cuda.get_rng_state_all(),sampler_update=1))
    loaded=torch.load(state,map_location=model.device,weights_only=True,mmap=True);require(tensor_hash(loaded['model'])==after and loaded['sampler_update']==1,'ADAPTIVE_CHECKPOINT_RESTORE','Не восстановилось полное состояние.')
    model.net.load_state_dict(loaded['model']);optimizer.load_state_dict(loaded['optimizer']);torch.set_rng_state(loaded['cpu_rng'].cpu());torch.cuda.set_rng_state_all([s.cpu() for s in loaded['cuda_rng']]);del loaded
    z,y,x=np.mgrid[:3,:16,:16];image=np.exp(-((x-8)**2+(y-8)**2+(z-1)**2*10)/30).astype(np.float32);grid=dict(spacing_zyx_um=[2.,1.,1.]);proof=[]
    for target in TARGETS:
        results=[]
        for repeat in (0,1):
            labels,fields,logits,telemetry,_=predict_volume(lambda:model,image,grid,profile['targets'][target],folder/target/str(repeat),dict(target=target,repeat=repeat,model=after,profile=digest(profile)),device=model.device,inference_tile_batch=execution['inference_tile_batch'])
            results.append((labels,fields,logits));proof.append(dict(target=target,repeat=repeat,planes=telemetry,valid_empty=not bool(labels.any())))
        require(all(np.array_equal(a,b) for a,b in zip(*results)),'ADAPTIVE_3D_REPEATABILITY','Полный3D canary не воспроизводится на устройстве.')
    result=dict(state='PASS',runtime=runtime,full_CPSAM_updated=True,full_state_roundtrip=True,gradient_parameters=detail['gradient_parameters'],before_tensor_sha256=before,after_tensor_sha256=after,
        routes=proof,validation_profile_sha256=digest(profile),protocol_sha256=protocol_identity(),real_TRAIN_arrays_read=0,CHECK_arrays_read=0,scientific_qualification=False)
    atomic_json(folder/'probe.json',result);return result

def main():
    p=argparse.ArgumentParser();p.add_argument('--workspace',type=Path,required=True);p.add_argument('--profile',type=Path);p.add_argument('--validation-profile',type=Path);p.add_argument('--checkpoint',type=Path);p.add_argument('--seconds',type=int,default=1800);p.add_argument('--_probe',type=Path);a=p.parse_args()
    if a._probe:
        value=read_json(a._probe);probe(value,a._probe.parent);return
    require(a.profile and a.validation_profile and a.checkpoint and 30<=a.seconds<=3600,'QUALIFICATION_ARGUMENTS','Нужны явные профили, веса и ограниченное время.')
    execution=read_json(a.profile);validation=read_json(a.validation_profile);require(OPERATION in execution['operations'],'QUALIFICATION_SCOPE','Профиль не объявляет адаптивный режим.')
    require(validation.get('schema')=='compass.adaptive-validation-profile/1' and validation.get('frozen_before_baseline') is True and validation.get('CHECK_used') is False and set(validation.get('targets',{}))==set(TARGETS),'QUALIFICATION_SCOPE','Нужен frozen TRAIN-only3D профиль.')
    prior=require_qualification(a.workspace,execution,'FINETUNE_FIXED_50')
    from .resources import admit
    lease,_=admit(a.workspace,execution,OPERATION);folder=a.workspace/'qualification-evidence'/new_id();folder.mkdir(parents=True)
    request=dict(execution=execution,validation=validation,checkpoint=str(a.checkpoint.resolve()));atomic_json(folder/'request.json',request)
    try:
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[2]),PYTHONNOUSERSITE='1',CUDA_VISIBLE_DEVICES=execution['gpu_uuid'],OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1')
        with (folder/'probe.log').open('w') as log:
            child=subprocess.Popen([execution['python'],'-B','-m','czi_route.server.adaptive_preflight','--workspace',str(a.workspace),'--_probe',str(folder/'request.json')],env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,pass_fds=(lease.fileno(),))
            try:code=child.wait(timeout=a.seconds)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid,signal.SIGTERM)
                try:child.wait(timeout=10)
                except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=5)
                raise RuntimeError('Adaptive qualification reached its time limit')
        require(code==0 and (folder/'probe.json').exists() and read_json(folder/'probe.json')['state']=='PASS','ADAPTIVE_PREFLIGHT_FAILED','Адаптивный canary не пройден; допуск не добавлен.')
        evidence=dict(file=str((folder/'probe.json').relative_to(a.workspace)),sha256=file_hash(folder/'probe.json'))
        receipt=dict(state='QUALIFIED_FOR_DECLARED_SCOPE',source_hash=code_identity(),execution_profile_sha256=digest(execution),validation_profile_sha256=digest(validation),protocol_sha256=protocol_identity(),boot_id=boot_id(),evidence_file=evidence['file'],evidence_sha256=evidence['sha256'],engineering_only=True,scientific_qualification=False)
        key=digest(dict(execution=digest(execution),validation=digest(validation),protocol=protocol_identity()));atomic_json(a.workspace/'adaptive-qualifications'/(key+'.json'),receipt)
        atomic_json(folder/'prior-qualification.json',prior);updated=dict(prior,operations=sorted(set(prior['operations'])|{OPERATION}),additional_operation_evidence=dict(prior.get('additional_operation_evidence',{}),**{OPERATION:evidence}))
        atomic_json(a.workspace/'qualifications'/(execution['id']+'.json'),updated);require_profile(a.workspace,execution,validation)
    finally:lease.close()
if __name__=='__main__':main()
