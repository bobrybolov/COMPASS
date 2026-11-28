"""Own, source-bound transfer process; original authorities are never adopted."""
import json,os,signal,subprocess,sys,time,uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from .analysis_contracts import atomic_json,read,require,sealed,verify_sealed
from .experiment_read_process import source

SCHEMA='compass.experiment-transfer-process/1'
OPS={'PREVIEW':{'root','scope'},'EXPORT':{'root','destination','scope','seconds','job'},
     'INTAKE':{'path','destination','seconds','job'},'IMPORT_BUNDLE':{'path','destination'}}


def execute(operation,*,boundary=lambda:None,progress=lambda **kw:None,**args):
    require(operation in OPS and set(args)==OPS[operation],'EXPERIMENT_PROCESS_SCOPE','Неверный состав операции переноса.')
    args={k:str(v) if isinstance(v,Path) else v for k,v in args.items()}
    job_path=args.get('job') or (str(args.get('destination',''))+('.work' if operation=='EXPORT' else '.intake-work'))
    fence=Path(str(job_path)+'.process-unknown') if operation!='PREVIEW' else None
    require(fence is None or not fence.exists(),'EXPERIMENT_PROCESS_OUTCOME_UNKNOWN','Сначала сверяйте прежнюю незавершённую попытку: '+str(fence))
    with TemporaryDirectory(prefix='compass-experiment-transfer-') as temp:
        folder=Path(temp);job=sealed(dict(schema=SCHEMA,operation=operation,args=args,source=source(),parent=os.getpid(),nonce=uuid.uuid4().hex))
        atomic_json(folder/'request.json',job)
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1')
        with (folder/'worker.log').open('w') as log:
            process=subprocess.Popen([sys.executable,'-B','-m',__name__,str(folder)],stdin=subprocess.DEVNULL,stdout=log,stderr=log,env=env,start_new_session=True)
            started=time.monotonic();stopping=None;last=None;confirmed=False
            try:
                while process.poll() is None:
                    if stopping is None:
                        try:
                            boundary();require(time.monotonic()-started<7200,'EXPERIMENT_PROCESS_TIMEOUT','Истёк предел процесса переноса.')
                        except Exception as error:
                            intent='CANCELLED' if getattr(error,'code','').endswith('CANCELLED') else 'PAUSED'
                            atomic_json(folder/'control.json',dict(job=job['id'],intent=intent));stopping=time.monotonic()
                    if stopping is not None and time.monotonic()-stopping>30:
                        require(False,'EXPERIMENT_PROCESS_OUTCOME_UNKNOWN','Процесс ещё не подтвердил сохранённую остановку.')
                    path=folder/'progress.json'
                    if path.is_file():
                        stamp=path.stat().st_mtime_ns
                        if stamp!=last:
                            value=read(path);require(value.pop('job')==job['id'],'EXPERIMENT_PROCESS_FOREIGN','Чужой прогресс переноса.')
                            progress(**value);last=stamp
                    time.sleep(.03)
                require((folder/'result.json').is_file(),'EXPERIMENT_PROCESS_FAILED','Процесс не подтвердил исход; проверьте checkpoint.')
                require((folder/'result.json').stat().st_size<=16*1024**2,'EXPERIMENT_PROCESS_BUDGET','Превышен предел ответа.')
                result=verify_sealed(read(folder/'result.json'),SCHEMA)
                require(result['job']==job['id'] and result['source']==job['source'],'EXPERIMENT_PROCESS_FOREIGN','Ответ другой операции/сборки.')
                confirmed=True
                require(result['state']=='COMPLETE',result.get('code','EXPERIMENT_PROCESS_FAILED'),result.get('error','Перенос не завершён.'))
                require(process.returncode==0,'EXPERIMENT_PROCESS_FAILED','Процесс завершился с ошибкой.')
                value=result['value']
                return Path(value) if operation=='INTAKE' else value
            except BaseException:
                if not confirmed and fence is not None:atomic_json(fence,dict(schema=SCHEMA,request=job,state='OUTCOME_UNKNOWN',automatic_retry=False))
                raise
            finally:
                if process.poll() is None:
                    atomic_json(folder/'control.json',dict(job=job['id'],intent='PAUSED'))
                    try:process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        try:process.wait(timeout=3)
                        except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)
                    if fence is not None:atomic_json(fence,dict(schema=SCHEMA,request=job,state='OUTCOME_UNKNOWN',automatic_retry=False))


def worker(folder):
    folder=Path(folder);job=verify_sealed(read(folder/'request.json'),SCHEMA);stopped=False;last=0.
    def stop(*_):
        nonlocal stopped
        stopped=True
    signal.signal(signal.SIGTERM,stop)
    def boundary():
        require(os.getppid()==job['parent'] and not stopped,'EXPERIMENT_TRANSFER_PAUSED','Владелец чтения исчез; перенос сохранён на паузе.')
        path=folder/'control.json'
        if path.is_file():
            control=read(path);require(control['job']==job['id'],'EXPERIMENT_PROCESS_FOREIGN','Чужое управление.')
            require(False,'EXPERIMENT_TRANSFER_'+control['intent'],'Передача сохранена; автоматического повтора нет.')
    def progress(**value):
        nonlocal last
        boundary();now=time.monotonic()
        if now-last>=.15 or value.get('completed')==value.get('total'):
            atomic_json(folder/'progress.json',dict(job=job['id'],**value));last=now
    result=dict(schema=SCHEMA,job=job['id'],source=job['source'])
    try:
        op=job['operation'];args=job['args'];require(op in OPS and set(args)==OPS[op] and job['source']==source(),'EXPERIMENT_PROCESS_SOURCE','Нужен процесс той же сборки.')
        boundary()
        from . import experiment_portable as P
        if op=='PREVIEW':value=P.preview(**args,boundary=boundary,progress=progress)
        elif op=='EXPORT':value=P.export(**args,boundary=boundary,progress=progress)
        elif op=='INTAKE':value=str(P.intake(**args,boundary=boundary,progress=progress))
        else:
            from zipfile import ZipFile
            with ZipFile(args['path']) as archive:
                require(archive.getinfo('MANIFEST.json').file_size<=64*1024**2,'EXPERIMENT_IMPORT_BUDGET','Превышен предел манифеста.')
                schema=json.loads(archive.read('MANIFEST.json')).get('schema')
            if schema=='compass.experiment-export/2':value=dict(experiment=str(P.intake(**args,boundary=boundary,progress=progress)))
            elif schema=='compass.experiment-application-export/2':
                from .learning_application_return import intake
                value=dict(application=str(intake(args['path'],args['destination'])))
            else:
                from .learning_bundle import intake
                value=intake(**args,progress=progress)
        result.update(state='COMPLETE',value=value)
    except Exception as error:result.update(state='FAILED',code=getattr(error,'code','EXPERIMENT_PROCESS_FAILED'),error=str(error))
    atomic_json(folder/'result.json',sealed(result))


if __name__=='__main__':worker(sys.argv[1])
