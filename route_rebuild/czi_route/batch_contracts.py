"""Additive V2 contracts. Semantic work units are independent of GPU assignment."""
from .core import TARGETS
from .remote_contracts import fields,identifier,require,sha256,digest

SCHEMA='compass.batch/1'
CAPABILITIES=['BATCH_UNITS_V1','MULTI_GPU_ADMISSION_V1','MISSING_OBJECTS_V1',
              'CLOSED_HANDOFF_V1','APPLICATION_FIELDS_V1','BATCH_OUTPUTS_V1','PARALLEL_RECEIVE_V1','OPERATION_PROGRESS_V1','ADAPTIVE_TWO_TRAIN_V1']
CAPABILITIES.append('COMPARISON_ABC_V1')
CAPABILITIES.append('XY_TRAIN_CHECK_V1')
OPERATIONS=('SUITABILITY_RANK3','FINETUNE_FIXED_50','FINETUNE_ADAPTIVE','APPLY_PROJECT_3D','COMPARE_ABC','FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D')
from .xy_volume_remote import OPERATIONS as VOLUME_OPS
OPERATIONS+=VOLUME_OPS
CAPABILITIES.append('XY_VOLUME_CPU_V1')
CAPABILITIES.append('OPERATION_CONTEXT_V1')
CAPABILITIES.append('FROZEN_OPERATION_INPUT_V1')
CAPABILITIES.append('XY_VOLUME_AUTO_V1')
TERMINAL=('SUCCEEDED','FAILED','CANCELLED','BLOCKED')
ACTIVE=('RUNNING','LAUNCHING','PAUSING','CANCELLING','OUTCOME_UNKNOWN')

def batch_spec(value):
    fields(value,('schema','command_id','project_id','operation','profile_ids',
                  'payload_artifact','wall_seconds','environment_kind','expected_revision'),
                 ('unit_batch_size','initial_intent','owner_deadline_utc','expected_input_sha256','operation_context'))
    if 'operation_context' in value:
        from .operation_context import OperationContext
        OperationContext.read(value['operation_context'],changing=True)
    require(value['schema']==SCHEMA and value['operation'] in OPERATIONS)
    for key in ('command_id','project_id'):identifier(value[key])
    sha256(value['payload_artifact'])
    ids=value['profile_ids']
    require(isinstance(ids,list) and 0<len(ids)<=64 and len(set(ids))==len(ids))
    for id_ in ids:identifier(id_)
    require(value['environment_kind'] in ('REAL','SYNTHETIC'))
    require(type(value['wall_seconds']) is int and 10<=value['wall_seconds']<=604800)
    require(type(value['expected_revision']) is int and value['expected_revision']>=0)
    require(type(value.get('unit_batch_size',4)) is int and 1<=value.get('unit_batch_size',4)<=16)
    require(value.get('initial_intent','RUN') in ('RUN','PAUSE'))
    if 'expected_input_sha256' in value:
        require(value['operation']=='ASSEMBLE_XY_3D' or value.get('operation_context',{}).get('binding')=='KNOWN' and value['operation_context'].get('parameters',{}).get('input_snapshot_sha256')==value['expected_input_sha256'],'BATCH_INPUT_BINDING','Для общего input binding нужен подтверждённый контекст новой версии.')
        sha256(value['expected_input_sha256'])
    if 'owner_deadline_utc' in value:
        import math
        limit=value['owner_deadline_utc']
        require(value['operation'] in VOLUME_OPS and type(limit) in (int,float) and math.isfinite(limit) and limit>0,'BATCH_OWNER_DEADLINE','Неверный абсолютный предел CPU/XY конвейера.')
    return value

def execution_scope(operation,request):
    """The internal group cannot obtain a looser admission than its actual work."""
    if operation!='EXECUTE_UNITS':return operation
    fields(request,('operation','units'))
    op=request['operation']
    require(op in ('SUITABILITY_RANK3','FINETUNE_TARGET_50','FINETUNE_ADAPTIVE_TARGET','APPLY_PROJECT_3D','COMPARE_ABC','FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D')+VOLUME_OPS)
    require(isinstance(request['units'],list) and 0<len(request['units'])<=16)
    keys=[]
    for unit in request['units']:
        fields(unit,('key','request'),('resume_files',));sha256(unit['key']);require(isinstance(unit['request'],dict));keys.append(unit['key'])
    require(len(set(keys))==len(keys))
    if op in ('FINETUNE_TARGET_50','FINETUNE_ADAPTIVE_TARGET'):require(len(keys)==1)
    if op.startswith('FINETUNE_XY_') or op=='CHECK_XY_2D':require(len(keys)==1)
    if op in VOLUME_OPS:require(len(keys)==1)
    return 'FINETUNE_FIXED_50' if op=='FINETUNE_TARGET_50' else 'FINETUNE_ADAPTIVE' if op=='FINETUNE_ADAPTIVE_TARGET' else op

def expand_units(operation,request,environment_kind,files):
    """Only the declared immutable roster determines the denominator."""
    if operation in VOLUME_OPS:
        from .xy_volume_remote import expand
        requests=expand(operation,request,environment_kind,files)
    elif operation in ('FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D'):
        from .xy_remote import expand_requests
        requests=expand_requests(operation,request,environment_kind,files)
    elif operation=='COMPARE_ABC':
        from .comparison_contracts import expand
        if environment_kind=='SYNTHETIC':
            from .comparison_synthetic import fixture_request
            request=fixture_request(request)
        requests=expand(request,files,synthetic=environment_kind=='SYNTHETIC')
    elif environment_kind=='SYNTHETIC':
        fields(request,(),('fixture_updates','fixture_delay','fixture_scenes','fixture_blocked','fixture_no_gain'))
        count=request.get('fixture_scenes',3)
        require(type(count) is int and 1<=count<=1000)
        rows=[dict(target=t,scene='SYN_'+str(i)) for i in range(count) for t in TARGETS]
        if operation in ('FINETUNE_FIXED_50','FINETUNE_ADAPTIVE'):rows=[dict(target=t) for t in TARGETS]
        if operation=='SUITABILITY_RANK3':rows=[dict(scene='SYN_'+str(i)) for i in range(count)]
        requests=[dict(request,**r) for r in rows]
    elif operation in ('FINETUNE_FIXED_50','FINETUNE_ADAPTIVE'):
        fields(request,('input_manifest','base_checkpoint','seed')+ (('validation_profile',) if operation=='FINETUNE_ADAPTIVE' else ()),('prepared_dataset',))
        requests=[dict(request,target=t) for t in TARGETS]
    elif operation=='SUITABILITY_RANK3':
        fields(request,('base_checkpoint','cases'));require(isinstance(request['cases'],list) and request['cases'])
        ids=[c['scene']['id'] for c in request['cases']];require(len(set(ids))==len(ids),'DUPLICATE_SCENE','Повтор сцены в партии.')
        requests=[dict(base_checkpoint=request['base_checkpoint'],cases=[c]) for c in request['cases']]
    else:
        fields(request,('units','roster_sha256'));require(isinstance(request['units'],list) and request['units'])
        require(digest([dict(scene=u['scene_id'],target=u['target']) for u in request['units']])==request['roster_sha256'],'APPLICATION_ROSTER_CHANGED','Не совпал полный roster проекта.')
        pairs=[(u['scene_id'],u['target']) for u in request['units']]
        require(len(pairs)==len(set(pairs)))
        for scene in set(p[0] for p in pairs):require({p[1] for p in pairs if p[0]==scene}==set(TARGETS),'APPLICATION_ROSTER_INCOMPLETE','Нужны все три target, включая blocked.')
        generations={t:set() for t in TARGETS}
        from .server.application import validate_request
        for unit in request['units']:
            if unit.get('blockers'):continue
            validate_request(unit)
            for name,key in (('W_file','W_sha256'),('checkpoint_file','checkpoint_sha256'),('model_manifest_file','model_manifest_sha256'),('preparation_manifest_file','preparation_sha256')):
                require(files.get(unit[name])==unit[key],'APPLICATION_INPUT_CHANGED','Входы не совпали с frozen closure.')
            if 'model_evidence_file' in unit:require(files.get(unit['model_evidence_file'])==unit.get('model_evidence_sha256'),'MODEL_SELECTION_REPORT','Нет frozen model evidence в closure.')
            generations[unit['target']].add(unit['checkpoint_sha256'])
        require(all(len(g)<=1 for g in generations.values()),'MODEL_GENERATION_MIXED','В одной партии нужен один frozen checkpoint каждого target.')
        requests=request['units']
    result=[]
    for i,args in enumerate(requests):
        closure=required_files(operation,args,files)
        key=digest(dict(operation=operation,request=args,files=closure))
        reasons=list(args.get('application',args).get('blockers',[]))
        if environment_kind=='SYNTHETIC' and i in request.get('fixture_blocked',[]):reasons.append('SYNTHETIC_BLOCKED_INPUT')
        require(isinstance(reasons,list) and all(isinstance(r,str) and r for r in reasons))
        result.append(dict(key=key,ordinal=i,request=args,files=closure,blockers=sorted(set(reasons))))
    require(len({r['key'] for r in result})==len(result),'DUPLICATE_UNIT','Повторная единица работы.')
    return result

def required_files(operation,request,files):
    if operation in VOLUME_OPS:return dict(files)
    if operation in ('FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D'):return dict(files)
    if operation in ('FINETUNE_FIXED_50','FINETUNE_ADAPTIVE'):return dict(files)
    names=set()
    def visit(v):
        if isinstance(v,str) and v in files:names.add(v)
        elif isinstance(v,dict):
            for x in v.values():visit(x)
        elif isinstance(v,list):
            for x in v:visit(x)
    visit(request)
    return {name:files[name] for name in sorted(names)}
