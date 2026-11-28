"""One bounded full CPSAM operation in an independently reclaimable process."""
from __future__ import annotations

import json,os,resource,sys,time,traceback,uuid
from pathlib import Path
import numpy as np

from .core import RouteError,atomic_json,file_hash,identity,MODEL_SHA256


def stream_torch_save(path,value):
    import torch
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name('.writing-'+str(uuid.uuid4()))
    with temporary.open('wb') as stream:
        torch.save(value,stream);stream.flush();os.fsync(stream.fileno())
    os.replace(temporary,path)


def operate(request,folder):
    from .full_route import code_hashes
    if request.get('code')!=code_hashes():raise RouteError('RECOVERY_BLOCKED','Изменился код полного шага после фиксации плана.')
    import torch
    from .full_cellpose import runtime_check,load_full_model,memory_bounded_optimizer,trim_cpu_memory,predict_full,inference_profile
    from .full_route_data import compact_normalization,save_npz,SOURCES
    from .synthetic_3d import instance_metrics
    from .synthetic_route import _tile,tensor_identity
    from .training_math import BalancedSampler
    from .training_runtime import balanced_update,optimizer_for
    root=Path(request['run_directory']).resolve();operation=request['operation']
    if operation not in ['PREPARE','TRAIN','EVAL','APPLY'] or request.get('scope')!='FULL_CELLPOSE_SYNTHETIC_ONLY':
        raise RouteError('FULL_MODEL_SCOPE','Этот исполнитель допускает только синтетический полный Cellpose.')
    if request.get('source') not in SOURCES+['SYNTH_APPLY']:
        raise RouteError('CHECK_TRAINING_FORBIDDEN','Неизвестный источник полного синтетического цикла.')
    if operation=='TRAIN' and (request['source'] not in SOURCES or request['role']!='DEMO_TRAIN'):
        raise RouteError('CHECK_TRAINING_FORBIDDEN','Градиенты допускаются только для синтетических TRAIN.')
    if operation=='PREPARE':
        from .full_route_data import prepare_compact
        runtime=runtime_check(request['threads'])
        dataset=prepare_compact(root,request['seed'],request['clip'])
        return {'scope':request['scope'],'operation':operation,'runtime':runtime,
                'dataset_sha256':file_hash(root/'dataset.json'),'M':dataset['M'],
                'sections':len(dataset['sections']),'negative_sections':dataset['negative_sections']}
    manifest_path=root/'dataset.json'
    if file_hash(manifest_path)!=request['dataset_sha256']:raise RouteError('RECOVERY_BLOCKED','Изменился синтетический dataset.')
    dataset=json.loads(manifest_path.read_text());runtime=runtime_check(request['threads'])
    if request['inference_profile']!=inference_profile():
        raise RouteError('FULL_3D_PROFILE_CHANGED','Не совпадает закреплённый full-3D профиль.')
    for row in dataset['sources'].values():
        p=(root/row['file']).resolve()
        if not p.is_relative_to(root) or file_hash(p)!=row['sha256']:raise RouteError('RECOVERY_BLOCKED','Изменился входной 3D-фантом.')
    status=lambda **kw:atomic_json(folder/'progress.json',dict(operation=operation,pid=os.getpid(),**kw))
    status(stage='LOAD_FULL_CPSAM')
    model=load_full_model(request['base_checkpoint'],checkpointed=operation=='TRAIN');previous=None
    if request.get('checkpoint'):
        descriptor=request['checkpoint'];path=(root/descriptor['file']).resolve()
        if not path.is_relative_to(root) or file_hash(path)!=descriptor['sha256']:
            raise RouteError('RECOVERY_BLOCKED','Повреждён checkpoint полного Cellpose.')
        previous=torch.load(path,map_location='cpu',weights_only=True,mmap=True)
        if previous['plan_sha256']!=request['plan_sha256'] or previous['dataset_sha256']!=request['dataset_sha256']:
            raise RouteError('RECOVERY_BLOCKED','Checkpoint относится к другому плану/данным.')
        model.net.load_state_dict(previous['model'],strict=True,assign=True)
        if tensor_identity(model.net.state_dict())!=descriptor['tensor_sha256']:
            raise RouteError('RECOVERY_BLOCKED','Не совпали фактически загруженные параметры.')
    trim_cpu_memory();forward_count=0
    def observed(net,inputs):
        nonlocal forward_count
        forward_count+=1;status(stage='FULL_NETWORK_FORWARD',forward_calls=forward_count)
    handle=model.net.register_forward_pre_hook(observed)
    result={'scope':request['scope'],'operation':operation,'runtime':runtime,'architecture':'CPSAM_SAM_VIT_L_24_BLOCKS',
            'model_floating_elements':sum(p.numel() for p in model.net.parameters()),'forward_calls':0,
            'scientific_model_C':False,'full_model':True,'weights_file_sha256':MODEL_SHA256}
    try:
        if operation=='TRAIN':
            if file_hash(root/'tiles.npz')!=dataset['tiles_sha256']:raise RouteError('RECOVERY_BLOCKED','Изменились обучающие сечения.')
            sampler=BalancedSampler.restore(dataset['pools'],request['sampler'])
            if previous and (previous['sampler']!=request['sampler'] or previous['update']!=request['expected_update']):
                raise RouteError('RECOVERY_BLOCKED','Неверное продолжение sampler/дозы.')
            optimizer=memory_bounded_optimizer(optimizer_for(model.net))
            if previous:
                optimizer.load_state_dict(previous['optimizer']);torch.set_rng_state(previous['rng'])
            else:torch.manual_seed(request['seed'])
            before=tensor_identity(model.net.state_dict());items=sampler.batch()
            expected=set(request['gradient_sources'])
            if set(sampler.sources)!=expected or not expected<=set(SOURCES):
                raise RouteError('CHECK_TRAINING_FORBIDDEN','Нарушена изоляция gradient sources.')
            with np.load(root/'tiles.npz',allow_pickle=False) as arrays:
                tiles=[_tile(arrays,item) for item in items]
            initial_optimizer_entries=len(optimizer.state);status(stage='FULL_FORWARD_BACKWARD_ADAMW',effective_batch=len(tiles))
            tick=time.monotonic();detail=balanced_update(model.net,optimizer,tiles,1,request['lr']);seconds=time.monotonic()-tick
            sampler.advance();after=tensor_identity(model.net.state_dict())
            gradients=sum(p.numel() for p in model.net.parameters() if p.grad is not None)
            # The next update starts with zero_grad, and gradients are not part
            # of a checkpoint. Release their ~1.2 GiB before streaming AdamW.
            optimizer.zero_grad(set_to_none=True);trim_cpu_memory()
            payload={'model':model.net.state_dict(),'optimizer':optimizer.state_dict(),'rng':torch.get_rng_state(),
                     'sampler':sampler.state(),'update':sampler.update,'plan_sha256':request['plan_sha256'],
                     'dataset_sha256':request['dataset_sha256'],'runtime':runtime,'request_sha256':identity(request)}
            status(stage='STREAM_CHECKPOINT',update=sampler.update)
            path=folder/'state.pt';stream_torch_save(path,payload);digest=file_hash(path)
            target=root/'checkpoints'/(digest+'.pt');target.parent.mkdir(parents=True,exist_ok=True);os.replace(path,target)
            result.update(checkpoint={'file':str(target.relative_to(root)),'sha256':digest,'tensor_sha256':after,
                'update':sampler.update,'parent':request.get('checkpoint',{}).get('sha256') if request.get('checkpoint') else None},
                update=sampler.update,sampler=sampler.state(),detail=detail,update_seconds=seconds,
                previous_tensor_sha256=before,weights_changed=before!=after,gradient_parameters=gradients,
                optimizer_initial_entries=initial_optimizer_entries,optimizer_entries=len(optimizer.state),
                gradient_sources=sorted(expected),effective_batch=len(items),activation_checkpointed_blocks=24)
        else:
            if operation=='APPLY':
                path=root/'final_model.pt';stream_torch_save(path,model.net.state_dict());model_file_hash=file_hash(path)
                # Apply the actual serialized file, not a still-live training object.
                loaded=torch.load(path,map_location='cpu',weights_only=True,mmap=True)
                expected=tensor_identity(model.net.state_dict())
                model.net.load_state_dict(loaded,strict=True,assign=True)
                if tensor_identity(model.net.state_dict())!=expected:
                    raise RouteError('MODEL_LOAD_MISMATCH','Не совпали повторно загруженные финальные веса.')
                result['final_model']={'file':path.name,'sha256':model_file_hash,'tensor_sha256':expected,
                     'model_kind':'FULL_CPSAM_V2_SYNTHETIC_FINETUNED','scientific_model_C':False}
                result['model_loaded_from_saved_file']=True
            source=request['source'];row=dataset['sources'][source]
            with np.load(root/row['file'],allow_pickle=False) as a:volume={n:a[n] for n in ('W','labels','support')}
            image,norm=compact_normalization(volume,request['clip'])
            status(stage='FULL_CELLPOSE_3D_INFERENCE')
            tick=time.monotonic();labels,flows,prob=predict_full(model,image);seconds=time.monotonic()-tick
            metric=instance_metrics(volume['labels'][2:5],labels,volume['support'][2:5])
            model_hash=tensor_identity(model.net.state_dict())
            prediction=folder/'prediction.npz';save_npz(prediction,{'labels':labels,'flow_zyx':flows,'cellprob':prob})
            result.update(metrics=metric,model_tensor_sha256=model_hash,source=source,
                inference_seconds=seconds,normalization=norm,prediction_file=str(prediction.relative_to(root)),
                prediction_sha256=file_hash(prediction),full_3D_cellpose_dynamics=True)
            result['inference_profile']=request['inference_profile']
        result.update(forward_calls=forward_count,max_RSS_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024,
            previous_application_modules=[n for n in sys.modules if n=='compass_czi63x' or n.startswith(('compass_czi63x.','czi_batch.','cziqc.'))])
        if file_hash(Path(request['base_checkpoint']))!=MODEL_SHA256:
            raise RouteError('MODEL_LOAD_MISMATCH','Изменился исходный файл cpsam_v2.')
        return result
    finally:handle.remove()


def main(path):
    import ctypes,signal
    # Do not leave a large unguarded child behind if its owning worker dies.
    parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
    if parent==1 or os.getppid()!=parent:return 125
    folder=Path(path).parent;request=json.loads(Path(path).read_text());tick=time.monotonic()
    atomic_json(folder/'started.json',{'pid':os.getpid(),'request_sha256':identity(request),'at':time.time()})
    try:
        value=operate(request,folder);atomic_json(folder/'result.json',{'state':'COMPLETE','value':value,'seconds':time.monotonic()-tick});return 0
    except BaseException as error:
        atomic_json(folder/'result.json',{'state':'FAILED','error':error.as_dict() if isinstance(error,RouteError)
                     else {'code':type(error).__name__,'message':str(error)},'traceback':traceback.format_exc()})
        traceback.print_exc();return 1


if __name__=='__main__':raise SystemExit(main(sys.argv[1]))
