"""Process-isolated, explicitly requested report I/O; no database writer.

Only the existing checked archive operations are dispatched. A lost result is
reported with its receipt, never automatically replayed. Parent death stops
the owned Linux child. The published archives keep their existing contracts.
"""
import json,os,subprocess,sys,tempfile,time,traceback
from pathlib import Path
from .analysis_contracts import atomic_json,read,require,file_hash

OPERATIONS=('import_report','export_report','export_package','export_view')


def execute(op,*,progress=lambda **kw:None,**args):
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
            while child.poll() is None:
                now=time.monotonic()
                if now-last>=1:
                    notice=read(folder/'progress.json') if (folder/'progress.json').is_file() else {}
                    progress(**dict(notice,elapsed_seconds=now-started,operation=op));last=now
                time.sleep(.05)
            require((folder/'result.json').is_file(),'ANALYSIS_REPORT_JOB_LOST',
                    'Операция завершилась без квитанции; не повторяйте её до проверки '+str(folder))
            result=read(folder/'result.json')
            require(result['request_sha256']==file_hash(folder/'request.json'),'ANALYSIS_REPORT_JOB_CHANGED','Изменена квитанция операции.')
            require(child.returncode==0 and result['state']=='COMPLETE','ANALYSIS_REPORT_JOB_FAILED',
                    str(result.get('error','Ошибка операции'))+' · квитанция '+str(folder))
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
        else:
            from .analysis_report import export_report,import_report
            path=(export_report if op=='export_report' else import_report)(**args)
        atomic_json(folder/'result.json',dict(state='COMPLETE',path=str(path),request_sha256=sha))
    except BaseException as error:
        atomic_json(folder/'result.json',dict(state='FAILED',error=str(error),traceback=traceback.format_exc(),request_sha256=sha));raise


if __name__=='__main__':
    assert len(sys.argv)==4 and sys.argv[1]=='--worker'
    worker(sys.argv[2],sys.argv[3])
