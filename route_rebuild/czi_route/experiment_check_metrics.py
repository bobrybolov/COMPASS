"""Estimands and deterministic reducers for the local CHECK route."""
from collections import Counter, defaultdict
from math import fsum

from . import experiment_check_geometry as G, experiment_check_signal as S
from . import experiment_measurement_math as M, experiment_measurement_registry as R
from .analysis_contracts import identity, require
from .analysis_dataset_math import number, ratio, sample, z_summary
from .core import TARGETS


MEASURES = R.METRICS + R.DONOR + R.RAW_EXTRA
FRACTIONS = {'MASK_FRACTION','DICE','OVERLAP_A','OVERLAP_B','CLUSTER_SHARE','RAW_MASK_SIGNAL_FRACTION',
             'RAW_SUPPORT_COVERAGE','NET_VOLUME_COVERAGE','P16_COVERAGE','P16_BAD_K','P16_BAD_LOWER','P16_BAD_UPPER','SPATIAL_F'}
COUNT_DEPENDENT = ('N','DENSITY','RATIO_N','RATIO_N_RESIDUAL','DELTA_N','M02_ANCHORS_IN_DONOR')
SCALAR = set(G.GEOMETRIC) | {m for m in R.METRICS if m.startswith(('RAW_', 'NET_'))}
SUPPORT_COUNTS = (*COUNT_DEPENDENT,'MORPH_MEDIAN','OBJECT_RAW_MEDIAN')


def query(value):
    require(isinstance(value,dict) and set(value)<={
        'metric','channels','source','count_rule','support','filter','feature','radius_um','component',
        'cluster_mode','profile_id','raw_question_id','model_report_id','model_id','mode','level'},
        'CHECK_MEASUREMENT_QUERY','Неизвестные параметры измерения CHECK.')
    metric=value.get('metric')
    channels=value.get('channels')
    source=value.get('source',R.MODEL if metric in R.TECHNICAL and metric.startswith('P16') else R.MANUAL)
    require(metric in MEASURES and isinstance(channels,list) and all(t in TARGETS for t in channels),
            'CHECK_MEASUREMENT_QUERY','Выберите меру и канал.')
    contract=R.source_contract(metric)
    require(len(channels)==(2 if contract['channels']=='ORDERED_PAIR' else 1) and len(channels)==len(set(channels)),
            'CHECK_MEASUREMENT_QUERY','Мера требует одного канала или упорядоченной пары.')
    require(source in (R.MANUAL,R.RAW,R.MODEL) and source in contract['routes'],
            'CHECK_MEASUREMENT_SOURCE','Этот источник недоступен для выбранной меры.')
    if metric in R.DONOR or metric in ('RATIO_N_RESIDUAL','RATIO_V_RESIDUAL'):
        require(tuple(channels) in tuple(zip(TARGETS,TARGETS[1:])), 'CHECK_DONOR_DIRECTION',
                'Остаточная и донорская опоры определены для AF488 → AF647 и AF647 → DAPI.')
    count=value.get('count_rule','N_P10' if metric=='DENSITY' else 'N_anchor')
    support=value.get('support','P10' if metric=='CLUSTER_SHARE' or count=='N_P10' and metric in SUPPORT_COUNTS else 'CORE')
    filter_=value.get('filter','ALL_IDS')
    require(count in G.COUNTS and support in ('CORE','P10') and filter_ in G.PROFILES
            and (count!='N_P10' or metric not in SUPPORT_COUNTS or support=='P10'),
            'CHECK_MEASUREMENT_SUPPORT','Счёт P10 требует объёма той же внутренней рамки.')
    if metric=='M02_ANCHORS_IN_DONOR':
        require(count in ('N_anchor','N_P10'),'CHECK_DONOR_COUNT','Для этой меры выберите счёт по якорям.')
    if metric in G.Z_METRICS:
        require(support=='CORE','CHECK_Z_OBSERVED_SUPPORT','Представимость Z считается по наблюдаемому CORE.')
    if metric in (*G.Z_METRICS,*G.SPATIAL) or source==R.MODEL:
        count='N_anchor'
    if source==R.MODEL or metric in R.RAW_EXTRA:
        filter_='ALL_IDS'
    if metric=='CLUSTER_SHARE':
        require(support=='P10','CHECK_CLUSTER_SUPPORT','Кластеры используют замороженную рамку P10.')
    radius=value.get('radius_um',5.0)
    feature=value.get('feature','volume_um3')
    component=value.get('component',0)
    mode=value.get('cluster_mode','MORPHOLOGY')
    require(number(radius) and 0.01<=radius<=1000 and feature in G.FEATURES
            and type(component) is int and 0<=component<6 and mode in ('MORPHOLOGY','MORPHOLOGY_FLUORESCENCE'),
            'CHECK_MEASUREMENT_QUERY','Радиус, признак либо компонента вне допустимого диапазона.')
    params={k:value.get(k) for k in ('profile_id','raw_question_id','model_report_id','model_id')}
    from .analysis_input_passport import is_sha
    require(all(v is None or is_sha(v) or k=='model_id' and v=='BASE-'+channels[0] for k,v in params.items()),
            'CHECK_MEASUREMENT_REFERENCE','Нужны закреплённые идентификаторы входов.')
    level,input_kind=value.get('level','3D'),value.get('mode','W')
    require(level in ('XY','3D') and input_kind in ('RAW','W'),'CHECK_MODEL_INPUT','Выберите RAW/W и XY/3D.')
    return dict(metric=metric,source=source,channels=channels,role='CHECK',depth='OBSERVED_CORE',
                support=support,count_rule=count,filter=filter_,feature=feature,radius_um=float(radius),
                component=component,cluster_mode=mode,mode=input_kind,level=level,**params)


def persisted_query(value):
    require(value.get('role')=='CHECK' and value.get('depth')=='OBSERVED_CORE','CHECK_MEASUREMENT_SCOPE',
            'Нужны роли CHECK и наблюдаемый объём.')
    return query({k:v for k,v in value.items() if k not in ('role','depth')})


def definition(q):
    basic=R.source_contract(q['metric'])
    metric=q['metric']
    unit=R.endpoint(metric,q)['unit'] if metric in R.METRICS else {
        'M02_SUPPORTS':'мкм³','M02_ANCHORS_IN_DONOR':'объекты'}.get(metric,'1')
    extra_formulas={
        'M02_SUPPORTS':'V(F_A ∩ S_B) внутри P10 или V(S_B) на общей наблюдаемой опоре',
        'M02_ANCHORS_IN_DONOR':'Σ 1(допущенный якорь A находится в опоре донора S_B, с рамкой F_A для P10)',
        'RAW_ZONE_RATIO':'(J_net,T / V_net,T) / (J_net,R / V_net,R) по закреплённым зонам M06b',
        'RAW_CONTRAST_C':'Медиана контраста независимых номинаций LoG на native RAW',
    }
    # Source and exact domain matter even when the old D07 ID matches.
    return dict(metric=metric,definition_version=basic['version'],unit=unit,
                formula=basic['formula'] or extra_formulas.get(metric),source=q['source'],role='CHECK',depth=q['depth'],
                support=q['support'],count_rule=q['count_rule'],filter=q['filter'],
                channels=q['channels'],feature=q['feature'] if metric=='MORPH_MEDIAN' else None,
                radius_um=q['radius_um'] if metric in G.SPATIAL else None,
                component=q['component'] if metric=='CLUSTER_SHARE' else None,
                purpose=basic['routes'][q['source']]['purpose'])


def is_raw_metric(metric):
    return metric not in R.RAW_EXTRA and metric.startswith(('RAW_','NET_','OBJECT_RAW'))


def scalar(value, numerator=None, denominator=None, *, unit=None, reason=None, **details):
    return dict(value=value,numerator=numerator,denominator=denominator,unit=unit,
                state='MISSING' if value is None else 'VALID_ZERO' if value==0 else 'OBSERVED',
                reason=reason if reason else 'NO_ELIGIBLE_SUPPORT' if value is None else None,**details)


def model_fraction(metric, states):
    n=sum(states.values())
    unknown=states.get('UNKNOWN',0)
    known=n-unknown
    bad=states.get('BAD',0)
    num,den={'P16_COVERAGE':(known,n),'P16_BAD_K':(bad,known),'P16_BAD_LOWER':(bad,n),
             'P16_BAD_UPPER':(bad+unknown,n)}[metric]
    return scalar(ratio(num,den),num,den,unit='1',known=known,total=n,UNKNOWN=unknown,
                  BAD=bad,BAD_bounds=[ratio(bad,n),ratio(bad+unknown,n)] if n else None,
                  diagnostic_state='PARTIAL' if unknown and known else 'UNKNOWN' if unknown else 'KNOWN')


def _z(q, parts):
    if q['metric']=='Z_N':
        n=sum(len(p['rows'][0]['anchor_ids']) for p in parts)
        return scalar(n,n,qualification='OBSERVED_CORE_ANCHOR_POPULATION')
    points=[o for p in parts for o in p['axial']['points']]
    z=z_summary(points)
    metric=q['metric']
    num,den={'Z_N':(z['N'],None),'Z_O':(z['O'],None),'Z_E':(z['E'],None),
             'Z_ER':(z['O'],z['E']),'Z_DELTA_PP':(100*(z['O']-z['E']),z['N'])}[metric]
    return scalar(num if den is None else ratio(num,den),num,den,
                  O=z['O'],E=z['E'],N=z['N'],qualification='CONDITIONAL_REPRESENTATION')


def _spatial(q, parts):
    if q['metric']=='NN_MEDIAN':
        values=[v for p in parts for v in p['spatial']['distance_um']]
        stats=sample(values)
        return scalar(stats['median'],distribution=stats,eligible=len(values),
                      edge_limited=sum(p['spatial']['edge_limited'] for p in parts))
    cells=defaultdict(list)
    for p in parts:
        for row in p['spatial']['points']:
            cells[row['r_um']].append(row)
    values=[]
    for r in sorted(cells):
        useful=[p for p in cells[r] if number(p['numerator']) and p['denominator']>0]
        v,n=fsum(p['numerator'] for p in useful),fsum(p['denominator'] for p in useful)
        values.append(dict(r_um=r,value=ratio(v,n),numerator=v if useful else None,
                           denominator=n if useful else None,fields=len(useful)))
    last=values[-1] if values else dict(value=None,numerator=None,denominator=None)
    return scalar(last['value'],last['numerator'],last['denominator'],curve=values,
                  edge_rule='TRANSLATION_K_G;BORDER_F_NN')


def _cluster(q, parts):
    ids={p['cluster']['reference_id'] for p in parts}
    if len(ids)!=1:
        return scalar(None,reason='CLUSTER_REFERENCE_CHANGED')
    eligible=sum(p['cluster']['eligible'] for p in parts)
    labels=[o['component'] for p in parts for o in p['cluster']['objects'] if o['component'] is not None]
    v=fsum(p['rows'][0]['V'] for p in parts)
    n=len(labels)
    k=labels.count(q['component'])
    return scalar(ratio(k,n),k,n,unit='1',eligible=eligible,assigned=n,
                  assignment_coverage=ratio(n,eligible),component_density_mm3=ratio(k,v,1e9),
                  reference_id=next(iter(ids)))


def _donor(q, parts):
    a,b=q['channels']
    rows=[next(r for r in p['donors'] if (r['target'],r['donor'])==(a,b)) for p in parts]
    k=q['count_rule']
    zone='INNER' if q['support']=='P10' else 'WHOLE'
    values=[r['values'][zone] for r in rows]
    available=[r for r in values if r[k] is not None and number(r['V_um3'])]
    if not available:
        return scalar(None,reason='WAIT_DONOR_SUPPORT')
    v=fsum(r['V_um3'] for r in available)
    n=sum(r[k] for r in available)
    data=dict(N=n,V_um3=v,donor=b,all_supports=rows)
    if q['metric']=='M02_SUPPORTS':
        return scalar(v,v,None,unit='мкм³',**data)
    return scalar(n,n,v,unit='объекты',**data)


def _estimate(q, parts, expected):
    metric=q['metric']
    rows=[p['rows'][0] for p in parts if p.get('rows')]
    if metric in SCALAR:
        result=M.scalar(rows,dict(metric=metric,target=q['channels'][0],domain=q['support'],
                                  depth=q['depth'],count_rule=q['count_rule']),expected)
        return result
    if metric in R.PAIR:
        return M.paired([(p['rows'][0],p['rows'][1],p['intersection']) for p in parts],
                        dict(metric=metric,depth=q['depth'],count_rule=q['count_rule']),expected)
    if metric in G.Z_METRICS:
        return _z(q,parts)
    if metric in G.SPATIAL:
        return _spatial(q,parts)
    if metric in R.DONOR:
        return _donor(q,parts)
    if metric=='CLUSTER_SHARE':
        return _cluster(q,parts)
    if metric.startswith('P16_'):
        counts=Counter()
        for p in parts:
            counts.update(p['diagnostics']['states'])
        return model_fraction(metric,counts)
    if metric=='RAW_ZONE_RATIO':
        from .experiment_fluorometry import _aggregate
        value,details,why=_aggregate([p['relative']['field'] for p in parts],parts[0]['relative']['question'])
        alone=parts[0]['relative'] if len(parts)==1 else {}
        return scalar(value,alone.get('numerator'),alone.get('denominator'),reason=why,strata=details)
    values=[v for p in parts for v in p['samples']]
    d=sample(values)
    return scalar(d['median'],distribution=d,eligible=len(values))


def _group_key(q, part):
    metric=q['metric']
    if is_raw_metric(metric):
        return tuple(part.get('scale') or ('UNKNOWN_MODE',part['scene_id']))
    if metric=='CLUSTER_SHARE':
        return ('CLUSTER',part['cluster']['reference_id'])
    if metric=='RAW_ZONE_RATIO':
        return ('RELATIVE_ROI',part['relative']['profile_id'])
    if metric=='RAW_CONTRAST_C':
        return ('TECHNICAL_LOG',part['relative']['profile_id'])
    if metric.startswith('P16_'):
        return ('DIAGNOSTIC',part['diagnostics']['profile_id'])
    return ('PHYSICAL',part.get('p10_id') or 'ACQUIRED_CORE')


def reduce(q, fields):
    """Keep field, object and physical denominators, with one recorded point per animal."""
    good=[f for f in fields if f.get('part') is not None and f['result']['value'] is not None]
    groups=defaultdict(list)
    # Include valid observed zero contributions to additive/pair totals even
    # when a ratio cannot be evaluated for that one field.
    usable=[f['part'] for f in fields if f.get('part') is not None]
    for p in usable:
        groups[_group_key(q,p)].append(p)
    results=[]
    for key,parts in sorted(groups.items(),key=lambda v:str(v[0])):
        r=_estimate(q,parts,len(fields))
        if not r.get('unit'):
            r['unit']=definition(q)['unit']
        if key[0]=='COMMON_RAW' and r['unit'] in ('ADU','ADU·мкм³'):
            r['unit']=r['unit'].replace('ADU',parts[0]['signal']['scale_unit'])
        eligible_fields={p['scene_id'] for p in parts}
        used={p['scene_id'] for p in parts if p.get('used',True)}
        partial=any(f['result']['state']=='PARTIAL' for f in fields if f['scene_id'] in eligible_fields)
        item=dict(r,group=list(key),scene_ids=sorted(eligible_fields),
                  field_coverage=dict(expected=len(fields),eligible=len(eligible_fields),numeric=len(used)))
        if r['value'] is not None and (len(used)<len(fields) or partial):
            item.update(state='PARTIAL',reason=item.get('reason') or 'INCOMPLETE_CHECK_COVERAGE')
        results.append(item)
    complete=len(results)==1 and results[0]['value'] is not None and results[0]['state']!='PARTIAL' and bool(fields)
    reason=next((f['result']['reason'] for f in fields if f['result']['reason']),None)
    summary=results[0] if len(results)==1 else scalar(None,unit=definition(q)['unit'],
        reason='CHECK_SCALES_OR_REFERENCES_DIFFER' if results else reason or 'WAIT_CHECK')
    return dict(summary,estimate=summary['value'] if complete else None,panels=results,
                expected=len(fields),numeric=len(good),complete=complete)


def contribution(q, part):
    r=_estimate(q,[part],1)
    if not r.get('unit'):
        r['unit']=definition(q)['unit']
    if q['metric']=='CLUSTER_SHARE' and r.get('eligible') and r.get('assigned',0)<r['eligible']:
        r['assignment_note']='INCOMPLETE_OR_OUT_OF_RANGE_FEATURES'
    return r


def contrast(q, animals, groups):
    a,b=groups
    index={x['project_id']:x for x in animals}
    people=[index[p] for p in a+b if p in index]
    result=dict(A=a,B=b,n_A=len(a),n_B=len(b),mean_A=None,mean_B=None,difference=None,
                unit=definition(q)['unit'],reason=None)
    if not a or not b:
        return dict(result,reason='WAIT_TWO_GROUPS')
    if len(people)!=len(a)+len(b) or len({p['biological_unit_id'] for p in people})!=len(people):
        return dict(result,reason='CHECK_ANIMAL_DUPLICATE_OR_UNKNOWN')
    if len({p['environment'] for p in people})!=1:
        return dict(result,reason='CHECK_ENVIRONMENT_MISMATCH')
    if any(not p['measurement']['complete'] for p in people):
        return dict(result,reason='INCOMPLETE_CHECK_COVERAGE')
    keys={tuple(p['measurement']['group']) for p in people}
    if len(keys)!=1:
        return dict(result,reason='CHECK_SCALES_OR_REFERENCES_DIFFER')
    key=next(iter(keys))
    if is_raw_metric(q['metric']) and key[0]!='COMMON_RAW' and q['metric'] not in S.GEOMETRY_ONLY:
        return dict(result,reason='WAIT_COMMON_RAW_SCALE')
    if key[0]=='COMMON_RAW':
        from .experiment_fluorometry_math import confounding

        used=[dict(group=i,stain_batch=f['part']['signal'].get('stain_batch'))
              for i,group in enumerate((a,b)) for p in group for f in index[p]['fields']
              if f['result']['value'] is not None]
        reason=confounding(used,['stain_batch'])
        if reason:
            return dict(result,reason=reason)
    if q['source']==R.MODEL or q['metric']=='RAW_CONTRAST_C':
        return dict(result,reason='TECHNICAL_CHECK_ONLY')
    av,bv=(fsum(index[p]['measurement']['estimate'] for p in group)/len(group) for group in (a,b))
    fraction=q['metric'] in FRACTIONS
    unit='п.п.' if fraction else people[0]['measurement']['unit']
    return dict(result,mean_A=av,mean_B=bv,difference=(bv-av)*(100 if fraction else 1),unit=unit)
