"""Owned common-Z preparation, execution, pause/reopen and atomic publication."""
import argparse
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from contextlib import ExitStack
import time

from . import experiment_manager as E, experiment_state as S
from . import learning_z as Z, learning_observed as O
from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS, MODEL_SHA256, atomic_json, file_hash
from .remote_contracts import digest, read_json, require
from .xy_protocol import PROFILE

PLAN='compass.experiment-z-generation/2'
DEFAULT_SECONDS=7200
TERMINAL=('FROZEN','NO_ADMISSIBLE_METHOD','CANCELLED','STALE_INPUT')
SIDECAR='/home/ivan/Projects/czi-route-rebuild-20261028/environments/useg-017-py312-v1/bin/python'
BASE_DEFAULT=Path.home()/'.local/share/compass-czi63x/model-inputs/cpsam_v2-0f1cc3f7ecdd8a03/cpsam_v2'


def _source():
    from .server.qualification import code_identity
    return code_identity()


def worker_python(environment, archive=False):
    if environment=='REAL' and not archive:
        return Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'
    return Path(sys.executable)


def runtime(useg_python, neural):
    from .xy_volume_useg import verify_environment
    from .xy_volume_runtime import runtime as assembly_runtime
    from scipy.optimize import milp
    require(callable(milp),'XZ_G1_ENVIRONMENT','Нет MILP для G1.')
    verify_environment(useg_python)
    value=dict(assembly={m:assembly_runtime(m,useg_python) for m in Z.S.METHODS},source_hash=_source())
    if neural:
        from .full_cellpose import runtime_check
        value['neural']=runtime_check(2)
    else:value['neural']=dict(device='cpu',fixture='ANALYTICAL_NOT_CPSAM')
    return value


def probe(python,useg_python,neural):
    require(Path(python).is_file(),'XZ_PYTHON','Выберите совместимую вычислительную среду Python.')
    source=Path(__file__).resolve().parents[1]
    cmd=[str(python),'-B','-c',
         'import sys,json;sys.path.insert(0,sys.argv[1]);from czi_route.learning_z_jobs import runtime;print(json.dumps(runtime(sys.argv[2],sys.argv[3]=="1")))',
         str(source),str(useg_python),'1' if neural else '0']
    result=subprocess.run(cmd,capture_output=True,text=True,timeout=150,
        env=dict(os.environ,PYTHONNOUSERSITE='1',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='2'))
    require(result.returncode==0,'XZ_RUNTIME','Не подтверждены все три метода и среда BASE.',
            detail=result.stderr[-2500:] or result.stdout[-1000:])
    import json
    value=json.loads(result.stdout.splitlines()[-1])
    require(value['source_hash']==_source(),'XZ_SOURCE_CHANGED','Среда импортирует другую сборку COMPASS.')
    return value


def _archive_index(archive, rosters):
    """Only address exact neutral TRAIN input manifests, not CHECK arrays."""
    from . import xy_volume_input as I
    root=Path(archive).expanduser().resolve()
    require(root.is_dir(),'XZ_ARCHIVE','Выберите папку принятых BASE XY TRAIN.')
    by_key={(f['source']['project_id'],f['source']['scene_id'],t):f for t,r in rosters.items() for f in r['fields']}
    result={};runtimes={}
    from .learning_route import ANALYTICAL_BASE
    for path in sorted(root.rglob('input.json')):
        if path.is_symlink() or not path.resolve().is_relative_to(root):continue
        try:v=read_json(path)
        except (OSError,ValueError):continue
        if v.get('schema')!=I.SCHEMA or v.get('role')!='TRAIN':continue
        key=tuple(v.get(k) for k in ('project_id','scene_id','target'))
        f=by_key.get(key)
        if f is None:continue
        src=f['source'];pv=v['provenance'];expected=MODEL_SHA256 if src['environment']=='REAL' else ANALYTICAL_BASE
        if (v.get('environment_kind')!=src['environment'] or pv.get('mode')!='BASE'
                or v.get('grid')!=f['core_grid'] or pv.get('model_input_sha256')!=f['core_W_sha256']
                or pv.get('preparation_sha256')!=f['preparation_sha256']
                or pv.get('weights_sha256')!=expected or pv.get('inference_profile_sha256')!=digest(PROFILE)):
            continue
        data,arrays=I.read(path)
        require(I.image_hash(arrays['observation_support'])==f['support_sha256']
                and data['provenance']['model_runtime'].get('state')==('KNOWN' if src['environment']=='REAL' else 'SYNTHETIC_ANALYTICAL'),
                'XZ_ARCHIVE','Кэш BASE без проверенной опоры или runtime.')
        rt=pv['model_runtime'];t=src['target']
        require(t not in runtimes or runtimes[t]==rt,'XZ_BASE_RUNTIME','Архив содержит разные среды BASE одного канала.')
        runtimes[t]=rt
        sid=f['source_id'];item=dict(path=str(path),sha256=file_hash(path),content=I.content_identity(path))
        if sid in result:require(result[sid]['content']==item['content'],'XZ_ARCHIVE_CONFLICT','Несколько несовместимых BASE для TRAIN.')
        else:result[sid]=item
    require(set(result)=={f['source_id'] for f in by_key.values()},'XZ_ARCHIVE_INCOMPLETE',
            'Архив не содержит совместимых BASE XY всех заявленных TRAIN. Новый inference не запускается скрыто.')
    return result,runtimes


def preview(experiment,*,targets=TARGETS,project_ids=None,environment='REAL',extent=O.CONTEXT,
            python=None,useg_python=SIDECAR,base_path=None,archive=None,maximum_seconds=DEFAULT_SECONDS):
    experiment=Path(experiment).resolve()
    view=Z.preview(experiment,targets=targets,project_ids=project_ids,environment=environment,extent=extent)
    view['plan']=None
    if not view['ready']:return view
    try:
        require(type(maximum_seconds) is int and 60<=maximum_seconds<=604800,'XZ_BUDGET','Нужен явный общий лимит.')
        S.writable(S.read(experiment),experiment)
        py=str(Path(python or worker_python(environment,bool(archive))).expanduser().absolute())
        up=str(Path(useg_python).expanduser().absolute())
        actual=probe(py,up,environment=='REAL' and not archive)
        rosters=view['rosters'];archives={};runtimes={};base=None
        if archive:
            archives,runtimes=_archive_index(archive,rosters)
        elif environment=='REAL':
            from .learning_catalog_contracts import pointer
            base=pointer(base_path or BASE_DEFAULT)
            require(base['sha256']==MODEL_SHA256,'XZ_BASE','Нужны исходные cpsam v2.')
        if not archive:runtimes={t:actual['neural'] for t in view['targets']}
        bytes_=sum(f['source']['data']['bytes']+int(__import__('math').prod(f['core_grid']['shape_zyx']))*32
                   for r in rosters.values() for f in r['fields'])+(base['bytes'] if base else 0)+64*1024**2
        available=shutil.disk_usage(experiment).free
        require(available>=bytes_,'XZ_DISK','Недостаточно диска для безопасной калибровки.')
        state=S.read(experiment)
        p=sealed(dict(schema=PLAN,experiment_id=view['experiment_id'],scope=view['scope'],members=view['members'],
            environment=environment,targets=view['targets'],extent=extent,rosters=rosters,python=py,useg_python=up,
            base=base,archives=archives,base_runtimes=runtimes,runtime=actual,source_hash=actual['source_hash'],
            authority=dict(id=state['authority_id'],epoch=state['authority_epoch']),maximum_seconds=maximum_seconds,
            expected_units=view['expected_units'],disk_estimate=bytes_,CHECK_arrays_read=0))
        view.update(plan=p,ready=True,available_bytes=available,estimated_bytes=bytes_)
    except (Z.ERRORS+(subprocess.SubprocessError,)) as e:
        view['blockers'].append(dict(code=getattr(e,'code','XZ_RUNTIME'),reason=str(e),project_id=None,target=None))
        view['ready']=False
    return view


def _validate_plan(p):
    verify_sealed(p,PLAN)
    require(p['CHECK_arrays_read']==0 and p['targets']==[t for t in TARGETS if t in p['rosters']]
            and set(p['targets'])==set(p['base_runtimes'])==set(p['rosters'])
            and p['extent'] in O.EXTENTS and p['scope'] in ('ALL_ACTIVE','SELECTED')
            and p['runtime']['source_hash']==p['source_hash']
            and set(p['runtime']['assembly'])==set(Z.S.METHODS),
            'XZ_GENERATION','Неверный замороженный план общего Z.')
    ids=[]
    for t,r in p['rosters'].items():
        Z.validate_roster(r)
        require(r['experiment_id']==p['experiment_id'] and r['target']==t and r['members']==p['members']
                and r['environment']==p['environment'] and r['application_extent']==p['extent'],
                'XZ_GENERATION','Чужая область TRAIN.')
        ids.extend(f['source_id'] for f in r['fields'])
    require(p['expected_units']==len(ids) and len(ids)==len(set(ids))
            and (not p['archives'] or set(p['archives'])==set(ids) and p['base'] is None),
            'XZ_GENERATION','Не все TRAIN входят в generation.')
    return p


def _live(experiment,p,*,all_active=True):
    state=S.read(experiment);S.writable(state,experiment)
    require((state['authority_id'],state['authority_epoch'])==(p['authority']['id'],p['authority']['epoch']),
            'XZ_AUTHORITY','Изменилось право записи эксперимента.')
    if all_active and p['scope']=='ALL_ACTIVE':
        require(Z.active_projects(E.read(experiment),p['environment'])==sorted(p['members']),
                'LEARNING_ASSEMBLY_STALE','Добавлен или архивирован проект. Для полного состава нужна новая калибровка.')
    return Z.fresh_rosters(experiment,p['rosters'])


def _freeze_source(experiment,pool,source,field):
    from .learning_catalog_contracts import capture_closure,read_evidence
    from .learning_data import arrays
    capture_closure(experiment,pool,source)
    data=E.capture(pool,E.checked(experiment,source['data']),expected_sha256=source['data']['sha256'])
    require(data==field['source']['data'],'XZ_GENERATION','Чужая копия TRAIN.')
    if source['environment']=='REAL':
        proof=read_evidence(pool,source);refs=list(proof['files']) if proof else []
        if not proof:
            for name in ('W','context_W','preparation_manifest'):
                f=(source.get('origin') or {}).get('files',{}).get(name)
                require(f,'LEARNING_NORMALIZATION_EVIDENCE','Нет сохранённого доказательства W и области её нормирования.')
                refs.append(E.capture(pool,Path(f['path']),expected_sha256=f['sha256']))
        from .learning_route_calibration import _source as verified_normalization
        verified_normalization(pool,dict(envelope_closure={source['target']:refs}),source)
    image,gt,support=arrays(pool,source);w,sup,g=O.neutral(pool,source,O.CORE)
    require(g==field['core_grid'] and Z.I.image_hash(w)==field['core_W_sha256']
            and Z.I.image_hash(gt)==field['GT_array_sha256'] and Z.I.image_hash(sup)==field['support_sha256'],
            'XZ_GENERATION','Не совпали W/GT/support сохранённого TRAIN.')


def freeze(experiment,p):
    from .learning_channel_worker import writer
    from .learning_catalog_contracts import verify_pointer
    from .learning_route import ANALYTICAL_BASE
    from . import xy_volume_input as I
    experiment=Path(experiment).resolve();p=_validate_plan(p)
    require(_source()==p['source_hash'],'XZ_SOURCE_CHANGED','Нужна исходная сборка COMPASS.')
    _live(experiment,p)
    parent=experiment/'common-z'/'generations';parent.mkdir(parents=True,exist_ok=True)
    folder=parent/p['id']
    with writer(parent):
        if (folder/'plan.json').is_file():
            require(read_plan(folder)==p,'XZ_GENERATION','Чужая сохранённая generation.')
            return folder
        require(not folder.exists(),'XZ_GENERATION','Незавершённая папка требует отдельной сверки.')
        with TemporaryDirectory(dir=parent,prefix='freeze-') as temp:
            stage=Path(temp)/p['id'];stage.mkdir();pool=stage/'pool';pool.mkdir()
            value=E.read(experiment)
            for t,r in p['rosters'].items():
                for f in r['fields']:
                    src=value['sources'][f['source_id']]
                    _freeze_source(experiment,pool,src,f)
                    if f['source_id'] in p['archives']:
                        a=p['archives'][f['source_id']];path=Path(a['path']);v=I.read(path,False)
                        require(file_hash(path)==a['sha256'] and I.content_identity(path)==a['content'],
                                'XZ_ARCHIVE','Изменён принятый кэш BASE.')
                        dest=stage/'archive'/f['source_id'];dest.mkdir(parents=True)
                        for name in ('input.json','commit.json',*v['files']):
                            require(not (path.parent/name).is_symlink(),'XZ_ARCHIVE','Недопустимая ссылка кэша.')
                            shutil.copyfile(path.parent/name,dest/name)
                        require(I.content_identity(dest/'input.json')==a['content'],'XZ_ARCHIVE','Кэш изменился при копировании.')
            if p['base']:
                E.capture(pool,verify_pointer(p['base']),expected_sha256=MODEL_SHA256)
            elif not p['archives']:
                atomic_json(stage/'analytical-base.json',dict(level=0.,fixture=True,model_kind='NOT_CPSAM'))
                E.capture(pool,stage/'analytical-base.json',expected_sha256=ANALYTICAL_BASE)
            _live(experiment,p)
            atomic_json(stage/'plan.json',p)
            atomic_json(stage/'state.json',dict(state='READY',generation_id=p['id'],channels={},at=time.time()))
            atomic_json(stage/'control.json',dict(intent='PAUSE',sequence=0))
            os.replace(stage,folder)
    return folder


def read_plan(root):
    root=Path(root);p=_validate_plan(read_json(root/'plan.json'))
    require(root.name==p['id'],'XZ_GENERATION','Чужая папка generation.')
    return p


def _experiment(root):return Path(root).resolve().parents[2]


def list_generations(experiment):
    rows=[]
    for folder in sorted((Path(experiment)/'common-z'/'generations').glob('*')):
        if not (folder/'plan.json').is_file():continue
        try:
            p=read_plan(folder);s=read_json(folder/'state.json')
            rows.append(dict(id=p['id'],state=s['state'],targets=p['targets'],members=p['members'],extent=p['extent'],at=s.get('at',0)))
        except Z.ERRORS as error:
            rows.append(dict(id=folder.name,state='INVALID',targets=[],members={},extent=None,at=0,reason=str(error)))
    return sorted(rows,key=lambda r:(r['at'],r['id']),reverse=True)


def status(root):
    root=Path(root);p=read_plan(root);state=read_json(root/'state.json')
    require(state['generation_id']==p['id'],'XZ_GENERATION','Чужое состояние калибровки.')
    reports={}
    for t in p['targets']:
        path=root/'reports'/(t+'.json')
        if path.is_file():
            r=Z.validate_report(read_json(path));binding=r['binding']
            require(binding['roster']==p['rosters'][t] and binding['runtimes']==p['runtime']['assembly']
                    and binding['base_runtime']==O.runtime_descriptor(p['base_runtimes'][t],p['environment']),
                    'XZ_GENERATION','Чужой отчёт сохранённой калибровки.')
            reports[t]=r
    set_path=root/'frozen'/'selected-set.json'
    selected=Z.read_set(set_path) if set_path.is_file() else None
    if selected:
        require(state['state'] not in ('CANCELLED','STALE_INPUT','NO_ADMISSIBLE_METHOD')
                and set(reports)==set(p['targets']) and selected['targets']==p['targets']
                and selected['scope']==p['scope'] and selected['members']==p['members']
                and all(selected['profiles'][t]==Z.materialize(reports[t]) for t in p['targets']),
                'XZ_GENERATION','Чужой или несогласованный commit общего Z.')
        # A crash just after the atomic selected-set rename cannot repeat a
        # committed calibration. The file is the publication barrier.
        state=dict(state,state='FROZEN')
    else:
        require(state['state']!='FROZEN','XZ_GENERATION','Нет атомарного selected-set commit.')
    b=read_json(root/'budget.json') if (root/'budget.json').exists() else None
    active=False if state['state'] in TERMINAL else _active(root)
    if not active and state['state']=='RUNNING':state=dict(state,state='INTERRUPTED_RECONCILED')
    return dict(plan=p,state=state,reports=reports,selected=selected,selected_path=str(set_path) if selected else None,
                budget=b,remaining=max(0,b['deadline']-time.time()) if b else None,active=active)


class Hold(Exception):
    def __init__(self,state):self.state=state


def _budget(root,p):
    path=Path(root)/'budget.json'
    if not path.exists():
        now=time.time();atomic_json(path,dict(started_at=now,deadline=now+p['maximum_seconds'],extensions=[]))
    return read_json(path)


def _owned(root,name):
    return (Path(root)/name).open('a+b')


def _active(root):
    root=Path(root)
    if (root/'worker.lock').exists():
        with _owned(root,'worker.lock') as f:
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return True
    marker=root/'dispatch-intent.json'
    if marker.is_file():
        from .learning_dispatch import service
        a=read_json(marker).get('active')
        if a:
            live=service(a['unit'],a['system'],_env())
            require(live is not None,'XZ_OUTCOME_UNKNOWN','Состояние прежнего сервиса неизвестно. Повторный запуск удерживается.')
            return live
    return False


def _env():
    uid=os.getuid()
    return dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(uid),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(uid)+'/bus')


def _set_control(root,intent):
    require(intent in ('RUN','PAUSE','CANCEL'),'XZ_CONTROL','Неизвестное действие.')
    with _owned(root,'control.lock') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        prior=read_json(Path(root)/'control.json')
        require(read_json(Path(root)/'state.json')['state'] not in TERMINAL and not (Path(root)/'frozen/selected-set.json').exists(),
                'XZ_TERMINAL','Завершённую калибровку не переисполняют.')
        require(prior['intent']!='CANCEL' or intent=='CANCEL','XZ_CANCELLED','Отменённый запуск не возобновляется.')
        atomic_json(Path(root)/'control.json',dict(intent=intent,sequence=prior['sequence']+1))


def control(root,intent):
    root=Path(root);p=read_plan(root);state=read_json(root/'state.json')
    require(intent in ('PAUSE','CANCEL') and state['state'] not in TERMINAL,'XZ_CONTROL','Завершённый запуск не меняется.')
    with _owned(root,'route-dispatch.lock') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        _set_control(root,intent)
        if not _active(root):
            live=read_json(root/'state.json')
            if live['state'] not in TERMINAL and not (root/'frozen/selected-set.json').exists():
                atomic_json(root/'state.json',dict(live,state='CANCELLED' if intent=='CANCEL' else 'PAUSED',at=time.time()))


def launch(root,*,extend_seconds=None):
    root=Path(root);p=read_plan(root)
    require(_source()==p['source_hash'],'XZ_SOURCE_CHANGED','Нужна исходная сборка COMPASS.')
    _live(_experiment(root),p)
    with _owned(root,'route-dispatch.lock') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        require(not _active(root),'XZ_ALREADY_RUNNING','Калибровка уже выполняется.')
        state=status(root)['state']
        require(state['state'] not in TERMINAL,'XZ_TERMINAL','Завершённую калибровку не переисполняют.')
        b=_budget(root,p)
        if extend_seconds is not None:
            require(type(extend_seconds) is int and 60<=extend_seconds<=604800,'XZ_BUDGET','Неверное продление.')
            now=time.time();b['extensions'].append(dict(previous_deadline=b['deadline'],at=now,seconds=extend_seconds))
            b['deadline']=max(now,b['deadline'])+extend_seconds;atomic_json(root/'budget.json',b)
        require(b['deadline']>time.time(),'XZ_LIMIT','Общий лимит исчерпан. Продлите его явно.')
        _set_control(root,'RUN')
        unit='compass-common-z-'+p['id'][:20]+'-s'+str(read_json(root/'control.json')['sequence'])
        system=os.getuid()==0
        source=str(Path(__file__).resolve().parents[1]);entry=root/'worker-entry.py'
        code='import sys\nsys.path.insert(0,'+repr(source)+')\nfrom czi_route.learning_z_jobs import run\nrun('+repr(str(root.resolve()))+')\n'
        from .core import atomic_bytes
        if entry.exists():require(entry.read_text()==code,'XZ_SOURCE_CHANGED','Изменён путь immutable-сборки.')
        else:atomic_bytes(entry,code.encode())
        command=['systemd-run']+([] if system else ['--user'])+['--unit='+unit,
            '--property=KillMode=control-group','--property=TimeoutStopSec=60','--property=MemoryMax=6G',
            '--property=MemorySwapMax=2G','--property=CPUQuota=200%','--property=Nice=10',
            '--property=RuntimeMaxSec='+str(max(60,int(b['deadline']-time.time())+60)),
            '--setenv=PYTHONNOUSERSITE=1','--setenv=OPENBLAS_NUM_THREADS=1','--setenv=OMP_NUM_THREADS=2',
            '--setenv=PYTHONPATH='+source]
        if 'HOME' in os.environ:command.append('--setenv=HOME='+os.environ['HOME'])
        command.extend([p['python'],'-B',str(entry)])
        from .learning_dispatch import dispatch
        dispatch(root,command,dict(operation='COMMON_Z',unit=unit,system=system,python=p['python']),_env())
        return unit


def run(root,*,progress=lambda **kw:None):
    """An owner-only local CPU generation; no real remote dispatch."""
    root=Path(root);p=read_plan(root);experiment=_experiment(root)
    require(_source()==p['source_hash'] and Path(sys.executable).absolute()==Path(p['python']).absolute(),
            'XZ_SOURCE_CHANGED','Нужна исходная сборка и вычислительная среда.')
    require(read_json(root/'control.json')['intent']=='RUN','XZ_WAIT_START','Перед вычислением нужен явный запуск.')
    with _owned(root,'worker.lock') as lock, ExitStack() as resources:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state=read_json(root/'state.json')
        if state['state'] in TERMINAL or (root/'frozen/selected-set.json').exists():return status(root)
        budget=_budget(root,p);pool=root/'pool';channels=state.get('channels',{})
        def save(status_,**kw):
            state.update(state=status_,channels=channels,at=time.time(),**kw);atomic_json(root/'state.json',state)
        def boundary():
            intent=read_json(root/'control.json')['intent']
            if intent=='CANCEL':raise Hold('CANCELLED')
            if intent=='PAUSE':raise Hold('PAUSED')
            if time.time()>=budget['deadline']:raise Hold('PAUSED_LIMIT')
        def update(**kw):
            channels.setdefault(kw['target'],{}).update(kw)
            save('RUNNING');progress(**kw)
        save('RUNNING',reason=None)
        try:
            boundary();_live(experiment,p)
            neural=p['environment']=='REAL' and not p['archives']
            if neural:
                for name in (Path('/home/ivan/.local/share/compass-czi63x/real-training-resource.lock'),Path.home()/'.cache/compass-czi63x/local-adaptive-resources.lock'):
                    name.parent.mkdir(parents=True,exist_ok=True)
                    lease=resources.enter_context(name.open('a+b'))
                    try:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    except BlockingIOError:raise Hold('WAIT_RESOURCE')
            require(runtime(p['useg_python'],neural)==p['runtime'],'XZ_RUNTIME_CHANGED','Изменилась среда алгоритма. Нужна новая generation.')
            from .learning_data import arrays
            from .learning_backend import FullBackend,SyntheticBackend
            from .learning_route import ANALYTICAL_BASE
            data=root/'dataset';data.mkdir(exist_ok=True)
            if not (data/'dataset.json').is_file():atomic_json(data/'dataset.json',dict(targets={}))
            reports={}
            if p['environment']=='SYNTHETIC':
                from .xy_volume_useg import synthetic_generation
                resources.enter_context(synthetic_generation())
            for t,r in p['rosters'].items():
                boundary();pairs={};backend=None;fields=r['fields'];sha=MODEL_SHA256 if p['environment']=='REAL' else ANALYTICAL_BASE
                try:
                    weight=None
                    if not p['archives']:
                        weight=E.checked(pool,dict(file='objects/'+sha,sha256=sha))
                        cls=FullBackend if neural else SyntheticBackend
                        backend=cls(weight,sha,pool,data,t,'XY',p['base_runtimes'][t],boundary=boundary,progress=lambda **_:None)
                    for i,f in enumerate(fields):
                        boundary();src=f['source'];sid=f['source_id']
                        image,truth,sup=arrays(pool,src);g=f['core_grid']
                        require(Z.I.image_hash(image)==f['core_W_sha256'] and Z.I.image_hash(truth)==f['GT_array_sha256'],
                                'XZ_GENERATION','Изменены сохранённые W/GT.')
                        value=O.prediction(experiment/'common-z'/'base-cache',pool,src,O.CORE,sha,PROFILE,p['base_runtimes'][t],
                            backend=backend,weight_path=weight,archive=root/'archive'/sid/'input.json' if sid in p['archives'] else None,
                            boundary=boundary)
                        ref=root/'references'/sid/'reference.json'
                        if not ref.exists():
                            ref.parent.parent.mkdir(parents=True,exist_ok=True)
                            with TemporaryDirectory(dir=ref.parent.parent,prefix='reference-stage-') as tmp:
                                stage=Path(tmp)/'reference'
                                Z.C.write_reference(stage,truth,sup,g,project=src['project_id'],scene=src['scene_id'],
                                    target=t,role='TRAIN',authority=dict(id_scope='PERSISTENT_3D_INSTANCE_IDS',
                                    complete_acquired_core=True,source_sha256=f['GT_sha256']),environment=p['environment'])
                                require(not ref.parent.exists(),'XZ_GT_CHANGED','Незавершённая reference требует сверки.')
                                os.replace(stage,ref.parent)
                        pairs[sid]=(value['path'],ref)
                        update(stage='Z_BASE_TRAIN',target=t,source_id=sid,completed=i+1,total=len(fields),cache_hit=value['cache_hit'])
                finally:
                    if backend is not None:backend.close()
                report=Z.compare(r,pairs,experiment/'common-z'/'selection-cache',python=p['useg_python'],boundary=boundary,progress=update)
                boundary();atomic_json(root/'reports'/(t+'.json'),report);reports[t]=report
                channels[t].update(stage='Z_SELECTED' if report['winner'] else 'NO_ADMISSIBLE_METHOD',winner=report['winner'])
                save('RUNNING')
            boundary()
            try:_live(experiment,p)
            except Z.ERRORS as e:save('STALE_INPUT',reason=str(e));return status(root)
            with _owned(root,'control.lock') as control_lock:
                fcntl.flock(control_lock,fcntl.LOCK_EX);boundary()
                if any(not r['winner'] for r in reports.values()):
                    save('NO_ADMISSIBLE_METHOD',reason='Нет допустимого победителя для каждого выбранного канала.')
                else:
                    Z.freeze(reports,root/'frozen',targets=p['targets'],scope=p['scope'],expected_rosters=p['rosters'])
                    save('FROZEN',reason=None)
        except Hold as error:save(error.state,reason=None)
        except Z.ERRORS as error:save('ERROR',reason=str(error),error_code=getattr(error,'code','XZ_EXECUTION'))
        return status(root)


def main(argv=None):
    parser=argparse.ArgumentParser(description='Common Z, TRAIN only')
    sub=parser.add_subparsers(dest='command',required=True)
    for c in ('run','status','start','pause','cancel'):
        arg=sub.add_parser(c);arg.add_argument('generation',type=Path)
    a=parser.parse_args(argv)
    if a.command=='run':value=run(a.generation)
    elif a.command=='status':value=status(a.generation)
    elif a.command=='start':value=launch(a.generation)
    else:value=control(a.generation,a.command.upper())
    print(value)

if __name__=='__main__':main()
