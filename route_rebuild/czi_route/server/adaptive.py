"""Separate P08/0.5 server operation. Sequential targets by default."""
import fcntl,os,time,uuid
from pathlib import Path
from ..core import MODEL_SHA256,TARGETS,atomic_json,file_hash
from ..remote_contracts import digest,read_json,require
from ..adaptive_protocol import OPERATION,TARGET_OPERATION,protocol_identity
from ..adaptive_engine import AdaptiveEngine
from ..adaptive_storage import estimate,StoragePressure
from .control import Boundary

def validation_cache(ctx,input_path,profile):
    from ..adaptive_data import preflight,prepare_validation
    preflight(input_path,profile)  # Reject CHECK/extra closure before array/cache access.
    root=Path(ctx.request['workspace_root'])/'prepared-adaptive';root.mkdir(parents=True,exist_ok=True)
    key=digest(dict(input=file_hash(input_path),profile=digest(profile),protocol=protocol_identity(),source_hash=ctx.request['source_hash']));target=root/key
    with (root/(key+'.lock')).open('a+b') as lock:
        while True:
            ctx.boundary()
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:time.sleep(.2)
        if not target.exists():
            temp=root/('.building-'+uuid.uuid4().hex);temp.mkdir();prepare_validation(input_path,temp,profile)
            os.rename(temp,target)
        manifest=read_json(target/'validation-data.json');require(manifest['input_manifest_sha256']==file_hash(input_path) and manifest['profile_sha256']==digest(profile),'ADAPTIVE_DATA_BINDING','Изменились TRAIN validation inputs.')
        from ..real_training_data import checked_file
        for rows in manifest['targets'].values():
            for row in rows.values():checked_file(target,row)
    return target

def execute(ctx,*,target=None):
    selected_target=target
    args=ctx.request['request'];selected=[target] if target else list(TARGETS);models=[];reports=[];outputs=[]
    synthetic=ctx.request['environment_kind']=='SYNTHETIC'
    if not synthetic:
        require(set(args)<= {'input_manifest','base_checkpoint','seed','validation_profile','target','prepared_dataset'},'ADAPTIVE_REQUEST','Неизвестные поля адаптивного запроса.')
        profile=read_json(ctx.file(args['validation_profile']));input_path=ctx.file(args['input_manifest'])
        from .adaptive_preflight import require_profile
        require_profile(ctx.request['workspace_root'],ctx.request['profile'],profile)
        validation_dir=validation_cache(ctx,input_path,profile)
        from ..real_training_protocol import protocol_identity as fixed_identity
        from .train_cache import obtain
        data_dir,data=obtain(ctx,input_path,fixed_identity(),lambda done,total,message:(ctx.boundary(),ctx.progress(stage='PREPARE_TRAIN_ONLY',completed=done,total=total,message=message)))
        from .qualification import runtime_inventory
        runtime=runtime_inventory(ctx.request['profile']);require(runtime==ctx.request['qualified_runtime'],'GPU_RUNTIME_CHANGED','Изменился GPU runtime.')
        # Candidate weights evolve; validation profile/runtime must be explicitly qualified for this operation.
        require(OPERATION in ctx.request['profile']['operations'],'ADAPTIVE_PROFILE_NOT_QUALIFIED','Профиль должен отдельно допускать адаптивное обучение и его 3D-маршрут.')
    for target in selected:
        require(target in TARGETS,'TRAINING_TARGET','Неизвестный канал.')
        root=ctx.folder/'adaptive'/target
        if synthetic:
            from ..adaptive_synthetic import SyntheticBackend
            backend=SyntheticBackend(target,gain=not args.get('fixture_no_gain',False),delay=min(.002,args.get('fixture_delay',0)))
        else:
            from ..adaptive_backend import FullBackend
            backend=FullBackend(ctx.file(args['base_checkpoint']),data_dir,validation_dir,profile,target,runtime=runtime,execution_profile=ctx.request['profile'],boundary=ctx.boundary,progress=ctx.progress)
        budget=estimate(backend.weight_bytes,reserve_bytes=backend.reserve_bytes,checkpoint_bytes=backend.checkpoint_bytes())
        root.mkdir(parents=True,exist_ok=True);engine=AdaptiveEngine(root,backend,progress=ctx.progress,intent=ctx.intent,seed=args.get('seed',42))
        backend.progress=lambda **kw:engine.emit(kw.pop('stage'),**kw)
        atomic_json(root/'disk-estimate.json',budget)
        if not (root/'run-state.json').exists() or not engine.state['folds']:
            # Do not mistake a disk-full late attempt for permission to delete someone else's files.
            engine.storage.room(budget['peak_bytes'])
        try:report=engine.run()
        except StoragePressure:
            ctx.checkpoint(dict(stage='ADAPTIVE_DISK_PAUSE',target=target,run_state_sha256=file_hash(root/'run-state.json')))
            raise Boundary('PAUSED')
        models.extend([report['model']] if report['model'] else []);reports.append(dict(target=target,state=report['state'],selection=report['selection']))
        # Full optimizer states remain server-side, never mistaken for final models.
        names={'plan.json','selection.json','adaptive-report.json','disk-estimate.json','model_manifest.json','last_model.pt'}
        export=[p for p in root.iterdir() if p.is_file() and p.name in names]
        export.extend(p for p in (root/'metrics').glob('*.json'))
        export.extend(root/r['file'] for r in engine.storage.ledger['files'].values() if r['kind'] in ('MASK','WEIGHTS') and r.get('group')!='FINAL')
        outputs.extend(ctx.output(p) for p in export)
    result=dict(schema='compass.remote-result/1',operation=TARGET_OPERATION if selected_target else OPERATION,environment_kind=ctx.request['environment_kind'],models=models,
        target_outcomes=reports,protocol_sha256=protocol_identity(),CHECK_training_arrays=0,scientific_model_C=False,quality_metrics=None,output_files=outputs)
    path=ctx.folder/'adaptive-training-report.json';atomic_json(path,{k:v for k,v in result.items() if k!='output_files'});result['output_files'].append(ctx.output(path));return result
