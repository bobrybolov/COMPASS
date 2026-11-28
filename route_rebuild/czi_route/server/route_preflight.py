"""Explicit bounded GPU route probe on TRAIN/calibration; never CHECK selection."""
import argparse,copy,json,math,os,signal,subprocess,sys,time,traceback
from pathlib import Path
import numpy as np
import tifffile
from ..core import atomic_json,file_hash
from ..remote_contracts import digest,new_id,read_json,require
from ..orthogonal_fields import DENSE
from .qualification import code_identity,require_qualification
from .application import route_qualification_key

def acceptance(value):
    limits={'max_flow_relative_rmse','max_logit_relative_rmse','min_AP50_to_dense','max_count_relative_error','max_split_fraction','max_merge_fraction'}
    require(value.get('schema')=='compass.route-acceptance/1' and value.get('source_role') in ('TRAIN','CALIBRATION') and value.get('frozen_before_CHECK') is True,'INCONCLUSIVE_TOLERANCE_UNREGISTERED','Нужен заранее зарегистрированный TRAIN/calibration acceptance profile.')
    require(set(value.get('limits',{}))==limits and all(type(v) in (int,float) and math.isfinite(v) and v>=0 for v in value['limits'].values()),'INCONCLUSIVE_TOLERANCE_UNREGISTERED','Нужны полные конечные acceptance limits.')
    require(0<=value['limits']['min_AP50_to_dense']<=1 and type(value.get('minimum_reference_objects')) is int and value['minimum_reference_objects']>=1,'INCONCLUSIVE_TOLERANCE_UNREGISTERED','Пустой reference не квалифицирует реальный маршрут.')
    return value

def compare(dense_labels,labels,dense_fields,fields,spacing,profile):
    from ..transfer_metrics import volume_metrics
    acceptance(profile)
    require(dense_fields.shape==fields.shape and dense_fields.shape==(*labels.shape,4) and np.isfinite(fields).all() and np.isfinite(dense_fields).all(),'FIELD_LAYOUT','Нужны согласованные конечные поля.')
    relative=lambda a,b:float(np.sqrt(np.mean((a.astype(np.float64)-b.astype(np.float64))**2))/max(np.sqrt(np.mean(a.astype(np.float64)**2)),np.finfo(np.float32).eps))
    metrics=volume_metrics(dense_labels,labels,np.ones(labels.shape,np.uint8),spacing)
    observed=dict(flow_relative_rmse=relative(dense_fields[...,:3],fields[...,:3]),logit_relative_rmse=relative(dense_fields[...,3],fields[...,3]),
                  AP50_to_dense=metrics['metrics']['AP50']['value'],count_relative_error=abs(metrics['count_error'])/max(1,metrics['N_GT']),
                  split_fraction=metrics['topology']['split_fraction'],merge_fraction=metrics['topology']['merge_fraction_pred'])
    l=profile['limits'];checks=dict(nonempty_reference=metrics['N_GT']>=profile['minimum_reference_objects'],
        flow=observed['flow_relative_rmse']<=l['max_flow_relative_rmse'],logit=observed['logit_relative_rmse']<=l['max_logit_relative_rmse'],
        partition=observed['AP50_to_dense'] is not None and observed['AP50_to_dense']>=l['min_AP50_to_dense'],count=observed['count_relative_error']<=l['max_count_relative_error'],
        split=observed['split_fraction'] is not None and observed['split_fraction']<=l['max_split_fraction'],merge=observed['merge_fraction'] is not None and observed['merge_fraction']<=l['max_merge_fraction'])
    return dict(state='PASS_DECLARED_ENGINEERING_LIMITS' if all(checks.values()) else 'FAIL',checks=checks,observed=observed,dense_reference_metrics=metrics,
                reference_role='DENSE_PREDICTION_NOT_GT',acceptance_profile_sha256=digest(profile),scientific_qualification=False)

def _probe(request):
    from .worker import Context
    from .application import execute
    root=Path(request['folder']);args=request['request'];results={}
    require(args['role'] in ('TRAIN','TRAIN_DEVELOPMENT','CALIBRATION'),'CHECK_FIREWALL','Для квалификации запрещены CHECK и остальные сцены.')
    for name in ('DENSE','SELECTED'):
        unit=copy.deepcopy(args)
        if name=='DENSE':unit['profile']['route_id']=DENSE;unit['profile_sha256']=digest(unit['profile'])
        folder=root/name;folder.mkdir();attempt=folder/'attempt';attempt.mkdir();atomic_json(folder/'intent.json',dict(intent='RUN',fence=1))
        child=dict(request,request=unit,folder=str(folder),attempt=str(attempt))
        results[name]=execute(Context(child),_qualification_probe=dict(id=root.name,engineering_only=True,scientific_qualification=False),_comparison=request.get('comparison'))
    labels={name:tifffile.imread(root/name/'prediction/labels_context.ome.tif') for name in results}
    fields={}
    for name in results:
        with np.load(root/name/'fields/fused.npz',allow_pickle=False) as a:fields[name]=a['field']
    comparison=compare(labels['DENSE'],labels['SELECTED'],fields['DENSE'],fields['SELECTED'],args['grid']['spacing_zyx_um'],request['acceptance'])
    return dict(comparison=comparison,results=results,runtime=results['SELECTED']['prediction']['execution']['runtime'],CHECK_arrays_read=0,TRAIN_gradients=False,scientific_qualification=False)

def main():
    p=argparse.ArgumentParser(description='Qualify one exact target/model/route on an admitted GPU')
    p.add_argument('--workspace',type=Path,required=True);p.add_argument('--profile');p.add_argument('--inputs',type=Path);p.add_argument('--scene');p.add_argument('--target');p.add_argument('--acceptance',type=Path);p.add_argument('--seconds',type=int,default=900);p.add_argument('--_probe',type=Path,help=argparse.SUPPRESS)
    from ..comparison_contracts import ARMS
    p.add_argument('--comparison-arm',choices=ARMS,help='Separate A/B/C engineering qualification; TRAIN/calibration only')
    a=p.parse_args();os.environ['CUBLAS_WORKSPACE_CONFIG']=':4096:8'
    if a._probe:
        try:atomic_json(a._probe.parent/'probe.json',dict(state='COMPLETE',evidence=_probe(read_json(a._probe))));return 0
        except BaseException as e:atomic_json(a._probe.parent/'probe.json',dict(state='FAILED',error=e.as_dict() if hasattr(e,'as_dict') else dict(code=type(e).__name__,message=str(e)),traceback=traceback.format_exc()));return 1
    require(a.profile and a.inputs and a.scene and a.target and a.acceptance and 30<=a.seconds<=1800,'QUALIFICATION_ARGUMENTS','Укажите профиль, TRAIN/calibration unit, frozen acceptance и конечный бюджет.')
    profile=next((p for p in read_json(a.workspace/'profiles.json') if p['id']==a.profile),None);require(profile is not None,'PROFILE_NOT_CONFIGURED','Нет выбранного профиля.')
    common=require_qualification(a.workspace,profile,'FINETUNE_FIXED_50');accept=acceptance(read_json(a.acceptance))
    comparison=None
    if a.comparison_arm:
        from ..comparison_inputs import inputs as comparison_inputs
        raw=read_json(a.inputs);files,request=comparison_inputs(a.inputs,raw['project_id'])
        wrapped=[u for u in request['units'] if u['application']['scene_id']==a.scene and u['application']['target']==a.target and u['comparison']['arm_id']==a.comparison_arm]
        require(len(wrapped)==1,'QUALIFICATION_ARGUMENTS','Не найден вариант A/B/C.');comparison=wrapped[0]['comparison'];selected=[wrapped[0]['application']]
    else:
        from ..remote_inputs import application_inputs
        raw=read_json(a.inputs);files,request=application_inputs(a.inputs,raw['project_id']);selected=[u for u in request['units'] if u['scene_id']==a.scene and u['target']==a.target]
    require(len(selected)==1 and selected[0]['role'] in ('TRAIN','TRAIN_DEVELOPMENT','CALIBRATION') and not selected[0]['blockers'],'CHECK_FIREWALL','Нужна готовая TRAIN/calibration единица, не CHECK.')
    from .resources import admit
    lease,admission=admit(a.workspace,profile,'APPLY_PROJECT_3D');id_=new_id();folder=a.workspace/'route-qualification-evidence'/id_;folder.mkdir(parents=True)
    try:
        inputs=folder/'inputs';inputs.mkdir()
        from ..batch_contracts import required_files
        needed=required_files('APPLY_PROJECT_3D',selected[0],files)
        for name,path in needed.items():
            target=inputs/name;target.parent.mkdir(parents=True,exist_ok=True)
            import errno,shutil
            try:os.link(path,target)
            except OSError as error:
                if error.errno!=errno.EXDEV:raise
                shutil.copy2(path,target);require(file_hash(target)==file_hash(path),'INPUT_INTEGRITY','Изменился calibration input.')
        runtime=read_json(a.workspace/common['evidence_file'])['evidence']['runtime']
        req=dict(source_hash=code_identity(),operation='QUALIFY_ROUTE',job_id=id_,environment_kind='REAL',profile=profile,request=selected[0],inputs=str(inputs),folder=str(folder),attempt=str(folder),fence=1,deadline=time.time()+a.seconds,deadline_monotonic=time.monotonic()+a.seconds,workspace_root=str(a.workspace),spec_hash=digest(dict(unit=selected[0],acceptance=accept)),qualified_runtime=runtime,acceptance=accept)
        if comparison is not None:req['comparison']=comparison
        atomic_json(folder/'request.json',req)
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[2]),PYTHONNOUSERSITE='1',OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',CUDA_VISIBLE_DEVICES=profile['gpu_uuid'])
        with (folder/'probe.log').open('w') as log:
            child=subprocess.Popen([profile['python'],'-B','-m','czi_route.server.route_preflight','--workspace',str(a.workspace),'--_probe',str(folder/'request.json')],env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,pass_fds=(lease.fileno(),))
            try:code=child.wait(timeout=a.seconds)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid,signal.SIGTERM)
                try:child.wait(timeout=15)
                except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=5)
                raise RuntimeError('Route probe exceeded its bounded budget')
        probe=read_json(folder/'probe.json');require(code==0 and probe['state']=='COMPLETE' and probe['evidence']['comparison']['state']=='PASS_DECLARED_ENGINEERING_LIMITS','ROUTE_QUALIFICATION_FAILED','Маршрут не прошёл объявленные limits; исходный результат сохранён.',evidence_id=id_)
        args=selected[0];receipt=dict(id=id_,state='QUALIFIED_FOR_DECLARED_SCOPE',source_hash=code_identity(),execution_profile_sha256=digest(profile),route_profile_sha256=args['profile_sha256'],route_id=args['profile']['route_id'],model_sha256=args['checkpoint_sha256'],target=args['target'],evidence_file=str((folder/'probe.json').relative_to(a.workspace)),evidence_sha256=file_hash(folder/'probe.json'),acceptance_profile_sha256=digest(accept),engineering_only=True,scientific_qualification=False)
        if comparison is not None:receipt['arm_id']=comparison['arm_id']
        path=a.workspace/'route-qualifications'/digest(profile)/(route_qualification_key(args,comparison)+'.json');atomic_json(path,receipt)
        if comparison is None:
            common['operations']=sorted(set(common['operations'])|{'APPLY_PROJECT_3D'});common.setdefault('additional_operation_evidence',{})['APPLY_PROJECT_3D']=dict(file=str(path.relative_to(a.workspace)),sha256=file_hash(path))
        else:
            # Enabling the operation requires all 3 targets × all 3 roles.
            from ..core import TARGETS
            paths={}
            candidates=[u for u in request['units'] if u['application']['scene_id']==a.scene]
            for u in candidates:
                q=a.workspace/'route-qualifications'/digest(profile)/(route_qualification_key(u['application'],u['comparison'])+'.json')
                if q.is_file():
                    v=read_json(q);e=a.workspace/v['evidence_file']
                    if v['source_hash']==code_identity() and e.is_file() and file_hash(e)==v['evidence_sha256']:paths[u['application']['target']+':'+u['comparison']['arm_id']]=dict(file=str(q.relative_to(a.workspace)),sha256=file_hash(q))
            if len(paths)==len(TARGETS)*len(ARMS):
                index=path.parent/'comparison-qualification-index.json';atomic_json(index,dict(schema='compass.comparison-qualification/1',routes=paths,CHECK_arrays_read=0,scientific_qualification=False))
                common['operations']=sorted(set(common['operations'])|{'COMPARE_ABC'});common.setdefault('additional_operation_evidence',{})['COMPARE_ABC']=dict(file=str(index.relative_to(a.workspace)),sha256=file_hash(index))
        atomic_json(a.workspace/'qualifications'/(profile['id']+'.json'),common)
        print(json.dumps(receipt,ensure_ascii=False,indent=2));return 0
    finally:lease.close()

if __name__=='__main__':raise SystemExit(main())
