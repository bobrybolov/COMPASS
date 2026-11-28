"""Versioned M06b questions and reviewed scopes."""
from collections import defaultdict
import math

import numpy as np

from .analysis_contracts import TARGETS, require, sealed, verify_sealed
from .analysis_input_passport import is_number as numeric, is_sha
from .experiment_raw_metadata import utc
from . import experiment_fluorometry_raw as R

QUESTION = 'compass.fluorometry-question/1'
DIRECT = 'compass.fluorometry-direct-profile/1'
RELATIVE = 'compass.fluorometry-relative-profile/1'
ANATOMY = 'compass.fluorometry-anatomy-profile/1'
REGISTRATION = 'compass.fluorometry-roi-registration/1'
BRIDGE_PLAN = 'compass.fluorometry-repeat-plan/1'
BRIDGE = 'compass.fluorometry-repeat-transfer/1'
REPORT = 'compass.fluorometry-report/1'
REGION_RETURN = 'compass.fluorometry-region-return/1'
BACKGROUND = 'INDEPENDENT_ANATOMICAL_ROI_MEAN/1'
CORE = 'ARCHIVE_COMMON_CORE'
ROI = 'ANATOMICAL_ROI'
MASK = 'COMMITTED_MASK_CORE'
ESTIMANDS = ('RAW_MEAN','NET_MEAN','ZONE_RATIO','MASK_RAW_MEAN','OBJECT_CONTRAST','LOG_CONTRAST')
SCHEMAS = (QUESTION,DIRECT,RELATIVE,ANATOMY,REGISTRATION,BRIDGE_PLAN,BRIDGE,REPORT,REGION_RETURN)
EPS = 1e-8


def setting(row,key):
    val = row['settings'][key]
    return val['value'] if val['state'] != 'CONFLICT' else None


def name(x):
    return isinstance(x,str) and bool(x.strip()) and len(x)<=240


def positive(x):
    return numeric(x) and x>0


def fraction(x):
    return numeric(x) and 0<=x<=1


def proof(value, expected_unit=None):
    require(isinstance(value,dict) and name(value.get('author')) and name(value.get('basis'))
            and is_sha(value.get('source_sha256')) and (expected_unit is None or value.get('unit')==expected_unit),
            'FLUORO_EVIDENCE','Нужны автор, основание и SHA-256 источника.')
    return value


def extent(value):
    return R.interval(value)


def range_adu(value):
    extent(value)
    require(0<=value[0]<value[1]<=65535,'FLUORO_RANGE','Диапазон RAW ADU должен лежать в пределах детектора uint16.')
    return value


def scope(value):
    require(is_sha(value.get('configuration_key')) and utc(value.get('valid_from'))
            and utc(value.get('valid_until')) and utc(value['valid_from'])<=utc(value['valid_until'])
            and all(isinstance(value.get(k),list) and value[k] and all(map(name,value[k]))
                    and len(set(value[k]))==len(value[k]) for k in ('sessions','stain_batches')),
            'FLUORO_ACQUISITION_SCOPE','Укажите проверенный режим, период, сеансы и партии.')
    proof(value.get('linearity'))
    proof(value.get('stability'))
    range_adu(value.get('range_adu'))
    require(fraction(value.get('maximum_saturation_fraction')), 'FLUORO_LIMIT','Задайте предел насыщения как долю.')
    return value


def matches(row, value):
    t = utc(setting(row,'time_start'))
    end = utc(setting(row,'time_end'))
    return bool(row['configuration_key']==value['configuration_key'] and row['channel_verified']
                and row['geometry_verified'] and row['timing_verified'] and setting(row,'optical_section') and t and end
                and utc(value['valid_from'])<=t<=end<=utc(value['valid_until'])
                and setting(row,'session_id') in value['sessions']
                and setting(row,'stain_batch') in value['stain_batches'])


def _question(q):
    value = q.get('estimand')
    kind = q.get('domain')
    require(value in ESTIMANDS and kind in (CORE,ROI,MASK)
            and isinstance(q.get('projects'),list) and q['projects'] and len(set(q['projects']))==len(q['projects'])
            and all(map(name,q['projects'])) and is_sha(q.get('inventory_id'))
            and fraction(q.get('minimum_coverage')) and q['minimum_coverage']>0
            and fraction(q.get('maximum_saturation_fraction')),
            'FLUORO_QUESTION','Задайте показатель, опору, состав и допуски охвата и насыщения.')
    depth = q.get('eligible_depth_um')
    require(depth is None or positive(depth),'FLUORO_QUESTION','Физическая глубина должна быть положительной.')
    require(depth is not None or (kind==CORE and q.get('scale')=='NATIVE_DESCRIPTIVE'),
            'FLUORO_DEPTH','Для сопоставимости укажите общую физическую глубину.')
    require(q.get('scale') in ('NATIVE_DESCRIPTIVE','DIRECT','AFFINE','WITHIN_FIELD','TECHNICAL')
            and (value in ('OBJECT_CONTRAST','LOG_CONTRAST'))==(q['scale']=='TECHNICAL')
            and (value=='ZONE_RATIO')==(q['scale']=='WITHIN_FIELD'),
            'FLUORO_ESTIMAND','Шкала и определение показателя расходятся.')
    require((kind!=ROI and q.get('anatomy_id') is None or kind==ROI and is_sha(q.get('anatomy_id')))
            and (value not in ('ZONE_RATIO','NET_MEAN') or kind==ROI and q.get('background')==BACKGROUND)
            and (value in ('ZONE_RATIO','NET_MEAN') or q.get('background') is None)
            and (kind==MASK)==(value in ('MASK_RAW_MEAN','OBJECT_CONTRAST'))
            and (value!='LOG_CONTRAST' or kind==CORE), 'FLUORO_ESTIMAND','Область, фон и показатель несовместимы.')
    weights = q.get('strata_weights')
    require(q.get('field_weight') in ('VOLUME','EQUAL') and isinstance(weights,dict)
            and all(name(k) and positive(v) for k,v in weights.items())
            and (not weights or kind==ROI and math.isclose(sum(weights.values()),1.,abs_tol=EPS))
            and (q['field_weight']=='VOLUME' or value=='ZONE_RATIO'),
            'FLUORO_WEIGHTS','Проверьте веса полей и анатомических страт.')
    group = q.get('contrast')
    require(group is None or isinstance(group,dict) and name(group.get('factor'))
            and isinstance(group.get('levels'),list) and len(group['levels'])==2
            and all(map(name,group['levels'])) and len(set(group['levels']))==2,
            'FLUORO_FACTOR','Выберите две различающиеся группы одного фактора.')
    if value=='LOG_CONTRAST':
        require(is_sha(q.get('log_profile')) and name(q.get('log_recipe')),
                'FLUORO_LOG_PROFILE','Закрепите профиль независимых LoG-номинаций.')
    if q.get('range_adu') is not None:
        range_adu(q['range_adu'])
    require(q['scale']=='NATIVE_DESCRIPTIVE' or q.get('range_adu') is not None,
            'FLUORO_RANGE','Закрепите допустимый диапазон RAW до сравнения.')


def question(inventory,target,environment,*,projects=None,**changes):
    ids = sorted(projects if projects is not None else
                 [pid for pid,r in inventory['members'].items() if r['environment']==environment and not r['archived']])
    values=dict(schema=QUESTION,experiment_id=inventory['experiment_id'],inventory_id=inventory['id'],
                target=target,environment=environment,projects=ids,domain=CORE,estimand='RAW_MEAN',
                scale='NATIVE_DESCRIPTIVE',eligible_depth_um=None,background=None,anatomy_id=None,
                field_weight='VOLUME',strata_weights={},minimum_coverage=1.,
                maximum_saturation_fraction=0.,range_adu=None,contrast=None)
    values.update(changes)
    return validate(sealed(values))


def _profile(value):
    proof(value.get('review'))
    proof(value.get('matched_support'))
    require(positive(value.get('eligible_depth_um')) and isinstance(value.get('scopes'),list) and value['scopes']
            and (value['domain'] in (CORE,ROI,MASK))
            and (is_sha(value.get('anatomy_id')) if value['domain']==ROI else value.get('anatomy_id') is None),
            'FLUORO_PROFILE','Закрепите глубину, области и режимы.')
    for item in value['scopes']:
        scope(item)
    if value['schema']==DIRECT:
        roots = {s['configuration_key'] for s in value['scopes']}
        require(len(roots)==1 and value.get('scale_unit')=='ADU' and value.get('root') in roots
                and value.get('background') in (None,BACKGROUND)
                and (value.get('background') is None or value['domain']==ROI),
                'FLUORO_DIRECT_ROOT','Прямая шкала требует одного подтверждённого режима, единицы ADU и совместимого фона.')
    else:
        require(value['domain']==ROI and value.get('background')==BACKGROUND
                and positive(value.get('minimum_reference_adu')),
                'FLUORO_RATIO_PROFILE','Для отношения нужны анатомические зоны, фон и предел знаменателя.')


def _anatomy(value):
    proof(value.get('independent_landmarks'))
    require(isinstance(value.get('strata'),dict) and value['strata'] and len(value['strata'])<=64,
            'FLUORO_ANATOMY','Определите анатомические страты независимо от сигнала и групп.')
    for key,definition in value['strata'].items():
        regions=definition.get('regions',{})
        require(name(key) and definition.get('side') in ('LEFT','RIGHT','MIDLINE','BILATERAL')
                and name(definition.get('level')) and {'TARGET'}<=set(regions)<={'TARGET','BG_TARGET','REFERENCE','BG_REFERENCE'},
                'FLUORO_ANATOMY','Укажите целевую область и нужные зоны фона и опоры.')
        geometries=[]
        for region in regions.values():
            geometries.append((R.polygon(region['xy_um']),extent(region['z_um'])))
        for i,(p,z) in enumerate(geometries):
            for other,w in geometries[i+1:]:
                overlap=max(0.,min(z[1],w[1])-max(z[0],w[0]))
                require(not overlap or overlap*R.overlap_area(p,other)<=EPS,
                        'FLUORO_REGION_OVERLAP','Цель, опора и фон должны занимать непересекающиеся области.')


def _points(value):
    require(isinstance(value,list) and len(value)<=128 and all(isinstance(p,list)
            and len(p)==3 and all(map(numeric,p)) for p in value),
            'FLUORO_LANDMARKS','Нужны проверяемые физические опорные точки XYZ.')
    return np.asarray(value,float)


def transform(value):
    """Rigid XY and signed depth, tested on held-out anatomical landmarks."""
    fit,check = [],[]
    for key,parts in (('fit',fit),('validation',check)):
        parts.extend(_points(value[key][side]) for side in ('atlas','field'))
    a,b = fit
    x,y = check
    require(a.shape==b.shape and x.shape==y.shape and len(a)>=3 and len(x)>=1 and
            np.linalg.matrix_rank(a[:,:2]-a[0,:2])>=2 and np.linalg.matrix_rank(b[:,:2]-b[0,:2])>=2 and
            not ({tuple(p) for p in a}&{tuple(p) for p in x}) and
            not ({tuple(p) for p in b}&{tuple(p) for p in y}),
            'FLUORO_LANDMARKS','Нужны три неколлинеарные и отдельные проверочные точки.')
    # The anatomical side and Z polarity are fixed by the review, then checked.
    sign = value['z_sign']
    ac,bc = a[:,:2].mean(0),b[:,:2].mean(0)
    u,_,vt = np.linalg.svd((a[:,:2]-ac).T@(b[:,:2]-bc))
    handed = np.linalg.det(u@vt)
    rotation = u@np.diag([1.,float(value['xy_sign'])*handed])@vt
    origin = bc-ac@rotation
    z0 = float(np.mean(b[:,2]-sign*a[:,2]))

    def error(src,dst):
        pred=np.column_stack((src[:,:2]@rotation+origin,src[:,2]*sign+z0))
        return float(np.linalg.norm(pred-dst,axis=1).max())
    errors=[error(a,b),error(x,y)]
    require(max(errors)<=value['maximum_registration_error_um'],'FLUORO_ROI_REGISTRATION','Ошибка анатомической привязки превышает закреплённый допуск.')
    return dict(xy_matrix=rotation.tolist(),xy_origin_um=origin.tolist(),z_sign=sign,z_origin_um=z0,
                fit_error_um=errors[0],validation_error_um=errors[1])


def _registration(value):
    proof(value.get('review'),'um')
    require(is_sha(value.get('anatomy_id'))
            and all(name(value.get(k)) for k in ('section_id','frame','biological_unit_id','stratum','level'))
            and value.get('side') in ('LEFT','RIGHT','MIDLINE','BILATERAL')
            and value.get('xy_sign') in (-1,1) and value.get('z_sign') in (-1,1)
            and type(value['xy_sign']) is int and type(value['z_sign']) is int
            and positive(value.get('maximum_registration_error_um')),
            'FLUORO_ROI_REGISTRATION','Укажите животное, срез, репер, анатомическую страту и допуск.')
    matrix=value.get('transform',{})
    # Dependent geometry is checked against landmarks before storing. Use a
    # numeric tolerance to preserve the result across LAPACK implementations.
    expected=transform(value)
    require(set(matrix)==set(expected) and all(np.allclose(matrix[k],v,rtol=0,atol=EPS) for k,v in expected.items()),
            'FLUORO_ROI_REGISTRATION','Сохранённое преобразование расходится с опорными точками.')


def registration(value):
    value=dict(value,schema=REGISTRATION,transform=transform(value))
    return validate(sealed(value))


def regions(anatomy, maps, row):
    g=row['physical']
    matches=[m for m in maps if m['anatomy_id']==anatomy['id'] and m['environment']==row['environment']
             and (m['biological_unit_id'],m['section_id'],m['frame'])==(row['biological_unit_id'],g['section_id'],g['frame'])]
    if not matches or g['reason']:
        return None,None,'FLUORO_WAIT_ANATOMICAL_REGISTRATION'
    if len(matches)!=1:
        return None,None,'FLUORO_AMBIGUOUS_ROI_REGISTRATION'
    m=matches[0]
    require(m['stratum'] in anatomy['strata'],'FLUORO_ANATOMY','Анатомическая страта отсутствует в закреплённой карте.')
    t=m['transform']
    out={}
    definition=anatomy['strata'][m['stratum']]
    if (m['side'],m['level'])!=(definition['side'],definition['level']):
        return None,None,'FLUORO_ANATOMICAL_SIDE_OR_LEVEL_MISMATCH'
    for key,r in definition['regions'].items():
        xy=(np.asarray(r['xy_um'])@np.asarray(t['xy_matrix'])+t['xy_origin_um']).tolist()
        if m['xy_sign']==-1:
            xy=xy[::-1]
        out[key]=dict(xy_um=xy,z_um=sorted(x*t['z_sign']+t['z_origin_um'] for x in r['z_um']))
    return out,dict(id=m['id'],stratum=m['stratum'],side=m['side'],level=m['level'],transform=t),None


def _bridge_plan(value):
    proof(value.get('review'))
    require(all(is_sha(value.get(k)) for k in ('inventory_id','direct_profile_id','source_configuration','root_configuration'))
            and value['source_configuration']!=value['root_configuration'],
            'FLUORO_REPEAT_SCOPE','Нужен прямой маршрут от одного режима к другому закреплённому режиму.')
    require(isinstance(value.get('scopes'),list) and value['scopes'] and
            all(scope(r)['configuration_key']==value['source_configuration'] for r in value['scopes']),
            'FLUORO_REPEAT_SCOPE','Режим применения не совпадает с планом подбора.')
    variances=value.get('error_variances_adu2')
    require(isinstance(variances,list) and len(variances)==2 and all(map(positive,variances))
            and positive(value.get('variance_ratio')) and math.isclose(variances[1]/variances[0],value['variance_ratio']),
            'FLUORO_DEMING','Нужны измеренные дисперсии ошибок обоих детекторов.')
    proof(value.get('variance_evidence'),'ADU^2')
    for field,unit in (('maximum_registration_error_um','um'),('minimum_coverage','fraction'),
                       ('maximum_saturation_fraction','fraction'),('maximum_abs_bias_adu','ADU'),
                       ('maximum_p95_residual_adu','ADU'),('range_edge_tolerance_adu','ADU'),
                       ('minimum_range_width_adu','ADU'),('sample_pitch_um','um')):
        test=fraction if unit=='fraction' else positive
        require(test(value.get(field)) and (field!='minimum_coverage' or value[field]>0),
                'FLUORO_LIMIT','Нужны численные допуски проверки.')
        proof(value.get('limit_evidence',{}).get(field),unit)
    lo,hi=range_adu(value.get('source_range_adu'))
    range_adu(value.get('root_range_adu'))
    edges=value.get('edges_adu')
    require(isinstance(edges,list) and 3<=len(edges)<=17 and all(map(numeric,edges))
            and edges==sorted(set(edges)) and [edges[0],edges[-1]]==[lo,hi]
            and hi-lo>=value['minimum_range_width_adu']
            and 2*value['range_edge_tolerance_adu']<min(b-a for a,b in zip(edges,edges[1:]))
            and type(value.get('minimum_points_per_bin')) is int and value['minimum_points_per_bin']>=2
            and set(value.get('minimum_sites',{}))=={'FIT','CHECK'}
            and all(type(x) is int and 2<=x<=64 for x in value['minimum_sites'].values()),
            'FLUORO_REPEAT_VALIDATION','Закрепите диапазон, бины и независимые FIT и CHECK.')
    pairs=value.get('pairs')
    require(isinstance(pairs,dict) and 1<=len(pairs)<=128 and all(map(is_sha,pairs)),
            'FLUORO_REPEAT_SCOPE','Нужны адреса принятых регистраций повторной съёмки.')
    for review in pairs.values():
        for key in ('bleaching','illumination','tissue_identity'):
            proof(review.get(key))


def validate(value):
    verify_sealed(value)
    schema=value.get('schema')
    require(schema in SCHEMAS and name(value.get('experiment_id')) and value.get('environment') in ('REAL','SYNTHETIC'),
            'FLUORO_SCHEMA','Неизвестная версия или область флуориметрии.')
    if schema not in (ANATOMY,REGISTRATION):
        require(value.get('target') in TARGETS,'FLUORO_CHANNEL','Выберите один маркер.')
    if schema==QUESTION:
        _question(value)
    elif schema in (DIRECT,RELATIVE):
        _profile(value)
    elif schema==ANATOMY:
        _anatomy(value)
    elif schema==REGISTRATION:
        _registration(value)
    elif schema==BRIDGE_PLAN:
        _bridge_plan(value)
    elif schema==BRIDGE:
        require(is_sha(value.get('plan_id')) and is_sha(value.get('inventory_id')) and isinstance(value.get('pairs'),list)
                and value.get('state') in ('VALIDATED','HOLD') and isinstance(value.get('fit'),dict)
                and (value['state']=='VALIDATED')==(value['fit'].get('reason') is None),
                'FLUORO_BRIDGE_RECEIPT','Недоступна проверка переноса.')
    elif schema==REPORT:
        verify_sealed(value.get('question'),QUESTION)
        require(value['question']['target']==value['target'] and value['question']['experiment_id']==value['experiment_id']
                and value['question']['environment']==value['environment'] and value['inventory_id']==value['question']['inventory_id']
                and isinstance(value.get('fields'),list) and isinstance(value.get('animals'),list),
                'FLUORO_REPORT_SCOPE','В отчёте расходятся область вопроса и измерения.')
    elif schema==REGION_RETURN:
        from .experiment_region_backfill import validate_receipt
        validate_receipt(value)
    return value


def parse(value):
    # Plain user-reviews become immutable when first accepted. A previously
    # sealed document is checked without re-identifying it.
    require(isinstance(value,dict) and value.get('schema') not in (BRIDGE,REPORT,REGION_RETURN),
            'FLUORO_REVIEW','Результат создаётся расчётом COMPASS.')
    if 'id' in value:
        return validate(value)
    return validate(registration(value) if value.get('schema')==REGISTRATION else sealed(value))


def index(values):
    by_schema=defaultdict(list)
    for document in values:
        by_schema[document['schema']].append(document)
    return by_schema
