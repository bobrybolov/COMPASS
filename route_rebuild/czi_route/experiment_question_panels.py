"""A single D08 panel/case catalogue for GUI, HTML, PDF and exact exports."""
from collections import defaultdict
from . import experiment_measurement as M,experiment_measurement_registry as R
from .analysis_contracts import require,sealed,identity

FAMILIES=('PRIMARY','COUNT_SUPPORT','FLUORESCENCE','RESIDUAL','Z','P16','MORPHOLOGY','OBJECT_RAW','CLUSTERS','SPATIAL')
NAMES=dict(PRIMARY='Основной вопрос',COUNT_SUPPORT='Количество и наблюдаемая опора',FLUORESCENCE='Флуоресценция на объём',
    RESIDUAL='Относительные плотности на остаточной опоре',Z='Представимость объектов в Z-окне',P16='Плохие и неизвестные объекты',
    MORPHOLOGY='Морфометрия',OBJECT_RAW='Объектный RAW',CLUSTERS='Замороженные кластеры',SPATIAL='Пространственная структура')


def catalogue(question):
    base=question['query'];items={};families=question['families'];targets=question['targets']
    def add(family,q):
        query={k:v for k,v in M.query(q).items() if v is not None};key=identity(query)
        item=items.setdefault(key,dict(query=query,families=[]))
        if family not in item['families']:item['families'].append(family)
    def variants(family,metric,target,**extra):
        d=R.endpoint(metric)['depth_model'];depths=('OBSERVED_CORE',) if d=='OBSERVED_DESCRIPTOR_ONLY' else M.L.DEPTHS
        for cohort in question['cohorts']:
            for depth in depths:
                for objects in M.L.FILTERS:
                    q=dict(metric=metric,target=target,domain=base['domain'],count_rule=base['count_rule'],
                        cohort=cohort,depth=depth,filter=objects)
                    q.update(extra);add(family,q)
    add('PRIMARY',base)
    # Sensitivity is always attached to the primary endpoint with exact axes.
    extras={k:v for k,v in base.items() if k not in M.L.DEFAULT_QUERY}
    if question.get('evidence',{}).get('acquisition_family'):
        extras['family']=base['family']
    variants('PRIMARY',base['metric'],base['target'],**extras)
    if full:=question.get('full'):
        from .experiment_full_comparison import endpoints
        for family,metric,target,extra in endpoints(question):
            variants(family,metric,target,**extra)
        require(len(items)<=1800,'D08_CASE_BUDGET','Сузьте набор показателей или каналов полного вопроса.')
        return [dict(key=k,**v) for k,v in sorted(items.items())]
    for target in targets:
        for family,metrics in (
            ('COUNT_SUPPORT',('N','DENSITY','V','MASK_FRACTION')),
            ('FLUORESCENCE',('RAW_WHOLE_MEAN','RAW_MASK_MEAN','NET_MASK_MEAN')),
            ('Z',('Z_N','Z_O','Z_E','Z_ER','Z_DELTA_PP')),
            ('P16',('P16_COVERAGE','P16_BAD_K','P16_BAD_LOWER','P16_BAD_UPPER')),
            ('MORPHOLOGY',('MORPH_MEDIAN',)),('OBJECT_RAW',('OBJECT_RAW_MEDIAN',)),
            ('CLUSTERS',('CLUSTER_SHARE',)),('SPATIAL',('NN_MEDIAN','SPATIAL_K','SPATIAL_g','SPATIAL_F'))):
            if family not in families:continue
            for metric in metrics:
                extra={}
                if metric=='MORPH_MEDIAN':extra['feature']=question['feature']
                if metric.startswith('SPATIAL_'):extra['radius_um']=question['radius_um']
                if metric=='CLUSTER_SHARE':
                    for mode in question['cluster_modes']:
                        variants(family,metric,target,component=question['component'],cluster_mode=mode)
                else:variants(family,metric,target,**extra)
    if 'RESIDUAL' in families:
        for a,b in zip(M.L.TARGETS,M.L.TARGETS[1:]):
            for metric in ('RATIO_N_RESIDUAL','RATIO_V_RESIDUAL'):
                variants('RESIDUAL',metric,a+'/'+b,domain=question['pair_domain'],count_rule=question['pair_count'])
    require(len(items)<=1200,'D08_CASE_BUDGET','Набор превышает1200 точных конфигураций; сузьте явный запрос.')
    return [dict(key=k,**v) for k,v in sorted(items.items())]


def registry(cases,definitions):
    groups=defaultdict(list)
    by_query={identity(c['source']['plan']['query']):cid for cid,c in cases.items()}
    for definition in definitions:
        q=definition['query'];cid=by_query[identity(q)]
        axes={k:v for k,v in q.items() if k not in ('cohort','filter','depth')}
        for family in definition['families']:groups[family,identity(axes)].append((cid,axes))
    # PRIMARY may be the same endpoint as COUNT_SUPPORT: one printed panel,
    # with both catalogue roles, preserves every case without repeating a figure.
    merged={}
    for (family,key),parts in sorted(groups.items(),key=lambda x:(x[0][1],x[0][0]!='PRIMARY',x[0][0])):
        value=merged.setdefault(key,dict(family=family,families=[],parts=[]))
        value['families'].append(family);value['parts'].extend(parts)
    panels=[]
    for key,value in sorted(merged.items()):
        family=value['family'];parts=value['parts']
        ids=sorted({cid for cid,q in parts});axes=parts[0][1]
        numeric=any(any(r.get('value') is not None or r.get('observed_value') is not None or r.get('native_RAW_by_family')
            for r in cases[cid]['source']['observations'].values()) for cid in ids)
        reasons=sorted({r for cid in ids for r in cases[cid]['result']['reasons']})
        panels.append(sealed(dict(schema='compass.experiment-question-panel/1',family=family,families=value['families'],axes=axes,case_ids=ids,
            state='NUMERIC' if numeric else 'UNAVAILABLE',reasons=reasons,
            title=NAMES[family]+' · '+axes['metric']+' · '+axes['target'],
            renderer='POINTS_PER_BIOLOGICAL_N;NO_UNPAIRED_CONNECTORS',scope='EXACT_DECLARED_CASES')))
    return panels
