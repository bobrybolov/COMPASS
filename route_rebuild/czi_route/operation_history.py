"""Read-only queue adapters. Cached/legacy rows never authorize a new dispatch."""
import json,os,sqlite3,time
from pathlib import Path
from .core import atomic_json
from .operation_context import legacy_context
from .remote_contracts import digest


def default_cache():return Path(os.environ.get('COMPASS_REMOTE_CACHE',str(Path.home()/'.cache/compass-czi63x/remote'))).expanduser()


def remember(cache,client,jobs,*,observed_at=None):
    if not client or not isinstance(client.expected_server,str) or not isinstance(client.expected_workspace,str):return
    groups={}
    stamp=time.time() if observed_at is None else observed_at
    for j in jobs:
        if not j.get('project'):continue
        c=j.get('spec',{}).get('operation_context') or legacy_context(dict(project_id=j['project'],run_id=j['id'],operation=j.get('spec',{}).get('operation'))).to_dict()
        row=dict(context=c,remote_job_id=j['id'],remote_kind=j.get('kind'),state=j['state'],
                 compute=(j.get('progress') or {}).get('completed'),verified=None,
                 server_id=client.expected_server,workspace_id=client.expected_workspace,
                 observed_at=stamp,location='SERVER',snapshot_only=True)
        if j.get('error'):row['error']=j['error']
        groups.setdefault(j['project'],[]).append(row)
    for pid,rows in groups.items():atomic_json(Path(cache)/'operation-queue-v1'/(digest([client.expected_server,client.expected_workspace,pid])+'.json'),dict(project_id=pid,rows=rows))


def legacy_jobs(directory,title):
    file=Path(directory)/'project.sqlite3'
    if not file.is_file():return []
    try:
        with sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True) as db:
            db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
            meta=db.execute("SELECT value FROM metadata WHERE key='id'").fetchone();pid=json.loads(meta[0])
            records=[json.loads(r[0]) for r in db.execute("SELECT value FROM records WHERE kind='job' AND json_extract(value,'$.operation_context') IS NULL")]
    except (OSError,ValueError,sqlite3.Error):return []
    rows=[]
    for r in records:
        state=r.get('state','UNKNOWN')
        context=legacy_context(dict(project_id=pid,run_id=r['id'],operation=r.get('operation')))
        row=dict(context=context.to_dict(),project_title=title,directory=str(directory),location='LOCAL',
                 state='OUTCOME_UNKNOWN' if state=='RUNNING' else state,compute=None,verified=None,legacy=True)
        if state=='RUNNING':row['reason']='ORIGINAL_OWNER_NOT_CONFIRMED'
        error=r.get('error') or (r.get('result') if state in ('FAILED','CANCELLED') else None)
        if error:row['error']=error
        rows.append(row)
    return rows


def experiment_rows(registry,experiment_root=None):
    """Read exact saved run/target progress; the queue itself never dispatches."""
    from .experiment_manager import canonical
    from .analysis_contracts import verify_sealed
    from .learning_route_execution import TERMINAL
    from .remote_contracts import read_json,RemoteError,require,relative
    from .core import RouteError
    from . import learning_route as Route
    from .experiment_metadata import run_roster
    result=[]
    for r in run_roster(experiment_root,registry):
        root=Path(r['path']);plan=next((f for f in (root/'plan.json',root/'launch-plan.json',root/'application-plan.json') if f.is_file()),None)
        status=next((f for f in (root/'status.json',root/'run.json') if f.is_file()),None)
        entry=Route.index(registry)['entries'].get(r['run_id'])
        staged=[]
        try:
            if plan is None or status is None:raise OSError('ORIGIN_UNAVAILABLE')
            p=read_json(plan);s=read_json(status)
            if r['mode']=='APPLICATION':
                from .learning_application import plan as application_plan
                p=application_plan(root)
                require(p['application_id']==r['run_id'] and p['experiment_id']==registry['experiment_id']
                        and digest(p)==r['plan_sha256'],'APPLICATION_RETURN_BINDING','Чужая принятая единица.')
            experiment=None;intent=None
            if entry:
                location_ref=Path(entry['run_directory'])
                experiment=Path(experiment_root) if experiment_root else root.parents[len(location_ref.parts)-1]
                intent=Route.read_intent(experiment,r['run_id'],value=registry)['intent']
            ids=sorted(set(intent['project_ids'] if intent else p.get('project_ids',[]) or [x['project_id'] for x in p.get('sources',[])]))
            if not ids:raise ValueError('No addressed project')
            pid=canonical(registry,ids[0]);member=registry['projects'].get(pid)
            if not member:continue
            terminal={}
            if intent and (root/'route-terminal.json').is_file():
                terminal=verify_sealed(read_json(root/'route-terminal.json'),TERMINAL)
                require(terminal['operation_id']==r['run_id'] and terminal['intent_id']==intent['id']
                        and terminal['plan_sha256']==digest(p),
                        'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
            location=(intent['execution_intent']['location'] if intent else p.get('execution_location','UNKNOWN'))
            titles=' + '.join(sorted(registry['projects'][canonical(registry,x)]['biological_unit_id'] for x in ids))
            phase=s.get('phase')
            operation='APPLY_EXPERIMENT' if r['mode']=='APPLICATION' or phase=='APPLY' else 'CHECK_EXPERIMENT' if phase=='CHECK' else 'EXPERIMENT_TRAIN'
            checks=None;checks3d=None;application=None
            if operation=='CHECK_EXPERIMENT' and (root/'CHECK_HEAD.json').is_file():
                from .learning_results import latest_check
                checks=latest_check(root,metadata_only=True)
            if operation=='CHECK_EXPERIMENT' and (root/'CHECK3D_HEAD.json').is_file():
                from .learning_check3d import latest
                checks3d=latest(root,metadata_only=True)
            if operation=='APPLY_EXPERIMENT' and (root/'report.json').is_file():
                application=read_json(root/'report.json')
                if r['mode']=='APPLICATION':
                    require(application['application_id']==r['run_id'] and application['application_sha256']==digest(p),
                            'APPLICATION_RETURN_BINDING','Чужая принятая единица.')
            for t in r['targets']:
                path=next((f for f in (root/'progress'/(t+'.json'),root/'targets'/t/'progress.json',root/t/'progress.json') if f.is_file()),None)
                progress=read_json(path) if path else {}
                term=(terminal.get('targets') or {}).get(t,{})
                ctx=legacy_context(dict(project_id=pid,run_id=r['run_id'],operation=operation,target=t)).to_dict()
                # This is a projection of saved progress, never a new authority.
                state=s.get('state','UNKNOWN') if operation!='EXPERIMENT_TRAIN' else term.get('state',s.get('state','UNKNOWN'))
                common=dict(project_title=titles,directory=member['directory'],location='SERVER' if location=='REMOTE' else location,
                            legacy=True,run_path=str(root),managed_route=bool(intent),experiment_root=str(experiment) if experiment else None,
                            run_projection=True)
                # A valid terminal is evidence of *previous* receipt. Never
                # turn a marker's mere existence or a vanished weight into a
                # current verification claim. Full SHA recheck is explicit.
                verified_model=None;model_state=term.get('state',s.get('state','UNKNOWN'))
                ref=term.get('weights')
                if term.get('state')=='FINAL_MODEL_READY':
                    f=root/relative(ref['file']) if ref else None
                    if f and f.resolve().is_relative_to(root.resolve()) and f.is_file() and not f.is_symlink() and f.stat().st_size==ref['bytes']:
                        verified_model=1
                    else:model_state='WEIGHTS_MISSING_OR_CHANGED'
                if operation!='EXPERIMENT_TRAIN' and term:
                    tc=legacy_context(dict(project_id=pid,run_id=r['run_id'],operation='EXPERIMENT_TRAIN',target=t)).to_dict()
                    staged.append(dict(common,context=tc,state=model_state,compute=(term.get('dose') or {}).get('total'),
                        verified=verified_model,verification_basis='SAVED_RECEIPT'))
                if operation=='EXPERIMENT_TRAIN':
                    verified=verified_model;state=model_state
                    compute=(term.get('dose') or {}).get('total') if term else progress.get('update',progress.get('completed'))
                elif operation=='CHECK_EXPERIMENT':
                    verified=sum(row['target']==t for row in checks['rows']) if checks is not None else None
                    compute=verified
                    if checks3d is not None:
                        cc=legacy_context(dict(project_id=pid,run_id=r['run_id'],operation='CHECK_EXPERIMENT_3D',target=t)).to_dict()
                        count=sum(row['target']==t for row in checks3d['rows'])
                        staged.append(dict(common,context=cc,state=state,compute=count,verified=count,verification_basis='SAVED_RECEIPT'))
                else:
                    selected=[row for row in application.get('rows',[]) if row['target']==t] if application else []
                    verified=sum(bool(row.get('verification_complete')) for row in selected) if selected else None
                    compute=sum(bool(row.get('computational_complete')) for row in selected) if selected else None
                staged.append(dict(common,context=ctx,state=state,compute=compute,verified=verified,verification_basis='SAVED_RECEIPT'))
            # Saved remote jobs remain visible even when the server is unavailable.
            for remote in [root/'remote-state.json',*sorted(root.glob('remote-check-*.json')),*sorted(root.glob('remote-apply-*.json'))]:
                if not remote.is_file():continue
                saved=read_json(remote)
                for key,job in saved.get('jobs',{}).items():
                    ctx=legacy_context(dict(project_id=pid,run_id=r['run_id'],operation=job.get('operation'),target=job.get('target'),command_id=job['id'])).to_dict()
                    staged.append(dict(context=ctx,project_title=titles,directory=member['directory'],location='SERVER',
                        state=job.get('server_state','OUTCOME_UNKNOWN'),compute=None,verified=1 if job.get('received') else None,
                        legacy=True,run_path=str(root),managed_route=bool(intent),experiment_root=str(experiment) if experiment else None,run_projection=True,
                        reason=(job.get('failure') or {}).get('message')))
            result.extend(staged)
        except (OSError,ValueError,KeyError,TypeError,RemoteError,RouteError):
            for t in r['targets'] or [None]:
                ctx=legacy_context(dict(project_id=None,run_id=r['run_id'],operation='EXPERIMENT_TRAIN',target=t)).to_dict()
                result.append(dict(context=ctx,project_title=registry['title'],directory=str(experiment_root or root),
                    location='UNKNOWN',state='ORIGIN_UNAVAILABLE',compute=None,verified=None,legacy=True,run_path=str(root),
                    managed_route=bool(entry),experiment_root=str(experiment_root) if experiment_root else None,run_projection=True))
            continue
    return result


def read_rows(paths,registry=None,cache=None,*,experiment_root=None):
    from .operation_context import Journal
    rows=[];locations={}
    for path,title in paths.items():
        for row in Journal(path).list():rows.append(dict(row,project_title=title,directory=path,location='LOCAL'))
        rows+=legacy_jobs(path,title)
    if registry:
        locations={pid:p for pid,p in registry['projects'].items()}
        rows+=experiment_rows(registry,experiment_root)
    for file in (Path(cache) if cache else default_cache()).joinpath('operation-queue-v1').glob('*.json'):
        if file.stat().st_size>16*1024**2:continue
        try:value=json.loads(file.read_text())
        except (OSError,ValueError):continue
        member=locations.get(value.get('project_id'))
        if not member:continue
        for r in value.get('rows',[]):rows.append(dict(r,project_title=member['title'],directory=member['directory'],server_state=r['state'],state='OUTCOME_UNKNOWN' if r['state']=='OUTCOME_UNKNOWN' else 'STALE',snapshot_only=True))
    return rows


def row_key(row):
    c=row['context']
    return (row.get('server_id'),row.get('workspace_id'),row.get('remote_job_id')) if row.get('remote_job_id') else ('LOCAL',c.get('dispatch_key') or c['id'])
