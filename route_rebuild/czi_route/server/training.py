"""Fixed P07/P08 0.4 CUDA executor. CPU122 is never converted or resumed here."""
from __future__ import annotations
import gc,os,time
from pathlib import Path
import numpy as np
from ..core import MODEL_SHA256,TARGETS,atomic_json,file_hash
from ..remote_contracts import digest,read_json,require
from ..real_training_protocol import protocols,protocol_identity,checkpoint_due
from ..real_training_data import input_manifest,prepare_dataset,checked_file,sample_for_update,crop_section
from ..real_training import learning_rate
from ..real_training_step import tensor_hash
from ..training_runtime import masked_loss
from ..full_step import stream_torch_save
from .qualification import load_model
from .control import Boundary
from .checkpoints import load_checkpoint
from .resume_compatibility import SCHEMA,semantic_identity,validate as validate_resume

def durable_torch_save(path,value):
    stream_torch_save(path,value)
    directory=os.open(Path(path).parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(directory)
    finally:os.close(directory)

def update_model(net,optimizer,tile,lr,cfg,device):
    import torch
    image,labels,support,flow=tile
    optimizer.zero_grad(set_to_none=True)
    for group in optimizer.param_groups:group['lr']=lr
    net.train();prediction=net(torch.from_numpy(image[None]).to(device))
    prediction=prediction[0] if isinstance(prediction,(tuple,list)) else prediction
    loss,parts=masked_loss(prediction,torch.from_numpy(flow[None]).to(device),
                          torch.from_numpy((labels[None]>0).astype(np.float32)).to(device),
                          torch.from_numpy(support[None].astype(np.float32)).to(device))
    loss.backward();gradients=[p.grad for p in net.parameters() if p.grad is not None]
    require(gradients and all(torch.isfinite(g).all() for g in gradients),'FAILED_NUMERICAL','Некорректный градиент.')
    norm=torch.nn.utils.clip_grad_norm_(net.parameters(),cfg['gradient_global_norm_clip'],error_if_nonfinite=True,foreach=False)
    optimizer.step();require(all(torch.isfinite(p).all() for p in net.parameters()),'FAILED_NUMERICAL','Некорректные веса.')
    return dict(loss=float(loss.detach()),lr=lr,gradient_parameters=sum(p.numel() for p in net.parameters() if p.grad is not None),
                gradient_norm_before_clip=float(norm),valid_pixels=int(parts['valid_pixels'][0]))

def execute(ctx,*,target=None):
    import torch
    args=ctx.request['request'];require(set(args)<= ({'input_manifest','base_checkpoint','seed','target','prepared_dataset'} if target is not None else {'input_manifest','base_checkpoint','seed'}))
    if target is not None:require(target in TARGETS and args.get('target')==target,'TRAINING_TARGET','Не совпал целевой канал.')
    selected_target=target;total_updates=2500 if selected_target else 7500
    input_path=ctx.file(args['input_manifest']);inputs=input_manifest(input_path)
    base=ctx.file(args['base_checkpoint']);require(file_hash(base)==MODEL_SHA256,'BASE_MODEL_HASH','Неверные исходные веса.')
    seed=args.get('seed',42);require(type(seed) is int and 0<=seed<2**31-4096)
    folder=ctx.folder/'training';folder.mkdir(exist_ok=True)
    data_folder=folder;data_path=folder/'dataset.json'
    if selected_target:
        from .train_cache import obtain
        def progress(done,total,message):ctx.boundary();ctx.progress(stage='PREPARE_TRAIN_ONLY',completed=done,total=total,message=message)
        data_folder,dataset=obtain(ctx,input_path,protocol_identity(),progress);data_path=data_folder/'dataset.json'
    elif not data_path.exists():
        ctx.progress(stage='PREPARE_TRAIN_ONLY',completed=0,total=150)
        def progress(done,total,message):ctx.boundary();ctx.progress(stage='PREPARE_TRAIN_ONLY',completed=done,total=total,message=message)
        prepare_dataset(input_path,folder,progress)
    dataset=read_json(data_path);data_hash=file_hash(data_path)
    require(dataset['input_manifest_sha256']==file_hash(input_path) and dataset['CHECK_arrays_read']==0)
    recipe=protocols()['P08'];cfg=recipe['optimizer'];outputs=[];models=[];global_completed=0;completion_reuse=[]
    for ti,target in enumerate(TARGETS):
        if selected_target is not None and target!=selected_target:continue
        target_dir=folder/target;target_dir.mkdir(exist_ok=True);final=target_dir/'model_manifest.json'
        semantic=semantic_identity(args,file_hash(input_path),data_hash,target,protocol_identity())
        if final.exists():
            manifest=read_json(final);checked_file(target_dir,manifest)
            require(manifest['updates']==2500,'GPU_RESUME_IDENTITY','Сохранённая модель ещё не завершила fixed50.')
            if selected_target:
                require(manifest.get('training_state_schema')==SCHEMA and manifest.get('semantic_sha256')==semantic
                        and manifest.get('target')==target and manifest.get('epochs')==50
                        and manifest.get('input_manifest_sha256')==file_hash(input_path)
                        and manifest.get('dataset_sha256')==data_hash and manifest.get('protocol_sha256')==protocol_identity()
                        and manifest.get('source_TRAIN')==[s['scene_key'] for s in inputs['sources']]
                        and manifest.get('CHECK_arrays_read')==0 and manifest.get('selection')=='LAST_AFTER_EPOCH_50',
                        'GPU_RESUME_IDENTITY','Готовая модель принадлежит другому fixed50-плану/входам.')
                completion_reuse.append(dict(target=target,source_spec_hash=manifest['spec_hash'],
                    consumer_spec_hash=ctx.request['spec_hash'],model_manifest_sha256=file_hash(final),additional_updates=0))
            else:require(manifest['spec_hash']==ctx.request['spec_hash'],'GPU_RESUME_IDENTITY','Изменился исходный план задания.')
            models.append(manifest);outputs.extend([ctx.output(target_dir/manifest['file']),ctx.output(final)]);global_completed+=2500;continue
        ctx.boundary();model,runtime=load_model(base,ctx.request['profile'],training=True);net=model.net;device=model.device
        require(runtime==ctx.request['qualified_runtime'],'GPU_RUNTIME_CHANGED','Текущий worker runtime отличается от принятого preflight.')
        optimizer=torch.optim.AdamW(net.parameters(),lr=cfg['warmup_start_lr'],betas=tuple(cfg['betas']),eps=cfg['eps'],weight_decay=cfg['weight_decay'],foreach=False,fused=False)
        pointer=target_dir/'latest.json';step=0;exposure={s['scene_key']:{o:0 for o in ('YX','ZX','ZY')} for s in inputs['sources']}
        segments=[dict(from_update=0,runtime=runtime,resume_mode='NEW_FROM_BASE')]
        if pointer.exists():
            descriptor=read_json(pointer);payload=checked_file(target_dir,descriptor)
            state=load_checkpoint(payload,descriptor['sha256'])
            if selected_target:
                mode=validate_resume(state,runtime,semantic,ctx.request['workspace_root'],ctx.request['source_hash'])
                segments=list(state['execution_segments'])+[dict(from_update=state['update'],runtime=runtime,resume_mode=mode)]
            else:require(state['runtime']==runtime and state['spec_hash']==ctx.request['spec_hash'] and state['dataset_sha256']==data_hash,'GPU_RESUME_IDENTITY','Checkpoint принадлежит другому GPU/runtime/плану.')
            net.load_state_dict(state['model']);optimizer.load_state_dict(state['optimizer'])
            torch.set_rng_state(state['cpu_rng'])
            if selected_target:torch.cuda.set_rng_state(state['active_cuda_rng'],device=0)
            else:torch.cuda.set_rng_state_all(state['cuda_rng'])
            step=state['update'];exposure=state['exposure'];del state
            require(tensor_hash(net.state_dict())==descriptor['tensor_sha256'],'CHECKPOINT_TENSOR_HASH','Не совпали загруженные tensors.')
        else:
            torch.manual_seed(seed+1001*ti);torch.cuda.manual_seed_all(seed+1001*ti)
        last_saved=step
        def checkpoint():
            nonlocal last_saved
            optimizer.zero_grad(set_to_none=True)
            path=target_dir/'checkpoints'/(f'{step:06d}-'+__import__('uuid').uuid4().hex)/'state.pt'
            ctx.progress(stage='SAVE_GPU_CHECKPOINT',target=target,completed=global_completed+step,total=total_updates,committed=global_completed+last_saved)
            state=dict(model=net.state_dict(),optimizer=optimizer.state_dict(),cpu_rng=torch.get_rng_state(),
                cuda_rng=torch.cuda.get_rng_state_all(),update=step,exposure=exposure,target=target,runtime=runtime,
                spec_hash=ctx.request['spec_hash'],dataset_sha256=data_hash,protocol_sha256=protocol_identity())
            if selected_target:state.update(schema=SCHEMA,semantic_sha256=semantic,active_cuda_rng=torch.cuda.get_rng_state(0),execution_segments=segments)
            durable_torch_save(path,state)
            descriptor=dict(file=str(path.relative_to(target_dir)),sha256=file_hash(path),tensor_sha256=tensor_hash(net.state_dict()),update=step,
                            spec_hash=ctx.request['spec_hash'],dataset_sha256=data_hash)
            atomic_json(pointer,descriptor);last_saved=step
            ctx.checkpoint(dict(schema='compass.remote-training-checkpoint/1',target=target,completed=global_completed+step,total=total_updates,
                                checkpoint=descriptor,spec_hash=ctx.request['spec_hash']))
            ctx.progress(stage='GPU_CHECKPOINT_SAVED',target=target,completed=global_completed+step,total=total_updates,
                         committed=global_completed+step,update=step,checkpoint_sha256=descriptor['sha256'])
            old=sorted((target_dir/'checkpoints').glob('*/state.pt'),key=lambda p:p.parent.name)
            for previous in old[:-2]:
                atomic_json(previous.parent/'evicted.json',dict(sha256=file_hash(previous),reason='DECLARED_LAST_TWO_RETENTION'))
                previous.unlink()
        try:
            while step<2500:
                state=ctx.intent()
                if state:
                    if step!=last_saved:checkpoint()
                    raise Boundary(state)
                row,rng=sample_for_update(dataset['targets'][target],seed+1001*ti,step);tile,selection=crop_section(data_folder,row,rng)
                tick=time.monotonic();detail=update_model(net,optimizer,tile,learning_rate(step),cfg,device);step+=1
                exposure[row['source']][row['orientation']]+=1
                ctx.progress(stage='FULL_CPSAM_FORWARD_BACKWARD_ADAMW',target=target,completed=global_completed+step,total=total_updates,
                             committed=global_completed+last_saved,update=step,seconds=time.monotonic()-tick,selection=selection,**detail)
                optimizer.zero_grad(set_to_none=True)
                if checkpoint_due(step,recipe):checkpoint()
            path=target_dir/'last_model.pt';durable_torch_save(path,net.state_dict())
            manifest=dict(schema='compass.remote-fixed-model/1',model_kind='FULL_CPSAM_V2_REAL_FIXED_DOSE',target=target,file=path.name,
                          sha256=file_hash(path),tensor_sha256=tensor_hash(net.state_dict()),updates=2500,epochs=50,
                          source_TRAIN=[s['scene_key'] for s in inputs['sources']],CHECK_arrays_read=0,selection='LAST_AFTER_EPOCH_50',
                          input_manifest_sha256=file_hash(input_path),dataset_sha256=data_hash,protocol_sha256=protocol_identity(),
                          spec_hash=ctx.request['spec_hash'],runtime=runtime,quality_metrics=None,scientific_model_C=False)
            if selected_target:manifest.update(training_state_schema=SCHEMA,semantic_sha256=semantic,execution_segments=segments)
            atomic_json(final,manifest);models.append(manifest);outputs.extend([ctx.output(path),ctx.output(final)]);global_completed+=2500
        finally:
            del optimizer,net,model;gc.collect();torch.cuda.empty_cache()
    result=dict(schema='compass.remote-result/1',operation='FINETUNE_TARGET_50' if selected_target else 'FINETUNE_FIXED_50',environment_kind='REAL',models=models,
                completed=total_updates,total=total_updates,protocol_sha256=protocol_identity(),CHECK_training_arrays=0,scientific_model_C=False,quality_metrics=None,
                completed_model_reuse=completion_reuse)
    path=ctx.folder/'training-report.json';atomic_json(path,result);outputs.append(ctx.output(path));result['output_files']=outputs
    return result
