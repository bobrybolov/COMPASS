"""Actual full Cellpose-SAM updates on the declared two real TRAIN sources."""
from __future__ import annotations

import ctypes
import gc
import os
from pathlib import Path
import resource
import shutil
import signal
import sys
import time
import traceback
import uuid

import numpy as np

from .core import RouteError, TARGETS, atomic_json, file_hash
from .real_training import validate_plan, learning_rate
from .real_training_protocol import checkpoint_due
from .real_training_data import read, checked_file, prepare_dataset, sample_for_update, crop_section


def tensor_hash(state):
    """Stream tensor bytes without making a full checkpoint-sized buffer."""
    import hashlib
    h=hashlib.sha256()
    for name,tensor in sorted(state.items()):
        a=tensor.detach().cpu().contiguous().numpy()
        h.update(name.encode());h.update(str((a.shape,str(a.dtype))).encode())
        h.update(memoryview(a).cast('B'))
    return h.hexdigest()


def single_update(net,optimizer,tile,lr,cfg):
    import torch
    from .training_runtime import masked_loss
    image,labels,support,flow=tile
    optimizer.zero_grad(set_to_none=True)
    for group in optimizer.param_groups:group['lr']=lr
    net.train()
    prediction=net(torch.from_numpy(image[None]))
    prediction=prediction[0] if isinstance(prediction,(tuple,list)) else prediction
    loss,parts=masked_loss(prediction,torch.from_numpy(flow[None]),
                          torch.from_numpy((labels[None]>0).astype(np.float32)),
                          torch.from_numpy(support[None].astype(np.float32)))
    loss.backward()
    gradients=[p.grad for p in net.parameters() if p.grad is not None]
    if not gradients or not all(torch.isfinite(g).all() for g in gradients):
        raise RouteError('FAILED_NUMERICAL','Градиент отсутствует или содержит неконечные значения.')
    count=sum(p.numel() for p in net.parameters() if p.grad is not None)
    norm=torch.nn.utils.clip_grad_norm_(net.parameters(),cfg['gradient_global_norm_clip'],
                                       error_if_nonfinite=True,foreach=False)
    optimizer.step()
    if not all(torch.isfinite(p).all() for p in net.parameters()):
        raise RouteError('FAILED_NUMERICAL','Неконечные веса после реального update.')
    return dict(loss=float(loss.detach()),flow_loss=float(parts['flow'][0]),
        foreground_loss=float(parts['foreground'][0]),valid_pixels=int(parts['valid_pixels'][0]),
        lr=lr,gradient_norm_before_clip=float(norm),gradient_parameters=count,
        clipped=bool(norm>cfg['gradient_global_norm_clip']),batch_size=1,
        foreground_pixels=int(np.count_nonzero(labels)),known_negative=not bool(labels.any()))


def prune_checkpoints(folder, *, protected=()):
    history=folder/'checkpoint_history';entries=[]
    for path in history.glob('*.json'):
        d=read(path)
        if (folder/d['file']).exists():entries.append(d)
    entries.sort(key=lambda d:(d['update'],d['at']),reverse=True)
    keep={d['file'] for d in entries[:2]}|set(protected)
    for d in entries:
        if d['file'] in keep:continue
        path=(folder/d['file']).resolve()
        if not path.is_relative_to((folder/'checkpoints').resolve()):
            raise RouteError('REAL_TRAIN_CHECKPOINT_PATH','Checkpoint не принадлежит этому запуску.')
        # The permanent manifest remains; evictions are append-only receipts.
        atomic_json(folder/'checkpoint_evictions'/(path.parent.name+'.json'),
                    dict(file=d['file'],sha256=d['sha256'],update=d['update'],
                         reason='DECLARED_RETENTION_LAST_TWO',at=time.time()))
        path.unlink();path.parent.rmdir()


def train_target(directory,target,plan,runtime):
    import torch
    from .full_cellpose import load_full_model,memory_bounded_optimizer,trim_cpu_memory
    from .full_step import stream_torch_save
    directory=Path(directory);folder=directory/target;folder.mkdir(exist_ok=True)
    dataset=read(directory/'dataset.json');dataset_hash=file_hash(directory/'dataset.json')
    plan_hash=file_hash(directory/'plan.json')
    if (dataset['input_manifest_sha256']!=plan['input_manifest_sha256']
            or dataset['protocol_sha256']!=plan['protocol_sha256']):
        raise RouteError('RECOVERY_BLOCKED','Набор не принадлежит плану/P07/P08 этого запуска.')
    rows=dataset['targets'][target]
    if len(rows)!=50 or {r['source'] for r in rows}!=set(plan['sources']):
        raise RouteError('CHECK_TRAINING_FORBIDDEN','Должны обучаться оба и только объявленные TRAIN.')
    for row in rows:checked_file(directory,row)
    cfg=plan['protocols']['P08']['optimizer']
    progress=dict(state='RUNNING',target=target,update=0,committed_update=0,epoch=0.,
                  total_updates=2500,stage='LOAD_FULL_CPSAM',quality_metrics=None)
    def show(**extra):
        progress.update(extra);progress['at']=time.time()
        atomic_json(folder/'progress.json',progress)
    show()
    model=load_full_model(plan['base_checkpoint'],checkpointed=True)
    update=0;loaded_checkpoint=None;before=None;last_descriptor=None
    exposure={s:{o:0 for o in ('YX','ZX','ZY')} for s in plan['sources']}
    if (folder/'latest.json').exists():
        descriptor=read(folder/'latest.json');path=checked_file(folder,descriptor)
        saved=torch.load(path,map_location='cpu',weights_only=True,mmap=True)
        if (saved['plan_sha256']!=plan_hash or saved['dataset_sha256']!=dataset_hash
                or saved['runtime']!=runtime or saved['target']!=target
                or saved['update']!=descriptor['update']):
            raise RouteError('RECOVERY_BLOCKED','Checkpoint относится к другому runtime/target/данным или дозе.')
        model.net.load_state_dict(saved['model'],strict=True,assign=True)
        # assign=True binds new parameters; create AdamW only after binding.
        optimizer=memory_bounded_optimizer(torch.optim.AdamW(model.net.parameters(),lr=cfg['warmup_start_lr'],
            betas=tuple(cfg['betas']),eps=cfg['eps'],weight_decay=cfg['weight_decay'],foreach=False,fused=False))
        optimizer.load_state_dict(saved['optimizer']);torch.set_rng_state(saved['torch_rng'])
        update=saved['update'];exposure=saved['exposure'];loaded_checkpoint=descriptor['file']
        last_descriptor=descriptor
        if tensor_hash(model.net.state_dict())!=descriptor['tensor_sha256']:
            raise RouteError('RECOVERY_BLOCKED','Загруженные параметры не совпали с checkpoint.')
        del saved
        show(update=update,committed_update=update,epoch=update/50,resumed_optimizer_entries=len(optimizer.state))
    else:
        optimizer=memory_bounded_optimizer(torch.optim.AdamW(model.net.parameters(),lr=cfg['warmup_start_lr'],
            betas=tuple(cfg['betas']),eps=cfg['eps'],weight_decay=cfg['weight_decay'],foreach=False,fused=False))
        torch.manual_seed(plan['seed']+1001*TARGETS.index(target))
        before=tensor_hash(model.net.state_dict())
    trim_cpu_memory()
    segment_started=time.monotonic();segment_start_update=update
    def checkpoint():
        nonlocal last_descriptor
        optimizer.zero_grad(set_to_none=True);trim_cpu_memory()
        needed=plan['resources']['checkpoint_estimate_bytes']+1024**3
        if shutil.disk_usage(folder).free<needed:
            raise RouteError('REAL_TRAIN_DISK_CAPACITY','Недостаточно места для атомарного checkpoint.',required=needed)
        show(stage='SAVE_CHECKPOINT')
        location=folder/'checkpoints'/(f'{update:06d}-'+str(uuid.uuid4()))/'state.pt'
        payload=dict(model=model.net.state_dict(),optimizer=optimizer.state_dict(),torch_rng=torch.get_rng_state(),
            update=update,target=target,exposure=exposure,plan_sha256=plan_hash,dataset_sha256=dataset_hash,
            runtime=runtime,protocol_sha256=plan['protocol_sha256'])
        stream_torch_save(location,payload)
        d=dict(file=str(location.relative_to(folder)),sha256=file_hash(location),
               tensor_sha256=tensor_hash(model.net.state_dict()),update=update,at=time.time(),
               plan_sha256=plan_hash,dataset_sha256=dataset_hash)
        atomic_json(folder/'checkpoint_history'/(location.parent.name+'.json'),d)
        atomic_json(folder/'latest.json',d)  # sole durable update commit
        last_descriptor=d
        show(committed_update=update,checkpoint=d['sha256'],stage='CHECKPOINT_COMMITTED')
        prune_checkpoints(folder,protected=([loaded_checkpoint] if loaded_checkpoint else []))
        return d
    terminal='COMPLETE'
    while update<2500:
        intent=read(directory/'control.json')['intent']
        if intent in ('PAUSE','CANCEL'):
            terminal='PAUSED' if intent=='PAUSE' else 'CANCELLED';break
        row,rng=sample_for_update(rows,plan['seed']+1001*TARGETS.index(target),update)
        tile,selection=crop_section(directory,row,rng)
        show(stage='FULL_FORWARD_BACKWARD_ADAMW',next_update=update+1,current_sample=selection)
        tick=time.monotonic()
        detail=single_update(model.net,optimizer,tile,learning_rate(update),cfg)
        update+=1;exposure[row['source']][row['orientation']]+=1
        detail.update(update=update,epoch=update/50,selection=selection,seconds=time.monotonic()-tick,
                      run_id=plan['run_id'],target=target,plan_sha256=plan_hash)
        if update==1:
            after=tensor_hash(model.net.state_dict())
            detail.update(previous_tensor_sha256=before,tensor_sha256=after,weights_changed=before!=after)
            if before==after:raise RouteError('REAL_TRAIN_NO_WEIGHT_UPDATE','Полная модель не изменилась после update.')
            atomic_json(folder/'first_update.json',detail)
        # Re-executed uncommitted suffix gets a new attempt; old diagnostics stay.
        atomic_json(folder/'diagnostics'/(f'{update:06d}-'+str(uuid.uuid4())+'.json'),detail)
        show(update=update,epoch=update/50,last_loss=detail['loss'],last_update_seconds=detail['seconds'],exposure=exposure,
             gradient_parameters=detail['gradient_parameters'],stage='UPDATE_EXECUTED',
             segment_updates=update-segment_start_update,segment_seconds=time.monotonic()-segment_started)
        optimizer.zero_grad(set_to_none=True);trim_cpu_memory()
        if checkpoint_due(update,plan['protocols']['P08']):checkpoint()
    intent=read(directory/'control.json')['intent']
    if intent in ('PAUSE','CANCEL'):terminal='PAUSED' if intent=='PAUSE' else 'CANCELLED'
    if update and (last_descriptor is None or last_descriptor['update']!=update):checkpoint()
    if terminal=='COMPLETE':
        show(stage='SAVE_FINAL_MODEL')
        optimizer.zero_grad(set_to_none=True)
        del optimizer;gc.collect();trim_cpu_memory()
        model_path=folder/'last_model.pt';stream_torch_save(model_path,model.net.state_dict())
        manifest=dict(schema='czi-route.real-fixed-model/1',target=target,run_id=plan['run_id'],
            model_kind='FULL_CPSAM_V2_REAL_FIXED_DOSE',architecture='SAM_VIT_L_24_BLOCKS',
            file='last_model.pt',sha256=file_hash(model_path),tensor_sha256=tensor_hash(model.net.state_dict()),
            base_checkpoint_sha256=plan['base_checkpoint_sha256'],dataset_sha256=dataset_hash,
            input_manifest_sha256=plan['input_manifest_sha256'],protocol_sha256=plan['protocol_sha256'],
            sources=plan['sources'],epochs=50,updates=2500,batch_size=1,exposure=exposure,
            selection='LAST_AFTER_EPOCH_50',normalization=plan['protocols']['P08']['normalization'],
            input_class=plan['input_class'],quality_metrics=None,quality_reason='NOT_REQUESTED_NOT_RUN',
            scientific_model_C=False,device='cpu',dtype='float32',CHECK_arrays_read=0)
        atomic_json(folder/'model_manifest.json',manifest)
    show(state=terminal,stage=terminal,exposure=exposure)
    prune_checkpoints(folder)
    if (folder/'terminal.json').exists():
        atomic_json(folder/'terminal_history'/(str(time.time_ns())+'.json'),read(folder/'terminal.json'))
    atomic_json(folder/'terminal.json',dict(progress,runtime=runtime,
        max_RSS_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024,
        model_manifest='model_manifest.json' if terminal=='COMPLETE' else None))
    return 0


def main():
    parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
    if parent==1 or os.getppid()!=parent:return 125
    directory=Path(sys.argv[1]).resolve();operation=sys.argv[2]
    target=sys.argv[3] if len(sys.argv)>3 else None
    receipt=directory/(target or 'preparation')/'terminal.json'
    try:
        plan=validate_plan(directory)
        from .full_cellpose import runtime_check
        runtime=runtime_check(plan['threads'])
        if operation=='PREPARE' and target is None:
            def progress(done,total,message):
                atomic_json(directory/'preparation_progress.json',dict(completed=done,total=total,message=message))
                intent=read(directory/'control.json')['intent']
                if intent in ('PAUSE','CANCEL'):raise RouteError('REAL_TRAIN_'+intent,'Управление при подготовке набора.')
            value=prepare_dataset(plan['input_manifest'],directory,progress)
            atomic_json(receipt,dict(state='COMPLETE',sections=sum(map(len,value['targets'].values())),
                                    dataset_sha256=file_hash(directory/'dataset.json'),runtime=runtime))
            return 0
        if operation=='TRAIN' and target in TARGETS:return train_target(directory,target,plan,runtime)
        raise RouteError('REAL_TRAIN_OPERATION','Неизвестная операция или target реального обучения.')
    except BaseException as error:
        code=error.code if isinstance(error,RouteError) else type(error).__name__
        state='PAUSED' if code=='REAL_TRAIN_PAUSE' else 'CANCELLED' if code=='REAL_TRAIN_CANCEL' else 'FAILED'
        atomic_json(receipt,dict(state=state,error=error.as_dict() if isinstance(error,RouteError)
                    else dict(code=code,message=str(error)),traceback=traceback.format_exc()))
        if state in ('PAUSED','CANCELLED'):return 0
        traceback.print_exc();return 1


if __name__=='__main__':raise SystemExit(main())
