"""Versioned A/B/C semantics. No arrays, tuning or implicit model substitution."""
from .core import TARGETS,MODEL_SHA256
from .remote_contracts import digest,require,fields

OP='COMPARE_ABC'
ARMS=('A_BASE_UNPROCESSED','B_BASE_PREPARED','C_FT3ORI_PREPARED')
BIAS='HUMAN_CORRECTED_MODEL_ASSISTED_PREPARED_VIEW_NOT_BLIND'

def validate_unit(unit,files=None,*,synthetic=False):
    fields(unit,('application','comparison'))
    a,c=unit['application'],unit['comparison']
    fields(c,('schema','plan_sha256','project_id','scope','arm_id','model_role','source_sha256','raw','GT','profile_set_sha256'),('suitability',))
    require(c['schema']=='compass.comparison-unit/1' and c['scope'] in ('CHECK','PROJECT') and c['arm_id'] in ARMS,'ABC_UNIT','Неизвестная единица A/B/C.')
    require(c['model_role']==('FINETUNED' if c['arm_id']==ARMS[2] else 'BASE_PRETRAINED'),'ABC_MODEL_ROLE','Нарушена роль весов A/B/C.')
    require(a['target'] in TARGETS,'ABC_TARGET','Неизвестный target.')
    if not a.get('blockers') and not synthetic:
        if c['scope']=='CHECK':
            gt=c.get('GT') or {}
            require(bool(gt.get('file') and gt.get('sha256') and gt.get('snapshot_sha256') and gt.get('reference_releases')) and gt.get('bias')==BIAS,
                    'ABC_GT_NOT_FROZEN','CHECK требует замороженную полную GT; отсутствующая разметка не считается фоном.')
        from .server.application import validate_request
        validate_request(a)
        if c['model_role']=='BASE_PRETRAINED':require(a['checkpoint_sha256']==MODEL_SHA256,'ABC_BASE_MODEL','A/B используют точные исходные веса.')
        for name,key in [('W_file','W_sha256'),('checkpoint_file','checkpoint_sha256'),('model_manifest_file','model_manifest_sha256'),('preparation_manifest_file','preparation_sha256')]:
            if files is not None:require(files.get(a[name])==a[key],'ABC_FILE_BINDING','Файл не входит в frozen closure.')
    for descriptor in (c['raw'],c['GT']):
        if descriptor and descriptor.get('file') and files is not None:require(files.get(descriptor['file'])==descriptor['sha256'],'ABC_FILE_BINDING','Не совпал raw/GT descriptor.')
    if c['scope']=='CHECK':require(a['role'] in ('CHECK','CHECK_DEVELOPMENT'),'ABC_CHECK_ROLE','В CHECK входят только четыре закреплённых CHECK.')
    return unit

def expand(request,files,*,synthetic=False):
    fields(request,('plan','plan_sha256','units'))
    plan=request['plan'];require(plan.get('schema')=='compass.comparison-plan/1' and digest(plan)==request['plan_sha256'],'ABC_PLAN_CHANGED','Изменился frozen план сравнения.')
    require(plan.get('scope') in ('CHECK','PROJECT') and plan.get('CHECK_tuning') is False and plan.get('biological_n')==1 and len(plan['scene_ids'])==len(set(plan['scene_ids'])),'ABC_PLAN','Не заданы роли и полный состав плана.')
    if not synthetic:require(plan.get('base_checkpoint_sha256')==MODEL_SHA256 and set(plan.get('model_hashes',{}))==set(TARGETS),'ABC_MODEL_ROLE','Не закреплена общая генерация моделей.')
    keys=[(u['application']['scene_id'],u['application']['target'],u['comparison']['arm_id']) for u in request['units']]
    expected={(s,t,arm) for s in plan['scene_ids'] for t in TARGETS for arm in ARMS}
    require(len(keys)==len(set(keys)) and set(keys)==expected,'ABC_ROSTER','Нужны все сцены×3канала×A/B/C, включая blocked.')
    if plan['scope']=='CHECK':require(len(plan['scene_ids'])==4,'ABC_CHECK_ROSTER','Нужны четыре CHECK.')
    for u in request['units']:
        validate_unit(u,files,synthetic=synthetic);c=u['comparison']
        require('suitability' not in c or 'suitability' in plan,'ABC_PLAN_CHANGED','Рейтинг не закреплён в плане сравнения.')
        require(c['plan_sha256']==request['plan_sha256'] and c['project_id']==plan['project_id'] and c['scope']==plan['scope'] and c['profile_set_sha256']==plan['profile_set_sha256'],'ABC_PLAN_CHANGED','Единица относится к другому плану.')
        if 'suitability' in plan:
            require(c.get('suitability')==plan['suitability'].get(u['application']['scene_id']+':'+u['application']['target']),'ABC_PLAN_CHANGED','Изменился закреплённый рейтинг источника.')
        if not synthetic:
            a=u['application'];expected=plan['model_hashes'][a['target']] if c['arm_id']==ARMS[2] else MODEL_SHA256
            require(a['checkpoint_sha256']==expected,'ABC_MODEL_GENERATION','Варианты должны использовать одну закреплённую генерацию весов.')
    for scene in plan['scene_ids']:
        for target in TARGETS:
            rows=[u for u in request['units'] if u['application']['scene_id']==scene and u['application']['target']==target]
            ready=[u for u in rows if not u['application'].get('blockers')]
            for key in (() if synthetic else ('grid','profile','profile_sha256')):
                require(len({digest(u['application'][key]) for u in ready})<=1,'ABC_PAIR_MISMATCH','У вариантов различаются сетка/P09/план.')
            for key in ('GT','raw','source_sha256'):
                require(len({digest(u['comparison'][key]) for u in rows})==1,'ABC_PAIR_MISMATCH','У вариантов различаются источник или GT.')
            bc=[u['application'] for u in ready if u['comparison']['arm_id'] in ARMS[1:]]
            require(len({u.get('W_sha256') for u in bc})<=1,'ABC_PAIR_MISMATCH','B/C должны использовать одни W bytes.')
    return request['units']
