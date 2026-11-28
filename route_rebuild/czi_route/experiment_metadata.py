"""Read-only metadata process. Large JSON decoding/hashing cannot hold Qt's GIL."""
import json,os,selectors,subprocess,sys,time
from pathlib import Path
from . import __version__
from .core import file_hash
from .analysis_contracts import require,sealed,verify_sealed

SCHEMA='compass.experiment-metadata/1'
MAXIMUM=16*1024**2


def source():return dict(version=__version__,module=str(Path(__file__).resolve()),sha256=file_hash(Path(__file__)))


def runs(manager):
    from .remote_contracts import read_json
    result=[]
    for row in sorted(manager['runs'].values(),key=lambda r:r['run_id']):
        path=Path(row['path'])
        if not (path/'status.json').exists():
            result.append(dict(row=row,state='ORIGIN_UNAVAILABLE',summary='Внешние файлы запуска недоступны; число результатов неизвестно'))
            continue
        state=read_json(path/'status.json')
        if row['mode']=='APPLICATION':
            receipt=read_json(path/'report.json') if (path/'report.json').exists() else {}
            received=sum(bool(r.get('verification_complete')) for r in receipt.get('rows',[]));summary=str(received)+' / '+str(receipt.get('expected_units','—'))+' единиц'
        else:summary=str(sum((path/'targets'/t/'model-commit.json').exists() for t in row['targets']))+' / '+str(len(row['targets']))+' модели'
        result.append(dict(row=row,state=state['state'],summary=summary))
    return result


def collect(root,index,progress=lambda message:None):
    from . import experiment_manager as M,experiment_comparison as C
    from .experiment_readiness import stamp
    root=Path(root).resolve();head=file_hash(root/'HEAD.json');v=M.read(root);comparison=C.read_registry(root,v);rows=M.readiness(root,v);matrices={}
    before={p['project_id']:stamp(p['directory']) for p in rows}
    for p in rows:
        progress('Проверяется '+p['title']);matrices[p['project_id']]=index.read(p,v,comparison,experiment_root=root)
    require(before=={p['project_id']:stamp(p['directory']) for p in rows},'EXPERIMENT_METADATA_STALE','Проект изменился во время проверки; предыдущий снимок сохранён.')
    require(file_hash(root/'HEAD.json')==head,'EXPERIMENT_METADATA_STALE','Состав эксперимента изменился во время проверки.')
    return sealed(dict(schema=SCHEMA,root=str(root),manager=v,comparison=comparison,projects=rows,matrices=matrices,runs=runs(v),source=source()))


class Client:
    """One reader process per Manager; callers serialize requests in its QThread."""
    def __init__(self):self.process=None
    def request(self,root,progress=lambda message:None,*,run_stamps=None):
        if self.process is None or self.process.poll() is not None:
            self.close();env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1')
            self.process=subprocess.Popen([sys.executable,'-B','-m','czi_route.experiment_metadata'],stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,start_new_session=True)
        proc=self.process;request=dict(root=str(Path(root).resolve()),source=source())
        if run_stamps is not None:request.update(operation='LEARNING_MONITOR',stamps=run_stamps)
        proc.stdin.write(json.dumps(request).encode()+b'\n');proc.stdin.flush()
        end=time.monotonic()+180;buffer=bytearray()
        # Unbuffered pipe readiness: the child emits one bounded line at a time.
        selector=selectors.DefaultSelector();selector.register(proc.stdout,selectors.EVENT_READ)
        try:
            while time.monotonic()<end:
                if b'\n' not in buffer:
                    if not selector.select(timeout=max(0.,min(1.,end-time.monotonic()))):continue
                    chunk=os.read(proc.stdout.fileno(),65536)
                    require(chunk,'EXPERIMENT_METADATA_WORKER','Процесс чтения метаданных завершился без ответа.')
                    buffer.extend(chunk);require(len(buffer)<=MAXIMUM,'EXPERIMENT_METADATA_WORKER','Превышен лимит ответа.')
                    if b'\n' not in buffer:continue
                line,_,rest=buffer.partition(b'\n');buffer=bytearray(rest)
                reply=json.loads(line)
                if reply.get('event')=='PROGRESS':progress(reply['message']);continue
                require(not reply.get('error'),reply.get('code','EXPERIMENT_METADATA_WORKER'),reply.get('error','Ошибка проверки метаданных.'))
                from .learning_monitor_reader import SCHEMA as RUN_SCHEMA
                value=verify_sealed(reply['value'],RUN_SCHEMA if run_stamps is not None else SCHEMA)
                require(value['source']==request['source'] and value['root']==request['root'],'EXPERIMENT_METADATA_FOREIGN','Ответ другого процесса или эксперимента.')
                return value
            require(False,'EXPERIMENT_METADATA_TIMEOUT','Истёк лимит проверки метаданных; вычислительные задания не изменены.')
        except BaseException:self.close();raise
        finally:selector.close()
    def close(self):
        p=self.process;self.process=None
        if p is None:return
        try:
            if p.stdin:p.stdin.close()
            try:p.wait(timeout=.1)
            except subprocess.TimeoutExpired:
                p.terminate()
                try:p.wait(timeout=.1)
                except subprocess.TimeoutExpired:p.kill();p.wait(timeout=.1)
        finally:
            if p.stdout:p.stdout.close()


def main():
    from .experiment_readiness import Index
    index=Index();truth=source()
    def emit(value):
        raw=json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()+b'\n'
        require(len(raw)<=MAXIMUM,'EXPERIMENT_METADATA_BUDGET','Метаданные превышают16МиБ; числа не обрезаны.')
        sys.stdout.buffer.write(raw);sys.stdout.buffer.flush()
    for line in sys.stdin.buffer:
        try:
            require(len(line)<=65536,'EXPERIMENT_METADATA_BUDGET','Слишком большой запрос.');request=json.loads(line)
            require(request['source']==truth,'EXPERIMENT_METADATA_FOREIGN','Нужен процесс той же сборки.')
            progress=lambda message:emit(dict(event='PROGRESS',message=message))
            if request.get('operation')=='LEARNING_MONITOR':
                from .learning_monitor_reader import collect as run_snapshot
                value=run_snapshot(request['root'],index,request['stamps'],truth,progress)
            else:
                require(request.get('operation') is None,'EXPERIMENT_METADATA_REQUEST','Неизвестная операция чтения.')
                value=collect(request['root'],index,progress)
            emit(dict(value=value))
        except Exception as error:emit(dict(code=getattr(error,'code','EXPERIMENT_METADATA_WORKER'),error=str(error)))


if __name__=='__main__':main()
