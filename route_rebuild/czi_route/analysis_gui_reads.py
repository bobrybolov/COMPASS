"""Owned read service keeps cold large-plan decoding outside the Qt process.

Only immutable Analysis reads are allowed. No Project/SQLite writer, training,
segmentation or external API is constructed. The child exits with its parent.
"""

from .ui_text import ui
import atexit,json,os,shutil,subprocess,sys,tempfile,threading,time,uuid
from pathlib import Path
from .analysis_contracts import require,read,atomic_json,file_hash

_lock=threading.RLock();_process=None;_directory=None;_logs=[]


def close():
    global _process,_directory
    with _lock:
        if _process:
            if _process.poll() is None:
                try:_process.stdin.write('{"op":"STOP"}\n');_process.stdin.flush();_process.wait(timeout=3)
                except (OSError,subprocess.TimeoutExpired):_process.terminate();_process.wait(timeout=5)
            _process.stdin.close();_process=None
        for stream in _logs:stream.close()
        _logs.clear()
        if _directory:shutil.rmtree(_directory);_directory=None


atexit.register(close)


def _perform(op,args,boundary,progress=None):
    global _process,_directory
    with _lock:
        if _process is not None and _process.poll() is not None:close()
        if _process is None:
            _directory=Path(tempfile.mkdtemp(prefix='compass-analysis-read-'))
            log=(_directory/'worker.log').open('wb');_logs.append(log)
            env=dict(os.environ,COMPASS_ANALYSIS_READ_CHILD='1',PYTHONDONTWRITEBYTECODE='1')
            # Bind the child to this exact application, including test snapshots.
            env['PYTHONPATH']=str(Path(__file__).resolve().parent.parent)
            _process=subprocess.Popen([sys.executable,'-B','-m',__name__,'--worker',str(_directory)],
                stdin=subprocess.PIPE,stdout=log,stderr=log,text=True,env=env)
        job=uuid.uuid4().hex;output=_directory/job
        request=dict(op=op,args=args,job=job,parent=os.getpid())
        _process.stdin.write(json.dumps(request)+'\n');_process.stdin.flush();started=time.monotonic()
        timeout=7200 if op=='review' else 600
        progress_path=output/'progress.json';last_update=None
        try:
            while not (output/'result.json').is_file():
                boundary();require(_process.poll() is None,'ANALYSIS_READ_FAILED',ui('Процесс чтения завершился до публикации результата.'))
                require(time.monotonic()-started<timeout,'ANALYSIS_READ_TIMEOUT',ui('Истёк срок чтения; исходный расчёт не изменён.'))
                if progress is not None and progress_path.is_file():
                    updated=progress_path.stat().st_mtime_ns
                    if updated!=last_update:
                        last_update=updated;progress(read(progress_path))
                time.sleep(.02)
            result=read(output/'result.json');require(result['job']==job,'ANALYSIS_READ_CHANGED',ui('Чужой результат чтения.'))
            require(result['state']=='COMPLETE','ANALYSIS_READ_FAILED',result.get('error') or ui('Ошибка чтения.'))
            raw=(output/'data.json').read_bytes();require(len(raw)<=32<<20 and __import__('hashlib').sha256(raw).hexdigest()==result['sha256'],'ANALYSIS_READ_CHANGED',ui('Повреждён результат чтения.'))
            value=json.loads(raw)
            if op in ('inspection','spatial_inspection'):
                import numpy as np
                require(file_hash(output/'arrays.npz')==result['arrays_sha256'],'ANALYSIS_READ_CHANGED',ui('Повреждены массивы просмотра.'))
                with np.load(output/'arrays.npz',allow_pickle=False) as arrays:
                    for name in ('labels','support','tissue'):
                        if name in arrays:value[name]=arrays[name]
            boundary();return value
        except BaseException:
            # Read-only cancellation has no scientific job to replay.
            close();raise
        finally:
            if output.exists():shutil.rmtree(output)


def external(op,*,boundary=lambda:None,progress=None,**args):
    """Qt callers service events while the owned read worker validates bytes."""
    require(op in ('spatial_source','spatial_recovery','spatial_metadata','spatial_query','spatial_inspection','xy_qc_preflight','plan_metadata','report_metadata','report_open','report_table','report_selection','compare_options','compare','query','review','inspection','status'),'ANALYSIS_READ_SCOPE',ui('Неизвестная операция чтения.'))
    try:
        from PySide6.QtCore import QThread,QTimer,QEventLoop
        from PySide6.QtWidgets import QApplication
        from .qt_text import QProgressDialog
        app=QApplication.instance();on_gui=app is not None and QThread.currentThread()==app.thread()
    except ImportError:on_gui=False
    if not on_gui:return _perform(op,args,boundary,progress)
    from concurrent.futures import ThreadPoolExecutor
    parent=app.activeWindow();enabled=parent.isEnabled() if parent else False
    if parent:parent.setEnabled(False)
    dialog=QProgressDialog(ui('Проверяются сохранённые данные…'),None,0,0,parent);dialog.setMinimumDuration(0);dialog.setAutoClose(False)
    timer=QTimer();timer.setInterval(20);loop=QEventLoop()
    try:
        with ThreadPoolExecutor(max_workers=1,thread_name_prefix='compass-read-wait') as pool:
            future=pool.submit(_perform,op,args,boundary,progress);timer.timeout.connect(lambda:loop.quit() if future.done() else None)
            timer.start();dialog.show()
            if not future.done():loop.exec()
            return future.result()
    finally:
        timer.stop();dialog.close();dialog.deleteLater()
        if parent:parent.setEnabled(enabled)


def worker(folder):
    import traceback
    folder=Path(folder);parent=os.getppid()
    prepared_review={};review_root=None
    for line in sys.stdin:
        request=json.loads(line)
        if request.get('op')=='STOP':return
        require(request['parent']==parent==os.getppid(),'ANALYSIS_READ_SCOPE',ui('Изменился владелец чтения.'))
        job=request['job'];require(len(job)==32 and all(c in '0123456789abcdef' for c in job),'ANALYSIS_READ_SCOPE',ui('Неверная единица чтения.'))
        output=folder/job;output.mkdir();args=request['args'];op=request['op']
        try:
            if op=='spatial_source':
                from .analysis import plan
                from .analysis_cohorts import read_cohort
                source=Path(args['root']);p=plan(source);cohorts=[]
                for file in sorted((source/'cohorts').glob('*.json')):
                    c=read_cohort(source,file)
                    cohorts.append(dict(id=c['id'],kind=c['kind'],accepted=c.get('owner_acceptance') is not False))
                value=dict(project_id=p['project_id'],plan_id=p['id'],run_id=p['run_id'],scenes=sorted({u['scene_id'] for u in p['units']}),units=len(p['units']),cohorts=cohorts,analysis_groups=sorted({u['analysis_group'] for u in p['units']}))
            elif op=='spatial_recovery':
                from .analysis_spatial_worker import recovery_candidates
                value=recovery_candidates(args['directory'],args['workspace_uuid'])
            elif op=='spatial_metadata':
                from .analysis_spatial_contracts import validate_plan,validate_result
                from .analysis_spatial_inputs import source_freshness
                began=time.monotonic()
                p=validate_plan(args['root']);result=validate_result(args['root'])[1] if (Path(args['root'])/'result/commit.json').is_file() else None
                freshness=source_freshness(args['root'],p,strict=False)
                value=dict(plan_id=p['id'],scenes=p['scene_ids'],roster=p['roster'],configuration=p['configuration'],preflight=p['preflight'],source_freshness=freshness,minimum_formal_B=p['minimum_formal_B'],source_cohort_id=p['cohort']['id'],summary=result['summary'] if result else None,result_id=result['id'] if result else None,report_ready=(Path(args['root'])/'report/commit.json').is_file(),run_state=read(Path(args['root'])/'state.json')['state'],control_intent=read(Path(args['root'])/'control.json')['intent'],initial_validation_seconds=time.monotonic()-began)
                if result is None and len(p['scene_ids']) > 10:
                    from .analysis_spatial_resources import canary_estimate
                    canary=canary_estimate(args['root'],p)
                    value['canary_seconds']=max((r['estimated_project_compute_seconds'] for r in canary['evidence']),default=None)
            elif op=='spatial_query':
                from .analysis_spatial_report import query
                value=query(args['root'],args.get('spec'),verified_result_id=args.get('verified_result_id'))
            elif op=='spatial_inspection':
                from .analysis_spatial_report import inspection
                import numpy as np
                value=inspection(args['root'],args['key'],args.get('object_key'))
                arrays={name:value.pop(name) for name in ('labels','support','tissue') if value.get(name) is not None}
                np.savez_compressed(output/'arrays.npz',**arrays)
            elif op=='xy_qc_preflight':
                from .analysis_xy_qc_jobs import preflight
                value=preflight(args['root'],args.get('profile'),args.get('diagnostic_refs'),target=args.get('target','488_soma'))
            elif op=='plan_metadata':
                from .analysis_plan_cache import verified_plan,_summary,_header
                plan=verified_plan(args['path']);value=dict(summary=_summary(plan),header=_header(plan));del plan
            elif op=='report_metadata':
                from .analysis_contracts import inside,verify_sealed,verify_commit,SCHEMAS
                from .analysis_plan_cache import verified_identity
                root=Path(args['root']);ref=read(root/'latest-report.json');path=inside(root,ref['path'])
                require(path.stat().st_size<=256<<20,'ANALYSIS_REPORT_READ_BUDGET',ui('Размер отчёта превышает предел чтения 256 МиБ этой версии.'))
                require(file_hash(path)==ref['sha256'],'ANALYSIS_REPORT_CHANGED',ui('Изменён закреплённый отчёт.'))
                report=verify_sealed(read(path),SCHEMAS['report']);proof=verify_commit(path.parent,kind='REPORT')
                require(report['run_id']==root.name and report['plan_id']==verified_identity(root/'plan.json')
                    and proof['binding']['plan_id']==report['plan_id'] and proof['binding']['cohort_id']==report['cohort']['id'],
                    'ANALYSIS_REPORT_CHANGED',ui('Отчёт другого запуска/выборки.'))
                value=dict(id=report['id'],project_id=report['project_id'],cohort_id=report['cohort']['id'],path=ref['path'],sha256=ref['sha256']);del report
            elif op=='report_open':
                from .analysis_report import validate_report
                from .analysis_report_display import project
                value=project(validate_report(args['path']))
            elif op=='report_table':
                from .analysis_report_query import query_report
                value=query_report(**args)
            elif op=='report_selection':
                from .analysis_report import validate_report
                from .analysis_selection import resolve
                path=Path(args['path']);value=resolve(validate_report(path),args['selector'],root=path.parent)
            elif op=='compare_options':
                from .analysis_compare import options
                value=options(args['root'])
            elif op=='compare':
                from .analysis_compare import compare
                value=compare(**args)
            elif op=='query':
                from .analysis_query import query_analysis
                value=query_analysis(args['root'],args.get('cohort'),args.get('spec'))
            elif op=='review':
                from .analysis_scene_review import review_packet
                if review_root!=args['root']:
                    prepared_review.clear();review_root=args['root']
                last_progress=0.
                def publish_review(completed,total):
                    nonlocal last_progress
                    current=time.monotonic()
                    if completed==total or current-last_progress>=.5:
                        atomic_json(output/'progress.json',dict(phase='AF488_TRIAGE',completed=completed,total=total))
                        last_progress=current
                value=review_packet(args['root'],args['cohort'],prepared=prepared_review,progress=publish_review)
            elif op=='status':
                from .analysis import read_run_summary
                value=read_run_summary(args['root'])
            elif op=='inspection':
                from .analysis_viewer import load_inspection
                import numpy as np
                value=load_inspection(args['root'],args.get('object_key'),args.get('unit_key'),label_id=args.get('label_id'))
                arrays={name:value.pop(name) for name in ('labels','support','tissue') if value.get(name) is not None}
                np.savez_compressed(output/'arrays.npz',**arrays)
            else:raise ValueError('Read scope')
            atomic_json(output/'data.json',value)
            result=dict(job=job,state='COMPLETE',sha256=file_hash(output/'data.json'))
            if op in ('inspection','spatial_inspection'):result['arrays_sha256']=file_hash(output/'arrays.npz')
            atomic_json(output/'result.json',result)
            # Do not retain an entire decoded plan/query between requests.
            # The verified-plan cache already keeps its own bounded bytes.
            value=None
        except BaseException as error:
            atomic_json(output/'result.json',dict(job=job,state='FAILED',error=str(error),traceback=traceback.format_exc()))


if __name__=='__main__':
    assert len(sys.argv)==3 and sys.argv[1]=='--worker'
    worker(sys.argv[2])
