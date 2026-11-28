"""XY units use the existing authenticated queue, device leases and fencing."""
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import read_json,digest,require
from ..xy_protocol import RECIPE,PROFILE,FIXED,ADAPTIVE,CHECK
from .control import Boundary

def require_project_scope(ctx,value,role):
    import sqlite3,json
    from ..xy_data import scope_from_project
    db=Path(ctx.request['workspace_root'])/'workspace.sqlite3'
    with sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True) as connection:
        row=connection.execute('SELECT snapshot FROM projects WHERE id=?',(ctx.request['request']['project_id'],)).fetchone()
    require(row is not None and value['project_binding']==scope_from_project(json.loads(row[0]),value['targets'],role),
        'XY_PROJECT_BINDING','Серверная выборка не совпала с frozen '+role+'.')

def execute(ctx,operation):
    from .qualification import code_identity,runtime_inventory,require_qualification
    args=ctx.request['request'];target=args['target'];root=ctx.folder/'xy';root.mkdir(exist_ok=True)
    from ..xy_remote import validate_unit_request
    validate_unit_request(operation,args,ctx.request['environment_kind'])
    synthetic=ctx.request['environment_kind']=='SYNTHETIC';runtime=None;profile=None
    if not synthetic:
        profile=ctx.request['profile'];require_qualification(Path(ctx.request['workspace_root']),profile,operation)
        require(profile['inference_tile_batch']==1,'XY_TILE_BATCH','XY recipe закрепляет batch1. Нужен отдельный GPU-профиль.')
        runtime=runtime_inventory(profile)
    plan_path=root/'launch-plan.json'
    if operation in (FIXED,ADAPTIVE):
        if synthetic:input_path=None;input_sha=args['training_input_sha256'];base=None
        else:
            from ..xy_data import validate
            input_path=ctx.file(args['input_manifest']);v=validate(input_path,'TRAIN',require_scope=True);base=ctx.file(args['base_checkpoint']);input_sha=file_hash(input_path)
            require(v['project_id']==args['project_id'] and target in v['targets'] and input_sha==args['training_input_sha256'],'XY_INPUT_CHANGED','XY TRAIN другого проекта/редакции.')
        plan=dict(schema='compass.xy-run/1',run_id=ctx.request['job_id']+'-'+target,project_id=args['project_id'],mode=operation,targets=[target],seed=args['seed'],
            environment_kind=ctx.request['environment_kind'],source_hash=code_identity(),recipe_sha256=digest(RECIPE),profile_sha256=digest(PROFILE),
            maximum_wall_seconds=max(60,int(ctx.request['deadline']-__import__('time').time())),auto_check=False,no_gain=args.get('fixture_no_gain',False),fixture_delay=args.get('fixture_delay',0.),
            input_manifest=str(input_path) if input_path else None,input_sha256=input_sha,check_input=None,check_sha256=None,base_checkpoint=str(base) if base else None)
        # Deadline shrinks across resumes; all scientific/model bindings remain original.
        if plan_path.exists():
            old=read_json(plan_path);require(all(old[k]==v for k,v in plan.items() if k!='maximum_wall_seconds'),'XY_RESUME_IDENTITY','Изменились входы XY unit.');plan=old
        else:atomic_json(plan_path,plan)
        atomic_json(root/'control.json',dict(intent='RUN',sequence=1,auto_check=False))
        prepared=None
        if not synthetic:
            from .xy_cache import obtain
            require_project_scope(ctx,v,'TRAIN')
            prepared=obtain(ctx,input_path,runtime)
        from ..xy_local import execute as run
        result=run(root,external_intent=ctx.intent,external_progress=ctx.progress,execution_profile=profile,runtime=runtime,prepared_directory=prepared)
        state=read_json(root/'status.json')['state']
        if state!='COMPLETE':raise Boundary(state)
        from ..xy_models import collection
        models=collection(root,plan);card=read_json(root/'targets'/target/'training-report.json')['model']
        result=dict(schema='compass.xy-server-result/1',operation=operation,target=target,models=[card] if card else [],
            environment_kind=ctx.request['environment_kind'],state='FINAL_MODEL_READY' if card else 'NO_INNER_GAIN',scientific_qualification=False)
        files=[]
        for name in ('plan.json','selection.json','model_manifest.json','last_model.pt','training-report.json'):
            p=root/'targets'/target/name
            if p.exists():files.append(p)
        files+=[root/'launch-plan.json',root/'model-collection.json',root/'status.json']
    else:
        require(operation==CHECK,'XY_OPERATION','Неизвестная XY операция.')
        # Only final, accepted per-target artifacts enter this separate post-training job.
        for name,logical in args['model_files'].items():
            source=ctx.file(logical);dest=root/'targets'/target/name;dest.parent.mkdir(parents=True,exist_ok=True)
            if not dest.exists():__import__('shutil').copy2(source,dest)
            require(file_hash(dest)==file_hash(source),'XY_MODEL_CHANGED','Изменились CHECK model files.')
        card=read_json(root/'targets'/target/'model_manifest.json')
        require(card['mode']==args['model_mode'] and card['training_input_sha256']==args['training_input_sha256'],'XY_MODEL_MODE','CHECK получил другой режим/вход обучения.')
        check_input=ctx.file(args['input_manifest']) if not synthetic else None
        if not synthetic:
            from ..xy_data import validate
            inp=validate(check_input,'CHECK',require_scope=True);require(inp['project_id']==args['project_id'] and target in inp['targets'],'XY_CHECK_PROJECT','Чужой CHECK.')
            require_project_scope(ctx,inp,'CHECK')
        plan=dict(schema='compass.xy-run/1',run_id=ctx.request['job_id']+'-'+target,project_id=args['project_id'],mode=card['mode'],targets=[target],
            environment_kind=ctx.request['environment_kind'],source_hash=code_identity(),input_sha256=card['training_input_sha256'],source_TRAIN=card['source_TRAIN'],
            check_input=str(check_input) if check_input else None,check_sha256=file_hash(check_input) if check_input else None,recipe_sha256=digest(RECIPE),profile_sha256=digest(PROFILE))
        plan['base_checkpoint']=str(ctx.file(args['base_checkpoint'])) if not synthetic else None
        if plan_path.exists():require(read_json(plan_path)==plan,'XY_CHECK_CHANGED','Изменился CHECK план.')
        else:atomic_json(plan_path,plan)
        from ..xy_models import collection
        collection(root,plan)
        if synthetic:
            from ..xy_backend import SyntheticBackend
            backend=SyntheticBackend(target,boundary=ctx.boundary,progress=ctx.progress)
        else:
            from ..xy_backend import FullBackend
            data=root/'check-data';data.mkdir(exist_ok=True);atomic_json(data/'dataset.json',dict(sources=card['source_TRAIN'],input_sha256=card['training_input_sha256']))
            backend=FullBackend(ctx.file(args['base_checkpoint']),data,target,runtime,profile=profile,boundary=ctx.boundary,progress=ctx.progress)
        from ..xy_check import run as run_check
        report=run_check(root,plan,backend,target,ctx.boundary,ctx.progress,source_filter=args['check_source_id'])
        run_check(root,plan,backend,target,ctx.boundary,ctx.progress,source_filter=args['check_source_id'],variant='BASE')
        files=[root/n for n in ('check-report.json','check-report.csv','check-summary.csv','check-report.html','launch-plan.json')]
        files.extend(p for p in (root/'checks').rglob('*') if p.is_file() and p.suffix in ('.npz','.json'))
        files.extend(p for p in (root/'controls').rglob('*') if p.is_file() and p.suffix in ('.npz','.json'))
        result=dict(schema='compass.xy-server-result/1',operation=operation,target=target,state='COMPLETE',models=[],expected_CHECK=4,completed_CHECK=report['completed_units'],scientific_qualification=False)
    atomic_json(ctx.folder/'xy-unit-report.json',result);files.append(ctx.folder/'xy-unit-report.json')
    return dict(result,output_files=[ctx.output(p) for p in files])
