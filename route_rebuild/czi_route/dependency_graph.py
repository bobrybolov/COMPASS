"""T56 semantic dependency DAG. Reuse evidence is never a scientific grant."""
from __future__ import annotations
import copy,hashlib,math,os,re,time
from pathlib import Path
from .core import RouteError,canonical,identity,check_cancel

SCHEMA='czi-route.dependency-snapshot/1'
PROFILE='LOCAL_SEMANTIC_DEPENDENCIES_V1'
STAGES={'RAW','METADATA','RANKING','WINDOW','WORKING','PRESENTATION','ANNOTATION','TRAIN_GT','CHECK_GT',
 'SECTIONS','MODEL','PREDICTION_A','PREDICTION_B','PREDICTION_C','MEASUREMENT','EVALUATION','QC','PROJECT_REPORT',
 'EXPERIMENT','RESEARCH','REPORT_ASSETS','OPAQUE'}
CONTENT_STAGES={'RAW','WORKING','PRESENTATION','TRAIN_GT','CHECK_GT','SECTIONS','MODEL',
 'PREDICTION_A','PREDICTION_B','PREDICTION_C','MEASUREMENT','EVALUATION','PROJECT_REPORT','EXPERIMENT','RESEARCH'}


def compact_inputs(value):
    """Keep explanatory field names; large immutable values retain their full content hash.

    No sample, truncation or numeric tolerance enters the identity. The original
    scientific payload stays in its producing artifact, outside this inspection.
    """
    if isinstance(value,(list,str)) and len(value)>64 or isinstance(value,dict) and len(value)>256:
        body=canonical(value)
        return dict(dependency_content_sha256=hashlib.sha256(body).hexdigest(),canonical_bytes=len(body),items=len(value),kind=type(value).__name__)
    if isinstance(value,(dict,list)):
        compact={k:compact_inputs(v) for k,v in value.items()} if isinstance(value,dict) else [compact_inputs(v) for v in value]
        if len(canonical(compact))>1024:
            body=canonical(value)
            return dict(dependency_content_sha256=hashlib.sha256(body).hexdigest(),canonical_bytes=len(body),items=len(value),kind=type(value).__name__)
        return compact
    return copy.deepcopy(value)


def _validate_node(value):
    if (not isinstance(value,dict) or not isinstance(value.get('key'),str) or not value['key']
            or value.get('stage') not in STAGES or not isinstance(value.get('inputs'),dict)
            or not isinstance(value.get('scope'),dict) or not isinstance(value.get('label'),str)
            or type(value.get('available')) is not bool or value.get('qualification')!='NOT_QUALIFIED'
            or not isinstance(value.get('parents'),list) or any(not isinstance(p,str) or not p for p in value['parents'])
            or value['parents']!=sorted(set(value['parents'])) or not isinstance(value.get('reasons'),list)
            or any(not isinstance(r,str) or not r for r in value['reasons']) or not isinstance(value.get('payloads'),list)
            or value.get('step') is not None and (type(value['step'])is not int or not 0<=value['step']<=12)):
        raise RouteError('DEPENDENCY_NODE_INVALID','Неподдерживаемый узел зависимостей.')
    for p in value['payloads']:
        if not isinstance(p,dict) or p.get('state') not in ('VERIFIED','UNVERIFIED','UNAVAILABLE','CHANGED'):
            raise RouteError('DEPENDENCY_PAYLOAD_INVALID','Неподдерживаемое свидетельство файла.')
        if p['state']=='VERIFIED' and (not isinstance(p.get('sha256'),str) or not re.fullmatch('[a-f0-9]{64}',p['sha256'])
                or type(p.get('bytes'))is not int or p['bytes']<0):
            raise RouteError('DEPENDENCY_PAYLOAD_INVALID','Проверенному файлу нужны фактические SHA-256 и размер.')
    if value['stage'] in CONTENT_STAGES and not value['payloads'] and 'PAYLOAD_MISSING' not in value['reasons']:
        value['reasons'].append('PAYLOAD_MISSING')
    if not value['available'] and not value['reasons']:value['reasons'].append('RESULT_NOT_AVAILABLE')


def file_receipt(path,expected=None,*,budget=None,cancel=None):
    """Path/stat are observations, never the content identity; full SHA or unknown."""
    p=Path(path);value=dict(locator=str(p),expected_sha256=expected,sha256=None,observed_sha256=None,bytes=None,state='UNVERIFIED',reason=None)
    try:
        before=p.stat();value['bytes']=before.st_size
        if not p.is_file():raise OSError('not a regular file')
        if budget is not None and before.st_size>budget[0]:value['reason']='VERIFICATION_BYTE_BUDGET';return value
        h=hashlib.sha256()
        with p.open('rb') as stream:
            while chunk:=stream.read(2**20):check_cancel(cancel);h.update(chunk)
        after=p.stat()
        if (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns):
            value['reason']='FILE_CHANGED_DURING_VERIFICATION';return value
        if budget is not None:budget[0]-=before.st_size
        value['observed_sha256']=h.hexdigest()
        if expected is not None and expected!=h.hexdigest():value.update(state='CHANGED',reason='REGISTERED_CONTENT_HASH_MISMATCH');return value
        value.update(state='VERIFIED',sha256=h.hexdigest(),identity=dict(device=after.st_dev,inode=after.st_ino,size_bytes=after.st_size,mtime_ns=after.st_mtime_ns,ctime_ns=after.st_ctime_ns))
    except OSError as error:value.update(state='UNAVAILABLE',reason='SOURCE_UNAVAILABLE',detail=type(error).__name__)
    return value


def node(key,stage,inputs,parents=(),*,payloads=(),available=True,reasons=(),label=None,step=None,scope=None):
    if stage not in STAGES:raise RouteError('DEPENDENCY_STAGE_UNSUPPORTED','Неизвестный этап зависимости.',stage=stage)
    return dict(key=key,stage=stage,label=label or key,inputs={k:compact_inputs(v) for k,v in inputs.items()},parents=sorted(set(parents)),
        payloads=copy.deepcopy(list(payloads)),available=bool(available),reasons=list(reasons),step=step,scope=scope or {},qualification='NOT_QUALIFIED')


def order(nodes):
    mapping={v['key']:v for v in nodes}
    if len(mapping)!=len(nodes):raise RouteError('DEPENDENCY_DUPLICATE','Повторяется ключ зависимости.')
    result=[];seen=set();active=set()
    def visit(key):
        if key not in mapping:raise RouteError('DEPENDENCY_PARENT_MISSING','Не найден родительский узел.',key=key)
        if key in active:raise RouteError('DEPENDENCY_CYCLE','Циклическая зависимость не допускается.',key=key)
        if key in seen:return
        active.add(key)
        for parent in mapping[key]['parents']:visit(parent)
        active.remove(key);seen.add(key);result.append(key)
    for key in sorted(mapping):visit(key)
    return result


def payload_identity(receipt):
    return {k:receipt.get(k) for k in ('role','sha256','bytes','array','shape','dtype','state','reason')}


def finish(nodes,*,project_id,title='',registry=None,source_pins=None,created_at=None):
    """All input types are explicit. Locator/mtime/global project revision are excluded."""
    nodes=copy.deepcopy(nodes)
    if not isinstance(nodes,list) or not isinstance(project_id,str) or not project_id:raise RouteError('DEPENDENCY_SNAPSHOT_INVALID','Нужны узлы и идентификатор проекта.')
    for value in nodes:_validate_node(value)
    mapping={v['key']:v for v in nodes};ordered=order(nodes)
    for key in ordered:
        value=mapping[key]
        value['fingerprint']=identity(dict(profile=PROFILE,stage=value['stage'],scope=value['scope'],inputs=value['inputs'],
            parents={p:mapping[p]['fingerprint'] for p in value['parents']},payloads=[payload_identity(p) for p in value['payloads']]))
        own=value['available'] and not value['reasons'] and all(p.get('state')=='VERIFIED' and p.get('sha256') for p in value['payloads'])
        value['verified']=bool(own and all(mapping[p]['verified'] for p in value['parents']))
    result=dict(schema=SCHEMA,profile=PROFILE,project_id=project_id,title=title,created_at=time.time() if created_at is None else created_at,
        registry=registry or {},source_pins=source_pins or {},nodes=[mapping[k] for k in ordered],scientific_qualified=False,
        CHECK_access_granted=False,new_computation=False)
    result['id']=identity({k:v for k,v in result.items() if k!='id'});return result


def validate(snapshot):
    try:
        if snapshot['schema']!=SCHEMA or snapshot['profile']!=PROFILE or snapshot['scientific_qualified'] is not False or snapshot['CHECK_access_granted'] is not False or snapshot['new_computation'] is not False:raise ValueError('schema/scope')
        if type(snapshot['created_at']) not in (int,float) or not math.isfinite(snapshot['created_at']):raise ValueError('timestamp')
        expected=identity({k:v for k,v in snapshot.items() if k!='id'})
        if snapshot['id']!=expected:raise ValueError('snapshot hash')
        rebuilt=finish([{k:v for k,v in n.items() if k not in ('fingerprint','verified')} for n in snapshot['nodes']],project_id=snapshot['project_id'],title=snapshot['title'],registry=snapshot['registry'],source_pins=snapshot['source_pins'],created_at=snapshot['created_at'])
        if snapshot!=rebuilt:raise ValueError('node fingerprints/verification')
    except (KeyError,TypeError,ValueError) as error:raise RouteError('DEPENDENCY_SNAPSHOT_INVALID','Снимок зависимостей повреждён или не поддерживается.',detail=str(error)) from error
    return snapshot


def differences(old,new,path=''):
    """Bounded UI explanation; the complete old/new snapshots remain available."""
    if old==new:return []
    if isinstance(old,dict) and isinstance(new,dict):
        return [d for key in sorted(set(old)|set(new)) for d in differences(old.get(key),new.get(key),path+'/'+str(key))][:128]
    return [dict(path=path or '/',before=old,after=new)]


def _known_payload_change(before,after):
    """Loss of a checksum observation is not evidence that content changed."""
    if before==after:return False
    if before and after and len(before)!=len(after) and all(p.get('state')=='VERIFIED' for p in before+after):return True
    for prior,p in zip(before,after):
        if p.get('state')=='CHANGED':return True
        if prior.get('sha256') and p.get('sha256'):
            if any(prior.get(k)!=p.get(k) for k in ('role','array','sha256','bytes','shape','dtype')):return True
    return False


def assess(previous,current):
    validate(previous);validate(current)
    if previous['project_id']!=current['project_id']:raise RouteError('DEPENDENCY_PROJECT_MISMATCH','Для сравнения нужен тот же проект; копия имеет другую идентичность.')
    profile_changed=previous['registry'].get('capture_profile')!=current['registry'].get('capture_profile')
    old={v['key']:v for v in previous['nodes']};new={v['key']:v for v in current['nodes']};results={}
    for key in order(current['nodes']):
        v=new[key];prior=old.get(key);causes=[];known_change=False
        if prior is None:causes.append(dict(origin=key,path='/',reason='NEW_EXPECTED_RESULT',trace=[key]))
        else:
            for field in ('stage','scope','inputs','payloads'):
                before=prior[field];after=v[field]
                reason='DEPENDENCY_VALUE_CHANGED'
                if field=='payloads':
                    payload_changed=_known_payload_change(before,after);known_change|=payload_changed
                    reason='DEPENDENCY_VALUE_CHANGED' if payload_changed else 'VERIFICATION_NOT_CONFIRMED'
                    before=[payload_identity(p) for p in before];after=[payload_identity(p) for p in after]
                elif before!=after:
                    known_change|=not profile_changed
                    if profile_changed:reason='INSPECTION_PROFILE_CHANGED'
                for d in differences(before,after):causes.append(dict(origin=key,path=field+d['path'],reason=reason,trace=[key],before=d['before'],after=d['after']))
            if prior['parents']!=v['parents']:
                known_change|=not profile_changed;causes.append(dict(origin=key,path='parents',reason='INSPECTION_PROFILE_CHANGED' if profile_changed else 'DEPENDENCY_MEMBERSHIP_CHANGED',trace=[key],before=prior['parents'],after=v['parents']))
        for parent in v['parents']:
            known_change|=results[parent]['state']=='STALE' or results[parent]['state']=='NEW' and not profile_changed
            for cause in results[parent]['causes']:causes.append(dict(cause,trace=cause['trace']+[key]))
        # Dedupe root causes; retain one concrete causal path for each.
        unique={}
        for cause in causes:unique.setdefault((cause['origin'],cause['path'],cause['reason']),cause)
        causes=list(unique.values())
        same=prior is not None and prior['fingerprint']==v['fingerprint']
        state='NEW' if prior is None else 'REUSE_VERIFIED' if same and v['verified'] and prior['verified'] else 'STALE' if known_change else 'UNVERIFIED'
        if not v['verified']:
            for reason in v['reasons']:causes.append(dict(origin=key,path='verification',reason=reason,trace=[key]))
            for p in v['payloads']:
                if p.get('state')!='VERIFIED':causes.append(dict(origin=key,path='payload',reason=p.get('reason') or 'PAYLOAD_NOT_VERIFIED',trace=[key]))
        results[key]=dict(key=key,label=v['label'],stage=v['stage'],state=state,reuse_allowed=state=='REUSE_VERIFIED',
            old_fingerprint=prior['fingerprint'] if prior else None,fingerprint=v['fingerprint'],causes=causes,step=v['step'],
            availability='AVAILABLE' if v['available'] else 'UNAVAILABLE',qualification='NOT_QUALIFIED',
            action='KEEP_VERIFIED_PAYLOAD' if state=='REUSE_VERIFIED' else 'VERIFY_INPUTS' if not v['verified'] else 'NEW_GENERATION_PLAN')
    removed=[dict(key=k,label=v['label'],stage=v['stage'],state='HISTORICAL_ONLY',reuse_allowed=False,causes=[dict(origin=k,path='/',reason='NO_LONGER_IN_CURRENT_MEMBERSHIP',trace=[k])],step=v['step'],action='KEEP_HISTORY') for k,v in old.items() if k not in new]
    rows=[*results.values(),*removed]
    plan=[dict(key=v['key'],stage=v['stage'],action=v['action'],step=v['step'],depends_on=[p for p in new[v['key']]['parents'] if not results[p]['reuse_allowed']]) for v in results.values() if not v['reuse_allowed']]
    assessment=dict(schema='czi-route.dependency-assessment/1',previous_id=previous['id'],current_id=current['id'],project_id=current['project_id'],
        rows=rows,recompute_plan=plan,reusable=[v['key'] for v in rows if v['reuse_allowed']],expected=len(current['nodes']),
        verified_reusable=sum(v['reuse_allowed'] for v in rows),scientific_qualified=False,CHECK_access_granted=False,
        execution_requested=False,history_rewritten=False)
    if profile_changed:assessment['inspection_profile_changed']=True
    return assessment
