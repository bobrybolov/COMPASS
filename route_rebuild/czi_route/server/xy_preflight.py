"""Explicit XY full-model/device canary. No user TRAIN or CHECK arrays are opened."""
import argparse,os,signal,subprocess
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import read_json,digest,require,new_id
from ..xy_protocol import RECIPE,PROFILE,OPERATIONS,FIXED
from .qualification import require_qualification,code_identity,runtime_inventory
from .store import boot_id

def probe(request,folder):
 import numpy as np,torch
 from cellpose import dynamics
 from ..xy_backend import FullBackend
 from ..full_route_data import save_npz
 from ..xy_metrics import evaluate
 execution=request['profile'];require(execution['inference_tile_batch']==1,'XY_TILE_BATCH','XY требует tile batch1.')
 runtime=runtime_inventory(execution);prepared=folder/'prepared';prepared.mkdir()
 y,x=np.mgrid[:512,:512];image=np.exp(-((x-256)**2+(y-256)**2)/900).astype(np.float32);labels=(image>.4).astype(np.uint32)
 flow=dynamics.labels_to_flows([labels],device=torch.device('cpu'),redo_flows=True,niter=None,return_flows=True)[0][2:].astype(np.float32)
 path=prepared/'section.npz';save_npz(path,dict(image=image,labels=labels,support=np.ones_like(labels,np.uint8),flow=flow))
 rows=[dict(id=s+str(z),source=s,source_z=z,orientation='YX',file='section.npz',sha256=file_hash(path),negative=False) for s in ('CAL_A','CAL_B') for z in range(9)]
 atomic_json(prepared/'dataset.json',dict(sources=['CAL_A','CAL_B'],input_sha256=digest(request),targets={'488_soma':rows}))
 backend=FullBackend(request['checkpoint'],prepared,'488_soma',runtime,profile=execution);key=digest(request);seed=143
 try:
  backend.open('A_to_B',None,seed,key);detail=backend.update(['CAL_A'],0,seed,1e-6)
  require(detail['gradient_parameters']>0,'XY_FULL_UPDATE','Нет полного обновления.')
  metadata=dict(schema='compass.xy-full-state/1',plan_sha256=key,fold='A_to_B',update=1,seed=seed,runtime=runtime,controller=None,sampler='HASHED_XY_EPOCH_UPDATE_9_OR_18')
  checkpoint=folder/'full-state.pt';backend.save_checkpoint(checkpoint,metadata);backend.close();backend.open('A_to_B',checkpoint,seed,key)
  require(backend.loaded_update==1 and len(backend.optimizer.state)>0,'XY_FULL_RESUME','Не восстановлен AdamW/RNG/sampler.')
  backend.optimizer=None;image=np.repeat(image[None],9,axis=0)
  a=backend.prediction(image,folder/'repeat0','CAL_B',source_z=list(range(9)));b=backend.prediction(image,folder/'repeat1','CAL_B',source_z=list(range(9)))
  require(np.array_equal(a,b),'XY_REPEATABILITY','XY512 не воспроизводится.')
  metrics=evaluate(np.repeat(labels[None],9,axis=0),a,np.ones_like(a,np.uint8))
  result=dict(state='PASS',source_hash=code_identity(),runtime=runtime,recipe_sha256=digest(RECIPE),profile_sha256=digest(PROFILE),full_CPSAM_updated=True,full_state_roundtrip=True,XY512_repeatable=True,inference_shape=list(a.shape),metrics_space=metrics['space'],update=detail,full_checkpoint_bytes=checkpoint.stat().st_size,CHECK_arrays_read=0,real_TRAIN_arrays_read=0,scientific_qualification=False)
  atomic_json(folder/'probe.json',result);return result
 finally:backend.close()

def main():
 p=argparse.ArgumentParser(description='Отдельная инженерная проверка XY на назначенной GPU')
 p.add_argument('--workspace',type=Path,required=True);p.add_argument('--profile',type=Path);p.add_argument('--checkpoint',type=Path);p.add_argument('--seconds',type=int,default=1800);p.add_argument('--_probe',type=Path);a=p.parse_args()
 os.environ['CUBLAS_WORKSPACE_CONFIG']=':4096:8'
 if a._probe:probe(read_json(a._probe),a._probe.parent);return
 require(a.profile and a.checkpoint and 60<=a.seconds<=3600,'XY_PREFLIGHT_ARGUMENTS','Нужны профиль,веса и конечный лимит.')
 execution=read_json(a.profile);require(set(OPERATIONS)<=set(execution['operations']),'XY_PREFLIGHT_SCOPE','Профиль должен явно объявлять три XY операции.')
 prior=require_qualification(a.workspace,execution,'FINETUNE_FIXED_50')
 from .resources import admit
 lease,_=admit(a.workspace,execution,FIXED);folder=a.workspace/'qualification-evidence'/new_id();folder.mkdir(parents=True)
 request=dict(profile=execution,checkpoint=str(a.checkpoint.resolve()),recipe_sha256=digest(RECIPE));atomic_json(folder/'request.json',request)
 try:
  env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[2]),PYTHONNOUSERSITE='1',CUDA_VISIBLE_DEVICES=execution['gpu_uuid'],OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='1')
  with (folder/'probe.log').open('w') as log:
   child=subprocess.Popen([execution['python'],'-B','-m','czi_route.server.xy_preflight','--workspace',str(a.workspace),'--_probe',str(folder/'request.json')],env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,pass_fds=(lease.fileno(),))
   try:code=child.wait(timeout=a.seconds)
   except subprocess.TimeoutExpired:
    os.killpg(child.pid,signal.SIGTERM)
    try:child.wait(timeout=10)
    except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=5)
    code=-1
  require(code==0 and (folder/'probe.json').is_file() and read_json(folder/'probe.json')['state']=='PASS','XY_PREFLIGHT_FAILED','XY canary не пройден. Допуск не добавлен.')
  evidence=dict(file=str((folder/'probe.json').relative_to(a.workspace)),sha256=file_hash(folder/'probe.json'))
  updated=dict(prior,operations=sorted(set(prior['operations'])|set(OPERATIONS)),additional_operation_evidence=dict(prior.get('additional_operation_evidence',{}),**{op:evidence for op in OPERATIONS}))
  atomic_json(folder/'prior-qualification.json',prior);atomic_json(a.workspace/'qualifications'/(execution['id']+'.json'),updated)
  for op in OPERATIONS:require_qualification(a.workspace,execution,op)
 finally:lease.close()
if __name__=='__main__':main()
