"""Controlled P08 CPU updates, masked loss and verified full-state recovery.

PyTorch 2.14: https://docs.pytorch.org/docs/2.14/generated/torch.optim.AdamW.html
Checkpoints: https://docs.pytorch.org/tutorials/beginner/saving_loading_models.html
The visible phantom run is a component test, never a substitute Cellpose model.
"""
from __future__ import annotations

import copy
import fcntl
import io
import json
import os
from pathlib import Path
import time
import uuid

import numpy as np

from .core import RouteError, atomic_bytes, atomic_json, file_hash, identity, MODEL_SHA256, TARGETS
from .flow_targets import CELLPOSE_DYNAMICS_SHA256
from .training_math import BalancedSampler, PairedController, d4, parameters, protocol


def masked_loss(prediction, flow, foreground, support):
    import torch
    import torch.nn.functional as F
    if (prediction.ndim != 4 or prediction.shape[1] != 3 or flow.shape != prediction[:, :2].shape
            or foreground.shape != prediction[:, 2].shape or support.shape != foreground.shape):
        raise RouteError('TRAIN_LOSS_GRID','Нужны три выхода и совпадающие карты flow/foreground/support.')
    if not all(torch.isfinite(t).all() for t in [prediction,flow,foreground,support]):
        raise RouteError('FAILED_NUMERICAL','Неконечные значения в loss inputs.')
    if not torch.all((support == 0) | (support == 1)) or not torch.all((foreground == 0) | (foreground == 1)):
        raise RouteError('TRAIN_LOSS_SUPPORT','Нужны отдельные бинарные foreground/support.')
    n=support.sum(dim=(1,2))
    if torch.any(n == 0):
        raise RouteError('ALL_INVALID_TILE','Плитка без валидной поддержки исключается с ledger reason.')
    # P08: sum two flow components / (4 * valid pixels), plus per-sample BCE.
    # On all-valid input this equals pinned Cellpose MSE/2 + BCE, including background.
    Lflow=(((prediction[:,:2]-5*flow)**2)*support[:,None]).sum(dim=(1,2,3))/(4*n)
    Lfg=(F.binary_cross_entropy_with_logits(prediction[:,2],foreground,reduction='none')*support).sum(dim=(1,2))/n
    return (Lflow+Lfg).mean(), {'flow':Lflow.detach(),'foreground':Lfg.detach(),'valid_pixels':n.detach()}


def optimizer_for(net, lr=1e-5):
    import torch
    p=parameters()
    return torch.optim.AdamW(net.parameters(),lr=lr,betas=tuple(p['betas']),eps=p['eps'],
                             weight_decay=p['weight_decay'],amsgrad=False,foreach=False,maximize=False,capturable=False,differentiable=False,fused=False)


def balanced_update(net, optimizer, tiles, microbatch, lr):
    """Each sample is one source/orientation; preserve its mean under accumulation."""
    import torch
    if not tiles or type(microbatch) is not int or microbatch < 1:
        raise RouteError('TRAIN_MICROBATCH','Нужен непустой эффективный batch и положительный microbatch.')
    for group in optimizer.param_groups:group['lr']=lr
    optimizer.zero_grad(set_to_none=True)
    net.train()
    loss_total=flow_total=fg_total=0.;valid_pixels=0
    for start in range(0,len(tiles),microbatch):
        batch=tiles[start:start+microbatch]
        images=torch.from_numpy(np.stack([t[0] for t in batch])).to(dtype=torch.float32,device='cpu')
        flows=torch.from_numpy(np.stack([t[3] for t in batch])).to(dtype=torch.float32,device='cpu')
        fg=torch.from_numpy(np.stack([t[1]>0 for t in batch])).to(dtype=torch.float32,device='cpu')
        support=torch.from_numpy(np.stack([t[2] for t in batch])).to(dtype=torch.float32,device='cpu')
        output=net(images);output=output[0] if isinstance(output,(tuple,list)) else output
        loss,detail=masked_loss(output,flows,fg,support)
        weighted=loss*(len(batch)/len(tiles))
        weighted.backward()
        loss_total+=float(weighted.detach())
        flow_total+=float(detail['flow'].sum())/len(tiles);fg_total+=float(detail['foreground'].sum())/len(tiles)
        valid_pixels+=int(detail['valid_pixels'].sum())
    gradients=[p.grad for p in net.parameters() if p.grad is not None]
    if not gradients or not all(torch.isfinite(g).all() for g in gradients):
        optimizer.zero_grad(set_to_none=True)
        raise RouteError('FAILED_NUMERICAL','Неконечный или отсутствующий градиент; update не выполнен.')
    norm=torch.nn.utils.clip_grad_norm_(net.parameters(),parameters()['gradient_global_norm_clip'],error_if_nonfinite=True,foreach=False)
    optimizer.step()
    if not all(torch.isfinite(p).all() for p in net.parameters()):
        raise RouteError('FAILED_NUMERICAL','Неконечные веса после optimizer update.')
    return {'loss':loss_total,'flow_loss':flow_total,'foreground_loss':fg_total,'valid_pixels':valid_pixels,
            'gradient_norm_before_clip':float(norm),'clipped':bool(norm>1),'lr':lr,'effective_batch':len(tiles),
            'microbatch':microbatch,'normalization_inside_model':False}


def code_fingerprint():
    return {n:file_hash(Path(__file__).with_name(n)) for n in ['training_runtime.py','training_math.py','flow_targets.py']}


def torch_runtime(threads):
    import torch,importlib.metadata
    if importlib.metadata.version('cellpose')!='4.2.1.1' or torch.__version__!='2.14.0+cpu':
        raise RouteError('TRAIN_RUNTIME_MISMATCH','Требуется закреплённый CPU PyTorch 2.14.0 / Cellpose 4.2.1.1.')
    torch.set_num_threads(threads)
    if torch.get_num_interop_threads()!=1:torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    return {n:importlib.metadata.version(n) for n in ['torch','cellpose','numpy','scipy','fastremap']}|{
        'device':'cpu','dtype':'float32','threads':threads,'interop_threads':1,'loader_workers':0,'code':code_fingerprint()}


def tiny_model():
    import torch
    # A deliberately small, explicitly separate model for executor qualification.
    return torch.nn.Sequential(torch.nn.Conv2d(3,4,3,padding=1),torch.nn.Tanh(),torch.nn.Conv2d(4,3,1))


def load_cellpose_net(checkpoint, expected_sha256=MODEL_SHA256):
    """Exact custom path and CPU float32; no stock path fallback or download."""
    import torch,importlib.metadata
    from cellpose import models
    path=Path(checkpoint).expanduser().resolve(strict=True)
    if expected_sha256!=MODEL_SHA256 or not path.is_file() or file_hash(path)!=expected_sha256:
        raise RouteError('MODEL_LOAD_MISMATCH','Нужны исходные immutable cpsam_v2 веса с заданным SHA256.')
    if importlib.metadata.version('cellpose')!='4.2.1.1':
        raise RouteError('TRAIN_RUNTIME_MISMATCH','Изменилась версия Cellpose.')
    model=models.CellposeModel(gpu=False,device=torch.device('cpu'),pretrained_model=str(path),use_bfloat16=False)
    if Path(model.pretrained_model).resolve()!=path or file_hash(path)!=expected_sha256:
        raise RouteError('MODEL_LOAD_MISMATCH','Cellpose загрузил другой файл.')
    if any(p.dtype!=torch.float32 or p.device.type!='cpu' for p in model.net.parameters()):
        raise RouteError('TRAIN_NUMERICAL_PROFILE','Нужен CPU float32 без BF16/AMP.')
    return model.net


def create_engineering_run(project_directory,target,seed=42,microbatch=1,threads=1,updates=64,wall_seconds=300):
    if (target not in TARGETS or type(seed) is not int or not 0<=seed<=2**31-2 or type(updates) is not int
            or not 2<=updates<=400 or type(microbatch) is not int or microbatch not in [1,2,3]
            or type(threads) is not int or threads not in [1,2,3,4] or type(wall_seconds) is not int or not 1<=wall_seconds<=21600):
        raise RouteError('ENGINEERING_RUN_PLAN','Нужны явные ограниченные параметры проверки.')
    run_id=str(uuid.uuid4());directory=Path(project_directory)/'training'/'engineering_runs'/run_id
    directory.mkdir(parents=True,exist_ok=False)
    plan={'schema':'czi-route.phantom-training/1','run_id':run_id,'target':target,'seed':int(seed),
          'deadline_unix':time.time()+wall_seconds,
          'microbatch':microbatch,'threads':threads,'updates_per_fold':updates,'wall_seconds':wall_seconds,
          'model_kind':'TINY_CONV_PHANTOM_ONLY','input_kind':'SYNTHETIC_PHANTOM_NOT_HUMAN_GT',
          'base_cellpose_weights_used':False,'scientific_model_C':False,'training_profile_sha256':identity(protocol()),
          'parameters':parameters(),'code':code_fingerprint()}
    atomic_json(directory/'plan.json',plan)
    atomic_json(directory/'control.json',{'intent':'RUN','sequence':0})
    atomic_json(directory/'run.json',{'run_id':run_id,'state':'PENDING','path':str(directory),'plan_sha256':file_hash(directory/'plan.json'),
                                     'engineering_only':True,'scientific_model_C':False,'updates':{'A_to_B':0,'B_to_A':0}})
    return directory


def control_run(directory,intent):
    if intent not in ['RUN','PAUSE','CANCEL']:raise ValueError(intent)
    directory=Path(directory);p=directory/'control.json';old=json.loads(p.read_text())
    if old['intent']=='CANCEL' and intent!='CANCEL':
        raise RouteError('TRAIN_CANCELLED_NOT_RESUMABLE','Отменённая проверка не возобновляется; создайте новый запуск.')
    atomic_json(p,{'intent':intent,'sequence':old['sequence']+1})


def assert_run_idle(directory):
    lock=(Path(directory)/'owner.lock').open('a+b')
    try:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RouteError('TRAIN_RUN_OWNED','Рабочий процесс ещё владеет запуском.')
    finally:lock.close()


def _phantom_data(directory,plan,progress):
    import torch
    from cellpose import dynamics
    if file_hash(Path(dynamics.__file__))!=CELLPOSE_DYNAMICS_SHA256:
        raise RouteError('FLOW_BACKEND_MISMATCH','Изменился закреплённый код flow targets.')
    arrays={};pools=[]
    y,x=np.indices((256,256));counter=0
    for si,source in enumerate(['PHANTOM_A','PHANTOM_B']):
        for oi,orientation in enumerate(['YX','ZX','ZY']):
            ids=[];n=(2,3,4,3,2,5)[si*3+oi]
            for ti in range(n):
                rng=np.random.default_rng(plan['seed']+si*1000+oi*100+ti)
                height=256 if orientation=='YX' else 113
                labels=np.zeros((height,256),np.uint32)
                if ti!=n-1: # Known reviewed negative examples remain in every stratum.
                    yy,xx=np.indices(labels.shape)
                    for label in range(1,4):
                        cy=int(rng.integers(18,height-18));cx=int(rng.integers(18,238));radius=int(rng.integers(7,14))
                        labels[(yy-cy)**2+(xx-cx)**2<=radius**2]=label
                from .sections import component_labels
                labels,_=component_labels(labels)
                fields=dynamics.labels_to_flows([labels.copy()],files=None,device=torch.device('cpu'),redo_flows=True,niter=None,return_flows=True)[0]
                key=f'{si}-{oi}-{ti}';ids.append(key)
                image=np.zeros((3,256,256),np.float32);image[0,:height]=np.clip(.15+.65*(labels>0)+rng.normal(0,.03,labels.shape),0,1)
                L=np.zeros((256,256),np.uint32);L[:height]=labels
                support=np.zeros((256,256),np.uint8);support[:height]=1
                flow=np.zeros((2,256,256),np.float32);flow[:,:height]=fields[2:]
                arrays[key+'_image']=image;arrays[key+'_labels']=L;arrays[key+'_support']=support;arrays[key+'_flow']=flow
                counter+=1
                if progress:progress(counter,19,'Фантомы: fresh full-section flow targets, без человеческой GT')
            pools.append({'source':source,'orientation':orientation,'role':'DEMO_TRAIN','tiles':ids})
    buffer=io.BytesIO();np.savez_compressed(buffer,**arrays);atomic_bytes(directory/'phantom_data.npz',buffer.getvalue())
    atomic_json(directory/'tile_manifest.json',{'pools':pools,'sha256':file_hash(directory/'phantom_data.npz'),
                'input_kind':'SYNTHETIC_PHANTOM_NOT_HUMAN_GT','known_negative_samples_retained':True,'flow_before_padding':True})
    return arrays,pools


def _save_checkpoint(directory,state,status):
    import torch
    payload=io.BytesIO();torch.save(state,payload)
    data=payload.getvalue();digest=__import__('hashlib').sha256(data).hexdigest()
    generation=directory/'checkpoints'/digest;generation.mkdir(parents=True,exist_ok=True)
    if not (generation/'state.pt').exists():atomic_bytes(generation/'state.pt',data)
    if file_hash(generation/'state.pt')!=digest:raise RouteError('TRAIN_CHECKPOINT_CHANGED','Повреждён checkpoint.')
    record={'schema':'czi-route.training-checkpoint/1','generation':digest,'payload_sha256':digest,'path':str((generation/'state.pt').relative_to(directory)),
            'plan_sha256':state['plan_sha256'],'runtime':state['runtime'],'updates':status['updates'],'engineering_only':True}
    atomic_json(generation/'manifest.json',record)
    previous=json.loads((directory/'latest.json').read_text()) if (directory/'latest.json').exists() else None
    atomic_json(directory/'latest.json',dict(record,previous_generation=previous['generation'] if previous else None))
    atomic_json(directory/'run.json',dict(status,checkpoint_generation=digest))
    return digest


def load_checkpoint(directory,plan_hash,runtime):
    import torch
    pointer=json.loads((Path(directory)/'latest.json').read_text());p=Path(directory)/pointer['path']
    if not p.resolve().is_relative_to(Path(directory).resolve()) or file_hash(p)!=pointer['payload_sha256']:
        raise RouteError('RECOVERY_BLOCKED','Checkpoint отсутствует или повреждён.')
    if pointer['plan_sha256']!=plan_hash or pointer['runtime']!=runtime:
        raise RouteError('RECOVERY_BLOCKED','Входы, код, устройство или runtime не совпадают; resume запрещён.')
    # Only our hash-verified tensor/basic-type state is accepted; arbitrary pickle globals are denied.
    state=torch.load(p,map_location='cpu',weights_only=True)
    if state['plan_sha256']!=plan_hash or state['runtime']!=runtime:
        raise RouteError('RECOVERY_BLOCKED','Payload не соответствует checkpoint manifest.')
    return state


def execute_engineering_run(request,progress=None):
    import torch
    directory=Path(request['run_directory']).resolve();plan_path=directory/'plan.json'
    plan=json.loads(plan_path.read_text());plan_hash=file_hash(plan_path)
    if (plan.get('schema')!='czi-route.phantom-training/1' or plan.get('model_kind')!='TINY_CONV_PHANTOM_ONLY'
            or plan.get('input_kind')!='SYNTHETIC_PHANTOM_NOT_HUMAN_GT' or plan.get('scientific_model_C') is not False):
        raise RouteError('ENGINEERING_ONLY','Этот entry point не принимает реальные изображения и не создаёт модель C.')
    if plan['code']!=code_fingerprint() or plan['training_profile_sha256']!=identity(protocol()):
        raise RouteError('RECOVERY_BLOCKED','Изменился зафиксированный код или P08.')
    runtime=torch_runtime(plan['threads'])
    lock=(directory/'owner.lock').open('a+b')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:raise RouteError('TRAIN_RUN_OWNED','Этот запуск уже принадлежит другому рабочему процессу.')
    started=time.monotonic();status=json.loads((directory/'run.json').read_text())
    diagnostic=[]
    try:
        intent=json.loads((directory/'control.json').read_text())['intent']
        if intent=='CANCEL':raise RouteError('TRAIN_CANCELLED_NOT_RESUMABLE','Запуск отменён; restart создаёт новый ID.')
        if time.time()>=plan['deadline_unix']:
            raise RouteError('TRAIN_TIME_LIMIT','Исходный срок запуска истёк; resume не продлевает его.')
        if (directory/'tile_manifest.json').exists():
            tm=json.loads((directory/'tile_manifest.json').read_text())
            if file_hash(directory/'phantom_data.npz')!=tm['sha256']:raise RouteError('RECOVERY_BLOCKED','Изменились входные фантомы.')
            with np.load(directory/'phantom_data.npz',allow_pickle=False) as a:arrays={n:a[n] for n in a.files}
            pools=tm['pools']
        else:arrays,pools=_phantom_data(directory,plan,progress)
        torch.manual_seed(plan['seed']);base=tiny_model().state_dict()
        networks={name:tiny_model() for name in ['A_to_B','B_to_A']}
        for net in networks.values():net.load_state_dict(copy.deepcopy(base))
        optimizers={name:optimizer_for(net) for name,net in networks.items()}
        samplers={name:BalancedSampler(pools,plan['seed'],[source]) for name,source in [('A_to_B','PHANTOM_A'),('B_to_A','PHANTOM_B')]}
        baseline={s:{'AP50':0.,'AP75':0.,'positive_instances':1} for s in ['PHANTOM_A','PHANTOM_B']}
        controller=PairedController(['PHANTOM_A','PHANTOM_B'],baseline,max(len(p['tiles']) for p in pools))
        # No AP event is fabricated from loss. This empty controller is part of
        # the recovery payload; scalar controller behavior is qualified separately.
        if (directory/'latest.json').exists():
            saved=load_checkpoint(directory,plan_hash,runtime)
            if saved['data_sha256']!=file_hash(directory/'phantom_data.npz'):
                raise RouteError('RECOVERY_BLOCKED','Входные данные не совпадают с immutable checkpoint; resume запрещён.')
            for name in networks:
                networks[name].load_state_dict(saved['models'][name]);optimizers[name].load_state_dict(saved['optimizers'][name])
                samplers[name]=BalancedSampler.restore(pools,saved['samplers'][name])
            torch.set_rng_state(saved['torch_rng']);controller=PairedController.restore(saved['controller'])
            diagnostic=saved['diagnostics'];status['resumed_from_updates']={n:s.update for n,s in samplers.items()}
        status.update(state='RUNNING',runtime=runtime,pid=os.getpid(),engineering_only=True,scientific_model_C=False,
                      full_3D_validation='NOT_RUN_NO_QUALIFIED_VALIDATOR',checkpoint_protocol='TENSOR_OPTIMIZER_RNG_SAMPLER_CONTROLLER')
        atomic_json(directory/'run.json',status)
        def snapshot(state_name):
            status.update(state=state_name,updates={n:s.update for n,s in samplers.items()},
                          optimizer_updates_total=sum(s.update for s in samplers.values()),duration_this_segment_seconds=time.monotonic()-started,
                          actual_cellpose_fine_tuning=False,model_kind='TINY_CONV_PHANTOM_ONLY')
            status['model_weights_changed']=any(not torch.equal(v,base[k]) for net in networks.values() for k,v in net.state_dict().items())
            payload={'plan_sha256':plan_hash,'runtime':runtime,'models':{n:net.state_dict() for n,net in networks.items()},
                     'optimizers':{n:o.state_dict() for n,o in optimizers.items()},'torch_rng':torch.get_rng_state(),
                     'samplers':{n:s.state() for n,s in samplers.items()},'controller':controller.state(),'diagnostics':diagnostic,
                     'intent':json.loads((directory/'control.json').read_text()),'data_sha256':file_hash(directory/'phantom_data.npz')}
            status['checkpoint_generation']=_save_checkpoint(directory,payload,status)
        snapshot('RUNNING')
        last_checkpoint=time.monotonic()
        while min(s.update for s in samplers.values())<plan['updates_per_fold']:
            intent=json.loads((directory/'control.json').read_text())['intent']
            if intent in ('PAUSE','CANCEL'):
                snapshot('PAUSED' if intent=='PAUSE' else 'CANCELLED');break
            if time.time()>=plan['deadline_unix']:
                snapshot('LIMIT_WALL_TIME');break
            name=min(samplers,key=lambda n:samplers[n].update)
            sampler=samplers[name]
            if sampler.update>=plan['updates_per_fold']:continue
            selected=sampler.batch();tiles=[]
            for item in selected:
                key=item['tile'];tiles.append(d4(arrays[key+'_image'],arrays[key+'_labels'],arrays[key+'_support'],arrays[key+'_flow'],item['augmentation']))
            detail=balanced_update(networks[name],optimizers[name],tiles,plan['microbatch'],controller.learning_rate(sampler.update))
            sampler.advance();detail.update(fold=name,update=sampler.update,cycle=sampler.update/sampler.M,
                                           strata=[{'source':i['source'],'orientation':i['orientation'],'tile':i['tile'],'weight':i['weight'],'augmentation':i['augmentation']} for i in selected])
            diagnostic.append(detail)
            if progress:progress(sum(s.update for s in samplers.values()),2*plan['updates_per_fold'],'Фантомы: AdamW, равные TRAIN/orientation градиенты; не модель C')
            if sum(s.update for s in samplers.values())%8==0 or time.monotonic()-last_checkpoint>=600:
                snapshot('RUNNING');last_checkpoint=time.monotonic()
        else:
            # A request arriving during the final update still owns the terminal
            # outcome; reaching the counter limit cannot erase CANCEL/PAUSE.
            final_intent=json.loads((directory/'control.json').read_text())['intent']
            snapshot('CANCELLED' if final_intent=='CANCEL' else 'PAUSED' if final_intent=='PAUSE' else 'ENGINEERING_LIMIT_REACHED')
        atomic_json(directory/'diagnostics.json',{'input_kind':plan['input_kind'],'rows':diagnostic,'accuracy_metrics':None})
        return dict(status,path=str(directory),run_id=plan['run_id'],scientific_qualification='NOT_ESTABLISHED',
                    diagnostics_path=str(directory/'diagnostics.json'),
                    interpretation='EXECUTOR_COMPONENT_ONLY_NOT_CELLPOSE_QUALIFICATION',previous_application_modules=[])
    except BaseException as error:
        # Keep the last valid immutable pointer; never label numerical failure as convergence.
        reason=error.code if isinstance(error,RouteError) else type(error).__name__
        state='CANCELLED' if reason=='TRAIN_CANCELLED_NOT_RESUMABLE' else 'LIMIT_WALL_TIME' if reason=='TRAIN_TIME_LIMIT' else 'FAILED'
        status.update(state=state,error=error.as_dict() if isinstance(error,RouteError) else {'code':reason,'message':str(error)})
        atomic_json(directory/'run.json',status)
        raise
    finally:
        fcntl.flock(lock,fcntl.LOCK_UN);lock.close()


def probe_training_backend(request):
    """Read model metadata on the meta device; no forward/backward or allocation of weights."""
    import torch,importlib.metadata
    from cellpose import train,models
    path=Path(request['checkpoint']).expanduser().resolve(strict=True)
    if file_hash(path)!=MODEL_SHA256:raise RouteError('MODEL_LOAD_MISMATCH','Изменился исходный cpsam_v2 checkpoint.')
    if importlib.metadata.version('cellpose')!='4.2.1.1' or torch.__version__!='2.14.0+cpu':
        raise RouteError('TRAIN_RUNTIME_MISMATCH','Нужен закреплённый Cellpose/PyTorch CPU runtime.')
    # https://docs.pytorch.org/docs/2.14/notes/serialization.html#layout-control
    metadata=torch.load(path,map_location='meta',weights_only=True,mmap=True)
    tensors=[]
    def walk(value):
        if isinstance(value,torch.Tensor):tensors.append(value)
        elif isinstance(value,dict):
            for v in value.values():walk(v)
        elif isinstance(value,(tuple,list)):
            for v in value:walk(v)
    walk(metadata)
    if not tensors or any(t.device.type!='meta' for t in tensors):raise RouteError('MODEL_METADATA','Не удалось прочитать только метаданные весов.')
    count=sum(t.numel() for t in tensors if t.is_floating_point())
    memory={k:int(v.split()[0])*1024 for line in Path('/proc/meminfo').read_text().splitlines() if ':' in line for k,v in [line.split(':',1)] if k in ['MemTotal','MemAvailable']}
    minimum=count*4*4 # float32 weights, gradients, two AdamW moments; excludes activations/temporary buffers
    margin=memory['MemAvailable']-minimum
    state='INSUFFICIENT_RESOURCE_MARGIN' if margin<1024**3 else 'CAPACITY_NOT_QUALIFIED'
    if file_hash(path)!=MODEL_SHA256:raise RouteError('MODEL_LOAD_MISMATCH','Checkpoint изменился во время чтения.')
    return {'schema':'czi-route.training-capability/1','state':state,'checkpoint':str(path),'model_sha256':MODEL_SHA256,
            'floating_tensor_elements':count,'tensor_count':len(tensors),'stored_dtypes':sorted({str(t.dtype) for t in tensors}),
            'estimated_CPU_float32_weight_grad_AdamW_bytes':minimum,'memory':memory,'remaining_before_activations_bytes':margin,
            'estimate_scope':'ONE_ACTIVE_MODEL_ONLY', 'estimated_two_resident_folds_bytes':2*minimum,
            'paired_resident_capacity':'ESTIMATE_EXCEEDS_TOTAL_RAM' if 2*minimum>memory['MemTotal'] else 'NOT_QUALIFIED',
            'estimate_assumption':'ALL_FLOATING_CHECKPOINT_ELEMENTS_TRAINABLE; BUFFERS_MAY_MAKE_THIS_CONSERVATIVE',
            'activation_memory':'NOT_MEASURED','full_forward_backward':'NOT_RUN','model_weights_allocated':False,
            'meta_device_only':True,'train_module_sha256':file_hash(Path(train.__file__)),'models_module_sha256':file_hash(Path(models.__file__)),
            'runtime':{n:importlib.metadata.version(n) for n in ['cellpose','torch','numpy','scipy']},
            'scientific_qualification':'NOT_ESTABLISHED','real_fine_tuning_ready':False}
