"""Process-isolated, explicitly requested report I/O; no database writer.

Only the existing checked archive operations are dispatched. A lost result is
reported with its receipt, never automatically replayed. Parent death stops
the owned Linux child. The published archives keep their existing contracts.
"""
import json,os,subprocess,sys,tempfile,time,traceback,signal
from pathlib import Path
from .analysis_contracts import atomic_json,read,require,file_hash
from .core import Cancelled,RouteError

TRANSFER_OPERATIONS=('maria_transfer_catalogue','maria_transfer_preflight','maria_transfer_export',
                     'maria_transfer_verify','maria_transfer_report','maria_legacy_preflight','maria_legacy_export')
OPERATIONS=('import_report','export_report','export_package','export_view')+TRANSFER_OPERATIONS


def execute(op,*,progress=lambda **kw:None,boundary=lambda:None,return_details=False,**args):
    require(op in OPERATIONS,'ANALYSIS_REPORT_SCOPE','Неизвестная операция отчёта.')
    folder=Path(tempfile.mkdtemp(prefix='compass-report-job-'))
    request=dict(op=op,args={k:str(v) if isinstance(v,Path) else v for k,v in args.items()},parent=os.getpid())
    atomic_json(folder/'request.json',request)
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),PYTHONDONTWRITEBYTECODE='1')
    started=time.monotonic();last=0
    with (folder/'worker.log').open('xb') as log:
        child=subprocess.Popen([sys.executable,'-B','-m',__name__,'--worker',str(folder),file_hash(folder/'request.json')],
                               stdin=subprocess.DEVNULL,stdout=log,stderr=log,env=env)
        try:
            cancelled=None;cancel_at=None
            while child.poll() is None:
                now=time.monotonic()
                if op in TRANSFER_OPERATIONS and cancelled is None:
                    try:boundary()
                    except Cancelled as error:
                        cancelled=error;cancel_at=now;atomic_json(folder/'cancel.json',dict(cancelled=True))
                if cancel_at is not None and now-cancel_at>=15:
                    child.terminate()
                    try:child.wait(timeout=10)
                    except subprocess.TimeoutExpired:child.kill();child.wait()
                    break
                if now-last>=1:
                    notice=read(folder/'progress.json') if (folder/'progress.json').is_file() else {}
                    progress(**dict(notice,elapsed_seconds=now-started,operation=op));last=now
                time.sleep(.05)
            if cancelled is not None and not (folder/'result.json').is_file():raise cancelled
            require((folder/'result.json').is_file(),'ANALYSIS_REPORT_JOB_LOST',
                    'Операция завершилась без квитанции; не повторяйте её до проверки '+str(folder))
            result=read(folder/'result.json')
            require(result['request_sha256']==file_hash(folder/'request.json'),'ANALYSIS_REPORT_JOB_CHANGED','Изменена квитанция операции.')
            if op in TRANSFER_OPERATIONS and result['state']!='COMPLETE':
                if result.get('code')=='CANCELLED' or cancelled is not None:raise Cancelled()
                raise RouteError(result.get('code','ANALYSIS_REPORT_JOB_FAILED'),
                                 str(result.get('error','Ошибка операции')),**result.get('details',{}))
            require(child.returncode==0 and result['state']=='COMPLETE','ANALYSIS_REPORT_JOB_FAILED',
                    str(result.get('error','Ошибка операции'))+' · квитанция '+str(folder))
            if return_details:return result['details']
            return Path(result['path'])
        finally:
            if child.poll() is None:child.terminate();child.wait(timeout=10)


def worker(folder,sha):
    folder=Path(folder);parent=os.getppid()
    if sys.platform=='linux':
        import ctypes,signal
        require(ctypes.CDLL(None).prctl(1,signal.SIGTERM,0,0,0)==0,'ANALYSIS_REPORT_SCOPE','Не удалось привязать процесс к владельцу.')
    require(parent==os.getppid() and file_hash(folder/'request.json')==sha,'ANALYSIS_REPORT_SCOPE','Изменился владелец операции.')
    request=read(folder/'request.json');require(request['parent']==parent and request['op'] in OPERATIONS,'ANALYSIS_REPORT_SCOPE','Чужая операция.')
    try:
        args=request['args'];op=request['op']
        if op=='export_view':
            from .analysis_query import export_view
            from .analysis_contracts import verify_sealed
            path=export_view(verify_sealed(args['query'],'compass.analysis-query/1'),args['destination'])
        elif op=='export_package':
            from .analysis_maria_package import export_package
            path=export_package(**args,progress=lambda **kw:atomic_json(folder/'progress.json',kw))
        elif op in TRANSFER_OPERATIONS:
            from . import analysis_maria_transfer as T
            def cancelled(*_):raise Cancelled()
            signal.signal(signal.SIGTERM,cancelled)
            def boundary():
                if (folder/'cancel.json').exists():raise Cancelled()
            progress=lambda **kw:atomic_json(folder/'progress.json',kw)
            if op=='maria_transfer_catalogue':details=T.catalogue(**args)
            elif op=='maria_transfer_preflight':details=T.preflight(**args,boundary=boundary,progress=progress)
            elif op=='maria_transfer_report':details=T.create_baseline_report(**args,boundary=boundary,progress=progress)
            elif op=='maria_transfer_export':details=T.compact_receipt(T.export_transfer(**args,boundary=boundary,progress=progress))
            elif op=='maria_transfer_verify':details=T.compact_receipt(T.verify_transfer(**args,boundary=boundary,progress=progress))
            elif op=='maria_legacy_preflight':details=T.legacy_preflight(**args,boundary=boundary,progress=progress)
            else:
                from .analysis_maria_package import export_package
                path=export_package(**args,boundary=boundary,progress=progress)
                details=T.compact_receipt(T.verify_transfer(path,maximum_MiB=args.get('maximum_MiB',2048),boundary=boundary,progress=progress))
            atomic_json(folder/'result.json',dict(state='COMPLETE',path=details.get('path'),details=details,request_sha256=sha))
            return
        else:
            from .analysis_report import export_report,import_report
            path=(export_report if op=='export_report' else import_report)(**args)
        atomic_json(folder/'result.json',dict(state='COMPLETE',path=str(path),request_sha256=sha))
    except BaseException as error:
        atomic_json(folder/'result.json',dict(state='FAILED',error=str(error),code=getattr(error,'code','ANALYSIS_REPORT_JOB_FAILED'),
                    details=getattr(error,'details',{}),traceback=traceback.format_exc(),request_sha256=sha));raise


if __name__=='__main__':
    assert len(sys.argv)==4 and sys.argv[1]=='--worker'
    worker(sys.argv[2],sys.argv[3])
