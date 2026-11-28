"""Source-bound, read-only experiment work outside Qt's Python interpreter.

No inference, Project writer, registry transaction or automatic replay. The
private result is disposable; only the existing explicit freeze/bind writes.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import os,signal,subprocess,sys,time,uuid

from . import __version__
from .analysis_contracts import atomic_json,file_hash,read,require,sealed,verify_sealed

SCHEMA='compass.experiment-read-job/1'
RESULT='compass.experiment-read-result/1'
SUITES=('QUESTION_PREVIEW','PUBLICATION_READ','QUESTION_HISTORY','FULL_RUN')
OPS=(*SUITES,'ANALYSIS_INDEX','ANALYSIS_WORKSPACE','COMPARISON_CONTEXT','FULL_PREVIEW','FULL_RUNS','FULL_PREPARE',
     'FULL_MODEL_REPORTS','FULL_LOCAL_APPLICATION_PREVIEW')


def local_hint(value):
    """Established DEV-share locator hint; readers still verify source hashes."""
    path=Path(value)
    if not path.exists() and str(path).startswith('/Volumes/') and Path('/mnt/mac-volumes').is_dir():
        return Path('/mnt/mac-volumes'+str(path).removeprefix('/Volumes'))
    return path


def source():
    from .server.qualification import code_identity
    return dict(version=__version__,code=code_identity(),python=list(sys.version_info[:3]))


def execute(operation,root,*,boundary=lambda:None,progress=lambda *a:None,**args):
    require(operation in OPS,'D09_READ_SCOPE','Неизвестная операция чтения.')
    require(set(args)=={'QUESTION_PREVIEW':{'request'},'ANALYSIS_INDEX':{'project_id'},'ANALYSIS_WORKSPACE':{'ref'},'COMPARISON_CONTEXT':set(),'PUBLICATION_READ':set(),'QUESTION_HISTORY':{'ref'},
        'FULL_PREVIEW':{'request'},'FULL_RUN':{'run_id'},'FULL_RUNS':set(),
        'FULL_PREPARE':{'request','preview_id'},'FULL_MODEL_REPORTS':{'environment'},
        'FULL_LOCAL_APPLICATION_PREVIEW':{'request','preview_id'}}[operation],
        'D09_READ_SCOPE','Неизвестный состав запроса.')
    with TemporaryDirectory(prefix='compass-experiment-read-') as temp:
        folder=Path(temp);job=sealed(dict(schema=SCHEMA,operation=operation,root=str(Path(root).resolve()),
            args=args,parent=os.getpid(),nonce=uuid.uuid4().hex,source=source()))
        atomic_json(folder/'request.json',job)
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),
                 PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1')
        with (folder/'worker.log').open('w') as log:
            process=subprocess.Popen([sys.executable,'-B','-m',__name__,str(folder)],
                stdout=log,stderr=log,stdin=subprocess.DEVNULL,env=env,start_new_session=True)
            start=time.monotonic();last=None
            try:
                while process.poll() is None:
                    boundary();require(time.monotonic()-start<7200,'D09_READ_TIMEOUT','Истёк лимит чтения; исходный эксперимент сохранён.')
                    path=folder/'progress.json'
                    if path.is_file():
                        stamp=path.stat().st_mtime_ns
                        if stamp!=last:
                            value=read(path);require(value['job']==job['id'],'D09_READ_FOREIGN','Чужой прогресс.')
                            progress(value['current'],value['total'],value['label']);last=stamp
                    time.sleep(.03)
                boundary()
                require((folder/'result.json').is_file(),'D09_READ_FAILED','Процесс чтения завершился без результата.')
                result=verify_sealed(read(folder/'result.json'),RESULT)
                require(result['job']==job['id'] and result['source']==job['source'],'D09_READ_FOREIGN','Ответ другой операции или сборки.')
                require(result['state']=='COMPLETE',result.get('code','D09_READ_FAILED'),result.get('error','Не удалось прочитать данные.'))
                require(process.returncode==0,'D09_READ_FAILED','Процесс чтения не подтвердил завершение.')
                if operation in SUITES:
                    from . import experiment_question as Q
                    from .experiment_numeric_transport import load
                    prepared=load(folder/'numeric',result['numeric_commit_sha256'],result['snapshot_id'])
                    meta=read(folder/'meta.json')
                    require(file_hash(folder/'meta.json')==result['meta_sha256'],'D09_READ_FOREIGN','Изменены метаданные внутреннего transport.')
                    audit=verify_sealed(meta['audit'],Q.VIEW) if meta['audit'] is not None else None
                    revisions=tuple(meta['revisions']) if meta['revisions'] is not None else None
                    require(audit is None or audit['snapshot_id']==prepared.snapshot['id'] and tuple(audit['source_revision'])==revisions,
                        'D09_READ_FOREIGN','Просмотр относится к другому численному результату.')
                    prepared=Q.Prepared(prepared.snapshot,prepared.cases,audit,revisions)
                    return (prepared,meta['presentation']) if operation=='PUBLICATION_READ' else prepared
                path=folder/'data.json'
                require(path.stat().st_size<=16*1024**2 and file_hash(path)==result['data_sha256'],
                    'D09_READ_BYTES','Повреждён или превышен результат чтения.')
                return read(path)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid,signal.SIGTERM)
                    try:process.wait(timeout=3)
                    except subprocess.TimeoutExpired:os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=3)


def worker(folder):
    folder=Path(folder);job=verify_sealed(read(folder/'request.json'),SCHEMA)
    def boundary():require(os.getppid()==job['parent'],'D09_READ_PARENT','Исчез владелец чтения; новые задания не создаются.')
    last=0.
    def progress(current,total,label):
        nonlocal last
        boundary();now=time.monotonic()
        if now-last>=.15 or current==total:
            atomic_json(folder/'progress.json',dict(job=job['id'],current=current,total=total,label=label));last=now
    result=dict(schema=RESULT,job=job['id'],source=job['source'])
    try:
        require(job['operation'] in OPS and job['source']==source(),'D09_READ_SOURCE','Нужен процесс той же сборки.')
        boundary();progress(0,1,'Проверка сохранённых входов');root=Path(job['root']);args=job['args']
        if job['operation'] in SUITES:
            from . import experiment_question as Q
            presentation=None
            if job['operation']=='QUESTION_PREVIEW':prepared=Q.preview(root,args['request'],boundary=boundary,progress=progress)
            elif job['operation']=='FULL_RUN':
                from .experiment_full_run import calculate
                prepared=calculate(root,args['run_id'],boundary=boundary,progress=progress)
            elif job['operation']=='PUBLICATION_READ':
                from .experiment_question_report import read_publication
                path=root/'publication.json' if root.is_dir() else root;before=file_hash(path)
                prepared,presentation=read_publication(root)
                require(file_hash(path)==before,'D09_READ_STALE','Публикация изменилась во время чтения.')
            else:
                before=file_hash(root/'HEAD.json');prepared=Q.load(root,args['ref'])
                require(file_hash(root/'HEAD.json')==before,'D09_READ_STALE','Состав изменился во время чтения.')
            Q.write_suite(folder/'numeric',prepared,boundary=boundary)
            atomic_json(folder/'meta.json',dict(audit=prepared.audit,revisions=prepared.revisions,presentation=presentation))
            result.update(numeric_commit_sha256=file_hash(folder/'numeric/commit.json'),snapshot_id=prepared.snapshot['id'],meta_sha256=file_hash(folder/'meta.json'))
        else:
            head=file_hash(root/'HEAD.json')
            if job['operation']=='FULL_PREVIEW':
                from .experiment_full_comparison import inspect
                value=inspect(root,args['request'],boundary=boundary)
            elif job['operation']=='FULL_LOCAL_APPLICATION_PREVIEW':
                from .experiment_full_comparison import local_application_preview
                value=local_application_preview(root,args['request'],args['preview_id'],boundary=boundary)
            elif job['operation']=='FULL_RUNS':
                from .experiment_full_run import runs
                value=runs(root)
            elif job['operation']=='FULL_PREPARE':
                from .experiment_full_run import prepare
                value=dict(id=prepare(root,args['request'],args['preview_id'],boundary=boundary))
            elif job['operation']=='FULL_MODEL_REPORTS':
                from .experiment_full_comparison import model_reports
                value=model_reports(root,args['environment'],boundary)
            elif job['operation']=='COMPARISON_CONTEXT':
                from . import experiment_comparison as E,experiment_question as Q
                base=E.M.read(root);state=E.read_registry(root,base)
                candidates={pid:(local_hint(row['directory'])/'dataset_runs/latest-dataset.json').is_file()
                    for pid,row in base['projects'].items()}
                loaded=dict(profiles={key:Q.M.load_profile(root,ref) for key,ref in state['profiles'].items()},
                    history=[ref for ref in state['snapshots'].values() if E.load_snapshot(root,ref)['schema']==Q.SNAPSHOT])
                value=[base,state,candidates,loaded]
            elif job['operation']=='ANALYSIS_INDEX':
                from . import project_analysis_handoff as H,project_analysis_workflow as W
                base,state,member=H.context(root,args['project_id']);pid=member['project_id']
                ready=W.sources(root,pid)
                work=[(ref,W.open_workspace(root,ref)) for ref in state.get('analysis_workspaces',{}).get(pid,[])]
                offers=[(ref,H.open_offer(root,ref)) for ref in state.get('analysis_offers',{}).get(pid,[])]
                # The GUI needs binding addresses, not another full registry copy.
                value=[ready,work,offers,dict(bindings=state['bindings']),member,base['projects'][pid]['title']]
            else:
                from . import project_analysis_workflow as W
                workspace=W.open_workspace(root,args['ref']);profiles=read(Path(workspace['analysis_root'])/'plan.json')['profiles']
                value=[workspace,profiles]
            require(file_hash(root/'HEAD.json')==head,'D09_READ_STALE','Состав изменился во время чтения; обновите окно.')
            atomic_json(folder/'data.json',value);result['data_sha256']=file_hash(folder/'data.json')
        boundary();result['state']='COMPLETE';progress(1,1,'Проверено; исходные данные не изменены')
    except Exception as error:result.update(state='FAILED',code=getattr(error,'code','D09_READ_FAILED'),error=str(error))
    atomic_json(folder/'result.json',sealed(result))


if __name__=='__main__':worker(sys.argv[1])
