"""Portable target checkpoints need explicit evidence for changed runtimes."""
from pathlib import Path
from ..core import file_hash
from ..remote_contracts import digest,read_json,require

SCHEMA='compass.training-state/2'

def runtime_class(runtime):
    """Exact software/driver/device class; only physical instance fields differ."""
    return digest({k:v for k,v in runtime.items() if k not in ('gpu_uuid','CUDA_VISIBLE_DEVICES')})

def semantic_identity(args,input_sha,dataset_sha,target,protocol_sha):
    return digest(dict(contract='FIXED50_TARGET_BATCH1_FP32',target=target,seed=args.get('seed',42),
                       input_manifest_sha256=input_sha,dataset_sha256=dataset_sha,protocol_sha256=protocol_sha))

def validate(state,current_runtime,semantic_sha,workspace,source_hash):
    require(state.get('schema')==SCHEMA and state.get('semantic_sha256')==semantic_sha,'GPU_RESUME_IDENTITY','Checkpoint принадлежит другому научному плану/входам.')
    require(type(state.get('update')) is int and 0<=state['update']<=2500,'GPU_RESUME_IDENTITY','Неверная позиция обучения.')
    old=state['runtime']
    if old==current_runtime:return dict(mode='EXACT_RUNTIME',previous_runtime_sha256=digest(old),current_runtime_sha256=digest(current_runtime))
    # A certificate cannot silently migrate libraries, source or precision.
    for key in ('torch','cellpose','CUDA','cuDNN','python','distributions','dtype','AMP','TF32','compile','relative_position_backend','source_hash','runtime_lock_sha256'):
        require(old.get(key)==current_runtime.get(key),'GPU_RESUME_IDENTITY','Изменился программный/численный контракт.',field=key)
    root=Path(workspace).resolve();old_hash=digest(old);new_hash=digest(current_runtime)
    path=root/'resume-qualifications'/(old_hash+'-'+new_hash+'.json')
    by_class=False
    if not path.exists():
        path=root/'resume-class-qualifications'/(runtime_class(old)+'-'+runtime_class(current_runtime)+'.json');by_class=True
    require(path.is_file(),'GPU_RESUME_COMPATIBILITY_NOT_QUALIFIED','Для новой GPU/runtime ещё нет проверки переносимости.')
    receipt=read_json(path)
    matched=receipt.get('old_runtime_class_sha256')==runtime_class(old) and receipt.get('new_runtime_class_sha256')==runtime_class(current_runtime) if by_class else receipt.get('old_runtime_sha256')==old_hash and receipt.get('new_runtime_sha256')==new_hash
    require(receipt.get('state')=='QUALIFIED_FOR_DECLARED_SCOPE' and receipt.get('source_hash')==source_hash and matched
            and receipt.get('checkpoint_schema')==SCHEMA and receipt.get('mode') in ('BITWISE_IDENTICAL','WITHIN_PREREGISTERED_TOLERANCE'),
            'GPU_RESUME_COMPATIBILITY_NOT_QUALIFIED','Не совпала область сертификата продолжения.')
    evidence=(root/receipt['evidence_file']).resolve()
    require(evidence.is_relative_to(root) and evidence.is_file() and file_hash(evidence)==receipt['evidence_sha256'],'GPU_RESUME_COMPATIBILITY_NOT_QUALIFIED','Нет целого результата проверки переноса.')
    if by_class:require(receipt.get('training_protocol_sha256')==state.get('protocol_sha256') and state.get('protocol_sha256') is not None,'GPU_RESUME_COMPATIBILITY_NOT_QUALIFIED','Не совпал тренировочный протокол class certificate.')
    return dict(mode=receipt['mode'],qualification_id=receipt['id'],previous_runtime_sha256=old_hash,current_runtime_sha256=new_hash,qualification_scope='RUNTIME_CLASS_PAIR' if by_class else 'EXACT_RUNTIME_PAIR')
