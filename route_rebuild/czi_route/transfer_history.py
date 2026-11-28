"""Append-only, conservative SYN test-exposure reservations across output dirs."""
from __future__ import annotations
import math,re,time
from pathlib import Path
from .core import RouteError,atomic_json,file_hash,identity
from .research_queue import owner
from .grouped_run import read


def validate_exposure(value,*,evaluation_id=None,task_id=None,plan_sha256=None,source_keys=None):
    """Validate portable reservation semantics as well as the live journal chain."""
    try:
        keys=value['source_keys'];prior=value['prior_reservations'];previous=value['previous_records']
        if (value['schema']!='czi-route.SYN-test-exposure/1'
                or value['state']!='RESERVED_POTENTIALLY_EXPOSED'
                or value['CHECK_released'] is not False or value['scientific_model_C'] is not False
                or not isinstance(keys,list) or not keys or len(keys)!=len(set(keys))
                or any(not isinstance(k,str) or not k for k in keys)
                or not isinstance(prior,dict) or set(prior)!=set(keys)
                or not isinstance(previous,dict)
                or any(not re.fullmatch('[0-9a-f]{64}\\.json',k) or not isinstance(h,str) or not re.fullmatch('[0-9a-f]{64}',h) for k,h in previous.items())
                or any(type(n)is not int or not 0<=n<=len(previous) for n in prior.values())
                or value['token']!=identity([value['evaluation_id'],value['task_id']])
                or value['token']+'.json' in previous
                or not re.fullmatch('[0-9a-f]{64}',value['plan_sha256'])
                or type(value['at'])not in (int,float) or not math.isfinite(value['at'])):raise ValueError('reservation')
        for actual,expected in [(value['evaluation_id'],evaluation_id),(value['task_id'],task_id),
                                (value['plan_sha256'],plan_sha256),(keys,source_keys)]:
            if expected is not None and actual!=expected:raise ValueError('binding')
        return 'SYN_REUSED_TEST_DATA' if any(prior.values()) else 'SYN_FIRST_EXPOSURE'
    except (KeyError,TypeError,ValueError) as e:
        raise RouteError('TRANSFER_HISTORY','История использования не связана с сохранённым тестом; новизна не подтверждена.',detail=str(e)) from e


def reserve(directory,evaluation_id,task_id,plan_sha256,source_keys):
    directory=Path(directory)
    if directory.is_symlink():raise RouteError('TRANSFER_HISTORY','История не должна быть ссылкой.')
    directory.mkdir(parents=True,exist_ok=True)
    token=identity([evaluation_id,task_id]);path=directory/(token+'.json')
    with owner(directory):
        records=[]
        for p in sorted(directory.glob('*.json')):
            value=read(p)
            validate_exposure(value)
            if (value.get('schema')!='czi-route.SYN-test-exposure/1' or p.stem!=value.get('token')
                    or value.get('CHECK_released') is not False or value.get('scientific_model_C') is not False):
                raise RouteError('TRANSFER_HISTORY','История повреждена; новый запуск не сбрасывает прежнее использование.')
            records.append((p,value))
        hashes={p.name:file_hash(p) for p,_ in records};values={p.name:v for p,v in records}
        for p,value in records:
            previous=value['previous_records']
            if (any(hashes.get(n)!=h for n,h in previous.items())
                    or value['prior_reservations']!={k:sum(k in values[n]['source_keys'] for n in previous) for k in value['source_keys']}):
                raise RouteError('TRANSFER_HISTORY','Нарушена цепь прежних использований; повтор не считается независимым.')
        if path.exists():
            value=read(path)
            if value['plan_sha256']!=plan_sha256 or value['source_keys']!=source_keys:
                raise RouteError('TRANSFER_HISTORY','Изменена исходная reservation того же UUID.')
            return value
        prior={k:sum(k in v['source_keys'] for _,v in records) for k in source_keys}
        value=dict(schema='czi-route.SYN-test-exposure/1',token=token,evaluation_id=evaluation_id,
            task_id=task_id,plan_sha256=plan_sha256,source_keys=source_keys,prior_reservations=prior,
            previous_records={p.name:file_hash(p) for p,_ in records},at=time.time(),
            state='RESERVED_POTENTIALLY_EXPOSED',CHECK_released=False,scientific_model_C=False,
            meaning='Reservation precedes array access; failed attempts remain possible exposure, never fresh scientific holdout.')
        atomic_json(path,value);return value
