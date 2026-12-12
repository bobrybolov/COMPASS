"""Versioned D05 application of registered models; no training or GT inference."""
from pathlib import Path
from copy import deepcopy
import fcntl,html,os,shutil,time,uuid
import numpy as np
from . import experiment_manager as E,experiment_state as S
from .core import TARGETS,atomic_json,file_hash,RouteError
from .remote_contracts import read_json,digest,require,relative,RemoteError
from .analysis_contracts import sealed,verify_sealed
from .operation_context import OperationContext
from .server.control import Boundary
from .xy_volume_acceptance import durable_json

PLAN='compass.experiment-application/2'
RECIPE=dict(schema='compass.experiment-application-recipe/2',GT_reads=False,assembly='ONE_FROZEN_METHOD_PER_UNIT',
    return_policy='W_CONTEXT_XY_FIELDS_MANIFESTS_FULL_SHA_V2',max_compute_inflight=2,max_return_inflight=2,
    max_pending_bytes=2*1024**3,field_origin='ORIGINAL_INFERENCE_NEVER_LABEL_RECONSTRUCTION')


def is_application(root):
    path=Path(root)/'application-plan.json'
    return path.is_file() and read_json(path).get('schema')==PLAN


def is_local_dataset(plan):
    from .experiment_onboarding_contracts import LOCAL_APPLICATION
    return (plan.get('onboarding') or {}).get('endpoint')==LOCAL_APPLICATION


def verify_local_check(experiment,plan):
    from .learning_channel_catalog import application_parts

    bindings=plan['catalog_channels']
    keys=[item['assignment']['key'] for item in bindings.values()]
    current=application_parts(experiment,E.read(experiment),keys)['channels']
    require(all(current[t]['check']['state']=='LOCAL_CHECK_PASSED'
                and current[t]['check'].get('receipt_id')==binding['check']['receipt_id']
                for t,binding in bindings.items()),
            'APPLICATION_WAIT_CHECK','Изменился допуск CHECK. Обновите локальный план.')
    return current


def scope_roster(value,project_ids,targets,*,af488_profile=None,project_records=None):
    rows=[]
    for pid in sorted(project_ids):
        project=value['projects'][pid]
        if project['environment']=='SYNTHETIC':
            sources=[s for s in E.latest_sources(value) if s['project_id']==pid and s['role']=='PROJECT']
            scenes=sorted({s['scene_id'] for s in sources})
            for scene in scenes:
                for target in targets:
                    source=next((s for s in sources if s['scene_id']==scene and s['target']==target),None)
                    rows.append(dict(project_id=pid,biological_unit_id=project['biological_unit_id'],scene_id=scene,target=target,
                        source_id=source['id'] if source else None,state='READY' if source else 'BLOCKED',reasons=[] if source else ['MISSING_SOURCE_CHANNEL']))
        else:
            records=(project_records or {}).get(pid)
            if records is None:
                snap,_=E.project_snapshot(project['directory'])
                records={(r['kind'],r['id']):r['value'] for r in snap['records']}
            scenes=sorted(r for k,r in records if k=='scene')
            for scene in scenes:
                for target in targets:
                    blockers=[]
                    if target not in records['scene',scene].get('channel_map',{}):blockers.append('MISSING_SOURCE_CHANNEL')
                    for k in ('prepared','window'):
                        row=records.get((k,scene));
                        if not row or row.get('stale'):blockers.append('WAIT_'+k.upper())
                    if af488_profile and not blockers:
                        manifest=records['prepared',scene]['manifest']
                        pitch=[manifest.get('spacing_z_um'),*manifest.get('geometry',{}).get('target_spacing_yx_um',[])]
                        if pitch!=af488_profile['calibration']['spacing_zyx_um']:
                            blockers.append('AF488_GEOMETRY_INCOMPATIBLE')
                    rows.append(dict(project_id=pid,biological_unit_id=project['biological_unit_id'],scene_id=scene,target=target,
                        source_id=None,state='BLOCKED' if blockers else 'NEEDS_INPUT_FREEZE',reasons=blockers))
        if not scenes:
            for target in targets:rows.append(dict(project_id=pid,biological_unit_id=project['biological_unit_id'],scene_id=None,target=target,
                source_id=None,state='BLOCKED',reasons=['WAIT_SCENES']))
    return rows


def preview(experiment,project_ids,models,*,branch='AS_PROCESSED',assembly=None,common_set_id=None,xy_only=False,assignment_keys=()):
    from . import learning_af488 as AF
    from .learning_application_models import resolve
    from .learning_assembly import validate_authority,freshness,synthetic
    v=E.read(experiment);require(project_ids and len(project_ids)==len(set(project_ids)) and set(project_ids)<=set(v['projects']),
        'APPLICATION_SCOPE','Выберите разные проекты одного эксперимента.')
    if branch=='COMMON_FROZEN' and not models and common_set_id is None:
        environments={v['projects'][p]['environment'] for p in project_ids}
        active=AF.active(v,next(iter(environments))) if len(environments)==1 else None
        require(active,'AF488_WAIT_RELEASE','В этой среде ещё нет действующего общего AF488.')
        common_set_id,release=active
        models=release['models']
    catalog = None
    if branch == 'CATALOG_CHANNELS':
        from .learning_channel_catalog import application_parts
        require(not models and assembly is None and common_set_id is None and not xy_only,
                'CHANNEL_ASSIGNMENT_SCOPE', 'Используйте модели и объёмный профиль из назначения.')
        catalog = application_parts(experiment, v, assignment_keys)
        require(list(project_ids) == [catalog['project_id']], 'CHANNEL_ASSIGNMENT_SCOPE', 'Другой проект назначения.')
        models, assembly = catalog['models'], catalog['assembly']
    else:
        require(not assignment_keys, 'CHANNEL_ASSIGNMENT_SCOPE', 'Выберите ветвь поканальных выпусков.')
    require(models and set(models)<=set(TARGETS) and branch in ('AS_PROCESSED','COMMON_FROZEN','CATALOG_CHANNELS'),'APPLICATION_MODELS','Выберите поканальные модели и ветвь.')
    common=v['common_sets'].get(common_set_id) if branch=='COMMON_FROZEN' else None
    af488=bool(common and common['schema']==AF.RELEASE)
    if af488:
        AF.require_current_executor(AF.read_release(common))
    resolved={t:resolve(experiment,mid) for t,mid in models.items()};targets=[t for t in TARGETS if t in models]
    rows=[r['row'] for r in resolved.values()];route=rows[0]['route'];environment=rows[0]['data_environment']
    require(all(r['target']==t for t,r in ((t,resolved[t]['row']) for t in targets))
        and len({(r['route'],r['data_environment'],r['model_engine']) for r in rows})==1,'APPLICATION_MODELS','Несовместимые поканальные модели.')
    require(all(not v['projects'][pid]['archived'] and v['projects'][pid]['environment']==environment for pid in project_ids),'APPLICATION_SCOPE','Проекты архивные или REAL/SYN не совпали.')
    if branch=='COMMON_FROZEN':
        require(common and not xy_only,'APPLICATION_COMMON','Выберите зарегистрированный объёмный комплект.')
        require(digest(common)==common_set_id and common['models']==models,
                'APPLICATION_COMMON','Модели не относятся к этому комплекту.')
        if af488:
            parts=AF.parts(experiment,v,common,project_ids)
        elif common['schema']=='compass.experiment-common-model-set/3':
            from .learning_evaluation_admission import validate
            parts=validate(experiment,common,project_ids)
        else:
            require(set(models)==set(TARGETS) and set(project_ids)<=set(common['conditions']['project_ids']),
                    'APPLICATION_COMMON','Трёхканальный комплект должен покрывать все выбранные проекты.')
            from .learning_common import validate
            parts=validate(experiment,common['conditions'],common['models'])
        if route=='XY':assembly=parts['assembly']
    elif common_set_id:require(False,'APPLICATION_COMMON','Назначение common set требует COMMON_FROZEN.')
    if route=='XY' and not xy_only:
        if assembly is None and environment=='SYNTHETIC':
            source=next(s for s in v['sources'].values() if s['project_id'] in project_ids)
            assembly=synthetic(v['experiment_id'],project_ids,targets,source['geometry']['spacing_zyx_um'])
        require(assembly,'WAIT_ASSEMBLY_PROFILE','Выберите frozen donor bundle либо только XY.')
        validate_authority(assembly);freshness(experiment,assembly)
        require(set(project_ids)<=set(assembly['allowed_project_ids']) and set(targets)<=set(assembly['profiles']),
            'APPLICATION_ASSEMBLY_SCOPE','Сборка не охватывает проекты/каналы.')
    else:
        require(route=='XY' or assembly is None,'XZ_XY_PROFILE','Ортогональный маршрут не принимает XY сборку.')
        assembly=None
    prepared_bytes=0
    project_records={}
    for pid in project_ids:
        project=v['projects'][pid]
        if project['environment']!='REAL':continue
        snap,_=E.project_snapshot(project['directory'])
        project_records[pid]={(r['kind'],r['id']):r['value'] for r in snap['records']}
    roster=scope_roster(v,project_ids,targets,af488_profile=assembly['profiles'][AF.TARGET] if af488 else None,
                        project_records=project_records)
    if catalog:
        from .learning_channel_catalog import KINDS
        scopes={t:{r['scene_id'] for r in c['assignment']['input']['rows']}
                for t,c in catalog['channels'].items() if c['assignment']['kind']==KINDS[1]}
        roster=[r for r in roster if r['target'] not in scopes or r['scene_id'] in scopes[r['target']]]
    scope={(r['project_id'],r['scene_id'],r['target']) for r in roster}
    for pid,records in project_records.items():
        for scene in {sid for project,sid,_ in scope if project==pid and sid is not None}:
            prepared=records.get(('prepared',scene))
            if prepared and not prepared.get('stale'):
                artifact=prepared.get('artifact',{})
                path=Path(v['projects'][pid]['directory'])/artifact.get('path','__missing__')
                if path.is_file():prepared_bytes+=path.stat().st_size
    from .learning_apply import estimate
    disk=estimate(experiment,project_ids,targets,scope=scope,project_records=project_records)
    core_voxels=max(0,disk['conservative_bytes']-1024**3)//16
    backlog=min(RECIPE['max_pending_bytes'],max(64*1024**2,core_voxels*128//max(1,len(roster))*2))
    required=core_voxels*128+prepared_bytes+sum(r['weights']['bytes'] for r in rows)+backlog+64*1024**2
    check={}
    extra={}
    if af488:
        live=[s for s in E.latest_sources(v) if s['target']==AF.TARGET and s['role']=='CHECK']
        frozen=common['candidate']['check_sources']
        for pid in project_ids:
            check[pid]=AF.local_check_status(v,project_records.get(pid,{}),
                [s for s in live if E.canonical(v,s['project_id'])==pid],
                [s for s in frozen if common['candidate']['check_geometry'][s['id']]['project_id']==pid])
        preparation_sha=digest(parts['preparation'])
        extra=dict(af488_check_details=check,af488_preparation_sha256=preparation_sha,
                   af488_preview_sha256=digest(dict(release=common_set_id, roster=roster, preparation=preparation_sha)))
    if catalog:
        extra.update(catalog_channels=catalog['channels'], catalog_preview_sha256=digest(catalog))
    return dict(expected_commit=v.get('_composite_commit'),project_ids=sorted(project_ids),models=models,targets=targets,route=route,
        environment=environment,model_engine=rows[0]['model_engine'],branch=branch,common_set_id=common_set_id,assembly=assembly,
        xy_only=bool(xy_only),roster=roster,expected_units=len(roster),expected_scenes=len({(r['project_id'],r['scene_id']) for r in roster if r['scene_id'] is not None}),blocked_inputs=sum(bool(r['reasons']) for r in roster),
        conservative_bytes=required,return_requirements=RECIPE['return_policy'],methods={t:assembly['profiles'][t]['method'] for t in targets} if assembly else {},
        disk_formula='128_BYTES_PER_CORE_VOXEL_PLUS_ORIGINAL_P05_PLUS_MODELS_AND_BOUNDED_BACKLOG',
        common_semantics='CHECK_ADMITTED_TECHNICAL' if common and common['schema']=='compass.experiment-common-model-set/3' else 'FROZEN' if common else 'CHANNEL_TECHNICAL_ONLY' if catalog else 'DESCRIPTIVE_WITH_LIMITATIONS',
        local_af488_check={pid:value['state'] for pid,value in check.items()},training_started=False,**extra)


def _capture_json(pool,value):
    from .learning_common import capture_json
    return capture_json(pool,value)


def _input_commit(roster, models, assembly, branch, catalog=None):
    value = dict(roster=roster, models=models, assembly=assembly, branch=branch)
    if catalog is not None:
        value['catalog_channels'] = catalog
    return digest(value)


def create(experiment,directory,project_ids,models,*,branch='AS_PROCESSED',assembly=None,common_set_id=None,xy_only=False,
           maximum_seconds=86400,expected_commit=None,expected_af488_preview=None,useg_python=None,execution_location='LOCAL',
           assignment_keys=(),expected_catalog_preview=None,onboarding=None,boundary=lambda:None):
    from .learning_application_models import freeze
    from .learning_data import project_images
    from .server.qualification import code_identity
    require(S.managed(experiment),'OPERATION_AUTHORITY_MIGRATION_REQUIRED','Согласуйте authority эксперимента.')
    state=S.read(experiment);S.writable(state,experiment)
    require(expected_commit is None or expected_commit==state['id'],'APPLICATION_PREVIEW_STALE','После предпросмотра реестр изменился.')
    require(type(maximum_seconds) is int and 60<=maximum_seconds<=604800,'APPLICATION_BUDGET','Задайте лимит от минуты до недели.')
    require(execution_location in ('LOCAL','REMOTE'),'APPLICATION_LOCATION','Неизвестное место выполнения.')
    shown=preview(experiment,project_ids,models,branch=branch,assembly=assembly,common_set_id=common_set_id,xy_only=xy_only,assignment_keys=assignment_keys)
    require(expected_af488_preview is None or shown.get('af488_preview_sha256')==expected_af488_preview,
            'APPLICATION_PREVIEW_STALE','Окна или W изменились. Обновите предпросмотр AF488.')
    require(expected_catalog_preview is None or expected_catalog_preview == shown.get('catalog_preview_sha256'),
            'APPLICATION_PREVIEW_STALE', 'Изменился выпуск или входы назначения. Обновите предпросмотр.')
    catalog_channels = shown.get('catalog_channels')
    models,common_set_id=shown['models'],shown['common_set_id']
    catalog_job = dict(catalog_assignment_keys=sorted(assignment_keys), execution_location=execution_location) if catalog_channels else {}
    if onboarding:
        from .experiment_onboarding_contracts import execution, LOCAL_APPLICATION
        onboarding=execution(onboarding)
        expected_location='LOCAL' if onboarding['endpoint']==LOCAL_APPLICATION else 'REMOTE'
        require(catalog_job and execution_location==expected_location,'ONBOARDING_APPLICATION','Уточните место исполнения выпуска.')
        if expected_location=='LOCAL':
            require(all(c['check']['state']=='LOCAL_CHECK_PASSED' and c['check'].get('receipt_id')
                        for c in catalog_channels.values()),
                    'APPLICATION_WAIT_CHECK','Нужен действующий поканальный допуск CHECK.')
        catalog_job['onboarding_context']={k:v for k,v in onboarding.items() if k!='deadline'}
    if catalog_job:
        for run in state['manager']['runs'].values():
            if all(run.get(k) == value for k, value in catalog_job.items()):
                previous = Path(run['path'])
                require((previous/'application-plan.json').is_file() and digest(plan(previous)) == run['plan_sha256'],
                        'APPLICATION_ARCHIVE_MISSING', 'Восстановите ранее закреплённый запуск по этому назначению.')
                return previous
    if execution_location=='LOCAL' and shown['assembly'] and any(v['method']=='U0' for v in shown['assembly']['profiles'].values()):
        from .xy_volume_useg import verify_environment
        verify_environment(useg_python)
    boundary()
    destination=Path(directory);destination.mkdir(parents=True,exist_ok=True)
    require(shutil.disk_usage(destination).free>=shown['conservative_bytes'],'APPLICATION_DISK','Недостаточно диска для W/fields/масок и backlog.',required=shown['conservative_bytes'])
    root=destination/str(uuid.uuid4());root.mkdir();pool=root/'pool'
    try:
        frozen=freeze(experiment,pool,models)
        scoped=onboarding or catalog_channels and any(c['assignment']['kind']=='PROJECT_VOLUME_FIELDS'
                                                         for c in catalog_channels.values())
        scopes={(r['project_id'],r['scene_id'],r['target']) for r in shown['roster']} if scoped else None
        actual=project_images(experiment,project_ids,shown['targets'],scope=scopes,boundary=boundary)
        v=E.read(experiment)
        key=lambda r:(r['project_id'],r['scene_id'],r['target'])
        expected={key(r):r for r in shown['roster']};actual=[r for r in actual if r['scene_id'] is not None or key(r) in expected]
        require(len({key(r) for r in actual})==len(actual) and {key(r) for r in actual}<=set(expected),'APPLICATION_PREVIEW_STALE','Состав сцен изменился при подготовке.')
        present={key(r):r for r in actual};roster=[dict(r,**{k:v for k,v in present.get(key(r),{}).items()}) for r in shown['roster']]
        for before, after in zip(shown['roster'],roster,strict=True):
            if 'AF488_GEOMETRY_INCOMPATIBLE' in before['reasons']:
                after.update(source_id=None,state='BLOCKED',reasons=before['reasons'])
        from .learning_assembly import common_extent
        from . import learning_observed as O
        for row in roster:
            row['biological_unit_id']=v['projects'][row['project_id']]['biological_unit_id']
            extent=common_extent(shown['assembly'],row['target'])
            if extent and row['source_id']:
                source=v['sources'][row['source_id']]
                try:
                    _,_,grid=O.neutral(experiment,source,extent);O.normalization(source)
                    require(grid['spacing_zyx_um']==shown['assembly']['profiles'][row['target']]['calibration']['spacing_zyx_um'],
                            'LEARNING_ASSEMBLY_GRID','Несовместимый физический шаг.')
                except (OSError,RouteError,RemoteError,ValueError) as error:
                    row.update(source_id=None,state='BLOCKED',reasons=[getattr(error,'code','XZ_INPUT_UNAVAILABLE')])
        require(len(roster)==shown['expected_units'],'APPLICATION_PREVIEW_STALE','Состав сцен изменился при подготовке.')
        sources=[];input_refs={}
        for row in roster:
            if not row['source_id']:continue
            boundary()
            source=deepcopy(v['sources'][row['source_id']]);require(source['role']=='PROJECT' and not source['reference_ready'],'APPLICATION_GT_FORBIDDEN','PROJECT input не принимает GT.')
            E.capture(pool,E.checked(experiment,source['data']),expected_sha256=source['data']['sha256']);sources.append(source)
            prep=dict(method='SYN_PROCESSED_W_NOT_REAL_P05',geometry=source['geometry'],scientific_qualification=False)
            refs={}
            if source['environment']=='REAL':
                snap,_=E.project_snapshot(v['projects'][source['project_id']]['directory']);records={(r['kind'],r['id']):r['value'] for r in snap['records']}
                prepared=records['prepared',source['scene_id']];prep=prepared['manifest']
                require(digest(prep)==source['provenance']['preparation_sha256'],'APPLICATION_PREPARATION','Изменилась P05-подготовка.')
                origin=source['origin']['files']['W'];refs['original_W']=E.capture(pool,origin['path'],expected_sha256=origin['sha256'])
            refs['preparation']=_capture_json(pool,prep);input_refs[source['id']]=refs
        common_parts=None
        if common_set_id:
            from . import learning_af488 as AF
            common=v['common_sets'][common_set_id]
            if common['schema']==AF.RELEASE:
                common_parts=AF.parts(experiment,v,common,project_ids)
                prep=common_parts['preparation']
                require(digest(prep)==shown['af488_preparation_sha256'],
                        'APPLICATION_PREVIEW_STALE','Окна или W изменились при подготовке входов AF488.')
                bindings={(b['project_id'],b['scene_id']):b for b in prep['bindings'] if 'scene_id' in b}
                for source in sources:
                    if source['environment']=='REAL':
                        binding=bindings.get((source['project_id'],source['scene_id']),{})
                        require(all(source['origin'][k]==binding.get(k) for k in ('prepared_sha256','window_sha256')),
                                'APPLICATION_PREVIEW_STALE','W в запуске относится к другой подготовке AF488.',scene=source['scene_id'])
            elif common['schema']=='compass.experiment-common-model-set/3':
                from .learning_evaluation_admission import validate
                common_parts=validate(experiment,common,project_ids)
            else:
                from .learning_common import validate
                common_parts=validate(experiment,common['conditions'],models)
        if catalog_channels:
            from .learning_channel_catalog import application_parts
            latest = application_parts(experiment, v, assignment_keys)
            require(digest(latest) == shown['catalog_preview_sha256'], 'APPLICATION_PREVIEW_STALE',
                    'Изменились условия назначения во время подготовки входов.')
        state=S.read(experiment);require(state['id']==v['_composite_commit'],'APPLICATION_PREVIEW_STALE','Реестр изменился до freeze.')
        roster=sorted(roster,key=lambda r:(r['project_id'],str(r['scene_id']),r['target']))
        generation=root.name;context=OperationContext.create(project_id=sorted(project_ids)[0],experiment_id=v['experiment_id'],
            operation='APPLY_EXPERIMENT',generation=generation,run_id=generation,source_hash=code_identity(),
            input_commit=_input_commit(roster,frozen,shown['assembly'],branch,catalog_channels),recipe=RECIPE,
            authority=dict(id=state['authority_id'],epoch=state['authority_epoch'],root=str(Path(experiment).resolve()),host=state['owner_host']))
        project_contexts={pid:OperationContext.create(project_id=pid,experiment_id=v['experiment_id'],operation='APPLY_EXPERIMENT',generation=generation,run_id=generation,
            source_hash=code_identity(),input_commit=_input_commit([r for r in roster if r['project_id']==pid],frozen,shown['assembly'],branch,catalog_channels),
            recipe=RECIPE,authority=context['authority'],parameters=dict(targets=shown['targets'])).to_dict() for pid in sorted(project_ids)}
        value=sealed(dict(schema=PLAN,application_id=generation,run_id=generation,experiment_id=v['experiment_id'],experiment_commit=state['id'],
            project_ids=sorted(project_ids),targets=shown['targets'],models=frozen,model_ids=models,route=shown['route'],model_engine=shown['model_engine'],
            data_environment=shown['environment'],branch=branch,common_set_id=common_set_id,
            common_receipt=deepcopy(v['common_sets'][common_set_id]) if common_set_id else None,common_parts=common_parts,assembly=shown['assembly'],xy_only=bool(xy_only),
            roster=roster,sources=sorted(sources,key=lambda s:s['id']),input_refs=input_refs,
            source_hash=code_identity(),operation_context=context.to_dict(),project_contexts=project_contexts,recipe=RECIPE,maximum_seconds=maximum_seconds,useg_python=useg_python,execution_location=execution_location,
            execution_profile_policy='EXACT_PROFILE_SHA_BEFORE_REMOTE_DISPATCH' if execution_location=='REMOTE' else 'LOCAL_EXACT_RUNTIME_BINDING',
            resource_estimate=shown,GT_arrays_read=0,scientific_qualification=False,
            **({'catalog_channels': catalog_channels} if catalog_channels else {}),
            **({'onboarding': onboarding} if onboarding else {})))
        if catalog_channels:
            from .learning_channel_catalog import verify_application
            verify_application(value)
        durable_json(root/'application-plan.json',value);durable_json(root/'application-commit.json',dict(sha256=file_hash(root/'application-plan.json'),id=value['id']))
        atomic_json(root/'experiment-snapshot.json',v);atomic_json(root/'origin.json',dict(experiment=str(Path(experiment).resolve())))
        atomic_json(root/'application-control.json',dict(intent='RUN',sequence=1));started=time.time()
        deadline=started+maximum_seconds
        atomic_json(root/'application-budget.json',dict(started_at=started,deadline=min(deadline,onboarding['deadline'])
                    if onboarding else deadline,extensions=[]))
        atomic_json(root/'status.json',dict(state='PENDING',phase='PROJECT',models=len(models),total=len(models)))
        def register(current):
            if catalog_job:
                prior = next((r for r in current['runs'].values()
                              if all(r.get(k) == val for k, val in catalog_job.items())), None)
                require(prior is None, 'APPLICATION_ALREADY_PREPARED',
                        'Другой процесс закрепил основание. Откройте сохранённое применение.', run=prior)
            current['runs'][generation] = dict(run_id=generation,path=str(root),route=value['route'],
                targets=value['targets'],mode='APPLICATION',branch=branch,plan_sha256=digest(value),
                application_id=generation,**catalog_job)
        boundary()
        E.update(experiment,register,expected_revision=v['revision'])
        report(root);return root
    except BaseException as e:atomic_json(root/'status.json',dict(state='FAILED',phase='PREPARING',error=str(e)));raise


def plan(root):
    root=Path(root);p=verify_sealed(read_json(root/'application-plan.json'),PLAN)
    require(read_json(root/'application-commit.json')==dict(sha256=file_hash(root/'application-plan.json'),id=p['id'])
        and p['recipe']==RECIPE and p['GT_arrays_read']==0,'APPLICATION_PLAN_CHANGED','Изменён frozen plan/return policy.')
    ctx=OperationContext.read(p['operation_context'],changing=True)
    require(ctx['generation']==p['application_id'] and ctx['experiment_id']==p['experiment_id'] and ctx['source_hash']==p['source_hash'],
        'APPLICATION_PLAN_CHANGED','Контекст относится к другому поколению.')
    require(ctx['input_commit']==_input_commit(p['roster'],p['models'],p['assembly'],p['branch'],p.get('catalog_channels')),
        'APPLICATION_PLAN_CHANGED','Изменились входы OperationContext.')
    slots=[(r['project_id'],r['scene_id'],r['target']) for r in p['roster']]
    require(len(slots)==len(set(slots)) and set(p['models'])==set(p['targets'])
        and all(s['role']=='PROJECT' and not s['reference_ready'] for s in p['sources']),'APPLICATION_PLAN_CHANGED','Повторный roster, чужая модель или GT input.')
    require(set(p['project_contexts'])==set(p['project_ids']),'APPLICATION_PLAN_CHANGED','Нет контекста одного из проектов.')
    for pid,value in p['project_contexts'].items():
        item=OperationContext.read(value,changing=True)
        require(item['project_id']==pid and item['generation']==p['application_id'] and item['source_hash']==p['source_hash']
            and item['input_commit']==_input_commit([r for r in p['roster'] if r['project_id']==pid],p['models'],p['assembly'],p['branch'],p.get('catalog_channels')),
            'APPLICATION_PLAN_CHANGED','Чужой контекст проекта.')
    if p['branch'] == 'CATALOG_CHANNELS':
        from .learning_channel_catalog import verify_application
        verify_application(p)
    if p.get('onboarding'):
        from .experiment_onboarding_contracts import execution
        execution(p['onboarding'])
        if is_local_dataset(p):
            require(p['execution_location']=='LOCAL' and p['branch']=='CATALOG_CHANNELS'
                    and all(c['check']['state']=='LOCAL_CHECK_PASSED' and c['check'].get('receipt_id')
                            for c in p['catalog_channels'].values()),
                    'APPLICATION_WAIT_CHECK','В плане отсутствует закреплённый допуск CHECK.')
    if p['branch']=='COMMON_FROZEN':
        from . import learning_af488 as AF
        require(digest(p['common_receipt'])==p['common_set_id']
            and p['common_receipt']['models']==p['model_ids'] and p['common_receipt']['weights']=={t:m['row']['weights']['sha256'] for t,m in p['models'].items()},'APPLICATION_COMMON','Неполный или чужой общий комплект.')
        if p['common_receipt']['schema']==AF.RELEASE:
            AF.verify_application(p)
        else:
            from .core import canonical
            import hashlib
            admitted=p['common_receipt']['schema']=='compass.experiment-common-model-set/3'
            require(admitted or set(p['models'])==set(TARGETS),'APPLICATION_COMMON','Нужны все три канала комплекта.')
            for k in ('preparation','inference','assembly','guard'):
                value=p['common_parts'][k]
                require(hashlib.sha256(canonical(value)+b'\n').hexdigest()==p['common_receipt']['conditions'][k]['sha256'],
                    'APPLICATION_COMMON','Изменены замороженные общие условия.')
            if admitted:
                from .learning_evaluation_admission import verify_application
                verify_application(p)
    return p


def unit_key(p,source):
    t=source['target'];m=p['models'][t]
    return digest(dict(project=source['project_id'],acquisition=source['native_identity'],scene=source['scene_id'],target=t,W=source['data']['sha256'],
        geometry=source['geometry'],model=m['row']['weights']['sha256'],inference=digest(m['profile']),assembly=digest(p['assembly']),generation=p['application_id']))


def expected_binding(p,source,runtime):
    m=p['models'][source['target']]
    return dict(application_sha256=digest(p),unit_key=unit_key(p,source),source_id=source['id'],weights_sha256=m['row']['weights']['sha256'],
        inference_profile_sha256=digest(m['profile']),runtime_sha256=digest(runtime),assembly_sha256=digest(p['assembly']),route=p['route'],target=source['target'],
        operation_context_sha256=digest(p['project_contexts'][source['project_id']]))


def input_files(root,p,source):
    pool=Path(root)/'pool';m=p['models'][source['target']]
    refs=[source['data'],*p['input_refs'][source['id']].values(),m['row']['weights'],m['row']['card']]
    return {'pool/'+r['file']:E.checked(pool,r) for r in refs}


def report(root,*,verify=False):
    from .learning_application_return import read_unit
    root=Path(root);p=plan(root);address=digest(p);rows=[];fail=root/'source-failures.json';failures=read_json(fail) if fail.exists() else {}
    remote=read_json(root/'remote-application-state.json') if (root/'remote-application-state.json').exists() else None
    if remote:require(remote['binding']['application_sha256']==address,'APPLICATION_SERVER_BINDING','Чужое состояние очереди.')
    sources={s['id']:s for s in p['sources']}
    jobs=(remote or {}).get('jobs',{}).values()
    final_jobs={j['source_id']:j for j in jobs if j['operation']=='ASSEMBLE_EXPERIMENT'}
    rejected={j['source_id']:j['return_error'] for j in jobs if j.get('return_error')}
    for slot in p['roster']:
        row=deepcopy(slot);s=sources.get(slot['source_id'])
        key=unit_key(p,s) if s else digest(dict(generation=p['application_id'],slot=slot));row['key']=key
        if s:
            row.update(state='WAIT_RESULT',computational_complete=False,transfer_complete=False,verification_complete=False,analysis_inputs_complete=False)
            final=final_jobs.get(s['id'])
            if final and final.get('computational_receipt'):
                receipt=final['computational_receipt'];require(receipt['plan_sha256']==address and receipt['source_id']==s['id'],'APPLICATION_SERVER_BINDING','Чужая квитанция вычисления.')
                row.update(computational_complete=receipt['state']=='COMPLETE',transfer_complete=bool(final.get('transfer_complete')),state='WAIT_VERIFIED_RETURN')
            for branch in ('units','predictions'):
                path=root/branch/key/'result.json'
                if not (path.parent/'commit.json').exists():continue
                try:
                    v=read_unit(path) if verify else verify_sealed(read_json(path),'compass.experiment-inference-unit/2')
                    require(v['binding']['application_sha256']==address and v['source']==s,
                        'APPLICATION_RETURN_BINDING','Чужая принятая единица.')
                except (RemoteError,ValueError,FileNotFoundError) as error:
                    if verify:
                        raise
                    code='APPLICATION_RETURN_INCOMPLETE' if isinstance(error,FileNotFoundError) else getattr(error,'code','APPLICATION_RETURN_CHANGED')
                    if code=='ANALYSIS_IDENTITY':
                        code='APPLICATION_RETURN_CHANGED'
                    row.update(state='FAILED',reasons=[code,str(error)])
                    break
                final=branch=='units';row.update(state=v['state'] if final else 'PREDICTION_READY',unit_file=str(path.relative_to(root)),unit_sha256=file_hash(path),
                    computational_complete=final and v['state']=='COMPLETE' or row['computational_complete'],transfer_complete=final or row['transfer_complete'],verification_complete=final,
                    analysis_inputs_complete=final and v['state']=='COMPLETE',label_space=v['label_space'],object_count_core=v.get('object_count_core'))
                if final:break
            if not row['analysis_inputs_complete'] and row['state']!='FAILED':
                return_error=rejected.get(s['id'])
                if return_error:
                    row.update(state='FAILED',reasons=[return_error['code'],return_error['message']])
                elif s['id'] in failures:
                    row.update(state='FAILED',reasons=[failures[s['id']]])
        rows.append(row)
    count=lambda k:sum(bool(r.get(k)) for r in rows)
    value=dict(schema='compass.experiment-application-report/2',application_id=p['application_id'],application_sha256=address,branch=p['branch'],
        rows=rows,expected_units=len(rows),completed_units=count('computational_complete'),available_units=sum(bool(r.get('unit_file')) for r in rows),
        computational_complete=count('computational_complete')==len(rows) and bool(rows),transfer_complete=count('transfer_complete')==len(rows) and bool(rows),
        verification_complete=count('verification_complete')==len(rows) and bool(rows),analysis_inputs_complete=count('analysis_inputs_complete')==len(rows) and bool(rows),
        blocked_units=sum(not r['source_id'] for r in rows),GT_arrays_read=0,scientific_qualification=False)
    atomic_json(root/'report.json',value)
    e=lambda s:html.escape(str(s));table=''.join('<tr>'+''.join('<td>'+e(r.get(k,'—'))+'</td>' for k in ('biological_unit_id','scene_id','target','state','analysis_inputs_complete'))+'</tr>' for r in rows)
    content='<html><meta charset="utf-8"><h1>Применение моделей · '+e(p['branch'])+'</h1><p>Generation '+e(p['application_id'])+'; '+str(value['completed_units'])+'/'+str(len(rows))+'; GT не читалась. Полнота Analysis: '+str(value['analysis_inputs_complete'])+'.</p><table border="1" cellpadding="5"><tr><th>n</th><th>Сцена</th><th>Канал</th><th>Состояние</th><th>Входы Analysis</th></tr>'+table+'</table></html>'
    from .core import atomic_bytes
    atomic_bytes(root/'report.html',content.encode())
    from .learning_application_analysis import publish
    publish(root,p,value);return value


def _tiff(path,array,geometry):
    import tifffile
    g=geometry;tifffile.imwrite(path,np.asarray(array,np.uint32),ome=True,compression='zlib',metadata=dict(axes='ZYX',
        PhysicalSizeZ=g['spacing_zyx_um'][0],PhysicalSizeY=g['spacing_zyx_um'][1],PhysicalSizeX=g['spacing_zyx_um'][2]))


def reuse_prediction(root,p,source,archived,profile,*,runtime=None):
    """Rebind an exact inference to a new assembly; the array bytes do not change."""
    from .analysis_contracts import check_binding, file_binding
    from .learning_application_return import read_unit, publish, validate_plan_unit
    from .learning_remote import copy_verified
    where=Path(check_binding(archived['result']))
    previous=plan(where.parents[2])
    old=read_unit(where)
    validate_plan_unit(previous,old,where)
    target=source['target'];old_model=previous['models'][target];model=p['models'][target]
    from .learning_assembly import common_extent
    fit=(old['phase']=='PREDICTION' and p['source_hash']==previous['source_hash']
         and common_extent(p['assembly'],target)==common_extent(previous['assembly'],target)
         and p['route']==previous['route'] and p['data_environment']==previous['data_environment']
         and source==old['source'] and old_model['row']['id']==model['row']['id']
         and old_model['profile']==model['profile'] and old_model['row']['weights']==model['row']['weights']
         and previous['input_refs'][source['id']]==p['input_refs'][source['id']])
    exact_runtime=all(old['actual_runtime'].get(k)==profile[k] for k in
                      ('gpu_uuid','runtime_lock_sha256','dtype','AMP','TF32') if k in profile)
    if not fit or runtime is not None and old['actual_runtime']!=runtime or p['data_environment']=='REAL' and not exact_runtime:
        return False
    folder=Path(root)/'predictions'/unit_key(p,source)
    if (folder/'commit.json').exists():
        return True
    for name in old['files']:
        if name!='input.json':
            copy_verified(where.parent/name,folder/name)
    input_=read_json(where.parent/'input.json')
    durable_json(folder/'input.json',dict(input_,application_sha256=digest(p)))
    value={k:v for k,v in old.items() if k not in ('id','schema','files','required_files')}
    value.update(binding=expected_binding(p,source,old['actual_runtime']),application_id=p['application_id'],
        operation_context=p['project_contexts'][source['project_id']],assembly=p['assembly'],
        reused_prediction=dict(application_id=old['application_id'],result_sha256=file_binding(where)['sha256']))
    publish(folder,value,old['files'])
    validate_plan_unit(p,read_unit(folder/'result.json'),folder/'result.json')
    return True


def prediction(root,p,source,backend,*,boundary=lambda:None,progress=lambda **kw:None):
    from .learning_application_return import publish,read_unit
    root=Path(root);key=unit_key(p,source);folder=root/'predictions'/key;path=folder/'result.json';m=p['models'][source['target']]
    binding=expected_binding(p,source,backend.runtime)
    if (folder/'commit.json').exists():
        v=read_unit(path);require(v['binding']==binding,'APPLICATION_RUNTIME_CHANGED','Нельзя продолжить prediction с другой средой.');return path
    folder.mkdir(parents=True,exist_ok=True);boundary();backend.application_capture=True;backend.inference_profile=m['profile']
    from .learning_assembly import common_extent
    from . import learning_observed as O
    from .xy_protocol import FIXED,ADAPTIVE
    from .full_route_data import save_npz
    extent=common_extent(p['assembly'],source['target']);observed=None
    weight=E.checked(root/'pool',m['row']['weights'])
    try:
        if extent:
            require(p['route']=='XY','XZ_XY_PROFILE','Нужен маршрут XY.')
            pred=O.prediction(root/'xy-inference-cache',root/'pool',source,extent,m['row']['weights']['sha256'],
                m['profile'],backend.runtime,backend=backend,weight_path=weight,fields=True,
                mode=ADAPTIVE if m['card'].get('mode')=='ADAPTIVE' else FIXED,boundary=boundary)
            ix=pred['receipt']['binding']['grid']['core_indices'];labels=pred['labels'][ix]
            save_npz(folder/'prediction/fields.npz',dict(cellprob=pred['fields']['cellprob'][ix],flow=pred['fields']['flow'][:,ix]))
            observed=O.payload(folder,pred)
        else:
            backend.open_weights(weight,m['row']['weights']['sha256']);backend.inference_profile=m['profile']
            _,labels=backend.predict_source(source,folder/'prediction')
    finally:backend.close()
    require(labels.dtype==np.uint32 and list(labels.shape)==source['geometry']['shape_zyx'],'APPLICATION_RETURN_GRID','Модель вернула другую сетку.')
    from .learning_remote import copy_verified
    copy_verified(E.checked(root/'pool',source['data']),folder/'input.npz');copy_verified(folder/'prediction/fields.npz',folder/'fields.npz')
    copy_verified(E.checked(root/'pool',p['input_refs'][source['id']]['preparation']),folder/'preparation.json')
    copy_verified(E.checked(root/'pool',m['row']['card']),folder/'model.json')
    durable_json(folder/'inference-profile.json',m['profile']);durable_json(folder/'model-reference.json',dict(target=source['target'],
        model_id=m['row']['id'],weights_sha256=m['row']['weights']['sha256'],card=m['row']['card'],history=m['history'],
        ancestry_state=m['ancestry_state'],CHECK_refs=m['CHECK_refs'],catalog_proof_reference=m['catalog_proof_reference'],historical_ref_scope='METADATA_REFERENCE_ONLY_NOT_REQUIRED_TRAIN_ARRAYS'))
    names={'input.npz','fields.npz','preparation.json','model.json','model-reference.json','inference-profile.json','input.json','labels.ome.tif'}
    from .learning_af488 import RELEASE
    if (p['common_receipt'] or {}).get('schema')==RELEASE:
        with np.load(folder/'input.npz',allow_pickle=False) as a:
            _tiff(folder/'observation-support.ome.tif',a['support'],source['geometry'])
        names.add('observation-support.ome.tif')
    if p['route']=='XY':_tiff(folder/'labels_xy.ome.tif',labels,source['geometry']);names.add('labels_xy.ome.tif')
    original=p['input_refs'][source['id']].get('original_W')
    if original:copy_verified(E.checked(root/'pool',original),folder/'working-source.npz');names.add('working-source.npz')
    _tiff(folder/'labels.ome.tif',labels,source['geometry']);inp=folder/'input.npz'
    durable_json(folder/'input.json',dict(schema='compass.experiment-application-input/2',source=source,application_sha256=digest(p),
        files={'input.npz':dict(sha256=file_hash(inp),bytes=inp.stat().st_size)},GT_arrays_present=False,original_prepared_W=original))
    v=dict(binding=binding,application_id=p['application_id'],**{k:source[k] for k in ('project_id','scene_id','target','biological_unit_id','geometry')},
        source=source,shape_zyx=source['geometry']['shape_zyx'],route=p['route'],label_space='INDEPENDENT_XY' if p['route']=='XY' else 'GLOBAL_3D',
        state='COMPLETE',phase='PREDICTION',assembly=p['assembly'],actual_runtime=backend.runtime,model_engine=p['model_engine'],data_environment=p['data_environment'],
        field_origin='ORIGINAL_INFERENCE' if p['model_engine']=='FULL_CPSAM' else 'ANALYTICAL_FIXTURE_NOT_CPSAM',object_count_core=None,
        operation_context=p['project_contexts'][source['project_id']])
    if observed is not None:v['xy_observed']=observed;names.add('xy-observed.npz')
    publish(folder,v,names);progress(stage='PREDICTION_READY',project_id=source['project_id'],scene=source['scene_id'],target=source['target']);return path


def assemble_unit(root,p,source,*,boundary=lambda:None,progress=lambda **kw:None,python=None):
    from .learning_application_return import read_unit,publish
    from .learning_data import arrays
    from .learning_remote import copy_verified
    import tifffile
    root=Path(root);key=unit_key(p,source);folder=root/'units'/key;prior=root/'predictions'/key/'result.json'
    if (folder/'commit.json').exists():
        old=read_unit(folder/'result.json');require(old['binding']['application_sha256']==digest(p),'APPLICATION_RETURN_BINDING','Чужая generation.');return folder/'result.json'
    v=read_unit(prior);folder.mkdir(parents=True,exist_ok=True);boundary();labels=tifffile.imread(prior.parent/'labels.ome.tif')
    names=set(v['files'])
    for n in names-{'labels.ome.tif'}:copy_verified(prior.parent/n,folder/n)
    assembly=None
    if p['route']=='XY' and p['assembly']:
        from .learning_assembly import assemble,common_extent
        from . import learning_observed as O
        extent=common_extent(p['assembly'],source['target'])
        if extent:
            b=v['binding']
            labels,_,_=O.read_payload(prior.parent,v['xy_observed'],source,labels,weights=b['weights_sha256'],
                profile_sha=b['inference_profile_sha256'],runtime=v['actual_runtime'],extent=extent,pool=root/'pool',fields=True)
            image,support,_=O.neutral(root/'pool',source,extent)
        else:
            image,truth,support=arrays(root/'pool',source,reference=False);require(truth is None,'APPLICATION_GT_FORBIDDEN','GT запрещена.')
        labels,assembly=assemble(labels,image,support,source,p['assembly'],folder/'assembly',python=python or p.get('useg_python'),boundary=boundary,progress=progress)
        names|={str(f.relative_to(folder)) for f in (folder/'assembly').rglob('*') if f.is_file() and not f.is_symlink()}
    global3d=p['route']=='ORTHOGONAL' or p['assembly'] is not None;objects=None
    if global3d:
        from .xy_volume_input import grid
        from .xy_volume_runtime import objects as object_rows
        objects=assembly['objects'] if assembly and assembly.get('extent') else object_rows(labels,grid(list(labels.shape),source['geometry']['source_z'],source['geometry']['spacing_zyx_um']))
        durable_json(folder/'objects.json',objects);names.add('objects.json')
    _tiff(folder/'labels.ome.tif',labels,source['geometry'])
    v={k:x for k,x in v.items() if k not in ('id','files','required_files')}
    v.update(phase='FINAL',label_space='GLOBAL_3D' if global3d else 'INDEPENDENT_XY',
        state='COMPLETE' if assembly is None or assembly['state']=='COMPLETE' else 'PARTIAL_ASSEMBLY',
        object_count_core=sum(not o['halo_only'] for o in objects) if objects is not None else None)
    publish(folder,v,names);progress(stage='ASSEMBLY_READY',project_id=source['project_id'],scene=source['scene_id'],target=source['target']);return folder/'result.json'


def execute(root,*,runtime=None,execution_profile=None,external_intent=None,external_progress=None,only_source=None,prediction_only=False,assembly_only=False,sidecar_python=None):
    from .server.qualification import code_identity
    from .learning_backend import FullBackend,SyntheticBackend
    from .learning_application_return import read_unit,validate_plan_unit
    root=Path(root);p=plan(root);require(code_identity()==p['source_hash'],'APPLICATION_SOURCE_CHANGED','Используйте исходную immutable-сборку.')
    local=is_local_dataset(p)
    if local or not only_source and (root/'origin.json').exists():
        origin=read_json(root/'origin.json')['experiment'];state=S.read(origin);S.writable(state,origin)
        authority=p['operation_context']['authority'];require(state['authority_id']==authority['id'] and state['authority_epoch']==authority['epoch'],
            'APPLICATION_AUTHORITY_CHANGED','Сверьте право записи исходного эксперимента.')
        if local:
            verify_local_check(origin,p)
        if not only_source:verify_qualified_current(root,p)
    require(only_source or p['execution_location']=='LOCAL','APPLICATION_LOCATION','Для этого плана выбран сервер; скрытый локальный fallback запрещён.')
    if runtime is None:
        if p['model_engine']=='FULL_CPSAM' and not assembly_only:
            from .full_cellpose import runtime_check
            runtime=runtime_check(2)
        else:runtime=dict(device='cpu',fixture='ANALYTICAL_NOT_CPSAM')
    def boundary():
        intent=external_intent() if external_intent else None
        if intent:raise Boundary(intent)
        if only_source:return
        control=read_json(root/'application-control.json');budget=read_json(root/'application-budget.json')
        if control['intent'] in ('PAUSE','CANCEL'):raise Boundary('PAUSED' if control['intent']=='PAUSE' else 'CANCELLED')
        if time.time()>=budget['deadline']:raise Boundary('PAUSED_LIMIT')
    def progress(**kw):
        atomic_json(root/'application-progress.json',dict(at=time.time(),**kw))
        if external_progress:external_progress(**kw)
    data=root/'dataset';data.mkdir(exist_ok=True)
    if not (data/'dataset.json').exists():atomic_json(data/'dataset.json',dict(targets={},sources=[]))
    lock=(root/'owner.lock').open('a+b');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    try:
        atomic_json(root/'status.json',dict(state='RUNNING',phase='PROJECT',models=len(p['models']),total=len(p['models'])))
        failures=read_json(root/'source-failures.json') if (root/'source-failures.json').exists() else {}
        reuse=read_json(root/'prediction-reuse.json') if local and (root/'prediction-reuse.json').is_file() else {}
        for source in p['sources']:
            if only_source and source['id']!=only_source:continue
            boundary()
            try:
                m=p['models'][source['target']]
                final=root/'units'/unit_key(p,source)/'result.json'
                done=False
                if local and not prediction_only and (final.parent/'commit.json').is_file():
                    existing=read_unit(final)
                    validate_plan_unit(p,existing,final)
                    done=existing['phase']=='FINAL' and existing['state']=='COMPLETE'
                if not assembly_only and not done:
                    frozen=sealed(dict(schema='compass.application-execution-binding/1',application_sha256=digest(p),target=source['target'],runtime=runtime,execution_profile=execution_profile))
                    binding=root/'execution-bindings'/(source['target']+'.json')
                    if binding.exists():require(read_json(binding)==frozen,'APPLICATION_RUNTIME_CHANGED','Resume требует исходный runtime/profile. Для другой среды создайте новую generation.')
                    else:durable_json(binding,frozen)
                    path=root/'predictions'/unit_key(p,source)/'result.json'
                    if source['id'] in reuse and not (path.parent/'commit.json').exists():
                        try:
                            reuse_prediction(root,p,source,reuse[source['id']],{},runtime=runtime)
                        except (OSError,ValueError,RemoteError,RouteError):
                            pass  # Re-evaluate the missing prediction from the exact frozen W.
                    if not (path.parent/'commit.json').exists():
                        cls=FullBackend if p['model_engine']=='FULL_CPSAM' else SyntheticBackend
                        backend=cls(E.checked(root/'pool',m['row']['weights']),m['row']['weights']['sha256'],root/'pool',data,source['target'],p['route'],runtime,
                            execution_profile=execution_profile,boundary=boundary,progress=progress)
                        prediction(root,p,source,backend,boundary=boundary,progress=progress)
                if not prediction_only and not done:
                    assemble_unit(root,p,source,boundary=boundary,progress=progress,python=sidecar_python)
                failures.pop(source['id'],None)
            except (OSError,ValueError,RemoteError,RouteError) as error:
                if only_source:raise
                failures[source['id']]=getattr(error,'code',type(error).__name__)+':'+str(error)
            atomic_json(root/'source-failures.json',failures);r=report(root)
            progress(stage='PROJECT',completed=r['completed_units'],total=r['expected_units'],project_id=source['project_id'],
                     target=source['target'],scene=source['scene_id'])
        r=report(root);atomic_json(root/'status.json',dict(state='VERIFYING' if r['analysis_inputs_complete'] and not only_source else 'PARTIAL',phase='PROJECT',models=len(p['models']),total=len(p['models'])))
        if not only_source and r['analysis_inputs_complete']:
            from .learning_application_return import verify_all
            verify_all(root,ack=True,boundary=boundary,progress=progress)
        atomic_json(root/'status.json',dict(state='COMPLETE' if r['analysis_inputs_complete'] else 'PARTIAL',phase='PROJECT',models=len(p['models']),total=len(p['models'])))
        return r
    except Boundary as e:
        report(root);atomic_json(root/'status.json',dict(state=e.state,phase='PROJECT',models=len(p['models']),total=len(p['models'])));raise
    finally:lock.close()


def control(root,intent,*,extend_seconds=None):
    from .learning_apply import control as old_control
    return old_control(root,intent,extend_seconds=extend_seconds)


def launch(root,*,configuration=None,python=None,reconcile_only=False):
    import sys,subprocess,shlex
    from .learning_run import alive
    from .core import atomic_bytes
    from .learning_dispatch import dispatch
    root=Path(root).resolve();p=plan(root);require((root/'origin.json').exists(),'APPLICATION_OFFLINE_READ_ONLY','Переносимый результат открыт только для просмотра.')
    require(not is_local_dataset(p),'APPLICATION_DATASET_CONTROL','Откройте локальный расчёт датасета для продолжения.')
    require((configuration is None)==(p['execution_location']=='LOCAL'),'APPLICATION_LOCATION','Продолжите в закреплённом месте выполнения.')
    require(not alive(root),'APPLICATION_ALREADY_RUNNING','Прежний worker ещё работает или его исход неизвестен.')
    if reconcile_only:
        require(configuration and p.get('onboarding') and read_json(root/'application-control.json')['intent']=='CANCEL',
                'ONBOARDING_AUTHORITY','Сверка после отмены доступна для закреплённого запуска.')
    b=read_json(root/'application-budget.json')
    require(reconcile_only or b['deadline']>time.time(),'APPLICATION_BUDGET_EXPIRED','Явно продлите сохранённый лимит.')
    if python is None:
        python=sys.executable
        if p['model_engine']=='FULL_CPSAM' and not configuration:
            python=Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'
            require(Path(python).is_file(),'APPLICATION_ENVIRONMENT','Нет полной локальной среды Cellpose.')
    if configuration:configuration=str(Path(configuration).resolve());atomic_json(root/'remote-launch.json',dict(configuration_file=configuration))
    code='import sys\nfrom pathlib import Path\nsys.path.insert(0,'+repr(str(Path(__file__).resolve().parents[1]))+')\nfrom czi_route.learning_application import worker\nworker(Path('+repr(str(root))+'),configuration='+repr(configuration)+')\n'
    entry=root/'application-entry.py'
    if entry.exists():require(entry.read_text()==code,'APPLICATION_ENTRY_CHANGED','Изменился исходный entry. Продолжите в исходном режиме.')
    else:atomic_bytes(entry,code.encode())
    sequence=read_json(root/'application-control.json')['sequence'];unit='compass-learning-application-'+p['application_id']+'-s'+str(sequence);system=os.getuid()==0
    command=['systemd-run']+([] if system else ['--user'])+['--unit='+unit,'--property=RuntimeMaxSec='+str(max(60,int(b['deadline']-time.time())+60)),
        '--property=KillMode=control-group','--property=TimeoutStopSec=45','--property=MemoryMax=6G','--property=MemorySwapMax=2G','--property=CPUQuota=200%',
        '--property=Nice=10','--setenv=PYTHONNOUSERSITE=1','--setenv=OPENBLAS_NUM_THREADS=1','--setenv=OMP_NUM_THREADS=2',str(python),'-B',str(entry)]
    env=dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(os.getuid()),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(os.getuid())+'/bus')
    return dispatch(root,command,dict(unit=unit,system=system,operation='APPLICATION',python=str(python)),env)


def verify_qualified_current(root,p):
    if (p.get('common_receipt') or {}).get('schema')=='compass.experiment-common-model-set/3':
        from .learning_evaluation_admission import validate
        experiment=read_json(Path(root)/'origin.json')['experiment']
        validate(experiment,p['common_receipt'],p['project_ids'])


def worker(root,*,configuration=None,external_intent=None,external_progress=None):
    import signal
    from contextlib import ExitStack
    stop={'value':False};previous=signal.getsignal(signal.SIGTERM);signal.signal(signal.SIGTERM,lambda *_:stop.update(value=True))
    root=Path(root);p=plan(root)
    try:
        if configuration:
            verify_qualified_current(root,p)
            from .learning_application_remote import drive
            drive(root,configuration=configuration,external_intent=lambda:'PAUSE' if stop['value'] else None);return
        with ExitStack() as locks:
            if p['model_engine']=='FULL_CPSAM':
                for path in (Path.home()/'.local/share/compass-czi63x/real-training-resource.lock',Path.home()/'.cache/compass-czi63x/local-adaptive-resources.lock'):
                    path.parent.mkdir(parents=True,exist_ok=True);f=locks.enter_context(path.open('a+b'))
                    try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    except BlockingIOError:atomic_json(root/'status.json',dict(state='WAIT_RESOURCE',phase='PROJECT'));return
            try:execute(root,external_intent=lambda:'PAUSED' if stop['value'] else external_intent() if external_intent else None,
                        external_progress=external_progress)
            except Boundary:pass
    except BaseException as e:
        import errno
        code=getattr(e,'code',type(e).__name__)
        if code=='APPLICATION_ALREADY_ACTIVE':
            return
        if isinstance(e,OSError) and e.errno in (errno.ENOSPC,errno.EDQUOT):
            code='EXPORT_DISK_FULL'
        if code in ('REMOTE_UNAVAILABLE','REMOTE_OUTCOME_UNKNOWN','COMMAND_RECONCILE_REQUIRED',
                    'SSH_CONNECTION_FAILED','SSH_CONNECTION_TIMEOUT'):
            state='WAIT_CONNECTION'
        elif code=='EXPORT_DISK_FULL':
            state='WAIT_RESOURCE'
        else:
            state='FAILED'
        atomic_json(root/'status.json',dict(state=state,phase='PROJECT',code=code,error=str(e)))
        raise
    finally:signal.signal(signal.SIGTERM,previous)
