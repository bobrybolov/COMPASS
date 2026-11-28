"""M07a. Exact per-field planning, explicit execution authority and durable queue."""
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import math
from pathlib import Path
import shutil
import sqlite3
import time

from . import experiment_comparison as E, experiment_p10 as P10, experiment_state as State
from . import learning_application as A, learning_channel_catalog as C
from .analysis_contracts import check_binding, file_binding, identity, inside, read, sealed, verify_sealed
from .core import RouteError, TARGETS
from .experiment_onboarding_contracts import (
    POLICY, QUEUE, DEFAULT_RESOURCES, LOCAL_APPLICATION, configuration, execution, resource_limits, addresses,
)
from .learning_channel_domain import project_input
from .remote_contracts import RemoteError, require
from .xy_volume_acceptance import durable_json

WAIT_INPUTS = (OSError, RouteError, RemoteError, sqlite3.Error)
COMPLETE = ('COMPLETE', 'PARTIAL')
CHECK_DONE = ('LOCAL_CHECK_VERIFIED','CANCELLED','FAILED')
AUTH = 'authority.json'
LEDGER = 'queue.json'


def folder(root):
    root=Path(root).resolve()
    work=root/'onboarding'
    require(not work.is_symlink(),'ONBOARDING_PATH','Каталог очереди должен находиться внутри эксперимента.')
    return work


def context(root, *, writing=False):
    state=State.read(root)
    if writing:
        State.writable(state,root)
    manager=E.M.read(root)
    require(manager.get('_composite_commit')==state['id'],'ONBOARDING_INPUT_STALE','Изменилась редакция эксперимента.')
    return state,manager,state['comparison']


@contextmanager
def lock(root,name):
    base=folder(root)
    base.mkdir(parents=True,exist_ok=True)
    path=base/(name+'.lock')
    require(not path.is_symlink(),'ONBOARDING_PATH','Недопустимый файл writer очереди.')
    with path.open('a+b') as handle:
        try:
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RouteError('ONBOARDING_BUSY','Очередь уже обслуживается.') from error
        yield base


def _get(path,default):
    return read(path) if path.is_file() else default


def authority(root):
    base=folder(root)
    head=_get(base/AUTH,None)
    if not head:
        return None
    from .remote_contracts import sha256
    sha256(head['id'])
    value=verify_sealed(read(base/'policies'/(head['id']+'.json')),POLICY)
    require(head==dict(id=value['id']) and value['intent'] in ('RUN','PAUSE','CANCEL'),
            'ONBOARDING_AUTHORITY','Повреждена редакция разрешения.')
    execution(value['execution'])
    return value


def save_authority(root, *, configuration_path=None, seconds=None, intent='RUN', resources=None,
                   environments=None, project_ids=None, question_ids=None, expected=None):
    """One owner decision, versioned. Resume carries the original budget."""
    require(intent in ('RUN','PAUSE','CANCEL'),'ONBOARDING_INTENT','Неизвестное действие.')
    with lock(root,'authority') as base:
        state,manager,_=context(root,writing=True)
        old=authority(root)
        require((old or {}).get('id')==expected,'ONBOARDING_AUTHORITY_STALE','Разрешение уже изменилось. Обновите очередь.')
        now=time.time()
        if configuration_path is not None:
            require(not old or old['intent']=='CANCEL','ONBOARDING_AUTHORITY_ACTIVE',
                    'Сначала завершите текущую политику и подтвердите новый профиль.')
            if old:
                pending=_read_ledger(root,manager,old['execution']['policy_id'])
                reconcile_runs(root,manager,pending)
                require(settled(pending,old),'ONBOARDING_CANCEL_PENDING',
                        'Сначала подтвердите состояние прежних серверных заданий.')
            ref,endpoint=configuration(configuration_path)
            selected=sorted(set(environments or ()))
            require(selected and set(selected)<={'SYNTHETIC','REAL'},'ONBOARDING_ENVIRONMENT','Выберите среду исполнения.')
            require(read(ref['path'])['mode']!='LOOPBACK_TEST' or selected==['SYNTHETIC'],
                    'ONBOARDING_ENVIRONMENT','Тестовый профиль допускает только синтетические данные.')
            require(type(seconds) is int and 60<=seconds<=604800,'ONBOARDING_BUDGET','Укажите время от минуты до семи суток.')
            ids=sorted(set(project_ids or ()))
            require(set(ids)<=set(manager['projects']),'ONBOARDING_PROJECT','В разрешении указан чужой участник.')
            from .experiment_question import SNAPSHOT
            questions=sorted(set(question_ids or ()))
            snapshots=state['comparison'].get('snapshots',{})
            for question in questions:
                require(question in snapshots,'ONBOARDING_QUESTION','Выберите сохранённый вопрос этого эксперимента.')
                value=E.load(root,snapshots[question],SNAPSHOT)
                require(value['environment'] in selected,'ONBOARDING_QUESTION','Вопрос принадлежит другой среде.')
            stable=dict(experiment_id=manager['experiment_id'],authority_id=state['authority_id'],
                        authority_epoch=state['authority_epoch'],endpoint=endpoint,
                        environments=selected,projects=ids,questions=questions,started_at=now)
            policy_id=identity(stable)
            run=execution(dict(policy_id=policy_id,endpoint=endpoint,deadline=now+seconds,
                               resources=resource_limits(dict(resources or DEFAULT_RESOURCES))))
            fields=dict(stable,configuration=ref,execution=run,extensions=[])
        else:
            require(old and old['intent']!='CANCEL','ONBOARDING_AUTHORITY','Сначала сохраните разрешение и профиль.')
            fields={k:deepcopy(v) for k,v in old.items() if k not in ('id','schema','parent','intent','updated_at')}
            if seconds is not None:
                require(intent=='RUN' and type(seconds) is int and 60<=seconds<=604800,
                        'ONBOARDING_BUDGET','Для продления задайте от минуты до семи суток.')
                previous=old['execution']['deadline']
                deadline=max(previous,now)+seconds
                require(deadline-now<=604800,'ONBOARDING_BUDGET','Будущий лимит превышает семь суток.')
                fields['execution']['deadline']=deadline
                fields['extensions'].append(dict(previous=previous,deadline=deadline,at=now))
            if intent=='RUN':
                require(fields['execution']['deadline']>now,'ONBOARDING_BUDGET_EXPIRED',
                        'Лимит исчерпан. Укажите явное продление.')
        value=sealed(dict(schema=POLICY,parent=(old or {}).get('id'),intent=intent,updated_at=now,**fields))
        durable_json(base/'policies'/(value['id']+'.json'),value)
        durable_json(base/AUTH,dict(id=value['id']))
        return value


def admits(value, member):
    return bool(value and member['environment'] in value['environments']
                and (not value['projects'] or member['project_id'] in value['projects']))


def checked_authority(root,value,state,manager):
    require(value['experiment_id']==manager['experiment_id'] and value['authority_id']==state['authority_id']
            and value['authority_epoch']==state['authority_epoch'],
            'ONBOARDING_AUTHORITY_CHANGED','Право записи изменилось. Требуется новая политика.')
    ref,endpoint=configuration(check_binding(value['configuration']))
    require(value['configuration']==ref and value['execution']['endpoint']==endpoint,
            'ONBOARDING_CONNECTION_CHANGED','Изменился закреплённый профиль сервера.')
    return ref['path']


def queue(root):
    value=_get(folder(root)/LEDGER,None)
    return verify_sealed(value,QUEUE) if value else None


def _records(member):
    if member['environment']=='SYNTHETIC':
        return None
    snap,_=E.M.project_snapshot(member['directory'])
    require(snap['project_id']==member['project_id'],'ONBOARDING_PROJECT','Каталог открыт для другого UUID.')
    return {(r['kind'],r['id']):r['value'] for r in snap['records']}


def _raw(root,state,pid):
    from . import experiment_raw_inventory as I
    from . import experiment_fluorometry_protocol as P, experiment_fluorometry_registry as F
    latest=max((r for r in state.get(I.SLOT,{}).values() if pid in r['projects']),
               key=lambda r:r['revision'],default=None)
    if latest is None:
        return {}
    inv=I.load(root,latest)
    profiles=[F.load(root,ref) for ref in state.get(F.SLOT,{}).values() if ref['schema'] in (P.DIRECT,P.BRIDGE)]
    rows={}
    for r in inv['rows']:
        if r['project_id']!=pid:
            continue
        modes=[p['id'] for p in profiles if p['target']==r['target'] and p['environment']==r['environment']
               and (p['schema']==P.DIRECT and any(P.matches(r,s) for s in p['scopes'])
                    or p['schema']==P.BRIDGE and p['state']=='VALIDATED'
                    and any(P.matches(r,s) for s in p['plan']['scopes']))]
        rows[r['scene_id'],r['target']]=dict(inventory_id=inv['id'],passport_id=r['id'],
             source_sha256=r['source_sha256'],profiles=sorted(modes),domain=r.get('configuration_key'))
    return rows


def _reason(error):
    fallback='PROJECT_DATABASE_READ_FAILED' if isinstance(error,sqlite3.Error) else type(error).__name__
    return getattr(error,'code',fallback),str(error)


def _put_groups(root,manager,project,fields,records):
    pid=project['project_id']
    classes=defaultdict(list)
    for row in fields:
        if not row['scene_id'] or row['reasons']:
            continue
        target=row['target']
        try:
            data=project_input(root,manager,pid,target,scenes=(row['scene_id'],),records=records)
            item=data['rows'][0]
            row['input']=item
            classes[target,identity((data['preparation'],item['domain']))].append((row,data))
        except WAIT_INPUTS as error:
            row['reason'],row['message']=_reason(error)
    checks={}
    for (target,_),entries in classes.items():
        sample=entries[0][1]
        items=[d['rows'][0] for _,d in entries]
        group=dict(sample,rows=items)
        scenes=tuple(r['scene_id'] for r in items)
        proposal=C.selection(root,manager,pid,target,scenes=scenes,checked_input=group,check_local=False)
        if proposal['state']=='TECHNICAL_READY':
            release=proposal['release']
            rid=release['id']
            if rid not in checks:
                try:
                    checks[rid]=C._local_check(root,manager,release,group)
                except WAIT_INPUTS as error:
                    checks[rid]=dict(state='WAIT_CHECK_EVIDENCE',rows=[],reason=_reason(error)[1])
            for row,_ in entries:
                pred,unit=addresses(manager['experiment_id'],pid,target,row['input'],sample['preparation'],release,project['environment'])
                row.update(reason=None,message=None,release_id=rid,prediction_key=pred,unit_key=unit,
                           check=checks[rid]['state'],check_rows=checks[rid].get('rows',[]),
                           check_receipt=checks[rid].get('receipt_id'),
                           weights_sha256=release['weights']['sha256'],
                           inference_sha256=identity(release['inference']),
                           assembly_sha256=identity((release['assembly'] or {}).get('profiles',{}).get(target)),
                           check_reason=checks[rid].get('reason'),
                           method=((release['assembly'] or {}).get('profiles',{}).get(target) or {}).get('method','NATIVE_3D'))
        else:
            for row,_ in entries:
                row.update(reason=proposal['state'],message=proposal['reason'])


def project_plan(root, manager, state, member):
    pid=member['project_id']
    try:
        records=_records(member)
        roster=A.scope_roster(manager,[pid],TARGETS,project_records={pid:records})
    except WAIT_INPUTS as error:
        reason,message=_reason(error)
        roster=[dict(project_id=pid,scene_id=None,target=t,reasons=[reason],message=message) for t in TARGETS]
        records=None
    try:
        raw=_raw(root,state,pid)
    except WAIT_INPUTS:
        raw={}
    guard=P10.active(root,manager,state,member['environment'])
    for row in roster:
        p=raw.get((row['scene_id'],row['target']))
        row.update(reason=next(iter(row['reasons']),None),release_id=None,prediction_key=None,unit_key=None,
                   check='WAIT_CHANNEL_RELEASE',check_rows=[],method=None,raw=p,
                   raw_state='PASSPORT_AVAILABLE' if p else 'WAIT_RAW_PASSPORT')
    _put_groups(root,manager,member,roster,records)
    for row in roster:
        native=(row.get('input') or {}).get('source_sha256')
        if row['raw'] and (not native or native!=row['raw']['source_sha256']):
            row.update(raw=None,raw_state='WAIT_CURRENT_RAW_PASSPORT')
    expected=[(r['scene_id'],r['target']) for r in roster]
    pins=[dict(scene_id=r['scene_id'],target=r['target'],unit_key=r['unit_key'],reason=r['reason']) for r in roster]
    return dict(project_id=pid,biological_unit_id=member['biological_unit_id'],environment=member['environment'],
                title=member['title'],guard_id=guard['id'] if guard else None,roster=roster,
                segmentation_id=identity(pins),expected_units=len(expected),ready_units=sum(r['unit_key'] is not None for r in roster))


def preview(root,project_id=None):
    _,manager,state=context(root)
    return [project_plan(root,manager,state,p) for pid,p in sorted(manager['projects'].items())
            if not p['archived'] and (project_id is None or pid==project_id)]


def planned_batches(plan, units, *, addressed=None):
    groups=defaultdict(list)
    for row in plan['roster']:
        key=row['unit_key']
        if not key or key in units:
            continue
        if addressed is not None:
            slot=(plan['project_id'],row['scene_id'],row['target'],row['prediction_key'],key)
            if slot not in addressed or row['check']!='LOCAL_CHECK_PASSED':
                continue
        groups[row['target'],row['release_id']].append(row)
    return list(groups.values())


def _return_offer(location,info):
    from .learning_application_analysis import SCHEMA
    index=read(inside(location,'ANALYSIS_OFFERS.json'))
    ref=index.get('projects',{}).get(info['project_id'])
    address=info['application_sha256']
    require(index.get('schema')==SCHEMA and index.get('application_sha256')==address and ref,
            'APPLICATION_RETURN_BINDING','Опись относится к другому запуску или проекту.')
    path=inside(location,ref['file'])
    offer_ref=file_binding(path)
    require(offer_ref['sha256']==ref['sha256'],'APPLICATION_RETURN_CHANGED','Изменилась контрольная сумма описи возврата.')
    offer=verify_sealed(read(path),SCHEMA)
    require(path==location.resolve()/'analysis-offers'/info['project_id']/(offer['id']+'.json')
            and file_binding(path)==offer_ref,
            'APPLICATION_RETURN_CHANGED','Опись возврата менялась во время чтения.')
    p=A.plan(location)
    require(offer['application_sha256']==identity(p)==address and offer['application_id']==p['application_id']
            and offer['project_id']==info['project_id'] and p['project_ids']==[info['project_id']]
            and p['targets']==[info['target']] and offer['branch']==p['branch']
            and offer['common_set_id']==p['common_set_id'],
            'APPLICATION_RETURN_BINDING','Опись не соответствует закреплённому проекту, каналу или поколению.')
    fields=('project_id','scene_id','target','source_id')
    rows=offer['rows']
    require([tuple(r[k] for k in fields) for r in rows]==[tuple(r[k] for k in fields) for r in p['roster']]
            and {r['scene_id'] for r in rows if r['source_id']}==set(info['slots']),
            'APPLICATION_RETURN_BINDING','Изменился состав ожидаемых полей.')
    return p,rows,offer_ref


def _returned_unit(location,p,row):
    from .learning_application_return import read_unit,validate_plan_unit,_validate_local
    require(row.get('unit_file')==f'units/{row["key"]}/result.json',
            'APPLICATION_RETURN_BINDING','Путь результата не совпадает с адресом поля.')
    path=inside(location,row['unit_file'])
    binding=file_binding(path)
    require(binding['sha256']==row['unit_sha256'],'APPLICATION_RETURN_CHANGED','Изменилась контрольная сумма результата.')
    result=read_unit(path)
    validate_plan_unit(p,result,path)
    if A.is_local_dataset(p):
        _validate_local(location,p,result)
    require(result['binding']['unit_key']==row['key'] and result['source']['id']==row['source_id']
            and result['phase']=='FINAL' and result['state']=='COMPLETE',
            'APPLICATION_RETURN_BINDING','Получен результат другого поля или этапа.')
    closure=[binding,*[dict(f,path=str(path.parent/name)) for name,f in result['files'].items()],
             file_binding(path.parent/'commit.json')]
    return binding,result['object_count_core'],closure


def _return_issue(error):
    code,reason=_reason(error)
    if isinstance(error,FileNotFoundError) or isinstance(error.__cause__,FileNotFoundError) or code=='APPLICATION_RETURN_CLOSURE':
        code='APPLICATION_RETURN_INCOMPLETE'
    elif code in ('ANALYSIS_IDENTITY','ANALYSIS_FILE','ANALYSIS_SOURCE_CHANGED'):
        code='APPLICATION_RETURN_CHANGED'
    elif code in ('ANALYSIS_PATH','APPLICATION_RETURN_PATH'):
        code='APPLICATION_RETURN_BINDING'
    return [code,reason]


def retained(value,runs,*,verify_existing=True):
    """Accept each closed result as it arrives, pinned to the same immutable offer."""
    for info in runs.values():
        location=Path(info['path'])
        if not location.is_dir():
            continue
        status=_get(location/'status.json',{})
        info['state']=status.get('state','WAIT_START')
        info['progress']=_get(location/'application-progress.json',{})
        d05=_get(location/'remote-application-state.json',{})
        info['remote_jobs']=[dict(id=j['id'],state=j.get('server_state'),target=j.get('target'),operation=j['operation'])
                             for j in d05.get('jobs',{}).values()]
        info['transfer']=_transfer(location)
        info['status_error']=status.get('error')
        info['status_code']=status.get('code')
        for slot in info['slots'].values() if verify_existing else ():
            key=slot['unit_key']
            unit=value.get(key)
            if not unit or unit['run']!=info['id']:
                continue
            try:
                for evidence in unit.get('closure',(unit['offer'],unit['result'])):
                    check_binding(evidence)
            except WAIT_INPUTS as error:
                info['failures'][unit['scene_id']]=_return_issue(error)
                del value[key]
                info['resolved']=False
        if (info['resolved'] and 'counts' in info) or not (location/'ANALYSIS_OFFERS.json').is_file():
            continue
        try:
            p,rows,offer_ref=_return_offer(location,info)
        except WAIT_INPUTS as error:
            info['return_error']=' · '.join(_return_issue(error))
            continue
        info.pop('return_error',None)
        info['counts']={k:sum(r.get(k) is True for r in rows) for k in ('computational_complete','transfer_complete')}
        unresolved=False
        for row in rows:
            scene=row['scene_id']
            match=info['slots'].get(scene)
            if not match:
                continue  # A blocked roster row has no submitted work.
            key=match['unit_key']
            if row.get('analysis_inputs_complete'):
                if key in value:
                    continue  # Preserve the first verified immutable offer for this exact input.
                try:
                    result,counts,closure=_returned_unit(location,p,row)
                except WAIT_INPUTS as error:
                    info['failures'][scene]=_return_issue(error)
                    unresolved=True
                    continue
                info['failures'].pop(scene,None)
                value[key]=dict(project_id=info['project_id'],scene_id=scene,target=row['target'],run=info['id'],
                    offer=offer_ref,result=result,closure=[offer_ref,*closure],counts=counts,prediction_key=match['prediction_key'])
            elif row['state'] in ('FAILED','PARTIAL_ASSEMBLY'):
                info['failures'][scene]=row.get('reasons') or ['APPLICATION_RETURN_INCOMPLETE']
            elif info['state']=='COMPLETE':
                info['failures'][scene]=['APPLICATION_RETURN_INCOMPLETE']
                unresolved=True
        info['resolved']=info['state'] in (*COMPLETE,'CANCELLED') and not unresolved


def settled(ledger,auth):
    ident=auth['execution']['policy_id']
    return (all(r['state'] in (*COMPLETE,'CANCELLED') for r in ledger['runs'].values() if r['policy_id']==ident)
            and all(r['state'] in (*CHECK_DONE,'SUCCEEDED') for r in
                    ledger['checks'].values() if r['policy_id']==ident))


def _transfer(location):
    m=_get(location/'remote-resources.json',{})
    return dict(bytes=m.get('pending_bytes'),state=m.get('backpressure'),transferred=m.get('received_bytes'),
                speed=m.get('receive_bytes_per_sec'),eta=m.get('receive_eta_seconds'),remaining=m.get('unreceived_units'),
                compute_eta=m.get('compute_eta_seconds'),computed=m.get('computed_units'))


def _read_ledger(root,manager,policy_id):
    current=queue(root)
    require(not current or current['experiment_id']==manager['experiment_id'],
            'ONBOARDING_QUEUE_SCOPE','Очередь относится к другому эксперименту.')
    return dict(experiment_id=manager['experiment_id'],policy_id=policy_id,
                runs=deepcopy(current['runs']) if current else {}, units=deepcopy(current['units']) if current else {},
                projects=deepcopy(current['projects']) if current else {},
                checks=deepcopy(current.get('checks',{})) if current else {},
                questions=deepcopy(current.get('questions',{})) if current else {},
                imported=deepcopy(current.get('imported',[])) if current else [])


def _save(root,value):
    copy={k:v for k,v in value.items() if k not in ('id','schema')}
    row=sealed(dict(schema=QUEUE,**copy))
    target=folder(root)/LEDGER
    if _get(target,{}).get('id')!=row['id']:
        durable_json(target,row)
    return row


def reconcile_runs(root,manager,ledger,*,include_local=False):
    """The application registry can lead the queue file if local ACK was lost."""
    for ident,registered in manager['runs'].items():
        context=registered.get('onboarding_context')
        if not context or ident in ledger['runs'] or not include_local and context['endpoint']==LOCAL_APPLICATION:
            continue
        location=Path(registered['path']).resolve()
        require(location.is_relative_to(folder(root)/'applications'),
                'ONBOARDING_PATH','Адрес зарегистрированной операции находится вне её очереди.')
        value=A.plan(location)
        require(identity(value)==registered['plan_sha256'],'ONBOARDING_APPLICATION','Сохранённый план изменён.')
        require(len(value['targets'])==1 and len(value['project_ids'])==1,'ONBOARDING_APPLICATION','Ожидается одна поканальная операция.')
        target=value['targets'][0];pid=value['project_ids'][0]
        packet=value['catalog_channels'][target]
        inp=packet['assignment']['input'];release=packet['release']
        slots={}
        for row in inp['rows']:
            prediction,unit=addresses(value['experiment_id'],pid,target,row,inp['preparation'],release,value['data_environment'])
            slots[row['scene_id']]=dict(prediction_key=prediction,unit_key=unit)
        ledger['runs'][ident]=dict(id=ident,project_id=pid,target=target,release_id=release['id'],path=str(location),
            application_sha256=identity(value),policy_id=value['onboarding']['policy_id'],slots=slots,
            location=value['execution_location'],
            state='PENDING',resolved=False,failures={},remote_jobs=[],progress={},transfer={})


def import_accepted(manager,ledger,*,allow_partial=False):
    """Reuse an existing exact catalog release only after the original D05 gate."""
    from .learning_application_return import RECEIPT
    from .learning_application_analysis import SCHEMA
    from .core import file_hash
    imported=set(ledger['imported'])
    for ident,r in manager['runs'].items():
        if not r.get('path'):
            continue
        location=Path(r['path'])
        ack_path=location/'RETURN_ACK.json'
        if ident in imported or r.get('onboarding_context') or not (
                location/'application-plan.json').is_file() or not (allow_partial or ack_path.is_file()):
            continue
        p=A.plan(location)
        if p['branch']!='CATALOG_CHANNELS' or len(p['project_ids'])!=1:
            imported.add(ident)
            continue
        addr=identity(p)
        require(r['plan_sha256']==addr,'ONBOARDING_RETURN_CHANGED','Изменён зарегистрированный план D05.')
        if ack_path.is_file():
            receipt=verify_sealed(read(location/'RETURN_VERIFIED.json'),RECEIPT)
            ack=read(ack_path)
            require(receipt['application_sha256']==ack['application_sha256']==addr
                    and receipt['verification_complete'] and file_hash(location/'RETURN_VERIFIED.json')==ack['receipt_sha256'],
                    'ONBOARDING_RETURN_CHANGED','Нет исходной квитанции D05 о принятии.')
        pid=p['project_ids'][0]
        ref=read(location/'ANALYSIS_OFFERS.json')['projects'][pid]
        offer=file_binding(inside(location,ref['file']))
        value=verify_sealed(read(check_binding(offer)),SCHEMA)
        keys=('project_id','scene_id','target','source_id')
        require(offer['sha256']==ref['sha256'] and value['application_sha256']==addr
                and value['project_id']==pid and value['application_id']==p['application_id']
                and [tuple(x[k] for k in keys) for x in value['rows']]==[tuple(x[k] for k in keys) for x in p['roster']],
                'ONBOARDING_RETURN_CHANGED','Изменилась готовая опись D05.')
        for row in value['rows']:
            if not row.get('analysis_inputs_complete'):
                continue
            target=row['target'];packet=p['catalog_channels'][target]
            inp=packet['assignment']['input'];release=packet['release']
            source=next(o for o in inp['rows'] if o['scene_id']==row['scene_id'])
            prediction,key=addresses(p['experiment_id'],pid,target,source,inp['preparation'],release,p['data_environment'])
            if key in ledger['units']:
                continue
            try:
                unit,count,closure=_returned_unit(location,p,row)
            except WAIT_INPUTS as error:
                if not allow_partial:
                    raise
                reason,message=_return_issue(error)
                ledger['issues'].append(dict(run=ident,reason=reason,message=message))
                continue
            ledger['units'][key]=dict(project_id=pid,scene_id=row['scene_id'],target=target,run=ident,
                result=unit,offer=offer,closure=[offer,*closure],counts=count,prediction_key=prediction)
        imported.add(ident)
    ledger['imported']=sorted(imported)


def _create(root, plan, batch, auth, ledger, *, boundary=lambda:None):
    from .learning_application import preview as app_preview
    boundary()
    manager=E.M.read(root)
    target=batch[0]['target']
    scenes=tuple(r['scene_id'] for r in batch)
    assigned,_=C.assign(root,plan['project_id'],[target],expected_revision=manager['revision'],scene_scopes={target:scenes})
    require(assigned and assigned[target]['release_id']==batch[0]['release_id'],'ONBOARDING_INPUT_STALE',
            'Выпуск или входы изменились перед отправкой.')
    ready={r['scene_id']:r for r in assigned[target]['input']['rows']}
    require(all(r['input']==ready.get(r['scene_id']) for r in batch),'ONBOARDING_INPUT_STALE','W или Z изменились перед отправкой.')
    config=auth['execution']
    remaining=config['deadline']-time.time()
    local=config['endpoint']==LOCAL_APPLICATION
    require(remaining>0 if local else remaining>=60,'ONBOARDING_BUDGET_EXPIRED','Недостаточно времени для нового задания.')
    p=plan['project_id']
    args=dict(branch='CATALOG_CHANNELS',assignment_keys=[assigned[target]['key']])
    shown=app_preview(root,[p],{},**args)
    if local:
        receipt=shown['catalog_channels'][target]['check'].get('receipt_id')
        require(receipt and all(r['check_receipt']==receipt for r in batch),
                'APPLICATION_WAIT_CHECK','Редакция допуска CHECK изменилась. Обновите план.')
    location=A.create(root,folder(root)/'applications',[p],{},**args,
                      expected_commit=shown['expected_commit'],expected_catalog_preview=shown['catalog_preview_sha256'],
                      execution_location='LOCAL' if local else 'REMOTE',
                      maximum_seconds=max(60,min(int(math.ceil(remaining)),604800)),onboarding=config,
                      useg_python=auth.get('useg_python'),boundary=boundary)
    request=A.plan(location)
    candidates={r['scene_id']:r for r in batch}
    previous={}
    for other in ledger['runs'].values():
        if other['project_id']!=p or other['target']!=target or other['id']==location.name:
            continue
        prior=Path(other['path'])
        if not prior.is_dir():
            continue
        old=A.plan(prior)
        for source in old['sources']:
            scene=source['scene_id']
            wanted=candidates.get(scene)
            if not wanted or other['slots'][scene]['prediction_key']!=wanted['prediction_key']:
                continue
            artifact=prior/'predictions'/A.unit_key(old,source)
            if (artifact/'commit.json').is_file():
                previous[scene]=dict(result=file_binding(artifact/'result.json'))
    if previous:
        durable_json(location/'prediction-reuse.json',{s['id']:previous[s['scene_id']]
                     for s in request['sources'] if s['scene_id'] in previous})
    info=dict(id=location.name,project_id=p,target=target,release_id=batch[0]['release_id'],path=str(location),
              application_sha256=identity(request),policy_id=config['policy_id'],
              location=request['execution_location'],
              slots={r['scene_id']:{k:r[k] for k in ('unit_key','prediction_key')} for r in batch},
              state='PENDING',resolved=False,failures={},remote_jobs=[],progress={},transfer={})
    ledger['runs'][info['id']]=info
    return info


def _live(info):
    from .learning_run import alive
    return alive(Path(info['path']))


def _actions(root,ledger,auth,cfg,start,*,addressed=None):
    from .learning_apply import control
    window=auth['execution']
    intent=auth['intent']
    if time.time()>=window['deadline'] and intent=='RUN':
        intent='PAUSE'
    owned=[v for v in ledger['runs'].values() if v['policy_id']==window['policy_id']]
    for info in owned:
        if addressed is not None:
            slots={(info['project_id'],sid,info['target'],r['prediction_key'],r['unit_key'])
                   for sid,r in info['slots'].items()}
            if not slots or not slots<=addressed:
                continue
        if info['state'] in (*COMPLETE,'CANCELLED'):
            continue
        path=Path(info['path'])
        current=read(path/'application-control.json')['intent']
        if intent!='RUN':
            if current!=intent:
                control(path,intent)
            if intent=='CANCEL' and not _live(info):
                if not any((path/'remote-commands').glob('*.json')):
                    status=_get(path/'status.json',{})
                    durable_json(path/'status.json',dict(status,state='CANCELLED'))
                    info['state']='CANCELLED'
                elif start:
                    start(path,cfg,reconcile_only=True)
            continue
        if _live(info):
            continue
        if info['state']=='FAILED':
            continue
        if info.get('status_code')=='EXPORT_DISK_FULL' and shutil.disk_usage(path).free<window['resources']['reserve_bytes']:
            continue
        if not start:
            return
        budget=read(path/'application-budget.json')
        if budget['deadline']<window['deadline']-1 and auth['extensions']:
            extension=dict(previous_deadline=budget['deadline'],at=time.time(),
                           seconds=max(0,window['deadline']-budget['deadline']))
            budget['extensions'].append(extension)
            budget['deadline']=window['deadline']
            durable_json(path/'application-budget.json',budget)
        if current!='RUN' or info['state']!='PENDING':
            control(path,'RUN')
        require((authority(root) or {}).get('id')==auth['id'] and time.time()<window['deadline'],
                'ONBOARDING_AUTHORITY_STALE','Разрешение изменилось до запуска.')
        start(path,cfg)
        return


def _check_queue(root,planned,ledger,auth):
    from . import learning_channel_validation as V, learning_channel_remote as remote
    ident=auth['execution']['policy_id']
    pending=next((r for r in ledger['checks'].values() if r['policy_id']==ident and r['state']
                  not in CHECK_DONE),None)
    if pending is None and auth['intent']=='RUN' and auth['execution']['deadline']>time.time()+60:
        for plan in planned:
            if not admits(auth,plan):
                continue
            missing={(r['target'],r['release_id']) for r in plan['roster']
                     if r['release_id'] and r['check'] in ('LOCAL_CHECK_AVAILABLE','WAIT_CURRENT_CHECK')}
            for target,rid in sorted(missing):
                try:
                    path=V.stage_local_check(root,folder(root)/'check-work',rid,plan['project_id'])
                except WAIT_INPUTS as error:
                    ledger['projects'][plan['project_id']]['issues'].append(dict(zip(('code','reason'),_reason(error))))
                    continue
                work=V.read_work(path)
                if not any(r['source'] for r in work['rows']):
                    continue
                key=identity(dict(work=work['id'],endpoint=auth['execution']['endpoint']))
                if key in ledger['checks']:
                    continue
                pending=dict(id=key,work_id=work['id'],project_id=plan['project_id'],target=target,
                             policy_id=ident,path=str(path),state='PENDING')
                ledger['checks'][key]=pending
                break
            if pending:
                break
    if pending:
        if auth['intent']=='CANCEL' and not pending.get('job') and not (
                Path(pending['path'])/'remote-commands'/'check.json').is_file():
            pending['state']='CANCELLED'
            return
        _save(root,ledger)
        try:
            remote.drive(root,Path(pending['path']),auth,pending)
        except WAIT_INPUTS as error:
            pending['error']=dict(zip(('code','reason'),_reason(error)))


def tick(root, *, start=None, analysis=True, checks=True, addressed=None):
    """Reconcile one bounded pass. A repeated notification cannot create another job."""
    with lock(root,'writer'):
        state,manager,comparison=context(root,writing=True)
        auth=authority(root)
        config=checked_authority(root,auth,state,manager) if auth else None
        ident=auth['execution']['policy_id'] if auth else None
        ledger=_read_ledger(root,manager,ident)
        reconcile_runs(root,manager,ledger)
        retained(ledger['units'],ledger['runs'])
        try:
            import_accepted(manager,ledger)
        except WAIT_INPUTS as error:
            ledger['last_error']=dict(zip(('code','reason'),_reason(error)))
        planned=preview(root)
        new_authority=authority(root)
        require((new_authority or {}).get('id')==(auth or {}).get('id'),
                'ONBOARDING_AUTHORITY_STALE','Разрешение изменилось. Очередь сверится при следующем обновлении.')
        running=bool(auth and any(_live(info) for info in ledger['runs'].values() if info['policy_id']==ident
                                  and info['state'] not in (*COMPLETE,'CANCELLED')))
        for plan in planned:
            pid=plan['project_id']
            prior=ledger['projects'].get(pid,{})
            carried={k:prior.get(k) for k in ('workspace','binding_id','analysis_key','analysis_state',
                                               'qc','dataset','cohort_id')}
            if prior.get('segmentation_id') and prior['segmentation_id']!=plan['segmentation_id']:
                carried.update(analysis_state='WAIT_VERIFIED_RETURN',binding_id=None)
            ledger['projects'][pid]=dict(plan,**carried,issues=[])
            by_key={r['unit_key']:r for r in plan['roster'] if r['unit_key']}
            for run in ledger['runs'].values():
                if run['project_id']!=pid:
                    continue
                for scene,reasons in run['failures'].items():
                    slot=by_key.get(run['slots'][scene]['unit_key'])
                    if slot and slot['unit_key'] not in ledger['units']:
                        slot.update(return_reason=reasons[0],message=' · '.join(reasons))
        eligible=auth and auth['intent']=='RUN' and auth['execution']['deadline']>time.time()+60
        one_slot=bool(auth and auth['execution']['resources']['max_jobs']==1)
        active_check=any(r['policy_id']==ident and r['state'] not in CHECK_DONE for r in ledger['checks'].values())
        ongoing=[r for r in ledger['runs'].values() if r['policy_id']==ident and r['state'] not in
                 (*COMPLETE,'CANCELLED','FAILED')]
        if eligible and not running and not (one_slot and active_check):
            if not ongoing:
                covered={**ledger['units'],**{slot['unit_key']:True for rr in ledger['runs'].values()
                         if rr['policy_id']==ident for slot in rr['slots'].values()}}
                for plan in planned:
                    if not admits(auth,plan):
                        continue
                    batches=planned_batches(plan,covered,addressed=addressed)
                    if batches:
                        try:
                            ongoing.append(_create(root,plan,batches[0],auth,ledger))
                        except WAIT_INPUTS as error:
                            ledger['projects'][plan['project_id']]['issues'].append(dict(zip(('code','reason'),_reason(error))))
                        else:
                            break
        if auth:
            _save(root,ledger)  # Intent and address survive any abrupt worker exit.
            try:
                if not (one_slot and active_check and auth['intent']=='RUN'):
                    _actions(root,ledger,auth,config,start,addressed=addressed)
            except WAIT_INPUTS as error:
                ledger['last_error']=dict(zip(('code','reason'),_reason(error)))
            if checks and start and (not eligible or not one_slot or active_check or not ongoing and not running):
                _check_queue(root,planned,ledger,auth)
            if analysis and auth['intent']=='RUN' and auth['execution']['deadline']>time.time():
                from .experiment_onboarding_analysis import advance
                from .analysis import Held
                for plan in planned:
                    if not admits(auth,plan):
                        continue
                    project=ledger['projects'][plan['project_id']]
                    try:
                        advance(root,project,ledger,auth)
                    except Held as error:
                        project['analysis_state']=error.state
                        project['issues'].append(dict(code=error.reason,reason=error.reason))
                    except WAIT_INPUTS as error:
                        project['issues'].append(dict(zip(('code','reason'),_reason(error))))
                if auth.get('questions'):
                    from .experiment_onboarding_analysis import questions
                    try:
                        questions(root,ledger,auth)
                    except (Held,*WAIT_INPUTS) as error:
                        ledger['last_error']=dict(zip(('code','reason'),_reason(error)))
        return _save(root,ledger)
