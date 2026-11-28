"""Independent GT-free CPSAM prediction qualification; graph/U0 is insufficient."""
import argparse,json,os,subprocess,sys
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import read_json,require,digest,new_id

def inventory(profile):
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[2]),PYTHONNOUSERSITE='1',OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='1');env.pop('PYTHONHOME',None)
    if profile['device']=='cuda':
        command='import sys,json;from czi_route.server.qualification import runtime_inventory;print(json.dumps(runtime_inventory(json.loads(sys.argv[1]))))'
        run=subprocess.run([profile['python'],'-c',command,json.dumps(profile)],capture_output=True,text=True,check=True,timeout=60,env=dict(env,CUDA_VISIBLE_DEVICES=profile['gpu_uuid'],CUBLAS_WORKSPACE_CONFIG=':4096:8'))
        return json.loads(run.stdout.strip())
    require(profile['device']=='cpu','XV_PREDICTION_DEVICE','Неизвестное устройство XY inference.')
    run=subprocess.run([profile['xy_python'],'-c','import json;from czi_route.full_cellpose import runtime_check;print(json.dumps(runtime_check()))'],capture_output=True,text=True,check=True,timeout=60,env=dict(env,CUDA_VISIBLE_DEVICES=''))
    return json.loads(run.stdout.strip())

def require_prediction_qualification(root,profile):
    from .qualification import code_identity
    require(profile.get('environment_kind')=='REAL' and 'PREDICT_XY_FOR_ASSEMBLY' in profile.get('operations',[]),'XV_PREDICTION_PROFILE','Нужен отдельный профиль GT-free XY prediction.')
    qp=Path(root)/'qualifications'/(profile['id']+'-xy-predict.json');require(qp.is_file(),'XV_PREDICTION_NOT_QUALIFIED','Выполните отдельный GT-free CPSAM XY preflight.')
    q=read_json(qp);require(q['schema']=='compass.xy-prediction-qualification/1' and q['state']=='QUALIFIED_FOR_DECLARED_SCOPE' and q['profile_hash']==digest(profile) and q['source_hash']==code_identity() and q['boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'XV_PREDICTION_STALE','Изменились профиль, код или загрузка сервера.')
    from ..xy_volume_runtime import checked
    evidence=read_json(checked(root,q['evidence_file'],q['evidence_sha256']))
    require(q['scientific_qualification'] is False and q['engineering_only'] is True and file_hash(profile['runtime_lock'])==q['runtime_lock_sha256'] and evidence['evidence']['GT_arrays_read']==0 and evidence['evidence']['runtime']==inventory(profile),'XV_PREDICTION_STALE','Изменён neural runtime или GT-free scope.')
    return q

def probe(root,profile,weights):
    import numpy as np
    from ..xy_volume_project import image_bundle,predict
    from ..xy_volume_input import grid,read
    from .qualification import code_identity
    root=Path(root);folder=root/'qualifications'/('xy-predict-'+new_id());folder.mkdir(parents=True,exist_ok=False)
    z,y,x=np.indices((3,256,256));image=np.exp(-((x-128)**2+(y-126)**2)/700).astype(np.float32);image=np.repeat(image[:1],3,axis=0)
    path=image_bundle(folder/'W',image,grid([3,256,256],[2,3,4],[2.,1.,1.]),project='PREDICTION_PREFLIGHT',scene='GT_FREE',target='488_soma',role='PROJECT',mode='BASE',preparation_sha256=digest(dict(phantom='ANALYTICAL_W_NOT_GT')))
    out=predict(path,weights,folder/'prediction',python=profile.get('xy_python',profile['python']),execution_profile=profile if profile['device']=='cuda' else None,maximum_seconds=600);read(out)
    runtime=read_json(folder/'prediction/prediction-complete.json')['runtime'];ep=folder/'evidence.json';atomic_json(ep,dict(evidence=dict(runtime=runtime,GT_arrays_read=0,full_CPSAM_XY_executed=True,input_sha256=file_hash(path),output_sha256=file_hash(out))))
    q=dict(schema='compass.xy-prediction-qualification/1',id=new_id(),state='QUALIFIED_FOR_DECLARED_SCOPE',source_hash=code_identity(),profile_hash=digest(profile),boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),operations=['PREDICT_XY_FOR_ASSEMBLY'],engineering_only=True,scientific_qualification=False,evidence_file=str(ep.relative_to(root)),evidence_sha256=file_hash(ep),runtime_lock_sha256=file_hash(profile['runtime_lock']))
    atomic_json(root/'qualifications'/(profile['id']+'-xy-predict.json'),q);require_prediction_qualification(root,profile);return q

def main():
    p=argparse.ArgumentParser();p.add_argument('--workspace',required=True,type=Path);p.add_argument('--profile',required=True,type=Path);p.add_argument('--weights',required=True,type=Path);a=p.parse_args();print(json.dumps(probe(a.workspace,read_json(a.profile),a.weights),indent=2))
if __name__=='__main__':main()
