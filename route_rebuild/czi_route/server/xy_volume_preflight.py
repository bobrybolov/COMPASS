"""Server-local, boot/source/lock-bound CPU qualification for XY reconstruction."""
import argparse,json,os,platform,sys
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import read_json,require,digest,new_id
from ..xy_volume_remote import CPU_OPERATIONS

def require_cpu_qualification(root,profile,operation):
    from .qualification import code_identity
    require(profile.get('device')=='cpu' and profile.get('environment_kind')=='REAL' and operation in profile.get('operations',[]),'XV_CPU_PROFILE','Нужен отдельный REAL CPU профиль сборки.')
    require(operation in CPU_OPERATIONS,'XV_PREDICTION_NOT_QUALIFIED','Для полной neural XY-сегментации нужен отдельный model/runtime preflight; квалификация графа её не заменяет.')
    path=Path(root)/'qualifications'/(profile['id']+'.json');require(path.is_file(),'XV_CPU_NOT_QUALIFIED','Сначала выполните CPU preflight новой версии.')
    q=read_json(path);require(q.get('schema')=='compass.xy-volume-qualification/1' and q['state']=='QUALIFIED_FOR_DECLARED_SCOPE' and operation in q['operations'] and q['engineering_only'] is True and q['scientific_qualification'] is False,'XV_CPU_NOT_QUALIFIED','Нет проверки нужной CPU операции.')
    require(q['source_hash']==code_identity() and q['profile_hash']==digest(profile) and q['boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'XV_CPU_STALE','Изменён код/профиль или перезагружен сервер.')
    require(file_hash(profile['runtime_lock'])==q['runtime_lock_sha256'],'XV_CPU_LOCK_CHANGED','Изменён runtime lock.')
    from ..xy_volume_runtime import checked,runtime
    e=read_json(checked(root,q['evidence_file'],q['evidence_sha256']));require(e['evidence']['runtime']==runtime('U0',profile['useg_python']),'XV_CPU_RUNTIME_CHANGED','Изменена CPU/sidecar среда.')
    if operation=='SELECT_XY_3D_METHOD':
        from ..xy_volume_selection import POLICY_SHA
        require(e['evidence'].get('auto_policy_sha256')==POLICY_SHA and e['evidence'].get('auto_tie_test') is True,'XV_AUTO_NOT_QUALIFIED','Не проверена TRAIN-only политика автовыбора.')
    if profile.get('cpu_slots'):
        from .cpu_slots import validate,require_measurement
        proof=q.get('cpu_slots_evidence',{})
        require(proof.get('slots')==validate(profile) and proof.get('parallel') is True
                and proof.get('measurement_sha256')==require_measurement(root,profile),'CPU_SLOTS_NOT_QUALIFIED','Нет параллельного CPU preflight этой версии/профиля.')
    return q

def phantom(folder):
    import numpy as np
    from .. import xy_volume_input as I,xy_volume_check as C
    folder=Path(folder);z,y,x=np.indices((5,32,32));truth=np.zeros(z.shape,np.uint32);truth[((y-10)**2+(x-11)**2<25)]=1;truth[((y-23)**2+(x-22)**2<10)]=2
    p=I.write(folder/'XY',truth,(truth>0).astype(np.float32),np.ones(truth.shape,np.uint8),project='CPU_PREFLIGHT',scene='TRAIN_A',target='488_soma',role='TRAIN',environment='SYNTHETIC',geometry=I.grid(list(truth.shape),list(range(5)),[2.,1.,1.]),provenance=dict(weights_sha256='a'*64,model_input_sha256=I.image_hash((truth>0).astype(np.float32)),inference_profile_sha256='c'*64,preparation_sha256='d'*64,model_runtime=I.declared_runtime(),mode='BASE',support_origin='ANALYTICAL_FULL_RECTANGLE'))
    gt=C.write_reference(folder/'GT',truth,np.ones(truth.shape,np.uint8),I.read(p,False)['grid'],project='CPU_PREFLIGHT',scene='TRAIN_A',target='488_soma',role='TRAIN',environment='SYNTHETIC',authority=dict(id_scope='PERSISTENT_3D_INSTANCE_IDS',complete_acquired_core=True,source_sha256='e'*64));return p,gt

def probe(root,profile):
    from .qualification import code_identity
    from .. import xy_volume_profiles as P,xy_volume_runtime as R,xy_volume_check as C
    os_release=dict(line.split('=',1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
    require(os_release.get('ID','').strip('"')=='ubuntu' and os_release.get('VERSION_ID','').strip('"')=='26.04' and platform.machine()=='x86_64','XV_PLATFORM','Этот CPU профиль квалифицируется на Ubuntu26.04 x86_64.')
    require(Path(profile['python']).absolute()==Path(sys.executable).absolute(),'XV_CPU_PYTHON','CPU preflight выполняйте тем же Python, которым сервер запускает CPU worker.')
    root=Path(root);folder=root/'qualifications'/('xy-volume-'+new_id());folder.mkdir(parents=True,exist_ok=False);p,gt=phantom(folder/'fixture');tests={}
    for method in P.METHODS:
        dest=folder/method;u=R.assemble(p,P.profile(method,[2.,1.,1.]),dest,python=profile['useg_python']);require(u['state']=='COMPLETE','XV_PREFLIGHT','Незавершённый phantom.')
        e=C.evaluate(dest/'unit.json',gt,dest/'evaluation');R.read(dest/'unit.json');tests[method]=dict(state=u['state'],objects=u['object_count_core'],AP50=e['metrics']['metrics']['AP50']['value'],method_executed=method!='U0' or read_json(dest/'diagnostics.json')['execution']['library_calls']>0)
        require(tests[method]['method_executed'],'XV_PREFLIGHT','U0 не исполнил библиотеку.')
    lock=Path(profile['runtime_lock']);require(lock.is_file(),'XV_CPU_LOCK','Нужен полный runtime lock.')
    from ..xy_volume_selection import POLICY_SHA,winner,METHODS
    tie=winner({m:dict(chosen=0,results=[dict(mean_AP50=.5)]) for m in reversed(METHODS)})=='G0';require(tie,'XV_PREFLIGHT','Не прошёл deterministic TRAIN tie.')
    evidence=dict(evidence=dict(runtime=R.runtime('U0',profile['useg_python']),tests=tests,auto_policy_sha256=POLICY_SHA,auto_tie_test=tie,CPU=platform.processor(),OS=platform.platform(),independent_scientific_validation=False))
    ep=folder/'evidence.json';atomic_json(ep,evidence)
    q=dict(schema='compass.xy-volume-qualification/1',id=new_id(),state='QUALIFIED_FOR_DECLARED_SCOPE',source_hash=code_identity(),profile_hash=digest(profile),boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),operations=list(CPU_OPERATIONS),engineering_only=True,scientific_qualification=False,runtime_lock_sha256=file_hash(lock),evidence_file=str(ep.relative_to(root)),evidence_sha256=file_hash(ep))
    if profile.get('cpu_slots'):
        from .cpu_slots import probe as slot_probe
        q['cpu_slots_evidence']=slot_probe(root,profile,p)
    atomic_json(root/'qualifications'/(profile['id']+'.json'),q);require_cpu_qualification(root,profile,'ASSEMBLE_XY_3D');return q

def main():
    p=argparse.ArgumentParser();p.add_argument('--workspace',required=True,type=Path);p.add_argument('--profile',required=True,type=Path);a=p.parse_args();profile=read_json(a.profile)
    require(profile.get('device')=='cpu' and profile.get('environment_kind')=='REAL','XV_CPU_PROFILE','Нужен отдельный REAL CPU профиль.');print(json.dumps(probe(a.workspace,profile),indent=2))
if __name__=='__main__':main()
