"""QC-gated numerical publication from exact per-field D05 returns."""
from pathlib import Path
import time

from . import experiment_comparison as E, project_analysis_handoff as H
from .analysis_contracts import check_binding,file_binding,identity,read,require,sealed,verify_sealed
from .core import TARGETS
from .experiment_onboarding_contracts import SOURCE
from .xy_volume_acceptance import durable_json


def resolve(path):
    """Use the original D05 readers; attach only the addressed field of each offer."""
    from .analysis_sources import _descriptor
    from .learning_application_analysis import resolve as d05
    value=verify_sealed(read(path),SOURCE)
    pid=value['project_id']
    slots={(r['scene_id'],r['target']) for r in value['rows']}
    require(len(slots)==len(value['rows']) and slots=={(s,t) for s,_ in slots for t in TARGETS},
            'ONBOARDING_ANALYSIS_ROSTER','Нужны все ожидаемые поля и каналы.')
    offers={}
    evidence={}
    rows=[]
    training=[]
    for entry in value['rows']:
        scene,target=entry['scene_id'],entry['target']
        if entry['result'] is None:
            require(entry['reason'],'ONBOARDING_ANALYSIS_ROSTER','У недостающей маски отсутствует причина.')
            rows.append(_descriptor(pid,scene,target,'CATALOG_CHANNELS','ONBOARDING_MISSING',state='MISSING',
                reason=entry['reason'],environment_kind=value['environment'],role='PROJECT',
                application_generation=value['generation'],mode='CATALOG_CHANNELS',channel_release_id=entry['release_id']))
            continue
        ref=entry['offer']
        key=ref['path'],ref['sha256']
        if key not in offers:
            origin=check_binding(ref)
            project,units,upstream,extras=d05(origin)
            require(project==pid,'ONBOARDING_ANALYSIS_PROJECT','Возврат другого проекта.')
            offers[key]={(u['scene_id'],u['target']):u for u in units}
            training.extend(upstream.get('training',[]))
            for item in (ref,*extras):
                evidence[item['path']]=item
        source=offers[key].get((scene,target))
        require(source and source['state']=='READY' and source['upstream']==entry['result']
                and source['environment_kind']==value['environment'] and source['channel_release_id']==entry['release_id'],
                'ONBOARDING_ANALYSIS_BINDING','Возврат относится к другому полю, выпуску или среде.')
        rows.append(dict(source,application_generation=value['generation'],
                         original_application_generation=source['application_generation']))
    upstream=dict(application_id=value['generation'],QC_confirmation_required=True,training=training,
                  onboarding_source=value['id'])
    if value.get('allow_declared_gaps') is True:
        upstream['allow_declared_gaps']=True
    return pid,rows,upstream,list(evidence.values())


def _manifest(root,project,ledger):
    rows=[]
    for slot in project['roster']:
        unit=ledger['units'].get(slot['unit_key'])
        rows.append(dict(scene_id=slot['scene_id'],target=slot['target'],release_id=slot['release_id'],
            offer=unit['offer'] if unit else None,result=unit['result'] if unit else None,
            reason=(slot['reason'] or 'WAIT_VERIFIED_RETURN') if not unit else None))
    return sealed(dict(schema=SOURCE,experiment_id=ledger['experiment_id'],project_id=project['project_id'],
                generation=project['segmentation_id'],environment=project['environment'],rows=rows,
                scientific_qualification=False))


def _approve(root,auth):
    from .analysis import Held
    from .experiment_onboarding import authority
    actual=authority(root)
    if not actual or actual['id']!=auth['id']:
        raise Held('PAUSED','ONBOARDING_AUTHORITY_CHANGED')
    if time.time()>=auth['execution']['deadline']:
        raise Held('PAUSED','ONBOARDING_BUDGET_EXPIRED')


def _current_workspace(root,state,pid,manifest,current):
    from .project_analysis_workflow import open_workspace
    source=file_binding(manifest)
    for ref in reversed(state.get('analysis_workspaces',{}).get(pid,[])):
        if ref['id']==current['id']:
            break
        candidate=E.load(root,ref,H.WORKSPACE)
        if candidate['source_generation']!=current['source_generation']:
            continue
        scope=read(check_binding(candidate['plan']))['profiles']['project_scope']
        if scope['source']==source:
            return open_workspace(root,ref)
    return current


def advance(root,project,ledger,auth):
    """Prepare the complete QC package and bind only a confirmed numerical revision."""
    from . import project_analysis_workflow as W, analysis_dataset as Dataset
    from .analysis import execute_analysis, read_run
    from .experiment_onboarding import folder, project_plan
    project['analysis_state']='WAIT_VERIFIED_RETURN'
    if (not project['ready_units'] or any(s['unit_key'] not in ledger['units']
         for s in project['roster'] if s['unit_key'])):
        return
    if project['ready_units']!=project['expected_units']:
        project['analysis_state']='WAIT_COMPLETE_CHANNELS'
        return
    _approve(root,auth)
    value=_manifest(root,project,ledger)
    # The Analysis-facing generation is independent of the individual D05 jobs.
    manifest=folder(root)/'analysis-sources'/(value['id']+'.json')
    if manifest.exists():
        require(read(manifest)==value,'ONBOARDING_ANALYSIS_BINDING','Изменена опись составного возврата.')
    else:
        durable_json(manifest,value)
    raw=sorted({r['raw']['passport_id'] for r in project['roster'] if r['raw']})
    key=identity(dict(source=value['id'],p10=project['guard_id'],raw=raw))
    pid=project['project_id']
    if project['analysis_key']!=key or not project['workspace']:
        base,state,_=H.context(root,pid)
        workspace,_=W.prepare(root,pid,manifest,expected=E.revisions(base,state))
        project.update(workspace=workspace,analysis_key=key,binding_id=None)
    else:
        _,state,_=H.context(root,pid)
        workspace=_current_workspace(root,state,pid,manifest,project['workspace'])
        if workspace['id']!=project['workspace']['id']:
            project.update(workspace=workspace,binding_id=None)
    workspace=project['workspace']
    qc=W.readiness(workspace)
    project['analysis_state']=qc['state']
    project['qc']=dict(required=qc['required'],unresolved=qc['unresolved'],blocked=qc['blocked'])
    if not qc['confirmed']:
        return
    directory=Path(workspace['analysis_root'])
    p,_,state=read_run(directory)
    if any(u['state']!='READY' for u in p['units']):
        project['analysis_state']='WAIT_COMPLETE_CHANNELS'
        return
    _approve(root,auth)
    if state['state']!='COMPLETE':
        state=execute_analysis(directory,control=lambda:_approve(root,auth))
    project['analysis_state']=state['state']
    if state['state']!='COMPLETE':
        return
    remaining=int(auth['execution']['deadline']-time.time())
    if remaining<=0:
        return
    output=Dataset.prepare(directory,folder(root)/'analysis-datasets'/pid,seconds=remaining)
    status=Dataset.status(output)
    if status['state']!='COMPLETE':
        budget=read(output/'budget.json')
        if budget['deadline_utc']<auth['execution']['deadline']-2 and auth['extensions']:
            seconds=int(auth['execution']['deadline']-max(time.time(),budget['deadline_utc']))
            if seconds>0:
                Dataset.control(output,'RUN',extend_seconds=seconds)
        status=Dataset.execute(output,additional_boundary=lambda:_approve(root,auth))
    project['analysis_state']=status['state']
    if status['state']!='COMPLETE':
        return
    _approve(root,auth)
    base,state,_=H.context(root,pid)
    fresh=project_plan(root,base,state,base['projects'][pid])
    require(fresh['segmentation_id']==project['segmentation_id'] and fresh['guard_id']==project['guard_id'],
            'ONBOARDING_INPUT_STALE','Выпуск, W или рамка изменились. Старый отчёт сохранён в своей редакции.')
    _,snap=Dataset.read_snapshot(output)
    require(_current_workspace(root,state,pid,manifest,workspace)['id']==workspace['id'],
            'ONBOARDING_INPUT_STALE','Закреплено новое рабочее место с другой опорой. Обновите расчёт.')
    bound=next((b for b in state['bindings'].get(pid,[]) if b['numeric_id']==snap['id']),None)
    if bound is None:
        result,state=H.offer_analysis(root,pid,output,expected=E.revisions(base,state))
        offer=next(r for r in state['analysis_offers'][pid] if r['id']==result['id'])
        candidate=H.preview_binding(root,offer)
        _approve(root,auth)
        project['binding_id'],_=H.bind_analysis(root,offer,candidate)
    else:
        project['binding_id']=bound['id']
    project.update(analysis_state='PUBLISHED',dataset=str(output),cohort_id=snap['cohort_id'])


def question_options(root):
    from . import experiment_question as Q
    base=E.M.read(root)
    state=E.read_registry(root,base)
    options=[]
    for ref in state['snapshots'].values():
        old=E.load(root,ref,None)
        if old.get('schema')!=Q.SNAPSHOT:
            continue
        query=old['plan']['question']['query']
        options.append((old['id'],old['environment'],query['metric']+' · '+query['target']))
    return sorted(options,key=lambda r:(r[1],r[2],r[0]))


def questions(root,ledger,auth):
    """Prepare fresh views of opted-in D08 questions under the same budget."""
    from . import experiment_question as Q, experiment_comparison_metrics as L
    opt_out=('schema','id','method','unit','look_policy')
    for ident in auth['questions']:
        _approve(root,auth)
        base=E.M.read(root)
        state=E.read_registry(root,base)
        old=E.load(root,state['snapshots'][ident],Q.SNAPSHOT)
        question=old['plan']['question']
        selected={pid:{'values':m['values'],'binding':(state['bindings'].get(pid) or [{}])[-1].get('id')}
                  for pid,m in E.members(base,state).items() if not m['archived'] and
                  m['environment']==question['environment'] and any(L.matches(t,m['values']) for t in question['terms'])}
        cut=identity(dict(design=state['design'],selected=selected))
        existing=ledger['questions'].get(ident,{})
        if existing.get('input_cut')==cut:
            continue
        if not any(r['binding'] for r in selected.values()):
            continue
        result=Q.preview(root,{k:v for k,v in question.items() if k not in opt_out},
                         boundary=lambda:_approve(root,auth))
        snapshot=result.snapshot
        if snapshot['id'] not in state['snapshots']:
            Q.freeze(root,result,expected=result.revisions,boundary=lambda:_approve(root,auth))
        ledger['questions'][ident]=dict(input_cut=cut,snapshot_id=snapshot['id'],
                                       selected_projects=sorted(selected),state='PREPARED')
