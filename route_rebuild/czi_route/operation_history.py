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


def read_rows(paths,registry=None,cache=None):
    from .operation_context import Journal
    rows=[];locations={}
    for path,title in paths.items():
        for row in Journal(path).list():rows.append(dict(row,project_title=title,directory=path,location='LOCAL'))
        rows+=legacy_jobs(path,title)
    if registry:
        locations={pid:p for pid,p in registry['projects'].items()}
        for r in registry['runs'].values():
            root=Path(r['path']);plan=root/'plan.json';status=root/'status.json'
            try:p=json.loads(plan.read_text());s=json.loads(status.read_text())
            except (OSError,ValueError):continue
            ids=sorted({x['project_id'] for x in p.get('sources',[])})
            if not ids:continue
            from .experiment_manager import canonical
            pid=canonical(registry,ids[0]);member=locations.get(pid)
            if not member:continue
            rows.append(dict(context=legacy_context(dict(project_id=pid,run_id=r['run_id'],operation='EXPERIMENT_TRAIN')).to_dict(),project_title=' + '.join(sorted({x.get('biological_unit_id',x['project_id']) for x in p['sources']})),directory=member['directory'],location=p.get('execution_location','UNKNOWN'),state=s.get('state','UNKNOWN'),compute=s.get('models'),verified=None,legacy=True,run_path=str(root)))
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
