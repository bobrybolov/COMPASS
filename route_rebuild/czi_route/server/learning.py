"""Typed multi-project work in the existing authenticated, fenced device queue."""
import os
import shutil
import time
from pathlib import Path

from ..core import atomic_json,file_hash,TARGETS
from ..remote_contracts import read_json,digest,require,relative,RemoteError
from ..learning_protocol import RECIPE,MULTIPROJECT_RECIPE
from .control import Boundary

OPERATIONS=('FINETUNE_EXPERIMENT','CHECK_EXPERIMENT','APPLY_EXPERIMENT','CHECK_EXPERIMENT_3D','ASSEMBLE_EXPERIMENT','CHECK_CHANNEL_DENSITY')


def validate_request(args):
    require(set(args)-{'expected_execution_profile_sha256'}=={'experiment_id','run_id','target','plan_file','plan_sha256','files','deadline','source_id'},
            'LEARNING_REMOTE_REQUEST','Неверные поля задания эксперимента.')
    require(args['target'] in TARGETS and isinstance(args['files'],dict) and len(args['files'])<=2048,
            'LEARNING_REMOTE_REQUEST','Неверный канал/размер пакета.')
    for name,logical in args['files'].items():relative(name);relative(logical)
    relative(args['plan_file'])


def copy_input(ctx,logical,dest):
    source=ctx.file(logical);dest=Path(dest);dest.parent.mkdir(parents=True,exist_ok=True)
    require(not dest.is_symlink(),'LEARNING_REMOTE_PATH','Недопустимый путь input.')
    if dest.exists():require(file_hash(dest)==file_hash(source),'LEARNING_REMOTE_CHANGED','Изменился исходный пакет.')
    else:
        try:os.link(source,dest)
        except OSError:shutil.copyfile(source,dest)


def execute(ctx,operation):
    from .qualification import require_qualification,runtime_inventory,code_identity
    from ..learning_run import execute as train,plan as read_plan
    args=ctx.request['request'];validate_request(args);require(operation in OPERATIONS,'LEARNING_REMOTE_OPERATION','Неизвестная операция.')
    original=read_json(ctx.file(args['plan_file']))
    if original.get('schema')=='compass.cumulative-job/1':
        from ..learning_cumulative_remote import server
        return server(ctx,operation,original)
    if operation=='CHECK_CHANNEL_DENSITY':
        from ..learning_channel_remote import server
        return server(ctx,original)
    if original.get('schema')=='compass.experiment-application/2':
        from ..learning_application_remote import server
        return server(ctx,operation,original)
    require('expected_execution_profile_sha256' not in args,'LEARNING_REMOTE_REQUEST','Новый execution binding не относится к legacy learning plan.')
    expected_source=original.get('source_hash')
    if operation in ('CHECK_EXPERIMENT','CHECK_EXPERIMENT_3D') and original.get('schema')=='compass.experiment-learning-run/2':
        from ..learning_workflow import check_executor
        from ..analysis_contracts import verify_sealed
        selection=verify_sealed(read_json(ctx.file(args['files']['check-plan.json'])),'compass.experiment-check-plan/2')
        expected_source=check_executor(original,selection)
    require(original.get('schema') in ('compass.experiment-learning-run/1','compass.experiment-learning-run/2') and digest(original)==args['plan_sha256']
            and original['experiment_id']==args['experiment_id'] and original['run_id']==args['run_id']
            and expected_source==code_identity() and original['recipe']==(MULTIPROJECT_RECIPE if original['schema'].endswith('/2') else RECIPE) and args['target'] in original['targets']
            and original['data_environment']==ctx.request['environment_kind'], 'LEARNING_REMOTE_BINDING','Чужой эксперимент, запуск, рецепт или код.')
    synthetic=ctx.request['environment_kind']=='SYNTHETIC';runtime=None;profile=None
    if synthetic:require(original['model_engine']=='ANALYTICAL','LEARNING_SYN_ONLY','Тестовая очередь не подменяет полный Cellpose.')
    else:
        profile=ctx.request['profile'];receipt=require_qualification(Path(ctx.request['workspace_root']),profile,operation)
        if operation!='CHECK_EXPERIMENT_3D':
            require(not original['schema'].endswith('/2') or receipt['schema']=='compass.learning-runtime-qualification/2','LEARNING_QUALIFICATION_STALE','Для нового плана нужен новый preflight.')
            require(profile['inference_tile_batch']==1,'LEARNING_TILE_BATCH','Нужен закреплённый inference batch1.')
            runtime=runtime_inventory(profile)
    root=ctx.folder/'learning';root.mkdir(exist_ok=True)
    if (root/'plan.json').exists():require(read_json(root/'plan.json')==original,'LEARNING_REMOTE_CHANGED','Изменён исходный план.')
    else:atomic_json(root/'plan.json',original)
    require(all(s['role']=='TRAIN' for s in original['sources']),'CHECK_TRAINING_FORBIDDEN','Основной план содержит CHECK.')
    route_bound=bool(original.get('route_execution_contract'))
    if operation=='FINETUNE_EXPERIMENT':
        # Reject an unexpected CHECK/object path before copying any input.
        target=args['target']
        allowed={'experiment-snapshot.json'}|{'pool/'+s['data']['file'] for s in original['sources'] if s['target']==target}
        allowed|={'pool/'+i['weights']['file'] for i in original['initializations'][target]}
        allowed.add('pool/'+original['base_weights']['file'])
        if original['schema'].endswith('/2'):
            allowed.add('plan-commit.json');allowed|={'pool/'+r['file'] for r in original['envelope_closure'][target]}
        if route_bound:allowed|={'route-server-admission.json','calibration/'+target+'.json'}
        require(set(args['files'])==allowed,'CHECK_TRAINING_FORBIDDEN','TRAIN-пакет содержит лишние файлы или неполон.')
    for name,logical in args['files'].items():
        require(name.startswith(('pool/objects/','targets/','checks/')) or name in ('experiment-snapshot.json','plan-commit.json','check-plan.json','application-plan.json','check3d-packet.json')
                or route_bound and operation=='FINETUNE_EXPERIMENT' and name in ('route-server-admission.json','calibration/'+args['target']+'.json'),
                'LEARNING_REMOTE_PATH','В пакет включён посторонний путь.')
        dest=root/relative(name);require(dest.resolve().is_relative_to(root.resolve()),'LEARNING_REMOTE_PATH','Выход из пакета.')
        copy_input(ctx,logical,dest)
    read_plan(root)  # Verify plan/2 commit and OperationContext before any update.
    from ..experiment_manager import read_snapshot
    snapshot=read_snapshot(root/'experiment-snapshot.json',expected_commit=original.get('experiment_commit') if operation=='FINETUNE_EXPERIMENT' else None)
    require(snapshot['experiment_id']==original['experiment_id'] and ctx.request['project_id'] in snapshot['projects'],
            'LEARNING_REMOTE_PROJECT','Контекст задания не принадлежит эксперименту.')
    for source in original['sources']:
        member=snapshot['projects'].get(source['project_id'])
        require(member and member['biological_unit_id']==source['biological_unit_id'] and source['id'] in snapshot['sources']
                and snapshot['sources'][source['id']]==source,'LEARNING_REMOTE_SOURCE','Не подтверждена принадлежность TRAIN.')
    if not (root/'control.json').exists():atomic_json(root/'control.json',dict(intent='RUN',sequence=1))
    if not (root/'status.json').exists():atomic_json(root/'status.json',dict(state='PENDING'))
    # The client's common deadline is never reset on server phases/reconnection.
    authorization=ctx.folder/'learning-budget.json';authorized=read_json(authorization) if authorization.exists() else None
    if authorized:require(authorized['run_id']==args['run_id'] and authorized['plan_sha256']==args['plan_sha256'],'LEARNING_BUDGET_SCOPE','Чужое продление.')
    deadline=min(authorized['deadline'] if authorized else args['deadline'],ctx.request['deadline'])
    old_budget=read_json(root/'budget.json') if (root/'budget.json').is_file() else None
    current=dict(started_at=old_budget['started_at'] if old_budget else time.time(),deadline=deadline,
                 extensions=old_budget['extensions'] if old_budget else [])
    if old_budget and old_budget['deadline']!=deadline:
        current['extensions'].append(dict(previous_deadline=old_budget['deadline'],deadline=deadline,
            at=time.time(),authorized=bool(authorized)))
    atomic_json(root/'budget.json',current)
    if operation=='FINETUNE_EXPERIMENT':
        if original['schema'].endswith('/2'):
            for ref in original['envelope_closure'][args['target']]:__import__('czi_route.experiment_manager',fromlist=['checked']).checked(root/'pool',ref)
        last={'at':0.}
        def progress(**value):
            if value.get('stage') not in ('INNER','FINAL') or time.monotonic()-last['at']>.25:
                ctx.progress(**value);last['at']=time.monotonic()
        state=train(root,execution_profile=profile,runtime=runtime,only_target=args['target'],external_intent=ctx.intent,external_progress=progress,register=False,route_server=route_bound)
        if state['state'].startswith('PAUSED'):raise Boundary('PAUSED')
        if state['state']=='CANCELLED':raise Boundary('CANCELLED')
        target=root/'targets'/args['target'];names=('model-card.json','model-commit.json','last_model.pt','selection.json','training-report.json','inference-profile.json')
        require(state['state'] in ('COMPLETE','PARTIAL') and (target/'training-report.json').is_file(),
                'LEARNING_MODEL_REPORT','Нет связанного отчёта финального обучения.')
        if not (target/'model-commit.json').is_file():
            from ..learning_models import no_gain
            no_gain(target,original,args['target'])
        files=[target/name for name in names if (target/name).exists()]
        result=dict(operation=operation,target=args['target'],state='FINAL_MODEL_READY' if (target/'model-commit.json').exists() else 'NO_INNER_GAIN')
    elif operation=='CHECK_EXPERIMENT_3D':
        from ..learning_check3d_remote import server
        value=server(root,original,args,python=profile.get('useg_python') if profile else None,boundary=ctx.boundary,progress=ctx.progress)
        files=[]
        for row in value['rows']:
            path=root/row['unit_file'];unit=read_json(path)
            files.extend(path.parent/n for n in [*unit['files'],'result.json','commit.json'])
        files=list(dict.fromkeys(files));result=dict(operation=operation,target=args['target'],source_id=args['source_id'],state='CHECK3D_READY',rows=value['rows'],missing=value['missing'])
    elif operation=='CHECK_EXPERIMENT':
        check_plan=read_json(root/'check-plan.json');require(len(check_plan['sources'])==1 and check_plan['sources'][0]['id']==args['source_id']
                and check_plan['sources'][0]['target']==args['target'],'LEARNING_REMOTE_CHECK','Нужен один CHECK стека/канала.')
        for source in check_plan['sources']:
            require(source['role']=='CHECK' and source['id'] in snapshot['sources'] and snapshot['sources'][source['id']]==source,
                    'LEARNING_REMOTE_CHECK','Чужой CHECK.')
        validate_inference_files(original,args,check_plan['sources'][0],'check-plan.json',root)
        data=root/'dataset';data.mkdir(exist_ok=True);atomic_json(data/'dataset.json',dict(targets={args['target']:[]},sources=[]))
        # Objects are already authenticated and expanded into this owned pool.
        from ..learning_results import check
        value=check(root,boundary=ctx.boundary,progress=ctx.progress,runtime=runtime,execution_profile=profile,reference_root=root/'pool',only_target=args['target'])
        files=[]
        for row in value['rows']:
            folder=(root/row['unit_file']).parent
            from ..learning_check3d_remote import names
            files += [folder/n for n in names(read_json(folder/'result.json'))]
        files=list(dict.fromkeys(files));result=dict(operation=operation,target=args['target'],source_id=args['source_id'],state='CHECK_READY',rows=value['rows'],missing=value['missing'])
    else:
        application=read_json(root/'application-plan.json')
        source=next((s for s in application['sources'] if s['id']==args['source_id']),None)
        require(source and source['role']=='PROJECT' and not source['reference_ready'] and source['target']==args['target']
                and snapshot['sources'].get(source['id'])==source,'LEARNING_REMOTE_APPLICATION','Чужая PROJECT единица или GT в применении.')
        validate_inference_files(original,args,source,'application-plan.json')
        from ..learning_apply import server_apply
        lease=None;sidecar=None
        if not synthetic and application.get('assembly'):
            from .xy_volume_preflight import require_cpu_qualification
            from .resources import admit
            workspace=Path(ctx.request['workspace_root']);configured=read_json(workspace/'profiles.json')
            candidates=sorted((p for p in configured if p.get('device')=='cpu' and 'ASSEMBLE_XY_3D' in p.get('operations',[])),key=lambda p:p['id'])
            require(candidates,'LEARNING_ASSEMBLY_NOT_QUALIFIED','Для сборки нужен отдельный квалифицированный CPU профиль.')
            cpu=candidates[0];require_cpu_qualification(workspace,cpu,'ASSEMBLE_XY_3D');sidecar=cpu.get('useg_python')
            try:lease,_=admit(workspace,cpu,'ASSEMBLE_XY_3D')
            except RemoteError as error:
                if error.code=='RESOURCE_WAIT':raise Boundary('PAUSED')
                raise
        try:result,files=server_apply(ctx,root,args,runtime,profile,sidecar_python=sidecar)
        finally:
            if lease:lease.close()
    result.update(experiment_id=original['experiment_id'],run_id=original['run_id'],plan_sha256=digest(original),environment_kind=ctx.request['environment_kind'],
                  full_CPSAM_executed=original['model_engine']=='FULL_CPSAM' and operation!='CHECK_EXPERIMENT_3D',scientific_qualification=False,output_files=[ctx.output(p) for p in files])
    return result


def validate_inference_files(plan,args,source,metadata,root=None):
    from ..learning_remote import MODEL_FILES
    target=args['target'];allowed={'experiment-snapshot.json',metadata,'pool/'+source['data']['file'],'pool/'+plan['base_weights']['file']}
    allowed|={'targets/'+target+'/'+name for name in MODEL_FILES}
    selection=read_json(root/'check-plan.json') if metadata=='check-plan.json' and root is not None else {}
    if selection.get('evaluation'):
        from ..learning_evaluation import validate
        ev=validate(plan,selection)
        for arm in ev['arms'][target]:
            if arm['state']=='READY':
                allowed|={'pool/'+r['file'] for r in (arm['weights'],arm['card']) if r}
                if arm['model_id']:
                    from .. import experiment_manager as E
                    snap=read_json(root/'experiment-snapshot.json')
                    row=snap['models'].get(arm['model_id'])
                    require(row and row['target']==target and row['route']==plan['route']
                            and row['weights']==arm['weights'] and row['card']==arm['card']
                            and row['profile_sha256']==arm['profile_sha256'],
                            'LEARNING_REMOTE_CHECK','Модель не относится к закреплённому каталогу.')
                    E.checked(root/'pool',arm['card'])
    else:allowed|={'pool/'+i['weights']['file'] for i in plan['initializations'][target]}
    if plan['schema'].endswith('/2'):
        allowed.add('plan-commit.json')
        if metadata=='check-plan.json' and source.get('catalog_evidence'):
            from ..learning_catalog_contracts import read_evidence
            # All closure objects are authenticated by their content hashes.
            proof=read_evidence(root/'pool',source) if root is not None else None
            allowed|={'pool/'+source['catalog_evidence']['file']}
            if proof:allowed|={'pool/'+r['file'] for r in proof['files']}
    require(set(args['files'])==allowed,'LEARNING_REMOTE_INPUT_SCOPE','Пакет CHECK/PROJECT содержит лишние или отсутствующие файлы.')
