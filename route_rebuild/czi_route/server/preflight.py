"""Explicit server-side hardware acceptance. Never grants scientific qualification."""
from __future__ import annotations
import argparse,importlib.metadata,json,os,platform,signal,subprocess,sys,time,traceback
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import RemoteError,digest,new_id,read_json,require
from .qualification import code_identity,load_model,runtime_inventory
from .store import boot_id
from .checkpoints import load_checkpoint
from .storage import workspace_storage

def platform_inventory():
    release={}
    if Path('/etc/os-release').exists():
        release={k:v.strip('"') for line in Path('/etc/os-release').read_text().splitlines() if '=' in line for k,v in [line.split('=',1)]}
    return dict(OS=release,kernel=platform.release(),machine=platform.machine(),python=platform.python_version(),boot_id=boot_id())

def check_lock(path):
    """Require complete pinned/hash lines and verify installed distribution versions."""
    import re
    rows={}
    for line in Path(path).read_text().splitlines():
        if not line.strip() or line.startswith('#'):continue
        match=re.fullmatch(r'([A-Za-z0-9_.-]+)==([^ ]+) --hash=sha256:([a-f0-9]{64})(?: --hash=sha256:[a-f0-9]{64})*',line.strip())
        require(match is not None,'GPU_LOCK_FORMAT','Нужен полный hash-pinned lock, без плавающих зависимостей.')
        name,version=match.group(1,2);actual=importlib.metadata.version(name)
        require(actual==version,'GPU_LOCK_VERSION','Установленная версия отличается от lock.',distribution=name,expected=version,actual=actual);rows[name.lower().replace('_','-')]=version
    required={'torch','torchvision','cellpose','numpy','scipy','scikit-image','tifffile','aicspylibczi'}
    require(required<=set(rows),'GPU_LOCK_INCOMPLETE','В lock отсутствует часть научной среды.',missing=sorted(required-set(rows)))
    installed={d.metadata['Name'].lower().replace('_','-'):d.version for d in importlib.metadata.distributions() if d.metadata.get('Name')}
    require(set(installed)-{'pip','setuptools','wheel'}<=set(rows),'GPU_LOCK_INCOMPLETE','Не все установленные зависимости включены в lock.',missing=sorted(set(installed)-set(rows)-{'pip','setuptools','wheel'}))
    return rows

def fixture():
    import numpy as np
    z,y,x=np.mgrid[:3,:256,:256];volume=np.exp(-((x-123)**2+(y-131)**2+(z-1)**2*30)/900).astype(np.float32)
    image=np.stack([volume[1],np.zeros((256,256),np.float32),np.zeros((256,256),np.float32)])
    labels=(volume[1]>.4).astype(np.uint32);support=np.ones((256,256),bool);support[:4]=False
    flow=np.stack([np.zeros_like(volume[1]),np.zeros_like(volume[1])]);return image,labels,support,flow

def probe(profile,checkpoint,folder):
    import copy,numpy as np,torch
    from .training import update_model,durable_torch_save
    from ..real_training_protocol import protocols
    from ..real_training_step import tensor_hash
    from ..suitability import infer_plane
    facts=platform_inventory()
    require(facts['OS'].get('ID')=='ubuntu' and facts['OS'].get('VERSION_ID')=='26.04' and facts['machine']=='x86_64','GPU_PLATFORM_UNQUALIFIED','Этот профиль предназначен для Ubuntu Server 26.04 amd64.')
    require(facts['python']==profile.get('python_version'),'GPU_PYTHON_VERSION','Python не совпал с профилем.')
    lock=check_lock(profile['runtime_lock']);runtime=runtime_inventory(profile);device=torch.device('cuda',runtime['device_index'])
    properties=next(g for g in __import__('czi_route.server.resources',fromlist=['gpu_inventory']).gpu_inventory() if g['uuid']==profile['gpu_uuid'])
    require(properties['driver']==profile.get('driver_version'),'GPU_DRIVER_CHANGED','Driver не совпал с профилем.')
    torch.cuda.set_device(device);allocation=torch.ones((1024,1024),device=device);require(float((allocation*2).sum())==2097152.);torch.cuda.synchronize(device);del allocation
    cfg=protocols()['P08']['optimizer'];tile=fixture();torch.manual_seed(431);torch.cuda.manual_seed_all(431)
    small=torch.nn.Conv2d(3,3,1);gpu=copy.deepcopy(small).to(device)
    optim=lambda net:torch.optim.AdamW(net.parameters(),lr=1e-5,betas=tuple(cfg['betas']),eps=cfg['eps'],weight_decay=cfg['weight_decay'],foreach=False,fused=False)
    a=update_model(small,optim(small),tile,1e-5,cfg,torch.device('cpu'));b=update_model(gpu,optim(gpu),tile,1e-5,cfg,device)
    tolerance=profile['numerical_tolerances'];require(set(tolerance)=={'rtol','atol'} and 0<tolerance['rtol']<=1e-3 and 0<tolerance['atol']<=1e-4,'GPU_TOLERANCE_PROFILE','Нужны заранее объявленные ограниченные допуски.')
    for name,tensor in small.state_dict().items():
        require(torch.allclose(tensor,gpu.state_dict()[name].cpu(),**tolerance),'GPU_FIXTURE_NUMERICAL','GPU fixture превысил объявленный допуск.')
    del gpu,small;torch.cuda.empty_cache()
    tick=time.monotonic();model,runtime=load_model(checkpoint,profile,training=True);net=model.net
    loaded_hash=tensor_hash(net.state_dict());optimizer=optim(net)
    detail=update_model(net,optimizer,tile,1e-5,cfg,device);torch.cuda.synchronize(device)
    changed=tensor_hash(net.state_dict());require(changed!=loaded_hash,'GPU_MODEL_NOT_UPDATED','Полные веса CPSAM не изменились.')
    masks,_=infer_plane(model,tile[0][0],dict(flow_threshold=.4,cellprob_threshold=0.,dynamics_iterations=200));torch.cuda.synchronize(device)
    path=folder/'full-checkpoint.pt';optimizer.zero_grad(set_to_none=True)
    cpu_rng=torch.get_rng_state();cuda_rng=torch.cuda.get_rng_state_all()
    durable_torch_save(path,dict(schema='compass.preflight-checkpoint/1',model=net.state_dict(),optimizer=optimizer.state_dict(),
        cpu_rng=cpu_rng,cuda_rng=cuda_rng,runtime=runtime,update=1,exposure={'CALIBRATION_ONLY':1},source_hash=code_identity()))
    checksum=file_hash(path);saved=load_checkpoint(path,checksum)
    require(saved['runtime']==runtime and saved['update']==1 and saved['exposure']=={'CALIBRATION_ONLY':1},
            'GPU_RESUME_METADATA','Не восстановилась полная metadata сохранения.')
    net.load_state_dict(saved['model']);optimizer.load_state_dict(saved['optimizer']);torch.set_rng_state(saved['cpu_rng']);torch.cuda.set_rng_state_all(saved['cuda_rng'])
    require(tensor_hash(net.state_dict())==changed and file_hash(path)==checksum,'GPU_RESUME_INTEGRITY','Не подтвердилось восстановление полного GPU checkpoint.')
    require(torch.equal(cpu_rng,torch.get_rng_state()) and all(torch.equal(x,y) for x,y in zip(cuda_rng,torch.cuda.get_rng_state_all())),'GPU_RNG_RESUME','Не восстановлено состояние RNG.')
    state_count=len(optimizer.state)
    require(state_count>0 and all(s['exp_avg'].device==device and s['exp_avg_sq'].device==device for s in optimizer.state.values()),'GPU_OPTIMIZER_DEVICE','Состояния AdamW восстановлены на другом устройстве.')
    return dict(platform=facts,runtime=runtime,GPU=properties,installed_lock=lock,source_hash=code_identity(),profile_hash=digest(profile),
        full_CPSAM_forward_backward=True,model_loaded_tensor_hash=loaded_hash,model_updated_tensor_hash=changed,optimizer_states=state_count,
        checkpoint_sha256=checksum,GPU_to_same_GPU_checkpoint_load=True,checkpoint_metadata_roundtrip=True,CPU_RNG_restored=True,CUDA_RNG_restored=True,
        fixture_cpu_loss=a['loss'],fixture_gpu_loss=b['loss'],numerical_tolerances=tolerance,inference_output_shape=list(masks.shape),
        peak_allocated_VRAM_bytes=torch.cuda.max_memory_allocated(device),seconds=time.monotonic()-tick,update=detail,
        scientific_qualification=False,engineering_only=True,real_TRAIN_executed=False,CHECK_arrays_read=0)

def main():
    p=argparse.ArgumentParser(description='Explicit COMPASS server preflight; no CPU fallback or scientific approval')
    p.add_argument('--workspace',type=Path,required=True);p.add_argument('--profile');p.add_argument('--checkpoint',type=Path)
    p.add_argument('--qualify',action='store_true');p.add_argument('--inspect',action='store_true');p.add_argument('--_probe',type=Path,help=argparse.SUPPRESS)
    a=p.parse_args();os.environ['CUBLAS_WORKSPACE_CONFIG']=':4096:8'
    if a._probe:
        request=read_json(a._probe);out=a._probe.parent/'probe.json'
        try:atomic_json(out,dict(state='PASS',evidence=probe(request['profile'],request['checkpoint'],a._probe.parent)));return 0
        except BaseException as e:atomic_json(out,dict(state='FAIL',error=e.as_dict() if hasattr(e,'as_dict') else dict(code=type(e).__name__,message=str(e)),traceback=traceback.format_exc()));return 1
    facts=dict(platform=platform_inventory(),storage=workspace_storage(a.workspace),source_hash=code_identity(),server_configured=(a.workspace/'profiles.json').exists(),GPU_qualification='NOT_RUN')
    if a.inspect:print(json.dumps(facts,ensure_ascii=False,indent=2));return 0
    workspace_storage(a.workspace,require_disk=True)
    require(a.qualify and a.profile and a.checkpoint,'QUALIFY_ARGUMENTS','Для acceptance укажите профиль и закреплённый checkpoint.')
    profiles=read_json(a.workspace/'profiles.json');profile=next((v for v in profiles if v['id']==a.profile),None)
    require(profile is not None,'PROFILE_NOT_CONFIGURED','Профиль не настроен.')
    require(profile.get('device')=='cuda' and profile.get('environment_kind')=='REAL' and profile.get('dtype')=='float32' and profile.get('AMP') is False and profile.get('TF32') is False and profile.get('compile') is False and profile.get('batch_size')==1,'PRECISION_PROFILE','Нужен явный CUDA float32 / batch1 / no AMP,TF32,compile.')
    require(profile.get('device_index')==0 and type(profile.get('native_stack_budget_bytes')) is int and profile['native_stack_budget_bytes']>0,'GPU_PROFILE_REQUIRED','Назначенная GPU отображается как cuda:0; задайте явный предел нативного стека.')
    seconds=profile.get('qualification_wall_seconds');require(type(seconds) is int and 30<=seconds<=1800,'QUALIFICATION_BUDGET','Укажите ограниченный бюджет qualification.')
    from .resources import admit
    base_operations={'SUITABILITY_RANK3','FINETUNE_FIXED_50'}
    require(base_operations<=set(profile.get('operations',[]))<=base_operations|{'APPLY_PROJECT_3D','FINETUNE_ADAPTIVE','COMPARE_ABC','FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D','FINETUNE_EXPERIMENT','CHECK_EXPERIMENT','APPLY_EXPERIMENT','CHECK_EXPERIMENT_3D','ASSEMBLE_EXPERIMENT','CHECK_CHANNEL_DENSITY'},'QUALIFICATION_SCOPE','Базовый preflight проверяет пригодность и fixed50. Другие операции требуют своей проверки маршрута.')
    lease,admission=admit(a.workspace,profile,'FINETUNE_FIXED_50');id_=new_id();folder=a.workspace/'qualification-evidence'/id_;folder.mkdir(parents=True)
    atomic_json(folder/'request.json',dict(profile=profile,checkpoint=str(a.checkpoint.resolve()),admission=admission))
    child=None
    try:
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[2]),PYTHONNOUSERSITE='1',OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',CUDA_VISIBLE_DEVICES=profile['gpu_uuid'])
        with (folder/'probe.log').open('w') as log:
            child=subprocess.Popen([profile['python'],'-B','-m','czi_route.server.preflight','--workspace',str(a.workspace),'--_probe',str(folder/'request.json')],env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,pass_fds=(lease.fileno(),))
            try:code=child.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid,signal.SIGTERM)
                try:child.wait(timeout=15)
                except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=5)
                raise RemoteError('GPU_PREFLIGHT_BUDGET','Preflight превысил заданный бюджет.')
        require(code==0 and (folder/'probe.json').exists(),'GPU_PREFLIGHT_FAILED','Preflight не завершён; профиль не квалифицирован.',evidence_id=id_)
        result=read_json(folder/'probe.json');require(result['state']=='PASS','GPU_PREFLIGHT_FAILED','Preflight завершился ошибкой.')
        receipt=dict(id=id_,state='QUALIFIED_FOR_DECLARED_SCOPE',operations=sorted(base_operations),source_hash=code_identity(),profile_hash=digest(profile),
            runtime_lock_sha256=file_hash(profile['runtime_lock']),boot_id=boot_id(),GPU_uuid=profile['gpu_uuid'],engineering_only=True,scientific_qualification=False,
            evidence_file=str((folder/'probe.json').relative_to(a.workspace)),evidence_sha256=file_hash(folder/'probe.json'),at=time.time())
        atomic_json(a.workspace/'qualifications'/(profile['id']+'.json'),receipt);print(json.dumps(receipt,ensure_ascii=False));return 0
    except BaseException as e:
        atomic_json(folder/'failed.json',dict(state='NOT_QUALIFIED',error=e.as_dict() if hasattr(e,'as_dict') else dict(code=type(e).__name__,message=str(e))));raise
    finally:lease.close()

if __name__=='__main__':raise SystemExit(main())
