"""Scalar comparisons with explicit physical support, scale and independent units."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import math

from . import experiment_analysis_binding as B, experiment_comparison as E
from .analysis_contracts import TARGETS, identity, require, sealed, verify_sealed
from .analysis_dataset_math import COUNTS, DEPTHS, DOMAINS, FILTERS, COHORTS, ratio
from .analysis_scenario_metrics import FORMULAS, metric_rows

NORMALIZATION = 'compass.experiment-normalization-profile/1'
PREDICTION = 'compass.experiment-raw-calibration/1'
FRAME = 'compass.experiment-sampling-frame/1'
AF488_FIELD_FRAME = 'compass.af488-field-instance-frame/1'
OPERATOR = 'compass.experiment-scalar/1'
PAIR_METRICS = ('RATIO_N','RATIO_N_RESIDUAL','RATIO_V','RATIO_V_RESIDUAL','DELTA_N','DICE','OVERLAP_A','OVERLAP_B')
Z_METRICS = ('Z_ER','Z_DELTA_PP')
P16_METRICS = dict(P16_COVERAGE='coverage',P16_BAD_K='BAD_among_known',P16_BAD_LOWER='BAD_bounds',
                   P16_BAD_UPPER='BAD_bounds')
METRICS = (*FORMULAS, *(m for m in PAIR_METRICS if m not in FORMULAS), *Z_METRICS, *P16_METRICS)
DEFAULT_QUERY = dict(metric='DENSITY', target=TARGETS[0], cohort='QC_SELECTED', domain='CORE',
                     count_rule='N_anchor', depth='OBSERVED_CORE', filter='ALL_IDS')
VOLUME_METRICS = ('V','RAW_SUPPORT_VOLUME','RAW_MASK_VOLUME','RAW_SUPPORT_COVERAGE','NET_VOLUME_COVERAGE')
COUNT_METRICS = ('N','DENSITY','RATIO_N','RATIO_N_RESIDUAL','DELTA_N')
NOISE = dict(RAW_WHOLE=('Jw','V_RAW'), RAW_MASK=('Jm','Vm_RAW'), RAW_COMPLEMENT=('Jc','Vc_RAW'))
ADDITIVE = {'N','V','MASK_V','DELTA_N','RAW_WHOLE','RAW_MASK','RAW_COMPLEMENT','NET_MASK',
            'RAW_MASK_VOLUME','RAW_SUPPORT_VOLUME'}


def normalization(value):
    if value.get('schema')=='compass.experiment-normalization-profile/2' or value.get('measurement_version')==2:
        from .experiment_measurement import normalization as current
        return current(value)
    mode = value.get('mode','AS_PROCESSED')
    require(mode in ('AS_PROCESSED','COMMON_FROZEN'), 'COMPARISON_NORMALIZATION', 'Неизвестный режим сопоставления.')
    coverage = value.get('minimum_coverage',1.)
    require(E.finite(coverage) and 0 < coverage <= 1, 'COMPARISON_COVERAGE', 'Покрытие должно быть в (0, 1].')
    weights = value.get('strata_weights',{})
    require(isinstance(weights,dict) and len(weights)<=200 and all(isinstance(k,str) and k.strip()
            and E.finite(w) and w>0 for k,w in weights.items())
            and (not weights or math.isclose(math.fsum(weights.values()),1.,rel_tol=0.,abs_tol=1e-10)),
            'COMPARISON_WEIGHTS', 'Положительные веса обязательных страт должны давать сумму 1.')
    raw = value.get('raw_calibration')
    if raw:
        verify_sealed(raw,PREDICTION)
        E.text(raw['scale_unit'])
        E.text(raw['background_policy'])
        require(raw.get('qualification')=='VERIFIED_REFERENCE' and isinstance(raw.get('evidence'),dict)
                and isinstance(raw.get('families'),list) and 0<len(raw['families'])<=512,
                'RAW_SCALE_UNRESOLVED', 'Калибровка требует закреплённый независимый эталон.')
        seen = set()
        for row in raw['families']:
            key = row['target'],row['family']
            lo,hi = row['range_ADU']
            require(key not in seen and key[0] in TARGETS and key[1] and E.finite(lo) and E.finite(hi) and lo<hi
                    and E.finite(row['a']) and row['a']>0 and E.finite(row['b']),
                    'RAW_SCALE_UNRESOLVED', 'Неверная область или параметры калибровки.')
            seen.add(key)
    frame = value.get('frame')
    if frame:
        require(isinstance(frame,dict) and frame.get('scope') in ('MATCHED_ANATOMY','FIELD_INSTANCE')
                and isinstance(frame.get('evidence'),dict), 'COMPARISON_FRAME', 'Нужно доказательство сопоставимой опоры.')
    return sealed(dict(schema=NORMALIZATION, mode=mode, minimum_coverage=float(coverage),
                       strata_weights=weights, raw_calibration=raw, frame=frame))


def verify_evidence(root, value):
    raw,frame=value['raw_calibration'],value['frame']
    if raw:
        E.M.checked(root,raw['evidence'])
    if frame and frame.get('contract')==AF488_FIELD_FRAME:
        from .analysis_contracts import read
        proof=verify_sealed(read(E.M.checked(root,frame['evidence'])),AF488_FIELD_FRAME)
        require(frame['scope']==proof['scope']=='FIELD_INSTANCE' and proof['sampling_rule']
                and proof['approval'] and proof['operator_id']
                and proof['overlap_policy']=='ACCOUNT_AS_FIELD_INSTANCES'
                and isinstance(proof['bindings'],dict) and len(proof['bindings'])>=2
                and isinstance(proof['domains'],list) and proof['domains'],
                'COMPARISON_FRAME','Нужно подтверждение сопоставимого отбора для конкретных сводок AF488.')
        return proof
    if frame and frame['scope']=='MATCHED_ANATOMY':
        from .analysis_contracts import read
        proof=verify_sealed(read(E.M.checked(root,frame['evidence'])),FRAME)
        require(proof.get('sampling_rule') and proof.get('overlap_policy') and proof.get('domains')
                and isinstance(proof.get('bindings'),dict), 'COMPARISON_FRAME',
                'Доказательство должно закреплять опоры, отбор полей и учёт перекрытий.')
        return proof
    if frame:
        E.M.checked(root,frame['evidence'])
    return None


def query(value):
    q = dict(DEFAULT_QUERY,**value)
    fields = set(DEFAULT_QUERY)|{'scenario','family','variant'}
    require(set(q)<=fields and q['metric'] in METRICS and q['domain'] in DOMAINS and q['cohort'] in COHORTS
            and q['count_rule'] in COUNTS and q['depth'] in DEPTHS and q['filter'] in FILTERS,
            'COMPARISON_ENDPOINT', 'Неизвестный показатель, область или правило счёта.')
    targets=q['target'].split('/')
    require(all(t in TARGETS for t in targets) and
            (len(targets)==2 and targets[0]!=targets[1] if q['metric'] in PAIR_METRICS else len(targets)==1),
            'COMPARISON_CHANNEL', 'Показатель требует один канал или упорядоченную пару.')
    require(not q.get('family') or len(targets)==1,'COMPARISON_CHANNEL',
            'Семейство съёмки выбирается для отдельного канала.')
    return q


def scenario_semantics(value):
    return B.scenario_semantics(value['recipe'])


def is_raw(metric):
    return metric.startswith(('RAW','NET')) and metric not in VOLUME_METRICS


def _missing(reason, *, expected=0, **extra):
    return dict(value=None, numerator=None, denominator=None, state='MISSING',reason=reason,
                coverage=dict(expected=expected,numeric=0,eligible=0),value_kind='OBSERVED',**extra)


def _rows(path, binding, q, scenario, *, reader=None):
    reader=reader or (lambda name:B.rows(path,binding,name))
    if scenario:
        scenario_id, recipe = scenario
        data = reader('SCENARIO_SUPPORTS')
        rows = [r for r in data if r['scenario_id']==scenario_id and r['included'] is True]
        expected = {r['scene_id'] for r in reader('SCENARIO_SCENES')
                    if r['scenario_id']==scenario_id and r['included'] is True}
        retained=recipe['summary']['retained'] if recipe['summary'] else None
        require(len(expected)==retained and {r['scene_id'] for r in rows}<=expected,
                'COMPARISON_SCENARIO_ROSTER','Состав сценария не совпал с численным отчётом.')
    else:
        expected=set(binding['summary']['cohorts'][q['cohort']]['scene_ids'])
        rows=[r for r in reader('SUPPORTS') if r['scene_id'] in expected
              and r['domain']==q['domain'] and r['depth']==q['depth'] and r['filter']==q['filter']]
    targets=set(q['target'].split('/'))
    rows=[r for r in rows if r['target'] in targets and (not q.get('family') or r['family']==q['family'])
          and (not q.get('variant') or r['variant']==q['variant'])]
    if q.get('family'):
        expected={s for s in expected if (not binding['scenes'][s]['families'].get(q['target'])
                  or q['family'] in binding['scenes'][s]['families'][q['target']])}
    require(len({(r['scene_id'],r['target']) for r in rows})==len(rows),'COMPARISON_VARIANT',
            'Укажите одно поколение или вариант для каждого канала.')
    return sorted(rows,key=lambda r:(r['scene_id'],r['target'])),expected


def _paired(path,binding,rows,q,expected):
    by_scene=defaultdict(dict)
    for row in rows:
        by_scene[row['scene_id']][row['target']]=row
    ta,tb=q['target'].split('/')
    geometry=q['metric'] not in COUNT_METRICS
    overlap=q['metric'] in ('DICE','OVERLAP_A','OVERLAP_B')
    if overlap and q.get('scenario'):
        return _missing('SCENARIO_INTERSECTION_UNAVAILABLE',expected=expected)
    cross={}
    if overlap:
        cross={r['scene_id']:r for r in B.rows(path,binding,'PAIR_SUPPORTS') if {r['A'],r['B']}=={ta,tb}
               and all(r[k]==q[k] for k in ('domain','filter','depth','count_rule'))}
    parts=[]
    count=q['count_rule']
    for scene,targets in sorted(by_scene.items()):
        a,b=targets.get(ta),targets.get(tb)
        if not (a and b and all(E.finite(r[k]) for r in (a,b) for k in ('V','Vm'))
                and a['domain_id']==b['domain_id']
                and math.isclose(a['V'],b['V'],rel_tol=1e-9,abs_tol=1e-8)):
            continue
        if not geometry and not (E.finite(a[count]) and E.finite(b[count])):
            continue
        if overlap:
            pair=cross.get(scene)
            if not pair or not E.finite(pair['V_intersect']) or set(pair['source_ids'])!={a['support_key'],b['support_key']}:
                continue
        parts.append((a,b,cross.get(scene)))
    if not parts:
        why=next((r['reason'] for r in rows if r.get('reason')),None)
        return _missing(why or 'NO_PAIRED_SUPPORT',expected=expected)
    v=math.fsum(a['V'] for a,_,_ in parts)
    u=math.fsum(max(0.,b['V']-b['Vm']) for _,b,_ in parts)
    va=math.fsum(a['Vm'] for a,_,_ in parts)
    vb=math.fsum(b['Vm'] for _,b,_ in parts)
    na=math.fsum(a[count] for a,_,_ in parts) if not geometry else None
    nb=math.fsum(b[count] for _,b,_ in parts) if not geometry else None
    inter=math.fsum(p['V_intersect'] for _,_,p in parts) if overlap else None
    metric=q['metric']
    if metric=='RATIO_N':
        num,den=na,nb
    elif metric=='RATIO_N_RESIDUAL':
        num,den=ratio(na,u),ratio(nb,v)
    elif metric=='DELTA_N':
        num,den=na-nb,None
    elif metric=='RATIO_V':
        num,den=va,vb
    elif metric=='RATIO_V_RESIDUAL':
        num,den=ratio(va,u),ratio(vb,v)
    elif metric=='DICE':
        num,den=2*inter,va+vb
    else:
        num,den=inter,va if metric=='OVERLAP_A' else vb
    value=num if metric=='DELTA_N' else ratio(num,den)
    state='MISSING' if value is None else 'PARTIAL' if len(parts)<expected else (
        'EXTRAPOLATED' if q['depth']==DEPTHS[1] else 'VALID_ZERO' if value==0 else 'OBSERVED')
    return dict(value=value,numerator=num,denominator=den,unit='обнаружения' if metric=='DELTA_N' else '1',
                N_A=na,N_B=nb,V=v,U=u,V_A=va,V_B=vb,intersection=inter,state=state,
                reason='ZERO_OR_UNKNOWN_DENOMINATOR' if value is None else None,
                coverage=dict(expected=expected,numeric=len(parts),eligible=len(parts)),
                source_ids=[r['support_key'] for a,b,_ in parts for r in (a,b)],
                physical_support_sha256=identity([(a['scene_id'],a['domain_id'],a['V']) for a,_,_ in parts]),
                value_kind='SCENARIO_ESTIMATE' if q['depth']==DEPTHS[1] else 'OBSERVED')


def _aggregate(path,binding,rows,q,expected):
    if q['metric'] in PAIR_METRICS:
        return _paired(path,binding,rows,q,expected)
    if not rows or expected==0:
        return _missing('NO_ELIGIBLE_SUPPORT',expected=expected)
    axes={k:q[k] for k in ('domain','depth','count_rule','target')}
    result=next(r for r in metric_rows(rows,axes,expected,raw=is_raw(q['metric']) or q['metric'] in VOLUME_METRICS)
                if r['metric_id']==q['metric'])
    if result['value'] is None:
        reasons={r['reason'] for r in rows if r['reason']}
        if len(reasons)==1 and not any(E.finite(r['V']) for r in rows):
            result['reason']=reasons.pop()
    source_ids=set(result['source_ids'])
    result['V']=math.fsum(r['V'] for r in rows if r['support_key'] in source_ids)
    return result


def _coverage(metric, profile, q):
    c=metric['coverage']
    physical=1.
    if is_raw(q['metric']):
        if q['metric'].startswith('NET'):
            physical=ratio(c.get('V_net'),c.get('Vm_geom'))
        else:
            physical=ratio(c.get('V_RAW'),c.get('V_geom'))
    fraction=ratio(c['numeric'],c['expected'])
    threshold=profile['minimum_coverage']
    return (fraction is not None and fraction+1e-9>=threshold and
            (physical is not None and physical+1e-9>=threshold or
             q['metric'].startswith('NET') and metric['value']==0 and c.get('Vm_geom')==0))


def _calibrate(rows, profile):
    cal=profile['raw_calibration']
    if not cal:
        return None,'RAW_SCALE_UNRESOLVED'
    scales={(r['target'],r['family']):r for r in cal['families']}
    result=[]
    for r in rows:
        if not E.finite(r['Jw']):
            result.append(r)
            continue
        scale=scales.get((r['target'],r['family']))
        limits=r.get('raw_range_ADU')
        if not scale or not limits or limits[0]<scale['range_ADU'][0] or limits[1]>scale['range_ADU'][1]:
            return None,'RAW_SCALE_UNRESOLVED'
        a,b=scale['a'],scale['b']
        transformed=dict(r)
        for source,volume in NOISE.values():
            transformed[source]=a*r[source]+b*r[volume] if E.finite(r[source]) and E.finite(r[volume]) else None
        transformed['Jn']=a*r['Jn'] if E.finite(r['Jn']) else None
        result.append(transformed)
    return result,None


def _observed_baseline(path,binding,rows,q,found):
    if q['depth']==DEPTHS[0]:
        return rows
    observed_q=dict(q,depth=DEPTHS[0])
    baseline=None
    if found:
        semantic=B.scenario_semantics(dict(found[1]['recipe'],depth=DEPTHS[0]))
        baseline=next(((k,v) for k,v in binding['recipes'].items() if scenario_semantics(v)==semantic),None)
        if not baseline:
            return None
    measured,_=_rows(path,binding,observed_q,baseline)
    # The companion value describes the same fields that support the modelled quantity.
    units={r['unit_key'] for r in rows if E.finite(r['V'])}
    return [r for r in measured if r['unit_key'] in units]


def _p16(path,binding,q,found):
    if not found:
        return _missing('SELECT_P16_SCENARIO')
    rows=[r for r in B.rows(path,binding,'RISK_COVERAGE') if r['scenario_id']==found[0]
          and r['target']==q['target'] and r['feature_id']=='P16_BAD']
    if len(rows)!=1:
        return _missing('P16_OBJECT_COVERAGE_UNAVAILABLE')
    row=rows[0]
    total,known=row['total'],row['known']
    bad,unknown=(row['counts'][key] for key in ('TRUE','UNKNOWN'))
    metric=q['metric']
    num,den={'P16_COVERAGE':(known,total),'P16_BAD_K':(bad,known),
             'P16_BAD_LOWER':(bad,total),'P16_BAD_UPPER':(bad+unknown,total)}[metric]
    value=ratio(num,den)
    return dict(value=value,observed_value=value,numerator=num,denominator=den,unit='1',
                state='MISSING' if value is None else 'VALID_ZERO' if value==0 else 'OBSERVED',
                reason='NO_KNOWN_P16_OBJECTS' if value is None else None,
                coverage=dict(expected=total,numeric=total,eligible=known),p16=row,
                value_kind='TECHNICAL_DIAGNOSTIC',source_ids=[row['row_sha256']])


def observation(root, member, ref, q, profile):
    path,binding=B.open_binding(root,ref)
    require(all(binding[k]==member[k] for k in ('project_id','observation_id','biological_unit_id','environment')),
            'COMPARISON_BINDING_PROJECT', 'Сводка другого наблюдения.')
    reasons=[]
    if q['cohort']=='QC_SELECTED' and not binding['owner_acceptance']:
        return _missing('WAIT_CONFIRMED_QC'),binding,[]
    found=None
    if q.get('scenario'):
        candidates=[(k,v) for k,v in binding['recipes'].items() if scenario_semantics(v)==q['scenario']]
        if len(candidates)!=1:
            return _missing('WAIT_MATCHED_SCENARIO'),binding,[]
        found=candidates[0]
        spec=found[1]['recipe']
        if any(spec[k]!=q[k] for k in ('domain','depth','count_rule','cohort')):
            return _missing('SCENARIO_AXES_CONFLICT'),binding,[]
        if found[1]['state']=='UNSUPPORTED':
            return _missing(found[1]['reason'] or 'SCENARIO_UNAVAILABLE'),binding,[]
        if spec['correction']['mode']!='OFF':
            return _missing('CHECK_CORRECTION_SEPARATE_ESTIMAND'),binding,[]
        if any(spec.get(k) and q.get(k) not in (None,spec[k]) for k in ('family','variant')):
            return _missing('SCENARIO_AXES_CONFLICT'),binding,[]
        q={**q,**{k:spec[k] for k in ('family','variant') if spec.get(k)}}
        if spec.get('risk') or spec.get('p16')!='ALL_IDS' or spec.get('scene_rule')!='FACTUAL' or spec.get('censor')!='KEEP':
            reasons.append('SCENARIO_SENSITIVITY')
    if q['metric'] in P16_METRICS:
        if profile['strata_weights'] or q.get('family') or q['depth']!=DEPTHS[0]:
            return _missing('P16_TECHNICAL_SCOPE'),binding,[]
        return _p16(path,binding,q,found),binding,['TECHNICAL_DIAGNOSTIC']
    if q['metric'] in Z_METRICS:
        if found or q['depth']!=DEPTHS[0] or profile['strata_weights'] or q.get('family'):
            return _missing('Z_TECHNICAL_SCOPE'),binding,[]
        selected=[r for r in B.rows(path,binding,'Z') if all(r[k]==q[k] for k in ('target','cohort','domain','filter'))]
        if len(selected)!=1:
            return _missing('Z_TECHNICAL_SCOPE'),binding,[]
        row=selected[0]
        value=row.get('ER' if q['metric']=='Z_ER' else 'delta_pp')
        metric=dict(row,value=value,observed_value=value,
                    numerator=row.get('O') if q['metric']=='Z_ER' else row['O']-row['E'] if value is not None else None,
                    denominator=row.get('E') if q['metric']=='Z_ER' else row.get('N'),
                    value_kind='TECHNICAL_DIAGNOSTIC',unit='1' if q['metric']=='Z_ER' else 'п.п.')
        return metric,binding,['TECHNICAL_DIAGNOSTIC']
    rows,expected=_rows(path,binding,q,found)
    raw=_aggregate(path,binding,rows,q,len(expected))
    observed=_observed_baseline(path,binding,rows,q,found)
    measured_q=dict(q,depth=DEPTHS[0])
    measured=(raw if q['depth']==DEPTHS[0] else
              _aggregate(path,binding,observed,measured_q,len(expected)) if observed is not None else None)
    evidence=dict(observed_value=measured['value'] if measured else None,
                  unnormalized_value=raw['value'],observed_unit=measured.get('unit') if measured else None)
    if is_raw(q['metric']) and observed:
        families=defaultdict(list)
        for row in observed:
            families[row['family'] or 'UNKNOWN'].append(row)
        if len(families)>1:
            evidence.update(observed_value=None,unnormalized_value=None,
                            raw_by_family={family:_aggregate(path,binding,parts,measured_q,len(parts))
                                           for family,parts in sorted(families.items())})
    raw.update(evidence)
    normalized=rows
    calibrated=False
    if is_raw(q['metric']):
        normalized,why=_calibrate(rows,profile)
        if why:
            if 'raw_by_family' in raw:
                raw.update(value=None,numerator=None,denominator=None,state='MISSING',reason=why)
            return raw,binding,[*reasons,why]
        calibrated=True
    weights=profile['strata_weights']
    if weights:
        if q['metric'] in ADDITIVE:
            return dict(raw,value=None,state='MISSING',reason='STRATA_ESTIMAND_UNSUPPORTED'),binding,reasons
        mapping=member.get('strata',{})
        proof=member.get('strata_evidence')
        if not proof or mapping!=E.read_strata(E.M.checked(root,proof)) or not expected<=set(mapping):
            return dict(raw,value=None,state='MISSING',reason='WAIT_MATCHED_STRATUM'),binding,reasons
        parts={}
        for stratum,weight in sorted(weights.items()):
            selected={s for s in expected if mapping[s]==stratum}
            part=_aggregate(path,binding,[r for r in normalized if r['scene_id'] in selected],q,len(selected))
            parts[stratum]=dict(part,weight=weight)
        eligible=all(E.finite(r['value']) and _coverage(r,profile,q) for r in parts.values())
        result=dict(raw,value=math.fsum(r['value']*r['weight'] for r in parts.values()) if eligible else None,
                    strata=parts,numerator=None,denominator=None,
                    state=raw['state'] if eligible else 'MISSING',reason=None if eligible else 'WAIT_MATCHED_STRATUM')
    else:
        result=_aggregate(path,binding,normalized,q,len(expected)) if calibrated else raw
    result.update(evidence)
    if calibrated and result['value'] is not None:
        result['value_kind']='CALIBRATED' if q['depth']==DEPTHS[0] else 'SCENARIO_ESTIMATE'
        result['unit']=result['unit'].replace('ADU',profile['raw_calibration']['scale_unit'])
        result['calibration_id']=profile['raw_calibration']['id']
    return result,binding,reasons


def _exposure(base, bio, models):
    result={}
    for target,summary in models.items():
        pins=summary['model_sha256']
        ids=sorted(mid for mid,row in base['models'].items()
                   if row['target']==target and row['weights']['sha256'] in pins)
        exposures=[E.M.exposures(base,mid) for mid in ids]
        known_weights={base['models'][mid]['weights']['sha256'] for mid in ids}
        status=('DEVELOPMENT_EXPOSED' if any(bio in r['biological_units'] for r in exposures)
                else 'HELD_OUT' if exposures and set(pins)==known_weights and all(r['history_known'] for r in exposures)
                else 'EXPOSURE_UNKNOWN')
        result[target]=dict(state=status,registry_model_ids=ids)
    return result


def terms(design, value):
    factors={f['factor_id']:f for f in design['factors']}
    require(1<=len(value)<=64, 'COMPARISON_TERMS', 'Укажите сравниваемые составы.')
    seen=set()
    out=[]
    for term in value:
        id_=E.identifier(term['term_id'])
        require(id_ not in seen and E.finite(term['coefficient']), 'COMPARISON_TERMS', 'Повтор или неверный вес.')
        seen.add(id_)
        disjunction=term.get('any',[[]])
        require(0<len(disjunction)<=64, 'COMPARISON_TERMS', 'Слишком сложное условие.')
        clauses=[]
        for tests in disjunction:
            require(len(tests)<=len(factors), 'COMPARISON_TERMS', 'Повтор фильтра фактора.')
            clause={}
            for test in tests:
                key=test['factor_id']
                op=test['op']
                val=test['value']
                require(key in factors and key not in clause and op in ('eq','in','range'),
                        'COMPARISON_FILTER', 'Неизвестное условие фактора.')
                values=[val] if op=='eq' else val
                require(isinstance(values,list) and 0<len(values)<=128, 'COMPARISON_FILTER', 'Нет значений условия.')
                for v in values:
                    E.assignments(factors,{key:v},unknown=False)
                if op=='range':
                    require(factors[key]['kind']=='continuous' and len(values)==2 and values[0]<=values[1],
                            'COMPARISON_FILTER','Диапазон относится к численному фактору.')
                clause[key]=dict(factor_id=key,op=op,value=val)
            clauses.append([clause[k] for k in sorted(clause)])
        out.append(dict(term_id=id_,coefficient=term['coefficient'],any=sorted(clauses,key=identity)))
    return sorted(out,key=lambda t:t['term_id'])


def matches(term, values):
    def fit(test):
        v=values.get(test['factor_id'])
        x=test['value']
        if v is None:
            return False
        if test['op']=='eq':
            return v==x
        if test['op']=='in':
            return v in x
        return x[0]<=v<=x[1]
    return any(all(map(fit,clause)) for clause in term['any'])


def uses_p10(q):
    return (q['domain'] in ('GUARD','EDGE','COMMON_ROI','COMMON_EDGE','T_COMMON','T_COMMON_EDGE')
            or q['count_rule']=='N_P10' and q['metric'] in COUNT_METRICS)


def guard_comparison(q,bindings,reference_id=None):
    if not uses_p10(q):
        return []
    pins=[(b.get('summary',{}).get('guard_profile') or {}).get('id') for b in bindings]
    valid=pins and all(pins) and len(set(pins))==1 and (reference_id is None or pins[0]==reference_id)
    return [] if valid else ['COMMON_P10_UNAVAILABLE']


def _comparable(q, profile, bindings, flags, frame):
    if 'RAW_SCALE_UNRESOLVED' in flags:
        return 'UNKNOWN', ['RAW_SCALE_UNRESOLVED']
    if not bindings:
        return 'UNKNOWN', []
    reasons=list(dict.fromkeys(flags))
    if not profile['frame']:
        reasons.append('SAMPLING_FRAME_UNKNOWN')
    elif profile['frame']['scope']=='FIELD_INSTANCE':
        reasons.append('FIELD_INSTANCE_ONLY')
    elif q['domain'] not in frame['domains'] or any(
            frame['bindings'].get(b['project_id'])!=b['id'] for b in bindings):
        reasons.append('SAMPLING_FRAME_UNBOUND')
    if q.get('scenario'):
        operators={identity(b['scenario_operator']) for b in bindings if b['scenario_operator']}
        if len(operators)>1:
            reasons.append('SCENARIO_OPERATOR_CHANGED')
    if is_raw(q['metric']) and q['metric'].startswith('NET'):
        reasons.append('NET_BACKGROUND_POLICY_UNQUALIFIED')
    if q['metric'] not in ('V','RAW_WHOLE','RAW_WHOLE_MEAN') or q.get('scenario'):
        for target in q['target'].split('/'):
            models=[b['models'][target] for b in bindings]
            for field in B.MODEL_FIELDS:
                pins=[m[field] for m in models]
                if any(not p or None in p for p in pins):
                    reasons.append('PROVENANCE_UNKNOWN:'+target+':'+field)
                elif any(p!=pins[0] or len(p)!=1 for p in pins):
                    reasons.append('MEASUREMENT_CONFOUNDED:'+target+':'+field)
    guard=guard_comparison(q,bindings)
    if guard:
        status='NOT_COMPARABLE' if any(r.startswith('MEASUREMENT_CONFOUNDED') for r in reasons) else 'UNKNOWN'
        return status,sorted(set(reasons+guard))
    if not reasons:
        return 'COMPARABLE', []
    if profile['mode']=='COMMON_FROZEN':
        status='NOT_COMPARABLE' if any(r.startswith('MEASUREMENT_CONFOUNDED') for r in reasons) else 'UNKNOWN'
        return status,reasons
    return 'DESCRIPTIVE_WITH_LIMITATIONS',reasons


def contrasts(groups, operation, reference):
    values={g['term_id']:g['value'] for g in groups}
    if any(v is None for v in values.values()):
        return dict(estimate=None,fold=None,percent=None,log2fold=None)
    estimate=math.fsum(g['coefficient']*g['value'] for g in groups)
    fold=percent=log=None
    if operation=='DIFFERENCE' and len(groups)==2 and reference in values:
        a=values[reference]
        b=next(v for k,v in values.items() if k!=reference)
        if a>0 and b>=0:
            fold=b/a
            percent=100*(fold-1)
            log=math.log2(fold) if fold>0 else None
    return dict(estimate=estimate,fold=fold,percent=percent,log2fold=log)


def compare(root, base, state, request, *, _adapter=None):
    from . import experiment_comparison_metrics as ops
    value=request.get('normalization',{})
    if value.get('schema')=='compass.experiment-normalization-profile/2' or request.get('measurement_version')==2:
        from . import experiment_measurement as ops
    if _adapter is not None:ops=_adapter
    q=ops.query(request['query'])
    profile=ops.normalization(value)
    frame=ops.verify_evidence(root,profile)
    operation=request.get('operation','DIFFERENCE')
    require(operation in ('DIFFERENCE','CONTRAST','WEIGHTED_MEAN'), 'COMPARISON_OPERATION','Неизвестный контраст.')
    selected_terms=terms(state['design'],request['terms'])
    coefficients=[t['coefficient'] for t in selected_terms]
    reference=request.get('reference')
    if operation=='DIFFERENCE':
        require(len(coefficients)==2 and sorted(coefficients)==[-1,1]
                and any(t['term_id']==reference and t['coefficient']==-1 for t in selected_terms),
                'COMPARISON_REFERENCE','Для B−A закрепите два терма и референс A.')
    else:
        require(math.isclose(math.fsum(coefficients),1 if operation=='WEIGHTED_MEAN' else 0,abs_tol=1e-10)
                and any(coefficients) and (operation!='WEIGHTED_MEAN' or all(c>0 for c in coefficients)),
                'COMPARISON_COEFFICIENTS','Недопустимые веса контраста.')
    env=request.get('environment','REAL')
    require(env in ('REAL','SYNTHETIC'), 'COMPARISON_ENVIRONMENT','Укажите среду измерений.')
    all_members={pid:m for pid,m in E.members(base,state).items() if not m['archived'] and m['environment']==env}
    scope=request.get('project_scope')
    if scope is not None:
        require(scope and len(scope)==len(set(scope)) and set(scope)<=set(all_members),
                'COMPARISON_PROJECT_SCOPE','Выберите действующих участников одной среды.')
        all_members={pid:all_members[pid] for pid in scope}
    needed={x['factor_id'] for t in selected_terms for clause in t['any'] for x in clause}
    definitions=[{k:v for k,v in f.items() if k not in ('label','levels')} |
        ({'levels':[{k:v for k,v in level.items() if k!='label'} for level in f['levels']]} if 'levels' in f else {})
        for f in sorted(state['design']['factors'],key=lambda row:row['factor_id']) if f['factor_id'] in needed]
    selected={t['term_id']:[pid for pid,m in sorted(all_members.items()) if matches(t,m['values'])] for t in selected_terms}
    cells=sorted((c for c in state['design']['cells'] if any(matches(t,c['values']) for t in selected_terms)),key=identity)
    projects={p for ps in selected.values() for p in ps}
    requested_bindings=request.get('bindings',{})
    require(set(requested_bindings)<=projects,'COMPARISON_BINDING_PROJECT','Привязка вне состава сравнения.')
    chosen={}
    inputs={}
    flags=[]
    numbers={}
    binding_values=[]
    proofs={}
    for pid in sorted(projects):
        member=all_members[pid]
        history=state['bindings'].get(pid,[])
        explicit=requested_bindings.get(pid)
        ref=next((r for r in history if r['id']==explicit),None) if explicit else history[-1] if history else None
        require(not explicit or ref, 'COMPARISON_BINDING_CHANGED','Запрошенная сводка не закреплена для проекта.')
        inputs[pid]={k:member.get(k) for k in ('project_id','biological_unit_id','observation_id','sample_id',
                    'experimental_unit_id','pair_id','repeat_subject_id','strata','strata_evidence')}
        inputs[pid]['values']={k:member['values'].get(k) for k in sorted(needed)}
        chosen[pid]=ref['id'] if ref else None
        metric,binding,extra=ops.observation(root,member,ref,q,profile) if ref else (_missing('WAIT_ANALYSIS'),None,[])
        if binding:
            binding_values.append(binding)
            proofs[pid]={k:binding[k] for k in ('source_project_id','generation','cohort_id','alias_id','sources')}
            proofs[pid]['models']={t:binding['models'][t] for t in q['target'].split('/')}
            proofs[pid]['scenario_operator']=binding['scenario_operator'] if q.get('scenario') else None
            proofs[pid]['exposure']=_exposure(base,member['biological_unit_id'],proofs[pid]['models'])
        flags.extend(extra)
        sufficient=ops._coverage(metric,profile,q)
        if metric.get('strata') and not metric.get('operator'):
            sufficient=metric['value'] is not None
        numbers[pid]=dict(metric,eligible=metric['value'] is not None and sufficient and not 'RAW_SCALE_UNRESOLVED' in extra,
                          limitations=extra,
                          binding_id=chosen[pid], biological_unit_id=member['biological_unit_id'])
    status,reasons=ops._comparable(q,profile,binding_values,flags,frame)
    if 'animal_query' not in q and uses_p10(q):
        from .experiment_p10 import active
        guard=active(root,base,state,env)
        if guard and (missing:=guard_comparison(q,binding_values,guard['id'])):
            status='NOT_COMPARABLE' if status=='NOT_COMPARABLE' else 'UNKNOWN'
            reasons.extend(missing)
    groups=[]
    for t in selected_terms:
        ids=selected[t['term_id']]
        usable=[pid for pid in ids if numbers[pid]['eligible']]
        cell_rows=[]
        for cell in (c for c in cells if matches(t,c['values'])):
            in_cell=[p for p in ids if all(all_members[p]['values'].get(k)==v for k,v in cell['values'].items())]
            cell_rows.append(dict(**cell,registered=len(in_cell),eligible=len(set(in_cell)&set(usable))))
        expected=sum(c['expected'] for c in cell_rows) if cell_rows else None
        cohorts={all_members[pid]['biological_unit_id'] for pid in ids}
        experimental=[all_members[pid]['experimental_unit_id'] for pid in usable]
        registered=all(c['registered']>=c['expected'] for c in cell_rows)
        admitted=bool(ids) and len(usable)==len(ids) and expected!=0 and registered
        admitted=admitted and len(cohorts)==len(ids)
        value=math.fsum(numbers[pid]['value'] for pid in usable)/len(usable) if admitted else None
        group_reason=(None if admitted else 'STRUCTURAL_ABSENCE' if expected==0 else 'WAIT_MEMBERS' if not ids or not registered
                      else 'WAIT_ANALYSIS' if any(chosen[pid] is None for pid in ids) else 'WAIT_METRIC')
        groups.append(dict(term_id=t['term_id'],coefficient=t['coefficient'],projects=ids,eligible=usable,
                           biological_n=len(cohorts) if env=='REAL' else 0,observations=len(ids),
                           experimental_n=len(set(experimental)) if experimental and all(experimental) else None,
                           expected=expected,cells=cell_rows,value=value,reason=group_reason))
    if sum(map(len,selected.values()))>len(projects):
        status='NOT_COMPARABLE'
        reasons.append('GROUPS_OVERLAP')
    for f in state['design']['factors']:
        if f['role']=='BATCH':
            batches=[{all_members[p]['values'].get(f['factor_id']) for p in ids} for ids in selected.values()]
            if len(batches)>1 and all(b and None not in b for b in batches) and sum(map(len,batches))==len(set.union(*batches)):
                reasons.append('BATCH_CONFOUNDED')
    reasons=sorted(set(reasons+[g['reason'] for g in groups if g['reason']]+
                       [r['reason'] for r in numbers.values() if r.get('reason')]))
    valid=status in ('COMPARABLE','DESCRIPTIVE_WITH_LIMITATIONS')
    # Relative changes of background-subtracted signal and signed differences
    # have no ratio-scale interpretation in this profile.
    ratio_ok=not (q['metric'].startswith('NET') or q['metric'] in ('DELTA_N','Z_DELTA_PP'))
    estimates=contrasts(groups,operation if ratio_ok else 'CONTRAST',reference) if valid else contrasts(
        [dict(g,value=None) for g in groups],operation,reference)
    unassigned=[pid for pid,m in sorted(all_members.items()) if needed and any(
        m['values'].get(k) is None for k in needed)]
    plan=sealed(dict(schema=E.PLAN,experiment_id=base['experiment_id'],query=q,normalization=profile,
                     operator=ops.OPERATOR,environment=env,operation=operation,reference=reference,terms=selected_terms,
                     factor_definitions=definitions,cells=cells,inputs=inputs,bindings=chosen,source_proofs=proofs))
    replicated=all(len(g['eligible'])>=2 for g in groups)
    independent=[g['experimental_n'] for g in groups]
    inference=('SYNTHETIC' if env=='SYNTHETIC' else 'NO_WITHIN_CELL_REPLICATION' if not replicated
               else 'DEPENDENCE_UNRESOLVED' if None in independent
               else 'NO_WITHIN_CELL_REPLICATION' if min(independent)<2 else 'METHOD_NOT_QUALIFIED')
    snapshot=sealed(dict(schema=E.SNAPSHOT,plan=plan,groups=groups,observations=numbers,unassigned=unassigned,
        comparability_status=status,estimate_status='AVAILABLE' if estimates['estimate'] is not None else 'UNAVAILABLE',
        inference_status=inference,
        reasons=reasons,claim_scope='DESCRIPTIVE',p_value=None,biological_CI=None,**estimates))
    return plan,snapshot
