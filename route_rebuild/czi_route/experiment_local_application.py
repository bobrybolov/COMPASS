"""M10d local orchestration of admitted D05 units and their D06 intake."""
from argparse import ArgumentParser
from pathlib import Path
import math
import time

from . import experiment_onboarding as O, learning_application as A
from .analysis_contracts import check_binding, identity, inside, read, sealed, verify_sealed
from .analysis_input_passport import is_sha
from .experiment_onboarding_contracts import DEFAULT_RESOURCES, LOCAL_APPLICATION, SOURCE
from .core import TARGETS
from .remote_contracts import require
from .server.control import Boundary
from .xy_volume_acceptance import durable_json

PLAN='compass.experiment-local-dataset/1'
REPORT='compass.experiment-local-dataset-report/1'
LIVE={'PENDING','RUNNING','PAUSED','PAUSED_LIMIT','WAIT_CONNECTION','WAIT_RECEIVE','WAIT_RESOURCE',
      'VERIFYING','WAIT_INPUT_TRANSFER','WAIT_RETURN_BACKLOG','WAIT_DISK_RESERVE'}


def folder(root):
    return O.folder(root)/'local-datasets'


def _work(root,work):
    work=Path(work).resolve()
    require(work.parent==folder(root) and is_sha(work.name),'APPLICATION_DATASET_SCOPE','Выберите локальный план этого эксперимента.')
    value=verify_sealed(read(inside(work,'plan.json')),PLAN)
    require(value['id']==work.name,'APPLICATION_DATASET_SCOPE','Локальный план относится к другому запуску.')
    return work,value


def workspaces(root):
    return sorted((file.parent for file in folder(root).glob('*/plan.json')),
                  key=lambda p:p.stat().st_mtime_ns,reverse=True)


def _ledger(root,base,projects,*,boundary=lambda:None):
    """Read closed D05 outputs by their numerical addresses, including older jobs."""
    ledger=dict(experiment_id=base['experiment_id'],runs={},units={},imported=[],issues=[])
    projects=set(projects)
    for key,run in sorted(base['runs'].items()):
        boundary()
        if run.get('mode')!='APPLICATION':
            continue
        path=Path(run['path'])
        context=run.get('onboarding_context')
        if not context and not (path/'ANALYSIS_OFFERS.json').is_file():
            continue
        try:
            saved=A.plan(path)
            if not projects.intersection(saved['project_ids']):
                continue
            scoped=dict(base,runs={key:run})
            if context:
                O.reconcile_runs(root,scoped,ledger,include_local=True)
                if A.is_local_dataset(saved):
                    job=ledger['runs'][key]
                    control=folder(root)/job['policy_id']/'budget.json'
                    if control.is_file() and _budget(control.parent,job['policy_id'])['intent']!='CANCEL':
                        authority=saved['operation_context']['authority']
                        job['local_dispatch']=dict(source=saved['source_hash'],
                            authority_id=authority['id'],authority_epoch=authority['epoch'],
                            check=saved['catalog_channels'][job['target']]['check']['receipt_id'])
            else:
                O.import_accepted(scoped,ledger,allow_partial=True)
        except (*O.WAIT_INPUTS,ValueError,KeyError) as error:
            ledger['issues'].append(dict(run=key,reason=O._reason(error)[0],message=str(error)))
    for key,run in ledger['runs'].items():
        boundary()
        try:
            O.retained(ledger['units'],{key:run},verify_existing=False)
        except (*O.WAIT_INPUTS,ValueError,KeyError) as error:
            ledger['issues'].append(dict(run=key,reason=O._reason(error)[0],message=str(error)))
    return ledger


def _hold(row):
    if row['reason']:
        return row['reason']
    if row['check']!='LOCAL_CHECK_PASSED':
        return row['check']
    if not row['unit_key'] or not is_sha(row.get('check_receipt')):
        return 'WAIT_CHECK_EVIDENCE'
    return None


def _address(row):
    return tuple(row[k] for k in ('project_id','scene_id','target','prediction_key','unit_key'))


def _requested(plan):
    return frozenset(map(tuple,plan['addressed'])) if 'addressed' in plan else None


def _roster(root,base,comparison,ids,boundary,*,addressed=None):
    projects={}
    matched=set()
    for pid in ids:
        boundary()
        member=base['projects'][pid]
        plan=O.project_plan(root,base,comparison,member)
        rows=[]
        for slot in plan['roster']:
            row={k:slot.get(k) for k in ('project_id','scene_id','target','source_id','input','release_id',
                                        'prediction_key','unit_key','method','check','check_receipt','reason',
                                        'weights_sha256','inference_sha256','assembly_sha256')}
            row.update(reason=_hold(row))
            if addressed is not None:
                address=_address(row)
                if row['reason'] or address not in addressed:
                    continue
                matched.add(address)
            rows.append(row)
        projects[pid]=dict(project_id=pid,biological_unit_id=plan['biological_unit_id'],
                           environment=plan['environment'],guard_id=plan['guard_id'],
                           roster=rows)
    require(addressed is None or matched==addressed,'APPLICATION_DATASET_STALE',
            'Изменились адреса полей или допуск CHECK. Обновите входы полного сравнения.')
    return projects


def _pending_elsewhere(ledger,plan):
    receipts={r['unit_key']:r['check_receipt'] for p in plan['projects'].values()
              for r in p['roster'] if not r['reason']}
    pending={}
    for run in ledger['runs'].values():
        if run['policy_id']==plan['id'] or run['state'] not in LIVE:
            continue
        local=run.get('local_dispatch',{})
        same_local=(local.get('source')==plan['source_sha256'] and local.get('authority_id')==plan['authority_id']
                    and local.get('authority_epoch')==plan['authority_epoch'])
        for slot in run['slots'].values():
            key=slot['unit_key']
            if key in receipts and (run['location']=='REMOTE' or same_local and local['check']==receipts[key]):
                pending[key]=run
    return pending


def _display(p,ledger,*,state='READY',errors=None):
    errors=errors or {}
    units={}
    rows=[]
    inflight=_pending_elsewhere(ledger,p)
    seen={(r['project_id'],sid,r['target']):r for r in ledger['runs'].values() for sid in r['slots']
          if r['policy_id']==p['id']}
    for project in p['projects'].values():
        for frozen in project['roster']:
            row=dict(frozen,biological_unit_id=project['biological_unit_id'])
            key=row['unit_key']
            addr=(row['project_id'],row['scene_id'],row['target'])
            run=seen.get(addr)
            unit=ledger['units'].get(key) if not row['reason'] else None
            if unit:
                units[key]=unit
            reason=row['reason'] or (None if unit else errors.get(key))
            detail=None
            if not reason and not unit and run:
                notices=run['failures'].get(row['scene_id'],())
                if notices:
                    reason,_,message=notices[0].partition(':')
                    detail=notices[1] if len(notices)>1 else message
                elif run['state'] in ('WAIT_RESOURCE','FAILED'):
                    reason=run.get('status_code') or run['state']
                    detail=run.get('status_error')
            if not reason and not unit and key in inflight:
                reason='WAIT_EXISTING_APPLICATION'
                detail='Сохранённый запуск '+inflight[key]['policy_id'][:12]
            row.update(state='VERIFIED' if unit else 'HELD' if reason else 'WAIT_VERIFIED_RETURN',
                       reason=reason,detail=detail,run=run['id'] if run else (unit or {}).get('run'),
                       accepted_sha256=(unit or {}).get('result',{}).get('sha256'))
            rows.append(row)
    runs={i:r for i,r in ledger['runs'].items() if r['policy_id']==p['id']}
    own={s['unit_key'] for r in runs.values() for s in r['slots'].values()}
    computed=sum(r.get('counts',{}).get('computational_complete',0) for r in runs.values())
    received=sum(r.get('counts',{}).get('transfer_complete',0) for r in runs.values())
    reused=len(set(units)-own)
    metrics=dict(expected=len(rows),computed=computed+reused,received=received+reused,verified=len(units),
                 reusable=reused,pending=sum(r['state']=='WAIT_VERIFIED_RETURN' for r in rows),
                 held=sum(r['state']=='HELD' for r in rows))
    return sealed(dict(schema=REPORT,plan_id=p['id'],state=state,rows=rows,runs=runs,units=units,
                       counts=metrics,issues=ledger['issues'],scientific_qualification=False,server_requests=0))


def _settled(counts):
    if counts['verified']==counts['expected']:
        return 'COMPLETE'
    return 'PARTIAL' if counts['verified'] else 'WAIT_INPUTS'


def _estimate(root,plan,rows):
    from .learning_apply import estimate
    ids=list(plan['projects'])
    need={(r['project_id'],r['scene_id'],r['target']) for r in rows if r['state']=='WAIT_VERIFIED_RETURN'}
    if not need:
        return 0
    result=estimate(root,ids,TARGETS,scope=need)
    # D05 charges 128 bytes per CORE voxel to cover W, masks, fields and copies.
    return (result['conservative_bytes']-1024**3)*8+128*1024**2


def preview(root,project_ids,*,addressed=None,boundary=lambda:None):
    from .server.qualification import code_identity

    state,base,comparison=O.context(root)
    ids=sorted(set(project_ids))
    require(ids and set(ids)<=set(base['projects'])
            and all(not base['projects'][p]['archived'] for p in ids)
            and len({base['projects'][p]['environment'] for p in ids})==1,
            'APPLICATION_DATASET_SCOPE','Выберите действующие проекты одного эксперимента и среды.')
    if addressed is not None:
        require(addressed and {s[0] for s in addressed}==set(ids),'APPLICATION_DATASET_SCOPE',
                'Адресная заявка должна содержать поля каждого выбранного проекта.')
    projects=_roster(root,base,comparison,ids,boundary,addressed=addressed)
    p=sealed(dict(schema=PLAN,experiment_id=base['experiment_id'],authority_id=state['authority_id'],
                  authority_epoch=state['authority_epoch'],source_sha256=code_identity(),projects=projects,
                  **({'addressed':[list(s) for s in sorted(addressed)]} if addressed is not None else {})))
    ledger=_ledger(root,base,ids,boundary=boundary)
    view=_display(p,ledger)
    return dict(plan=p,report=view,output_reserve_bytes=_estimate(root,p,view['rows']))


def prepare(root,shown,*,seconds=7200,useg_python=None):
    p=verify_sealed(shown,PLAN)
    current=preview(root,p['projects'],addressed=_requested(p))['plan']
    require(p==current,'APPLICATION_DATASET_STALE','Входы или допуск CHECK изменились. Обновите предпросмотр.')
    require(type(seconds) is int and 60<=seconds<=604800,'APPLICATION_BUDGET','Лимит от минуты до недели.')
    O.context(root,writing=True)
    with O.lock(root,'local-plan'):
        work=folder(root)/p['id']
        existing=(work/'plan.json').exists()
        if existing:
            _work(root,work)
            return work
        require(not work.is_symlink(),'APPLICATION_DATASET_SCOPE','Укажите рабочий каталог этого эксперимента.')
        budget=dict(plan_id=p['id'],deadline=time.time()+seconds,extensions=[],intent='RUN',useg_python=useg_python)
        durable_json(work/'budget.json',budget)
        durable_json(work/'plan.json',p)
        return work


def budget(root,work):
    work,p=_work(root,work)
    return _budget(work,p['id'])


def _budget(work,plan_id):
    value=read(inside(work,'budget.json'))
    require(value['plan_id']==plan_id and value['intent'] in ('RUN','PAUSE','CANCEL')
            and math.isfinite(value['deadline']),'APPLICATION_DATASET_SCOPE','Повреждён бюджет локального плана.')
    return value


def control(root,work,intent,*,extend_seconds=None):
    require(intent in ('RUN','PAUSE','CANCEL'),'APPLICATION_DATASET_SCOPE','Неизвестная команда локального запуска.')
    O.context(root,writing=True)
    with O.lock(root,'local-control'):
        work,p=_work(root,work)
        value=budget(root,work)
        require(value['intent']!='CANCEL' or intent=='CANCEL','APPLICATION_CANCELLED','Этот локальный запуск отменён.')
        if extend_seconds is not None:
            require(intent=='RUN' and type(extend_seconds) is int and 60<=extend_seconds<=604800,
                    'APPLICATION_BUDGET','Для продления укажите от минуты до недели.')
            previous=value['deadline']
            value['deadline']=max(time.time(),previous)+extend_seconds
            value['extensions'].append(dict(previous=previous,deadline=value['deadline']))
        if intent=='RUN':
            require(value['deadline']>time.time(),'APPLICATION_BUDGET_EXPIRED','Явно продлите сохранённый лимит.')
        durable_json(work/'budget.json',dict(value,intent=intent))


def status(root,work):
    work,p=_work(root,work)
    path=work/'report.json'
    if path.is_file():
        value=verify_sealed(read(path),REPORT)
        require(value['plan_id']==p['id'],'APPLICATION_DATASET_SCOPE','Отчёт другого локального запуска.')
        return value
    return _display(p,dict(units={},runs={},issues=[]))


def reconcile(root,work):
    """Refresh only local receipts after a manual return or reopening."""
    work,p=_work(root,work)
    with O.lock(root,'local-dataset-worker'):
        base,_=_fresh(root,p,lambda:None)
        ledger=_ledger(root,base,p['projects'])
        view=_display(p,ledger)
        c=view['counts']
        current=_budget(work,p['id'])
        state=('CANCELLED' if current['intent']=='CANCEL' else
               'COMPLETE' if c['verified']==c['expected'] else 'PAUSED' if current['intent']=='PAUSE' else
               'PAUSED_LIMIT' if time.time()>=current['deadline'] else _settled(c))
        view=_display(p,ledger,state=state)
        durable_json(work/'report.json',view)
        return view


def _read_current(root,p):
    state,base,comparison=O.context(root,writing=True)
    require(p['experiment_id']==base['experiment_id'] and p['authority_id']==state['authority_id']
            and p['authority_epoch']==state['authority_epoch'],
            'APPLICATION_AUTHORITY_CHANGED','Изменилось право записи исходного эксперимента.')
    return base,comparison


def _fresh(root,p,boundary):
    base,comparison=_read_current(root,p)
    require(all(pid in base['projects'] and not base['projects'][pid]['archived'] for pid in p['projects'])
            and p['projects']==_roster(root,base,comparison,p['projects'],boundary,addressed=_requested(p)),
            'APPLICATION_DATASET_STALE','Изменились поля, выпуск или допуск. Подготовьте новый предпросмотр.')
    return base,comparison


def run(root,work,*,execute=A.worker,progress=lambda _:None):
    """A bounded local run. Accept each completed D05 unit while the next is processed."""
    from .server.qualification import code_identity

    work,p=_work(root,work)
    require(code_identity()==p['source_sha256'],'APPLICATION_SOURCE_CHANGED','Продолжение требует исходную сборку.')
    errors={}
    with O.lock(root,'local-dataset-worker'):
        base=_read_current(root,p)[0]
        ledger=_ledger(root,base,p['projects'])

        def save(state):
            view=_display(p,ledger,state=state,errors=errors)
            durable_json(work/'report.json',view)
            progress(view)
            return view

        def intent():
            current=_budget(work,p['id'])
            if current['intent']!='RUN':
                return {'PAUSE':'PAUSED','CANCEL':'CANCELLED'}[current['intent']]
            return 'PAUSED_LIMIT' if time.time()>=current['deadline'] else None

        def boundary():
            if value:=intent():
                raise Boundary(value)

        def drive(job):
            path=Path(job['path'])
            boundary()
            current=_budget(work,p['id'])
            child=read(path/'application-budget.json')
            if current['extensions'] and child['deadline']<current['deadline']:
                durable_json(path/'application-budget.json',dict(child,deadline=current['deadline'],
                    extensions=current['extensions']))
            if read(path/'application-control.json')['intent']=='PAUSE':
                A.control(path,'RUN')

            def accepted(**info):
                if info['stage']=='PROJECT':
                    O.retained(ledger['units'],{job['id']:job},verify_existing=False)
                    save('RUNNING')

            try:
                execute(path,external_intent=intent,external_progress=accepted)
            finally:
                O.retained(ledger['units'],{job['id']:job},verify_existing=False)
            if job['state'] in ('PAUSED','PAUSED_LIMIT','CANCELLED'):
                raise Boundary(job['state'])

        try:
            boundary()
            _fresh(root,p,boundary)
            saved=[j for j in ledger['runs'].values() if j['policy_id']==p['id']]
            covered=set(ledger['units'])|set(_pending_elsewhere(ledger,p))
            for job in saved:
                slots={s['unit_key'] for s in job['slots'].values()}
                if not slots<=covered and job['state']!='CANCELLED':
                    drive(job)
                covered.update(slots)
            wanted=frozenset(_address(r) for pp in p['projects'].values() for r in pp['roster'] if not r['reason'])
            for project in p['projects'].values():
                batches=O.planned_batches(project,covered,addressed=wanted)
                for batch in batches:
                    _fresh(root,p,boundary)
                    boundary()
                    current=_budget(work,p['id'])
                    approval=dict(execution=dict(policy_id=p['id'],endpoint=LOCAL_APPLICATION,
                        deadline=current['deadline'],resources=DEFAULT_RESOURCES),useg_python=current['useg_python'])
                    try:
                        job=O._create(root,project,batch,approval,ledger,boundary=boundary)
                        save('RUNNING')
                        drive(job)
                    except (*O.WAIT_INPUTS,ValueError,KeyError) as error:
                        reason,message=O._reason(error)
                        for row in batch:
                            errors[row['unit_key']]=reason
                        ledger['issues'].append(dict(reason=reason,message=message))
                    boundary()
            _fresh(root,p,boundary)
            O.retained(ledger['units'],{i:r for i,r in ledger['runs'].items() if r['policy_id']==p['id']})
            view=_display(p,ledger,errors=errors)
            return save(_settled(view['counts']))
        except Boundary as error:
            return save(error.state)
        except (*O.WAIT_INPUTS,ValueError,KeyError) as error:
            reason,message=O._reason(error)
            ledger['issues'].append(dict(reason=reason,message=message))
            return save('WAIT_REPLAN' if reason=='APPLICATION_DATASET_STALE' else 'WAIT_INPUTS')


def analysis_source(root,work,pid):
    """Build a complete address roster for the standard QC interface."""
    work,p=_work(root,work)
    base,comparison=_fresh(root,p,lambda:None)
    require(pid in p['projects'],'APPLICATION_DATASET_SCOPE','Выберите проект этого запуска.')
    ledger=_ledger(root,base,[pid])
    projects=(p['projects'] if _requested(p) is None else
              _roster(root,base,comparison,[pid],lambda:None))
    project=projects[pid]
    view=_display(dict(p,projects=projects),ledger)
    rows=[]
    for slot in view['rows']:
        if slot['project_id']!=pid:
            continue
        unit=view['units'].get(slot['unit_key']) if slot['state']=='VERIFIED' else None
        if unit:
            for evidence in unit['closure']:
                check_binding(evidence)
        rows.append(dict(scene_id=slot['scene_id'] or 'NO_REGISTERED_SCENES',target=slot['target'],
            release_id=slot['release_id'],offer=unit['offer'] if unit else None,result=unit['result'] if unit else None,
            reason=None if unit else slot['reason'] or 'WAIT_VERIFIED_RETURN'))
    require(any(r['result'] for r in rows),'APPLICATION_WAIT_RESULTS','Нужна хотя бы одна проверенная маска проекта.')
    generation=identity(dict(project_id=pid,roster=[(r['scene_id'],r['target'],r['unit_key']) for r in project['roster']]))
    doc=sealed(dict(schema=SOURCE,experiment_id=p['experiment_id'],project_id=pid,
                    environment=project['environment'],generation=generation,rows=rows,
                    scientific_qualification=False,
                    **({'allow_declared_gaps':True} if any(not r['result'] for r in rows) else {})))
    path=folder(root)/'analysis'/pid/(doc['id']+'.json')
    if path.exists():
        require(read(path)==doc,'APPLICATION_RETURN_CHANGED','Изменилась опись Analysis.')
    else:
        durable_json(path,doc)
    return path


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument('experiment',type=Path)
    parser.add_argument('work',type=Path)
    args=parser.parse_args()
    run(args.experiment,args.work)


if __name__=='__main__':
    main()
