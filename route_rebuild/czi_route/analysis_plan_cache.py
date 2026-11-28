"""Bounded verified-JSON cache; every caller receives independent JSON objects.

Only a single plan of at most 64 MiB is retained. File identity and both change
timestamps invalidate it. This is an in-process read optimization, never a
persistent artifact or an alternative to executing runtime/source gates.
"""
import json,pickle,threading,os
from collections import OrderedDict
from pathlib import Path
from .analysis_contracts import require,verify_sealed,SCHEMAS,identity
from .core import RouteError

MAX_BYTES=64*1024**2
_cached=None
_lock=threading.Lock()
_summaries=OrderedDict()
_headers=OrderedDict()

def _signature(path):
    try:s=path.stat()
    except OSError as error:raise RouteError('ANALYSIS_FILE','Файл анализа отсутствует или повреждён.',path=str(path)) from error
    return (str(path),s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)

def clear():
    global _cached
    with _lock:_cached=None;_summaries.clear();_headers.clear()


def _summary(value):
    return {k:value[k] for k in ('id','run_id','project_id','biological_n','workspace_uuid') if k in value}|dict(
        units=[{k:u.get(k) for k in ('key','target','scene_id','route','mode','method','model_sha256','profile_sha256')} for u in value['units']],
        profiles={name:dict(id=profile['id'],content_id=identity(profile)) for name,profile in value.get('profiles',{}).items()
            if isinstance(profile,dict) and profile.get('id')})


def verified_summary(path):
    """Small, independent display metadata with the same file-identity seal.

    The summary cache is separate: reading a prior run for geometry reuse must
    not make each GUI tick deserialize the full current 55-MB scientific plan.
    """
    path=Path(path).resolve();signature=_signature(path)
    with _lock:blob=_summaries.get(signature)
    if blob is None:
        if signature[3]>2<<20 and os.environ.get('COMPASS_ANALYSIS_READ_CHILD')!='1':
            from .analysis_gui_reads import external
            packet=external('plan_metadata',path=str(path));value=packet['summary']
            require(_signature(path)==signature,'ANALYSIS_SOURCE_BUSY','План изменился во время чтения.')
            with _lock:
                _headers[signature]=tuple(packet['header'])
                while len(_headers)>16:_headers.popitem(last=False)
        else:value=_summary(verified_plan(path))
        blob=pickle.dumps(value,protocol=5)
        with _lock:
            _summaries[signature]=blob
            while len(_summaries)>8:_summaries.popitem(last=False)
    require(_signature(path)==signature,'ANALYSIS_SOURCE_BUSY','План изменился во время чтения.')
    return pickle.loads(blob)

def _header(value):
    units=value['units']
    return (value['id'],value['run_id'],value['biological_n'],len({u['key'] for u in units})==len(units) and all(u['project_id']==value['project_id'] for u in units))

def verified_identity(path):
    """The same sealed/roster proof without cloning seven MB for every unit."""
    expected_run_id=Path(path).parent.name;path=Path(path).resolve();before=_signature(path)
    with _lock:cached=_cached;header=_headers.get(before)
    if header is not None:pass
    elif cached is not None and cached[0]==before:
        header=cached[2];require(_signature(path)==before,'ANALYSIS_SOURCE_BUSY','План изменился во время чтения.')
    elif before[3]>2<<20 and os.environ.get('COMPASS_ANALYSIS_READ_CHILD')!='1':
        verified_summary(path)
        with _lock:header=_headers[before]
    else:header=_header(verified_plan(path))
    require(_signature(path)==before,'ANALYSIS_SOURCE_BUSY','План изменился во время чтения.')
    require(header[1]==expected_run_id and header[2]==1,'ANALYSIS_PLAN','Не совпала identity запуска.')
    require(header[3],'ANALYSIS_PLAN','Изменён roster проекта.')
    return header[0]

def verified_plan(path):
    global _cached
    path=Path(path).resolve();before=_signature(path)
    with _lock:cached=_cached
    hit=cached is not None and cached[0]==before
    try:
        # These bytes are created below from validated JSON primitives in this
        # process only. No pickle file or external pickle bytes are ever read.
        value=pickle.loads(cached[1]) if hit else json.loads(path.read_text(),parse_constant=lambda x:(_ for _ in ()).throw(ValueError(x)))
    except (OSError,ValueError) as error:
        raise RouteError('ANALYSIS_FILE','Файл анализа отсутствует или повреждён.',path=str(path)) from error
    if not hit:verify_sealed(value,SCHEMAS['plan'])
    require(_signature(path)==before,'ANALYSIS_SOURCE_BUSY','План изменился во время чтения.')
    if not hit:
        blob=pickle.dumps(value,protocol=5) if before[3]<=MAX_BYTES else None
        with _lock:_cached=(before,blob,_header(value)) if blob is not None and len(blob)<=MAX_BYTES else None
    return value
