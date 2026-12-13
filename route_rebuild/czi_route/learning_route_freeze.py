"""Transactional L02 publication and thin adapters to existing plan writers."""
from contextlib import contextmanager
from copy import deepcopy
import fcntl
from pathlib import Path
import shutil

from . import experiment_manager as E, experiment_state as S, learning_workflow as W
from . import learning_route as R
from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS, MODEL_SHA256, atomic_json, atomic_bytes, file_hash
from .remote_contracts import digest, read_json, require, relative
from .learning_catalog_contracts import verify_pointer


def _folder(root, op):
    R.operation_id(op)
    root=Path(root).resolve();p=root/'training-routes'/op
    require(not p.is_symlink() and p.resolve().is_relative_to(root),'LEARNING_ROUTE_PATH','Недопустимый каталог плана.')
    return p


@contextmanager
def _freeze_lock(root):
    # Do not hold the HEAD writer while copying inputs. The HEAD transaction
    # compares the original revision at the very end of preparation.
    p=Path(root)/'training-route.lock'
    require(not p.is_symlink(),'LEARNING_ROUTE_PATH','Недопустимый каталог плана.')
    with p.open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def require_fresh(root,old,progress=lambda message:None):
    current=E.read(root)
    require(current.get('_composite_commit')==old['member_commit'] and current['revision']==old['member_revision'],
            'LEARNING_PREVIEW_STALE','Реестр изменился после просмотра. Повторно откройте мастер.')
    new=R.preview(root,old['request'],value=current,op=old['operation_id'],progress=progress)
    require(new==old and new['ready'],'LEARNING_PREVIEW_STALE','TRAIN, CHECK или исходные веса изменились. Повторите предпросмотр.')
    return current



def verify_commit_metadata(root,value,p):
    # Last read under the manager HEAD transaction. Project metadata is
    # managed independently of the experiment; do not rely on HEAD alone.
    require(value['_composite_commit']==p['member_commit'] and value['revision']==p['member_revision'],
            'LEARNING_PREVIEW_STALE','Реестр изменился после просмотра. Повторно откройте мастер.')
    from . import learning_roster as roster
    snapshots=roster.capture_project_metadata(value,p['gradient_project_ids'])
    for t in p['targets']:
        ids=sorted(set(p['project_ids'])|set(p['request']['replay_projects'][t]))
        old=p['gradient_roster'][t]
        now=roster.resolve(root,value,'TRAIN',project_ids=ids,targets=[t],verify=False,project_snapshots=snapshots)
        require(now['declarations']==old['declarations']
                and (set(p['source_ids']) & {x['source_id'] for x in old['rows']}) <=
                    {x['source_id'] for x in now['rows'] if x['declared'] and not x['reasons']},
                'LEARNING_PREVIEW_STALE','TRAIN, CHECK или исходные веса изменились. Повторите предпросмотр.')
    require(R.evaluation_roster(root,value,p['request'],p['initializations'],p['project_ids'],p['training_signature'])==p['evaluation'],
            'LEARNING_PREVIEW_STALE','TRAIN, CHECK или исходные веса изменились. Повторите предпросмотр.')


def engine_check_plan(value,run_id,preview,experiment):
    ev=verify_sealed(preview['evaluation'],R.EVALUATION)
    sources=[deepcopy(value['sources'][sid]) for sid in ev['candidate_source_ids']]
    slots=[]
    for row in ev['rows']:
        if row['declared']:
            slots.append(dict(project_id=row['observation_id'],biological_unit_id=row['biological_unit_id'],
                scene_id=row['scene_id'],target=row['target'],
                source_id=row['source_id'] if row['source_id'] in ev['candidate_source_ids'] else None))
    return sealed(dict(schema=W.CHECK,experiment_id=preview['experiment_id'],run_id=run_id,sources=sources,roster=slots,
        unknown_rosters=[dict(project_id=d['observation_id'],biological_unit_id=d['biological_unit_id'],
            state='WAIT_CHECK_ROSTER',reason='Нет объявленного состава CHECK.') for d in ev['declarations'] if not d['declaration_complete']],
        targets=ev['targets'],scope=ev['scope'],expected_projects=ev['project_ids'],reference_root=str(Path(experiment).resolve()),
        arm_policy='BASE_CHILD_PLUS_SELECTED_NONBASE_PARENT',generation_id=ev['id'],CHECK_selection=False))


def verify_projection(p,plan,run,*,live=True):
    r=p['request'];recipe=r['recipe_id']
    require(Path(run).name==p['operation_id'] and plan['run_id']==p['operation_id'],
            'LEARNING_ROUTE_BINDING','План исполнителя относится к другой операции.')
    if recipe==R.MULTI:
        require(plan['schema']==W.RUN and plan['experiment_id']==p['experiment_id']
            and plan['experiment_commit']==p['member_commit'] and plan['targets']==r['targets']
            and plan['route']==r['route'] and plan['mode']==r['mode'] and plan['seed']==r['seed']
            and plan['recipe_sha256']==p['recipe_sha256'] and plan['source_hash']==p['source_hash']
            and plan['model_engine']==r['model_engine'] and plan['data_environment']==r['environment']
            and plan['base_weights']['sha256']==p['base']['weights_sha256']
            and plan['execution_location']==r['execution']['location'] and plan['maximum_seconds']==r['execution']['maximum_seconds']
            and [R.source_binding(s) for s in sorted(plan['sources'],key=lambda s:s['id'])]==p['source_bindings']
            and plan['folds']==p['fold_plan'] and plan['auto_check'] is False,
            'LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
        for t in r['targets']:
            i=plan['initializations'][t];b=p['initializations'][t];d=p['dose'][t]
            require(len(i)==1 and i[0]['model_id']==b['model_id'] and i[0]['weights']['sha256']==b['weights_sha256']
                    and i[0]['ancestry']==b['ancestry'] and plan['dose'][t]['updates_per_epoch']==d['updates_per_epoch']
                    and plan['dose'][t]['source_shares']==d['source_shares'],
                    'LEARNING_ROUTE_BINDING','Изменилась инициализация или доза принятого плана.')
        return
    if recipe==R.XY:
        from .xy_protocol import FIXED,ADAPTIVE
        require(plan['schema']=='compass.xy-run/1' and plan['targets']==r['targets']
            and plan['mode']==(FIXED if r['mode']=='FIXED_100' else ADAPTIVE) and plan['seed']==r['seed']
            and plan['recipe_sha256']==p['recipe_sha256'] and plan['profile_sha256']==p['profile_plan']['sha256']
            and plan['source_hash']==p['source_hash'] and plan['environment_kind']==r['environment']
            and plan['maximum_wall_seconds']==r['execution']['maximum_seconds']
            and plan['project_id']==p['project_ids'][0] and plan['auto_check'] is False and plan['check_input'] is None
            and plan['base_checkpoint']==(p['base']['ref'] or {}).get('path'),
            'LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
        # Old XY freezes its own canonical input manifest, with addresses
        # matching the original input, not the mutable original pathname.
        if p['legacy']['input_ref'] and live:
            frozen=read_json(plan['input_manifest'])
            catalog=p['legacy'].get('catalog_train')
            if catalog:
                require(frozen.get('project_binding')==catalog['scope'] and frozen['project_id']==plan['project_id']
                        and frozen['original_manifest_sha256']==catalog['manifest_sha256'],
                        'LEARNING_ROUTE_BINDING','Изменился замороженный TRAIN старого XY-запуска.')
            require(frozen['original_manifest_sha256']==p['legacy']['input_ref']['sha256']
                and [s['scene_key'] for s in frozen['sources']]==p['legacy']['effective_scenes']
                and file_hash(Path(plan['input_manifest']))==plan['input_sha256'],
                'LEARNING_ROUTE_BINDING','Изменился замороженный TRAIN старого XY-запуска.')
    elif recipe==R.FIXED50:
        require(plan['schema']=='czi-route.fixed-real-training/1' and plan['targets']==list(TARGETS)
                and plan['protocol_sha256']==p['recipe_sha256'] and plan['epochs']==50
                and plan['updates_per_target']==2500 and plan['sections_per_epoch']==50 and plan['seed']==r['seed']
                and plan['sources']==p['legacy']['effective_scenes']
                and plan['input_manifest_sha256']==p['legacy']['input_ref']['sha256']
                and plan['base_checkpoint_sha256']==MODEL_SHA256
                and plan['resources']['maximum_wall_seconds']==r['execution']['maximum_seconds'],
                'LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
    else:
        require(plan['schema']=='compass.adaptive-local-run/1' and plan['project_id']==p['project_ids'][0]
                and plan['seed']==r['seed'] and plan['source_hash']==p['source_hash']
                and plan['environment_kind']==r['environment'] and plan['maximum_wall_seconds']==r['execution']['maximum_seconds']
                and plan['input_sha256']==(p['legacy']['input_ref'] or {}).get('sha256')
                and plan['base_checkpoint']==(p['base']['ref'] or {}).get('path'),
                'LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
        if p['legacy']['profile_ref'] and live:
            require(file_hash(Path(plan['validation_profile']))==p['legacy']['profile_ref']['sha256']
                    and digest(read_json(plan['validation_profile']))==plan['validation_profile_sha256'],
                    'LEARNING_ROUTE_BINDING','Изменился сохранённый профиль.')
    require(plan.get('CHECK_arrays_read',0)==0,'CHECK_TRAINING_FORBIDDEN','CHECK не используется в плане обучения.')


def staged_binding(root,run,plan,p):
    """Called by the old create() before publishing the run row."""
    p=verify_sealed(p,R.PREVIEW);require_fresh(root,p)
    run=Path(run).resolve();folder=_folder(root,p['operation_id'])
    require(run.parent==folder/'engine','LEARNING_ROUTE_PATH','Недопустимый каталог плана.')
    verify_projection(p,plan,run)
    plan_path=run/('plan.json' if p['recipe_id'] in (R.MULTI,R.FIXED50) else 'launch-plan.json')
    require(read_json(plan_path)==plan,'LEARNING_ROUTE_BINDING','План исполнителя изменился.')
    plan_ref=E.capture(root,plan_path)
    ev=p['evaluation'];ev_path=folder/'evaluation-intent.json';atomic_json(ev_path,ev);eval_ref=E.capture(root,ev_path)
    check_ref=None
    if p['recipe_id']==R.MULTI:
        stored=read_json(run/'check-plan.json')
        require(stored==engine_check_plan(E.read(root),run.name,p,root),
                'LEARNING_ROUTE_BINDING','Начальная CHECK-редакция не совпала.')
        check_ref=E.capture(root,run/'check-plan.json')
    data={k:deepcopy(v) for k,v in p.items() if k not in ('id','schema','evaluation','ready','blockers')}
    final=sealed(dict(schema=R.INTENT,**data,preview_id=p['id'],evaluation_generation_ref=eval_ref,
        source_plan_ref=plan_ref,engine_check_plan_ref=check_ref,engine_plan_sha256=digest(plan),
        engine_training_signature=plan.get('training_signature'),run_id=run.name,
        run_directory=run.relative_to(Path(root).resolve()).as_posix(),dispatch_state='NOT_DISPATCHED'))
    atomic_json(folder/'intent.json',final);ref=E.capture(root,folder/'intent.json')
    return sealed(dict(schema=R.ENTRY,operation_id=run.name,experiment_id=p['experiment_id'],preview_id=p['id'],
        intent_ref=ref,evaluation_ref=eval_ref,plan_ref=plan_ref,engine_check_plan_ref=check_ref,
        intent_sha256=final['id'],training_signature=final['training_signature'],effective_engine=final['effective_engine'],
        run_directory=final['run_directory'],run_id=run.name))


def publish_binding(value,entry):
    catalog=value.setdefault('catalog',dict(schema='compass.experiment-catalog/1',imports={},locators={},model_evidence={}))
    history=catalog.setdefault('training_routes',dict(schema=R.INDEX,entries={},evaluations={}))
    require(entry['operation_id'] not in history['entries'],'LEARNING_ROUTE_DUPLICATE','План этой операции уже сохранён.')
    history['entries'][entry['operation_id']]=entry


def validate(value,collection):
    require(collection.get('schema')==R.INDEX,'CATALOG_SCHEMA','Неизвестная версия каталога.')
    for op,entry in collection['entries'].items():
        verify_sealed(entry,R.ENTRY);R.operation_id(op)
        require(entry['operation_id']==entry['run_id']==op and entry['experiment_id']==value['experiment_id']
                and entry['effective_engine'] in (R.MULTI,R.XY,R.FIXED50,R.ADAPTIVE3D)
                and entry['run_directory']==f'training-routes/{op}/engine/{op}',
                'CATALOG_REFERENCE','Нарушена адресная ссылка каталога.')
        if entry['effective_engine']==R.MULTI:
            require(op in value['runs'] and value['runs'][op]['run_id']==op,
                    'CATALOG_REFERENCE','Нарушена адресная ссылка каталога.')
        for key in ('intent_ref','plan_ref','evaluation_ref','engine_check_plan_ref'):
            ref=entry.get(key)
            if ref is not None:
                require(ref['file']=='objects/'+ref['sha256'],'CATALOG_REFERENCE','Нарушена адресная ссылка каталога.')

    for op,rows in collection.get('evaluations',{}).items():
        require(op in collection['entries'] and isinstance(rows,list),
                'CATALOG_REFERENCE','Нарушена адресная ссылка каталога.')
        previous=None;seen=set()
        for row in rows:
            verify_sealed(row,R.EVAL_REVISION)
            require(row['operation_id']==op and row['training_signature']==collection['entries'][op]['training_signature']
                    and row['previous_revision']==previous and row['id'] not in seen
                    and row['evaluation_ref']['file']=='objects/'+row['evaluation_ref']['sha256'],
                    'CATALOG_REFERENCE','Нарушена адресная ссылка каталога.')
            previous=row['id'];seen.add(previous)


def read_intent(root,operation_id,*,value=None):
    root=Path(root).resolve();value=E.read(root) if value is None else value
    entry=R.index(value)['entries'].get(operation_id)
    require(entry is not None,'LEARNING_ROUTE_NOT_SAVED','План ещё не закреплён.')
    verify_sealed(entry,R.ENTRY)
    intent=verify_sealed(read_json(E.checked(root,entry['intent_ref'])),R.INTENT)
    ev=verify_sealed(read_json(E.checked(root,entry['evaluation_ref'])),R.EVALUATION)
    plan=read_json(E.checked(root,entry['plan_ref']))
    require(intent['id']==entry['intent_sha256'] and intent['preview_id']==entry['preview_id']
            and intent['source_plan_ref']==entry['plan_ref'] and intent['evaluation_generation_ref']==entry['evaluation_ref']
            and intent['training_signature']==entry['training_signature']==ev['training_signature']
            and intent['engine_plan_sha256']==digest(plan) and intent['experiment_id']==value['experiment_id']
            and intent['run_id']==operation_id and intent['run_directory']==entry['run_directory']
            and intent['engine_check_plan_ref']==entry['engine_check_plan_ref'],
            'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
    if entry['engine_check_plan_ref']:
        check=verify_sealed(read_json(E.checked(root,entry['engine_check_plan_ref'])),W.CHECK)
        require(check['generation_id']==ev['id'] and check['run_id']==operation_id,
                'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
    run=root/relative(entry['run_directory'])
    require(run.resolve().is_relative_to(root) and not run.is_symlink(),'LEARNING_ROUTE_PATH','Недопустимый каталог плана.')
    live=run/('plan.json' if intent['recipe_id'] in (R.MULTI,R.FIXED50) else 'launch-plan.json')
    if live.is_file():
        require(not live.is_symlink() and file_hash(live)==entry['plan_ref']['sha256'],
                'LEARNING_ROUTE_BINDING','Изменился исходный план исполнителя.')
        availability='LOCAL_PLAN_VERIFIED'
    else:availability='ARCHIVED_PLAN_ONLY'
    if entry['effective_engine']==R.MULTI:
        require(value['runs'][operation_id]['plan_sha256']==digest(plan) and intent['engine_training_signature']==plan['training_signature'],
                'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
    verify_projection(intent,plan,run,live=live.is_file())
    revisions=[];latest=ev
    previous=None
    for row in R.index(value).get('evaluations',{}).get(operation_id,[]):
        verify_sealed(row,R.EVAL_REVISION)
        require(row['operation_id']==operation_id and row['previous_revision']==previous
                and row['training_signature']==intent['training_signature'],
                'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
        previous=row['id']
        next_ev=verify_sealed(read_json(E.checked(root,row['evaluation_ref'])),R.EVALUATION)
        require(next_ev['id']==row['evaluation_sha256'] and next_ev['training_signature']==intent['training_signature']
                and next_ev['experiment_id']==intent['experiment_id'] and next_ev['targets']==intent['targets'],
                'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
        revisions.append(row);latest=next_ev
    return dict(entry=entry,intent=intent,evaluation=ev,latest_evaluation=latest,
                evaluation_revisions=revisions,plan=plan,availability=availability)


def _copy_legacy_train(folder,legacy):
    from .real_training_data import input_manifest,checked_file
    from .adaptive_data import train_closure
    ref=legacy['input_ref'];source=verify_pointer(ref)
    manifest=input_manifest(source,verify_files=False);files=train_closure(manifest)
    dest=folder/'legacy-train';dest.mkdir()
    for name,desc in files.items():
        p=checked_file(source.parent,desc);output=dest/relative(name)
        output.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,output)
        require(file_hash(output)==desc['sha256'],'LEARNING_ROUTE_LEGACY_INPUT','Изменён исходный TRAIN старого рецепта.')
    final=dest/'input.json';atomic_bytes(final,source.read_bytes())
    require(file_hash(final)==ref['sha256'],'LEARNING_ROUTE_LEGACY_INPUT','Изменён исходный TRAIN старого рецепта.')
    return final


def freeze_catalog_train(root,p,snapshot,destination):
    """Use only the TRAIN blobs already bound to this exact verified intent."""
    from .xy_data import _freeze_selected
    p=verify_sealed(p,R.PREVIEW)
    value=E.read(root)
    pid=p['project_ids'][0]
    rows=[value['sources'][sid] for sid in p['source_ids']]
    catalog=R._catalog_xy_input(root,value,snapshot,pid,rows,p['targets'],p['request']['legacy_input'])
    require(catalog and catalog.binding==p['legacy']['catalog_train'] and p['member_commit']==value['_composite_commit']
            and p['legacy']['input_ref']['sha256']==catalog.binding['manifest_sha256'],
            'LEARNING_PREVIEW_STALE','TRAIN, CHECK или исходные веса изменились. Повторите предпросмотр.')
    return _freeze_selected(catalog.manifest,catalog.sources,catalog.binding['manifest_sha256'],
                            destination,pid,p['targets'],'TRAIN',catalog.binding['scope'],
                            lambda ref:E.checked(root,catalog.objects[ref['sha256']]))


def _create_legacy(root,folder,p,value):
    r=p['request'];legacy=p['legacy'];syn=r['environment']=='SYNTHETIC';op=p['operation_id']
    target_dir=folder/'engine';project=value['projects'][p['project_ids'][0]]['directory']
    base=p['base']['ref']['path'] if p['base']['ref'] else None
    if r['recipe_id']==R.XY:
        from .xy_local import create
        from .xy_protocol import FIXED,ADAPTIVE
        context=E.project_context(project) if not syn else None
        run=create(target_dir,p['project_ids'][0],FIXED if r['mode']=='FIXED_100' else ADAPTIVE,r['targets'],
            input_path=legacy['input_ref']['path'] if not syn else None,base=base,synthetic=syn,seed=r['seed'],
            auto_check=False,wall_seconds=r['execution']['maximum_seconds'],
            project_snapshot=context['snapshot'] if context else None,run_id=op,route_bound=True,
            catalog_train=(root,p) if legacy.get('catalog_train') else None)
        plan=read_json(run/'launch-plan.json')
    elif r['recipe_id']==R.ADAPTIVE3D:
        from .adaptive_local import create
        inputs=_copy_legacy_train(folder,legacy) if not syn else None
        profile=None
        if not syn:
            ref=legacy['profile_ref'];old=verify_pointer(ref);profile=folder/'legacy-profile.json'
            atomic_bytes(profile,old.read_bytes());require(file_hash(profile)==ref['sha256'],'LEARNING_ROUTE_PROFILE','Изменился сохранённый профиль.')
        run=create(project,inputs,base,profile,synthetic=syn,seed=r['seed'],
                   wall_seconds=r['execution']['maximum_seconds'],run_directory=target_dir,run_id=op,route_bound=True)
        plan=read_json(run/'launch-plan.json')
    else:
        from .real_training import create_run
        inputs=_copy_legacy_train(folder,legacy)
        run=create_run(project,inputs,base,seed=r['seed'],run_directory=target_dir,run_id=op,route_bound=True)
        plan=read_json(run/'plan.json')
    control=read_json(run/'control.json');control['intent']='PAUSE';atomic_json(run/'control.json',control)
    state_path=run/('run.json' if r['recipe_id']==R.FIXED50 else 'status.json')
    status=read_json(state_path);status['state']='FROZEN';atomic_json(state_path,status)
    entry=staged_binding(root,run,plan,p)
    def publish(v):
        verify_commit_metadata(root,v,p)
        publish_binding(v,entry)
    E.update(root,publish,expected_revision=p['member_revision'])
    return run


def freeze(root,preview_,*,progress=lambda message:None):
    """Idempotent reservation and freeze, with no model launch."""
    p=verify_sealed(deepcopy(preview_),R.PREVIEW);root=Path(root).resolve();op=R.operation_id(p['operation_id'])
    require(p['ready'] and not p['blockers'] and p['training_signature'],'LEARNING_ROUTE_NOT_READY','Устраните причины блокировки перед закреплением.')
    S.writable(S.read(root),root)
    with _freeze_lock(root):
        value=E.read(root)
        require(value['experiment_id']==p['experiment_id'],'LEARNING_ROUTE_BINDING','План исполнителя относится к другой операции.')
        previous=R.index(value)['entries'].get(op)
        if previous:
            require(previous['preview_id']==p['id'],'LEARNING_ROUTE_DUPLICATE','План этой операции уже сохранён.')
            return read_intent(root,op,value=value)
        S.writable(S.read(root),root)
        value=require_fresh(root,p,progress)
        progress('TRAIN · SHA-256')
        folder=_folder(root,op)
        require(not folder.exists(),'LEARNING_ROUTE_PREPARATION_INTERRUPTED','Незавершённая подготовка сохранена отдельно; создайте новый предпросмотр.')
        folder.mkdir(parents=True)
        r=p['request']
        try:
            if r['recipe_id']==R.MULTI:
                from .learning_run import create
                create(root,folder/'engine',p['source_ids'],r['targets'],initializations={t:[r['parents'][t]] for t in r['targets']},
                    base=p['base']['ref']['path'] if p['base']['ref'] else None,route=r['route'],mode=r['mode'],
                    model_engine=r['model_engine'],seed=r['seed'],maximum_seconds=r['execution']['maximum_seconds'],
                    auto_check=False,execution_location=r['execution']['location'],workflow_version=2,
                    check_scope=W.SCOPES[3],check_projects=p['evaluation']['project_ids'],check_ids=p['evaluation']['candidate_source_ids'],
                    application_projects=r['application_projects'],expected_commit=p['member_commit'],route_intent=p)
            else:_create_legacy(root,folder,p,value)
        except Exception:
            # The durable HEAD, rather than the caller's exception, decides
            # whether the reservation became visible.
            current=E.read(root)
            entry=R.index(current)['entries'].get(op)
            if entry and entry['preview_id']==p['id']:
                return read_intent(root,op,value=current)
            raise
        return read_intent(root,op)


def revise_evaluation(root,operation_id,*,expected_revision=None):
    """Freeze new CHECK metadata for the SAME weights/intent; never change the engine plan."""
    root=Path(root).resolve();S.writable(S.read(root),root)
    with _freeze_lock(root):
        value=E.read(root)
        require(expected_revision is None or value['revision']==expected_revision,
                'LEARNING_PREVIEW_STALE','Реестр изменился после просмотра. Повторно откройте мастер.')
        old=read_intent(root,operation_id,value=value);intent=old['intent']
        r=intent['request']
        new=R.evaluation_roster(root,value,r,intent['initializations'],
                     intent['project_ids'],intent['training_signature'])
        if new==old['latest_evaluation']:return old
        folder=_folder(root,operation_id)/'evaluations';folder.mkdir(parents=True,exist_ok=True)
        path=folder/(new['id']+'.json')
        if path.is_file():require(read_json(path)==new,'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
        else:atomic_json(path,new)
        ref=E.capture(root,path)
        previous=old['evaluation_revisions'][-1]['id'] if old['evaluation_revisions'] else None
        revision=sealed(dict(schema=R.EVAL_REVISION,operation_id=operation_id,training_signature=intent['training_signature'],
                    previous_revision=previous,evaluation_ref=ref,evaluation_sha256=new['id'],
                    member_commit=value['_composite_commit'],CHECK_arrays_read=0))
        def publish(v):
            index=v['catalog']['training_routes']
            rows=index.setdefault('evaluations',{}).setdefault(operation_id,[])
            require((rows[-1]['id'] if rows else None)==previous,'LEARNING_PREVIEW_STALE','Реестр изменился после просмотра. Повторно откройте мастер.')
            rows.append(revision)
        E.update(root,publish,expected_revision=value['revision'])
        return read_intent(root,operation_id)


def freeze_wizard(root,preview,progress=lambda message:None):
    """Run the same transaction outside Qt. Only the durable entry is success.

    Do not give a writer the read-only client's timeout or terminate it while
    it is committing. A lost acknowledgement is reconciled without a retry.
    """
    import json,os,subprocess,sys
    from .remote_contracts import canonical
    root=Path(root).resolve()
    preview=verify_sealed(preview,R.PREVIEW)
    op=R.operation_id(preview['operation_id'])
    payload=canonical(dict(root=str(root),preview=preview))
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),
             PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1')
    failure={}
    with subprocess.Popen([sys.executable,'-B','-m','czi_route.learning_route_freeze'],
                          env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as writer:
        try:
            writer.stdin.write(payload)
            writer.stdin.close()
            for line in writer.stdout:
                event=json.loads(line)
                if 'progress' in event:progress(event['progress'])
                elif 'error' in event:failure=event
        except (BrokenPipeError,ValueError):
            # The worker may already have published. Always read HEAD below.
            pass
    value=E.read(root)
    entry=R.index(value)['entries'].get(op)
    if entry is None:
        require(False,failure.get('code','LEARNING_ROUTE_NOT_SAVED'),
                failure.get('error','План ещё не закреплён.'))
    require(entry['preview_id']==preview['id'] and value['experiment_id']==preview['experiment_id'],
            'LEARNING_ROUTE_DUPLICATE','План этой операции уже сохранён.')
    return read_intent(root,op,value=value),value


def _writer():
    import json,sys
    def emit(**message):
        print(json.dumps(message),flush=True)
    try:
        job=json.load(sys.stdin.buffer)
        freeze(job['root'],job['preview'],progress=lambda message:emit(progress=message))
    except Exception as error:
        emit(code=getattr(error,'code','LEARNING_ROUTE_NOT_SAVED'),error=str(error))
        return 1
    return 0


if __name__=='__main__':
    raise SystemExit(_writer())
