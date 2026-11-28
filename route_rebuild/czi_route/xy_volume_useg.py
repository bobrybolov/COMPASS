"""Bounded isolated U0 invocation. Pause/cancel stops only this owned child group."""
import os,signal,subprocess,time
from pathlib import Path
import numpy as np
from .core import atomic_json,file_hash
from .remote_contracts import read_json,require

def verify_environment(python):
    python=Path(python);require(python.is_file(),'USEG_ENVIRONMENT_UNAVAILABLE','Выберите отдельную среду uSegment3D.')
    env=dict(os.environ,PYTHONPATH='',PYTHONNOUSERSITE='1',OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='1');env.pop('PYTHONHOME',None)
    result=subprocess.run([str(python),'-B',str(Path(__file__).with_name('xy_volume_useg_worker.py')),'--verify-environment'],capture_output=True,text=True,timeout=60,env=env)
    require(result.returncode==0,'USEG_ENVIRONMENT_UNQUALIFIED','Проверка исходников, зависимостей или API uSegment3D не пройдена.',details=result.stderr[-2500:])
    import json
    value=json.loads(result.stdout.strip().splitlines()[-1]);require(value['state']=='ENVIRONMENT_VERIFIED','USEG_ENVIRONMENT_UNQUALIFIED','Среда не подтверждена.');return value

def execute(labels,profile,folder,python,boundary=lambda:None,progress=lambda **kw:None):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);python=Path(python)
    require(python.is_file(),'USEG_ENVIRONMENT_UNAVAILABLE','Выберите отдельную проверенную среду uSegment3D.')
    pin=python.parent.parent/'source-pin.json';require(pin.is_file(),'USEG_ENVIRONMENT_UNQUALIFIED','Нет pinned sidecar environment.')
    source=read_json(pin);require(source['commit']=='7fbaf96bd4bc2cd68b53ee376370b316a9805f49','USEG_SOURCE_CHANGED','Другой uSegment3D commit.')
    require(source.get('offline_bundle_manifest_sha256')=='1ac064328b82bebdc836745ffcb3e9cc8aba53193a3b0fe2f8504f786005fd31','USEG_ENVIRONMENT_UNQUALIFIED','Нужен закреплённый полный CPU wheel lock.')
    np.save(folder/'input.npy',labels,allow_pickle=False);atomic_json(folder/'request.json',dict(parameters=profile['parameters']))
    worker=Path(__file__).with_name('xy_volume_useg_worker.py');tick=time.monotonic()
    with (folder/'worker.log').open('w') as log:
        child_env=dict(os.environ,PYTHONPATH='',PYTHONNOUSERSITE='1',OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='1');child_env.pop('PYTHONHOME',None)
        child=subprocess.Popen([str(python),'-B',str(worker),str(folder/'request.json')],stdout=log,stderr=subprocess.STDOUT,start_new_session=True,env=child_env)
        try:
            while child.poll() is None:
                boundary();require(time.monotonic()-tick<600,'USEG_TIME_LIMIT','Истёк бюджет U0; готовые единицы сохранены.');progress(stage='USEG_RECONSTRUCTION',elapsed_seconds=time.monotonic()-tick);time.sleep(.2)
            require(child.returncode==0,'USEG_FAILED','U0 завершился с ошибкой.',log=(folder/'worker.log').read_text()[-3000:])
        finally:
            if child.poll() is None:
                os.killpg(child.pid,signal.SIGTERM)
                try:child.wait(timeout=10)
                except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=5)
    value=read_json(folder/'worker-result.json')
    require(value.get('state')!='UNSUPPORTED','USEG_UNSUPPORTED_FOREGROUND','uSegment3D не нашёл опорную точку для этой формы маски. Профиль и метод не изменены; оценка не вычислена, пустая маска не создана.',reason=value.get('reason'),block_z=value.get('block_z'))
    require(value['state']=='COMPLETE','USEG_PARTIAL','Нет законченного результата U0.')
    result=np.load(folder/'labels.npy',allow_pickle=False)
    require(result.shape==labels.shape and result.dtype==np.uint32,'USEG_GRID','Неверная сетка результата.')
    value.update(environment_pin_sha256=file_hash(pin),worker_sha256=file_hash(worker));return result,value
