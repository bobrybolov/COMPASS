"""Analysis v1 contracts, bounded shards and immutable file commits.

This dispatcher is additive. It never weakens the legacy P10 guard=null reader.
"""
from __future__ import annotations
import copy, json, math, os, re
from pathlib import Path
from .core import RouteError, atomic_bytes, atomic_json, canonical, file_hash, identity

SCHEMAS={k:'compass.analysis-'+k+'/1' for k in ('plan','object','domain','cohort','metric','cluster','report')}
TARGETS=('488_soma','647_soma','DAPI_nucleus')
STATES={'OBSERVED','VALID_ZERO','VALID_EMPTY','MISSING','NOT_RUN','UNSUPPORTED','ERROR','STALE','EXTRAPOLATED'}
ROOT=Path(__file__).parent/'spec/revisions/2026-11-06-analysis-review'

def require(value,code='ANALYSIS_CONTRACT',message='Нарушен контракт анализа.',**details):
    if not value:raise RouteError(code,message,**details)

def application_scope(units):
    """Read the addressed channel scope, without promoting technical CHECK to biology."""
    units=list(units)
    if any(u.get('qualified_target_scope') for u in units):
        scope=units[0].get('qualified_target_scope') or []
        cid=units[0].get('common_set_id')
        require(scope and scope==[t for t in TARGETS if t in scope]
                and isinstance(cid,str) and re.fullmatch('[a-f0-9]{64}',cid)
                and len({u.get('admission_p10_reference_id') for u in units})==1
                and all(len({(u.get('channel_release_id'),u.get('check_receipt_id')) for u in units if u['target']==t})==1
                        for t in scope)
                and all(u.get('qualified_target_scope')==scope and u.get('common_set_id')==cid
                        and not u.get('target_scope') and u['target'] in scope
                        and u.get('check_qualification')=='ENGINEERING_ONLY'
                        and all(isinstance(u.get(k),str) and re.fullmatch('[a-f0-9]{64}',u[k])
                                for k in ('channel_release_id','check_receipt_id','admission_p10_reference_id'))
                        for u in units),
                'ANALYSIS_TARGET_SCOPE','Несовместимые области поканального допуска Analysis.')
        return tuple(scope)
    if not any(unit.get('target_scope') for unit in units):
        return TARGETS
    operators={unit.get('common_operator_id') for unit in units}
    require(len(operators)==1 and isinstance(next(iter(operators)),str)
            and re.fullmatch('[a-f0-9]{64}',next(iter(operators)))
            and all(unit.get('target_scope')==[TARGETS[0]] and unit['target']==TARGETS[0] for unit in units),
            'ANALYSIS_TARGET_SCOPE','Нельзя объединять одно- и трёхканальные поколения или разные операторы AF488.')
    return (TARGETS[0],)

def read(path):
    try:
        with Path(path).open() as stream:return json.load(stream,parse_constant=lambda x:(_ for _ in ()).throw(ValueError(x)))
    except (OSError,ValueError) as error:raise RouteError('ANALYSIS_FILE','Файл анализа отсутствует или повреждён.',path=str(path)) from error

def inside(root,name):
    root=Path(root).resolve();p=Path(name)
    require(not p.is_absolute() and '..' not in p.parts and p.parts,'ANALYSIS_PATH','Недопустимый путь.')
    q=root/p;require(q.resolve().is_relative_to(root) and not q.is_symlink(),'ANALYSIS_PATH','Выход за пределы пакета.');return q

def sealed(value,field='id'):
    value=copy.deepcopy(value);value[field]=identity({k:v for k,v in value.items() if k!=field});return value

def verify_sealed(value,schema=None,field='id'):
    require(isinstance(value,dict) and value.get(field)==identity({k:v for k,v in value.items() if k!=field}),'ANALYSIS_IDENTITY','Изменён frozen manifest.')
    if schema:require(value.get('schema')==schema,'ANALYSIS_SCHEMA','Неизвестная версия анализа.')
    return value

def recipe():
    value=read(ROOT/'recipe.json');sources=read(ROOT/'sources.json')
    for row in sources['sources']:require(file_hash(inside(ROOT,row['path']))==row['sha256'],'ANALYSIS_SOURCE_CHANGED','Изменён научный источник.')
    require(value['schema']=='compass.analysis-recipe/1','ANALYSIS_PROFILE','Неизвестный рецепт.')
    return value

def source_pins():
    return {str(p.relative_to(ROOT)):file_hash(p) for p in sorted(ROOT.rglob('*')) if p.is_file()}

_binding_cache={}

def file_binding(path):
    p=Path(path).expanduser().resolve(strict=True);require(p.is_file(),'ANALYSIS_SOURCE','Нужен файл.')
    before=p.stat();key=(str(p),before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)
    if key in _binding_cache:return copy.deepcopy(_binding_cache[key])
    h=file_hash(p);after=p.stat()
    require((before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)==(after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns),'ANALYSIS_SOURCE_BUSY','Источник меняется во время снимка.')
    value=dict(path=str(p),sha256=h,bytes=after.st_size)
    if len(_binding_cache)>8192:_binding_cache.clear()
    _binding_cache[key]=value;return copy.deepcopy(value)

_checked={}
def check_binding(binding):
    p=Path(binding['path']);s=p.stat();key=(str(p.resolve()),s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
    require(s.st_size==binding['bytes'] and (_checked.get(key)==binding['sha256'] or file_hash(p)==binding['sha256']),'ANALYSIS_SOURCE_CHANGED','Исходный файл изменён или ещё не получен.',path=str(p))
    if len(_checked)>8192:_checked.clear()
    _checked[key]=binding['sha256'];return p

def snapshot_freshness(plan,*,boundary=lambda:None):
    """Check addressed source files too; a report manifest alone is insufficient."""
    bindings={}
    def walk(value,address):
        if isinstance(value,dict):
            if {'path','sha256','bytes'}<=set(value):
                key=(value['path'],value['sha256']);entry=bindings.setdefault(key,dict(binding=value,addresses=[]));entry['addresses'].append(address);return
            for key,item in value.items():walk(item,address+'.'+str(key))
        elif isinstance(value,list):
            for i,item in enumerate(value):walk(item,address+'['+str(i)+']')
    walk(plan.get('sources',[]),'sources');walk(plan.get('units',[]),'units');walk(plan.get('profiles',{}),'profiles');rows=[]
    for entry in bindings.values():
        boundary()
        binding=entry['binding']
        try:check_binding(binding);state='MATCHED';reason=None
        except (OSError,RouteError) as error:state='STALE' if Path(binding['path']).exists() else 'OFFLINE';reason=getattr(error,'code',type(error).__name__)
        rows.append(dict(path=binding['path'],sha256=binding['sha256'],addresses=entry['addresses'],state=state,reason=reason))
    return dict(state='MATCHED' if all(r['state']=='MATCHED' for r in rows) else 'STALE' if any(r['state']=='STALE' for r in rows) else 'OFFLINE',rows=rows,scope='HISTORICAL_IMMUTABLE_SNAPSHOT; REFRESH_CREATES_NEW_PLAN')

def metric(name,value,unit,*,reason=None,state=None,numerator=None,denominator=None,expected=1,eligible=None,numeric=None,cohort_id=None,domain_id=None,**extra):
    require(value is None or isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value))
    if state is None:state=('MISSING' if value is None else 'VALID_ZERO' if value==0 else 'OBSERVED')
    require(state in STATES and (value is None)==(state in {'MISSING','NOT_RUN','UNSUPPORTED','ERROR','STALE'}),'ANALYSIS_METRIC_STATE','Число и статус метрики не согласованы.')
    require(value is not None or bool(reason),'ANALYSIS_METRIC_REASON','У пропуска нужна причина.')
    return dict(schema=SCHEMAS['metric'],metric_id=name,value=value,unit=unit,state=state,reason=reason,numerator=numerator,denominator=denominator,expected=expected,eligible=(expected if value is not None else 0) if eligible is None else eligible,numeric=(1 if value is not None else 0) if numeric is None else numeric,cohort_id=cohort_id,domain_id=domain_id,profile='ANALYSIS_1.1',**extra)

def write_rows(folder,name,rows,*,max_rows=1000,max_bytes=32*1024**2):
    """Stream deterministic shards. Manifest commits the full roster, never a prefix."""
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);parts=[];chunk=[];size=0;total=0
    def flush():
        nonlocal chunk,size
        if not chunk:return
        n=name+'-'+format(len(parts),'05d')+'.jsonl';p=folder/n;data=b''.join(chunk);atomic_bytes(p,data)
        parts.append(dict(file=n,sha256=file_hash(p),bytes=len(data),rows=len(chunk)));chunk=[];size=0
    for row in rows:
        data=canonical(row)+b'\n';require(len(data)<=max_bytes,'ANALYSIS_ROW_BUDGET','Одна запись превышает лимит файла.')
        if chunk and (len(chunk)>=max_rows or size+len(data)>max_bytes):flush()
        chunk.append(data);size+=len(data);total+=1
    flush();return dict(rows=total,shards=parts,ordering='FROZEN_UNIT_THEN_GLOBAL_ID')

def iter_rows(folder,manifest,*,offset=0,limit=None):
    require(type(offset) is int and offset>=0 and (limit is None or type(limit) is int and limit>=0))
    consumed=shown=total=0
    for part in manifest['shards']:
        p=inside(folder,part['file']);require(p.stat().st_size==part['bytes'] and file_binding(p)['sha256']==part['sha256'],'ANALYSIS_SHARD_CHANGED','Изменилась таблица анализа.')
        if limit is not None and (consumed+part['rows']<=offset or shown>=limit):
            # Keep exact roster verification; paging need not parse earlier JSON
            # after the immutable table has passed its full semantic reader.
            with p.open('rb') as stream:n=sum(block.count(b'\n') for block in iter(lambda:stream.read(4*1024**2),b''))
            require(n==part['rows'],'ANALYSIS_SHARD_CHANGED','Число строк не совпало.');consumed+=n;total+=n;continue
        n=0
        with p.open() as f:
            for line in f:
                row=json.loads(line,parse_constant=lambda x:(_ for _ in ()).throw(ValueError(x)));n+=1
                if consumed>=offset and (limit is None or shown<limit):yield row;shown+=1
                consumed+=1
        require(n==part['rows'],'ANALYSIS_SHARD_CHANGED','Число строк не совпало.');total+=n
    require(total==manifest['rows'],'ANALYSIS_SHARD_CHANGED','Нарушен общий знаменатель.')

def commit(folder,files,*,binding,kind):
    folder=Path(folder);v=sealed(dict(schema='compass.analysis-commit/1',kind=kind,binding=binding,files={n:file_hash(inside(folder,n)) for n in sorted(set(files))}))
    atomic_json(folder/'commit.json',v);return v

def verify_commit(folder,*,binding=None,kind=None):
    folder=Path(folder);v=verify_sealed(read(folder/'commit.json'),'compass.analysis-commit/1')
    require((binding is None or v['binding']==binding) and (kind is None or v['kind']==kind),'ANALYSIS_COMMIT_BINDING','Получен другой committed результат.')
    for n,h in v['files'].items():require(file_binding(inside(folder,n))['sha256']==h,'ANALYSIS_COMMIT_CHANGED','Изменён committed файл.',file=n)
    return v
