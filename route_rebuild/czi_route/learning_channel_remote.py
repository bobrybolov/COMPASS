"""Bounded typed server transport for M06a CHECK. No training inputs."""
from contextlib import contextmanager
import fcntl
from pathlib import Path
import time

from . import learning_channel_validation as V, learning_channel_worker as W
from .analysis_contracts import identity, read
from .core import atomic_json, file_hash
from .remote_contracts import identifier, new_id, require


OPERATION='CHECK_CHANNEL_DENSITY'


def transport_project(plan):
    """Use one stable server project for job/artefact ownership across retries."""
    return min(plan['members'])


def require_scope(plan, auth):
    release = plan['release']
    members = set(plan['members'])
    allowed = set(auth['projects'])
    require(auth['experiment_id']==release['experiment_id'] and release['environment'] in auth['environments']
            and (not allowed or members<=allowed),
            'CHANNEL_CHECK_SERVER_SCOPE','Выбранный состав CHECK не входит в действующее разрешение эксперимента.')


def files(folder,plan):
    from .experiment_manager import checked
    refs={r['source']['data']['file']:r['source']['data'] for r in plan['rows'] if r['source']}
    refs[plan['weights']['file']]=plan['weights']
    return {'pool/'+n:checked(Path(folder)/'pool',ref) for n,ref in refs.items()}


def server(ctx,original):
    from .server.learning import copy_input
    from .server.qualification import require_qualification,runtime_inventory
    from .server.resources import admit
    args=ctx.request['request']
    p=V.read_plan(original)
    experiment=identifier(args['experiment_id'])
    release=p['release']
    require(p['phase']=='CHECK' and p['id']==args['run_id'] and identity(p)==args['plan_sha256']
            and release['experiment_id']==args['experiment_id'] and release['target']==args['target']
            and release['environment']==ctx.request['environment_kind']
            and ctx.request['project_id']==transport_project(p),
            'CHANNEL_WORK_RETURN','Чужой или неподдерживаемый CHECK-пакет.')
    folder=ctx.folder/'density'
    copy_input(ctx,args['plan_file'],folder/'WORK.json')
    expected={'pool/'+p['weights']['file']}|{'pool/'+r['source']['data']['file'] for r in p['rows'] if r['source']}
    require(set(args['files'])==expected,'CHANNEL_WORK_INPUT','В CHECK-пакете недостающие или лишние входы.')
    for n in sorted(expected):
        copy_input(ctx,args['files'][n],folder/n)
    files(folder,p)
    workspace=Path(ctx.request['workspace_root'])
    profile=ctx.request['profile']
    require(args.get('expected_execution_profile_sha256')==identity(profile),'APPLICATION_PROFILE_CHANGED','Профиль CHECK изменился.')
    authorization=read(ctx.folder/'learning-budget.json') if (ctx.folder/'learning-budget.json').is_file() else None
    if authorization:
        require(authorization['run_id']==p['id'] and authorization['plan_sha256']==identity(p),
                'LEARNING_BUDGET_SCOPE','Чужое продление CHECK.')
    deadline=authorization['deadline'] if authorization else args['deadline']
    real=release['environment']=='REAL'
    runtime=sidecar=lease=None
    if real:
        require_qualification(workspace,profile,OPERATION)
        runtime=runtime_inventory(profile)
        method=((release['assembly'] or {}).get('profiles',{}).get(release['target']) or {}).get('method')
        if method=='U0':
            from .server.xy_volume_preflight import require_cpu_qualification
            cpu=next((r for r in read(workspace/'profiles.json') if r.get('device')=='cpu' and
                       'ASSEMBLE_XY_3D' in r.get('operations',[])),None)
            require(cpu,'XV_CPU_REQUIRED','Для CHECK нужен CPU-профиль uSegment3D.')
            require_cpu_qualification(workspace,cpu,'ASSEMBLE_XY_3D')
            sidecar=cpu['useg_python']
            lease,_=admit(workspace,cpu,'ASSEMBLE_XY_3D')
    def boundary():
        ctx.boundary()
        if time.time()>=deadline:
            from .server.control import Boundary
            raise Boundary('PAUSED')
    try:
        report=W.execute(folder,runtime=runtime,execution_profile=profile if real else None,useg_python=sidecar,
            cache=workspace/'channel-density-predictions'/experiment,boundary=boundary,
            progress=lambda done,total:ctx.progress(stage='CHECK_CHANNEL',completed=done,total=total))
    finally:
        if lease:
            lease.close()
    returned=[folder/'WORK.json',folder/'REPORT.json']
    for slot in report['units']:
        returned.extend([folder/'units'/slot/'unit.json',folder/'units'/slot/'labels.ome.tif'])
    return dict(operation=OPERATION,target=release['target'],run_id=p['id'],plan_sha256=identity(p),
                report_sha256=file_hash(folder/'REPORT.json'),state=report['state'],scientific_qualification=False,
                output_files=[ctx.output(f) for f in returned])


def connect(root,cfg,project_id):
    from .remote_connection import Tunnel
    from .remote_client import Client
    from .remote_contracts import RemoteError
    tunnel=None;url=cfg['url']
    try:
        if cfg['mode']=='SSH':
            tunnel=Tunnel(cfg['ssh'],Path(root)/'check-ssh.log')
            url=tunnel.start()
        client=Client(url,Path(cfg['token_file']).expanduser().read_text().strip(),Path(root)/'remote-client',
                      expected_server=cfg['expected_server'],expected_workspace=cfg['expected_workspace'])
        client.connect()
        require(cfg['mode']!='LOOPBACK_TEST' or client.snapshot['test_server'],'TEST_SERVER_REQUIRED','Это не тестовый сервер.')
        from .server.qualification import code_identity
        require(client.expected_source==code_identity() and 'APPLICATION_CAPACITY_V1' in client.snapshot['capabilities'],
                'APPLICATION_SERVER_VERSION','Нужна совместимая сборка серверной очереди.')
        marker=Path(root)/'check-project.json'
        if marker.is_file():
            pending=read(marker)['command']
            if any(v['payload']['command_id']==pending for v in client.pending_commands(project_id)):
                client.reconcile(pending)
        try:
            project=client.request('GET','/v1/projects/'+project_id)
        except RemoteError as error:
            if error.code not in ('PROJECT_NOT_FOUND','NOT_FOUND'):
                raise
            if not marker.exists():
                atomic_json(marker,dict(command=new_id()))
            cid=read(marker)['command']
            if client.command_path(cid).exists():
                client.reconcile(cid)
            client.import_project(dict(schema='compass.project-snapshot/1',project_id=project_id,
                  title='COMPASS CHECK '+project_id,biological_n=1,source_revision=0,records=[]),command_id=cid)
            project=client.request('GET','/v1/projects/'+project_id)
        return client,project,tunnel
    except BaseException:
        if tunnel:
            tunnel.close()
        raise


@contextmanager
def check_lease(folder):
    path = Path(folder)/'remote-check.lock'
    require(not path.is_symlink(),'CHANNEL_WORK_BUSY','Недопустимая блокировка серверного CHECK.')
    with path.open('a+b') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            require(False,'CHANNEL_WORK_BUSY','Эта проверка уже обслуживается.')
        yield


def drive(root,folder,auth,info):
    with check_lease(folder):
        return _drive(root,folder,auth,info)


class ReceiveBoundary:
    def __init__(self,deadline,pause):
        self.deadline=deadline
        self.pause=pause

    def is_set(self):
        return time.time()>=self.deadline or self.pause is not None and self.pause.is_set()


def _drive(root,folder,auth,info,*,pause=None,received=None):
    """One poll or one accepted result. Same command survives an unknown ACK."""
    from .learning_remote import submit
    from .experiment_onboarding import authority, checked_authority, context
    from shutil import disk_usage
    from .experiment_onboarding_contracts import disk_gate
    from .server.control import Boundary
    p=V.read_work(folder);release=p['release'];pid=transport_project(p)
    require_scope(p,auth)
    state_snapshot, manager, _ = context(root, writing=True)
    cfg=read(checked_authority(root,auth,state_snapshot,manager))
    deadline=auth['execution']['deadline']
    state=auth['intent'] if auth['intent']=='CANCEL' or time.time()<deadline else 'PAUSE'
    if state=='RUN' and pause is not None and pause.is_set():
        state='PAUSE'
    marker=folder/'remote-commands'/'check.json'
    if state!='RUN' and not (info.get('job') or marker.is_file()):
        info['state']='CANCELLED' if state=='CANCEL' else 'PAUSED'
        return
    client,project,tunnel=connect(folder,cfg,pid)
    try:
        environment=release['environment']
        profiles=[v for v in client.snapshot['profiles'] if v.get('qualified') and OPERATION in v['operations']
                  and v['environment_kind']==environment and (environment!='REAL' or v.get('device')=='cuda')]
        require(profiles,'CHECK_SERVER_PROFILE','Требуется квалифицированный серверный профиль CHECK.')
        profile=sorted(profiles,key=lambda v:v['id'])[0]
        if not info.get('job'):
            if marker.is_file():
                command=read(marker)['command_id']
                if client.command_path(command).is_file():
                    reply=client.reconcile(command)
                    if reply.get('found') is not False:
                        info['job']=reply['id']
                else:
                    lookup=client.request('GET','/v1/commands/'+command)
                    if lookup['found']:
                        info['job']=lookup['response']['id']
        if not info.get('job'):
            if state!='RUN':
                if state=='CANCEL':
                    info['state']='CANCELLED'
                return
            V.current_check(root,p)
            inputs=files(folder,p)
            placement=client.request('GET','/v1/application-capacity')
            available=min(disk_usage(folder).free,placement['storage']['free_bytes'])
            unique={file_hash(path):path.stat().st_size for path in inputs.values()}
            blocked,reason=disk_gate(0,available,False,auth['execution']['resources'],
                                     next_bytes=2*sum(unique.values()))
            if blocked:
                info['state']=reason
                return
            request=dict(experiment_id=release['experiment_id'],run_id=p['id'],target=release['target'],
                plan_file='WORK.json',plan_sha256=identity(p),files={n:n for n in inputs},deadline=deadline,source_id=None,
                expected_execution_profile_sha256=profile['profile_sha256'])
            def boundary(*_):
                if (authority(root) or {}).get('id')!=auth['id'] or time.time()>=deadline or (
                        pause is not None and pause.is_set()):
                    raise Boundary('PAUSED')
            try:
                reply=submit(client,project,profile,folder,'check',OPERATION,dict(inputs,**{'WORK.json':folder/'WORK.json'}),
                             request,environment=environment,progress=boundary)
            except Boundary:
                return
            info['job']=reply['id']
        job=client.request('GET','/v1/jobs/'+info['job'])
        info['state']=job['state']
        info['progress']=job.get('progress')
        info['error']=job.get('error')
        if state!='RUN' and (job['state'] in ('RUNNING','QUEUED','WAIT_RESOURCE','LAUNCHING') or
                             state=='CANCEL' and job['state'] in ('PAUSED','PAUSING','INTERRUPTED')):
            client.control(info['job'],state)
        elif state=='RUN' and job['state'] in ('PAUSED','INTERRUPTED'):
            marker=read(folder/'remote-commands'/'check.json')
            before=(job.get('learning_budget') or {}).get('deadline',marker['args']['deadline'])
            if before<deadline and auth['extensions']:
                name=folder/('extend-'+str(len(auth['extensions']))+'.json')
                if not name.exists():
                    atomic_json(name,dict(command_id=new_id(),deadline=deadline,expected_deadline=before))
                client.request('POST','/v1/jobs/'+info['job']+'/learning-budget',read(name))
            client.control(info['job'],'RESUME')
        elif job['state']=='SUCCEEDED' and state=='RUN':
            result=job['result']
            require(result['plan_sha256']==identity(p) and result['operation']==OPERATION,
                    'CHANNEL_WORK_RETURN','Сервер вернул другое задание.')
            items=[]
            for item in result['artifacts']:
                name=item['name'].removeprefix('density/')
                require(name in ('WORK.json','REPORT.json') or name.startswith('units/'),'CHANNEL_WORK_RETURN','Посторонний файл CHECK.')
                items.append(dict(item,export_path=name))
            dest=folder/'incoming'
            boundary=ReceiveBoundary(deadline,pause)
            have=client.download_many(pid,items,dest,workers=2,cancel=boundary,progress=received)
            if boundary.is_set():
                info['state']='PAUSED'
                return
            if (authority(root) or {}).get('id')!=auth['id']:
                info['state']='PENDING'
                return
            require(have['state']=='RECEIVED' and not have.get('errors'),'CHANNEL_WORK_RETURN','CHECK получен частично.')
            require(file_hash(dest/'REPORT.json')==result['report_sha256'],'CHANNEL_WORK_RETURN','Изменён отчёт CHECK.')
            W.transfer(dest,folder,receiving=True)
            info['receipt']=V.publish(root,folder)['id']
            info['state']='LOCAL_CHECK_VERIFIED'
    finally:
        if tunnel:
            tunnel.close()


def run(root, folder, *, pause, progress=lambda *_:None, received=None):
    """Drive an explicitly requested CHECK using the existing experiment policy."""
    with check_lease(folder):
        return _track(root,folder,pause,progress,received)


def _track(root,folder,pause,progress,received):
    from .experiment_onboarding import authority
    plan = V.read_work(folder)
    initial = authority(root)
    require(initial and initial['intent']=='RUN','CHANNEL_CHECK_SERVER_SCOPE',
            'Подключите и разрешите сервер в очереди эксперимента.')
    require_scope(plan,initial)
    policy = initial['execution']['policy_id']
    info = dict(state='PENDING')
    while True:
        current = authority(root)
        require(current and current['execution']['policy_id']==policy,'CHANNEL_CHECK_SERVER_SCOPE',
                'Изменилась политика сервера. Прежнее задание сохранено.')
        stopping = pause.is_set() or current['intent']!='RUN' or time.time()>=current['execution']['deadline']
        _drive(root,folder,current,info,pause=pause,received=received)
        remote = info.get('progress') or {}
        done, total = (remote.get(k) for k in ('completed','total'))
        if type(done) is int and type(total) is int and 0<=done<=total:
            progress(done,total)
        status = info['state']
        if status in ('LOCAL_CHECK_VERIFIED','FAILED','CANCELLED','WAIT_DISK_RESERVE','WAIT_RETURN_BACKLOG'):
            return info
        stopping = stopping or pause.is_set() or time.time()>=current['execution']['deadline']
        if stopping and (not info.get('job') or status in ('PAUSED','INTERRUPTED','SUCCEEDED')):
            return dict(info,state='PAUSED')
        time.sleep(.4)
