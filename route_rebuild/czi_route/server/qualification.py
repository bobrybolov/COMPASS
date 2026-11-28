"""A server-owned qualification receipt is tied to code, lock and actual device."""
from __future__ import annotations
import hashlib,os,platform,re,subprocess,sys
from pathlib import Path
from ..remote_contracts import digest,read_json,require
from ..core import file_hash
from .deterministic_sam import POLICY,install_relative_position_reference

def require_position_policy(profile):
    require(profile.get('relative_position_backend')==POLICY,'REL_POS_PROFILE',
            'Нужен явный CPU_FLOAT32_REFERENCE для детерминированного оператора SAM.')

def canonical_gpu_uuid(value):
    """Compare Torch's bare _CUuuid and NVIDIA's GPU-prefixed UUID strictly."""
    raw=str(value)
    if raw.startswith('GPU-'):raw=raw[4:]
    require(re.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}',raw) is not None,
            'GPU_IDENTITY','GPU не предоставила допустимый UUID.')
    return 'GPU-'+raw.lower()

def code_identity():
    root=Path(__file__).resolve().parents[1]
    for name in ('REMOTE_SOURCE_MANIFEST.json','XY_SOURCE_MANIFEST.json'):
        manifest=read_json(root/'spec'/name)
        for row in manifest['documents']:
            path=(root/'spec'/row['path']).resolve()
            require(path.is_relative_to((root/'spec').resolve()) and path.is_file() and file_hash(path)==row['sha256'],'REMOTE_SOURCE_CHANGED','Изменился закреплённый remote/XY source.')
    paths=[p for p in root.rglob('*') if p.is_file() and (p.suffix=='.py' or p.is_relative_to(root/'spec') and p.suffix in ('.json','.md')) and '__pycache__' not in str(p)]
    return digest({str(p.relative_to(root)):file_hash(p) for p in sorted(paths)})

def require_qualification(root,profile,operation):
    if operation in ('CHECK_EXPERIMENT_3D','ASSEMBLE_EXPERIMENT'):
        from .xy_volume_preflight import require_cpu_qualification
        return require_cpu_qualification(root,profile,'ASSEMBLE_XY_3D')
    if operation in ('FINETUNE_EXPERIMENT','CHECK_EXPERIMENT','APPLY_EXPERIMENT','CHECK_CHANNEL_DENSITY'):
        from .learning_preflight import require_learning_qualification
        return require_learning_qualification(root,profile,operation)
    from ..xy_volume_remote import OPERATIONS as VOLUME_OPS
    if operation=='PREDICT_XY_FOR_ASSEMBLY':
        from .xy_predict_preflight import require_prediction_qualification
        return require_prediction_qualification(root,profile)
    if operation in VOLUME_OPS:
        from .xy_volume_preflight import require_cpu_qualification
        return require_cpu_qualification(root,profile,operation)
    require_position_policy(profile)
    require(profile.get('device')=='cuda' and profile.get('environment_kind')=='REAL','GPU_PROFILE_REQUIRED','Для реальных данных нужен явный GPU-профиль.')
    require(profile.get('dtype')=='float32' and profile.get('AMP') is False and profile.get('TF32') is False,'PRECISION_PROFILE','Нужен закреплённый float32 без AMP/TF32.')
    require(profile.get('compile') is False and profile.get('batch_size')==1,'PRECISION_PROFILE','Compile должен быть выключен; batch обучения — 1.')
    require(type(profile.get('inference_tile_batch')) is int and 1<=profile['inference_tile_batch']<=32,'TILE_BATCH_PROFILE','GPU tile batch должен быть явно закреплён.')
    require(type(profile.get('native_stack_budget_bytes')) is int and profile['native_stack_budget_bytes']>0,'NATIVE_STACK_BUDGET','Нужен явный предел памяти нативного стека.')
    path=Path(root)/'qualifications'/(profile['id']+'.json')
    require(path.is_file(),'GPU_NOT_QUALIFIED','GPU-профиль ещё не проверен на сервере.')
    receipt=read_json(path)
    require(receipt.get('state')=='QUALIFIED_FOR_DECLARED_SCOPE' and operation in receipt.get('operations',[]),'GPU_NOT_QUALIFIED','Операция не входит в проверенную область.')
    require(receipt.get('source_hash')==code_identity() and receipt.get('profile_hash')==digest(profile),'GPU_PROFILE_STALE','Изменился код или профиль GPU; требуется новый preflight.')
    require(receipt.get('boot_id')==Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'GPU_BOOT_CHANGED','После перезагрузки нужен свежий GPU preflight.')
    require(receipt.get('GPU_uuid')==profile.get('gpu_uuid') and receipt.get('engineering_only') is True and receipt.get('scientific_qualification') is False,'GPU_NOT_QUALIFIED','Не соответствует область qualification.')
    lock=Path(profile['runtime_lock']);require(lock.is_file() and file_hash(lock)==receipt.get('runtime_lock_sha256'),'GPU_LOCK_CHANGED','Изменился runtime lock.')
    evidence=(Path(root)/receipt['evidence_file']).resolve()
    require(evidence.is_relative_to(Path(root).resolve()) and evidence.is_file() and file_hash(evidence)==receipt['evidence_sha256'],'GPU_EVIDENCE_CHANGED','Изменились acceptance evidence профиля.')
    if operation in ('APPLY_PROJECT_3D','FINETUNE_ADAPTIVE','COMPARE_ABC','FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D'):
        extra=receipt.get('additional_operation_evidence',{}).get(operation)
        require(extra is not None,'GPU_NOT_QUALIFIED','Нет отдельной проверки выбранной операции на этой GPU.')
        route=(Path(root)/extra['file']).resolve()
        require(route.is_relative_to(Path(root).resolve()) and route.is_file() and file_hash(route)==extra['sha256'],'GPU_EVIDENCE_CHANGED','Изменился результат проверки 3D-маршрута.')
    # Config files and receipts are server-local owner inputs, never accepted from HTTP.
    return receipt

def runtime_inventory(profile):
    require_position_policy(profile)
    import importlib.metadata,torch,cellpose
    from ..full_cellpose import LIBRARY_PINS
    require(torch.cuda.is_available(),'GPU_UNAVAILABLE','CUDA GPU недоступен; CPU fallback запрещён.')
    require(importlib.metadata.version('cellpose')=='4.2.1.1','CELLPOSE_VERSION','Нужен закреплённый Cellpose 4.2.1.1.')
    require(torch.__version__.split('+')[0]=='2.14.0','TORCH_VERSION','Нужна отдельная GPU-сборка закреплённого torch 2.14.0.')
    root=Path(cellpose.__file__).parent
    require(all(file_hash(root/n)==h for n,h in LIBRARY_PINS.items()),'CELLPOSE_SOURCE','Изменился закреплённый Cellpose.')
    index=profile.get('device_index',0);require(type(index) is int and 0<=index<torch.cuda.device_count())
    require(index==0 and torch.cuda.device_count()==1 and os.environ.get('CUDA_VISIBLE_DEVICES')==profile['gpu_uuid'],'GPU_VISIBILITY_MAPPING','Worker должен видеть только назначенную GPU под cuda:0.')
    prop=torch.cuda.get_device_properties(index);uuid=canonical_gpu_uuid(getattr(prop,'uuid',''))
    require(uuid and uuid==profile.get('gpu_uuid'),'GPU_IDENTITY','GPU UUID не совпал с выбранным профилем.')
    torch.set_num_threads(int(profile.get('CPU_threads',2)));torch.use_deterministic_algorithms(True)
    torch.backends.cuda.matmul.allow_tf32=False;torch.backends.cudnn.allow_tf32=False
    torch.backends.cudnn.benchmark=False;torch.backends.cudnn.deterministic=True
    require(os.environ.get('CUBLAS_WORKSPACE_CONFIG')==':4096:8','CUDA_DETERMINISM','CUBLAS_WORKSPACE_CONFIG должен быть закреплён до загрузки torch.')
    lock=Path(profile['runtime_lock']);require(lock.is_file(),'GPU_LOCK_REQUIRED','Не найден полный hashed runtime lock.')
    from .resources import gpu_inventory
    cards=[g for g in gpu_inventory() if g['uuid']==uuid];require(len(cards)==1 and cards[0]['driver']==profile['driver_version'],'GPU_DRIVER_CHANGED','Изменился driver выбранной GPU.')
    versions={d.metadata['Name'].lower().replace('_','-'):d.version for d in importlib.metadata.distributions() if d.metadata.get('Name')}
    return dict(device='cuda',device_index=index,gpu_uuid=uuid,GPU_name=prop.name,VRAM_bytes=prop.total_memory,
                torch=str(torch.__version__),cellpose=importlib.metadata.version('cellpose'),CUDA=torch.version.cuda,
                cuDNN=torch.backends.cudnn.version(),compute_capability=list(torch.cuda.get_device_capability(index)),
                driver=cards[0]['driver'],CUDA_VISIBLE_DEVICES=os.environ['CUDA_VISIBLE_DEVICES'],python=platform.python_version(),distributions=versions,
                CPU_threads=torch.get_num_threads(),dtype='float32',AMP=False,TF32=False,compile=False,relative_position_backend=POLICY,runtime_lock_sha256=file_hash(lock),source_hash=code_identity())

def load_model(path,profile,*,training=False,expected_sha256=None):
    import torch
    from cellpose import models
    from cellpose.vit import CPSAM
    from ..core import MODEL_SHA256
    from ..full_cellpose import activation_checkpointing
    runtime=runtime_inventory(profile);path=Path(path)
    install_relative_position_reference()
    require(type(profile.get('inference_tile_batch')) is int and 1<=profile['inference_tile_batch']<=32,'TILE_BATCH_PROFILE','Не указан явный inference tile batch.')
    from ..remote_contracts import sha256
    expected=MODEL_SHA256 if expected_sha256 is None else sha256(expected_sha256)
    require(not training or expected==MODEL_SHA256,'BASE_MODEL_HASH','Обучение начинается от закреплённых исходных весов.')
    require(file_hash(path)==expected,'BASE_MODEL_HASH' if expected_sha256 is None else 'MODEL_LOAD_MISMATCH','Неверные закреплённые веса CPSAM.')
    with torch.device('meta'):net=CPSAM(dtype=torch.float32)
    state=torch.load(path,map_location='cpu',weights_only=True,mmap=True)
    if set(net.state_dict())-set(state)=={'diam_labels','diam_mean'}:
        state=dict(state,diam_labels=torch.tensor([30.]),diam_mean=torch.tensor([30.]))
    net.load_state_dict(state,strict=True,assign=True)
    device=torch.device('cuda',runtime['device_index']);net.to(device=device,dtype=torch.float32)
    if training:activation_checkpointing(net)
    class VerifiedModel(models.CellposeModel):
        def __init__(self):
            self.net=net;self.device=device;self.gpu=True;self.backbone='sam_vitl';self.pretrained_model=str(path);self._compass_tile_batch=profile['inference_tile_batch']
    return VerifiedModel(),runtime
