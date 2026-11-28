"""One set of chart queries, source addresses, and labels for HTML and PDF."""
from collections import defaultdict

from . import analysis_dataset_report as D
from .analysis_contracts import TARGETS
from .analysis_dataset_math import DEPTHS, number, ratio

NAMES = dict(zip(TARGETS,('AF488 · TH','AF647 · NeuN','DAPI')))
DEPTH = dict(zip(DEPTHS,('Наблюдаемая область','Модель 40 мкм')))
METRIC_CAPTIONS = dict(V='Опора',N='Число',DENSITY='Плотность',MASK_V='Объём масок',
 RAW_WHOLE='Весь сигнал',RAW_MASK='В масках',RAW_COMPLEMENT='Вне масок',
 RAW_WHOLE_MEAN='Вся область',RAW_MASK_ON_SUPPORT='Вклад масок',RAW_COMPLEMENT_ON_SUPPORT='Вклад вне масок',
 RAW_MASK_MEAN='Внутри масок',RAW_COMPLEMENT_MEAN='Вне масок',
 NET_MASK_MEAN='Net на измеренный масочный объём',NET_ON_SUPPORT='Net на всю опору',
 RAW_SUPPORT_COVERAGE='Объём RAW / геометрия',NET_VOLUME_COVERAGE='Объём с фоном / RAW-маски',
 RAW_SUPPORT_VOLUME='Объём RAW-опоры',MASK_FRACTION='Доля объёма',RAW_MASK_SIGNAL_FRACTION='Доля сигнала',
 RATIO_N='Отношение плотностей на общей опоре',RATIO_N_RESIDUAL='Отношение с остаточным объёмом',
 DELTA_N='Разность чисел')
REASONS = {
 'KEEP_ORIGIN_UNRESOLVED':'Происхождение индивидуального решения KEEP неизвестно.',
 'CANONICAL_QUEUE_UNAVAILABLE':'К этому снимку не приложена подтверждённая очередь.',
 'PRIORITY_P16_COVERAGE_ZERO':'Нет сцен с вычисленным результатом P16.',
 'NO_MATCHED_CHECK_GROUP':'Отсутствует подходящая группа CHECK.',
 'COUNT_CORRECTION_OFF':'Поправка отключена. Архивные counts доступны отдельно.',
 'UNSUPPORTED_ARCHIVED_BINDING_OR_COUNT_DOMAIN':'У архива отсутствует точная привязка весов и/или совпадение области счёта.',
 'ZERO_OR_UNKNOWN_COUNTING_SUPPORT':'Плотность при отсутствующем или нулевом объёме не определена.',
 'ZERO_OR_UNKNOWN_RAW_COMPLEMENT_VOLUME':'Среднее по пустой или недоступной области не определено.',
 'INCOMPLETE_NET_COVERAGE':'Полное покрытие фоном отсутствует.',
 'FEATURE_COVERAGE_ZERO':'Нет достаточных исходных доказательств для признака.',
 'NO_ELIGIBLE_SUPPORT':'Нет пригодной опоры для показателя.',
 'TISSUE_SUPPORT_UNKNOWN':'Карта ткани не зарегистрирована.',
 'NO_PAIRED_SUPPORT_OR_ZERO_DENOMINATOR':'Нет общей опоры или знаменатель равен нулю.',
 'INCOMPLETE_PHYSICAL_OR_SCENE_COVERAGE':'Использована доступная часть физической опоры.',
 'EXACT_HISTOGRAM_REQUIRES_NATIVE_PASS':'Для новой гистограммы нужны исходные воксели RAW.',
 'NO_QUALIFIED_PAIRED_Q':'Нет совместимых пар рейтингов.',
 'EXACT_SPATIAL_SUPPORT_OR_MEMBERSHIP_NOT_AVAILABLE':'Нужен пространственный пересчёт.',
 'NATIVE_SIGNAL_OR_CONTEXT_MATCHING_REQUIRES_PASS':'Нужен расчёт на совпадающем CONTEXT.',
 'PAIRED_TISSUE_OR_COMMON_SUPPORT_UNAVAILABLE':'Нет зарегистрированной опоры ткани.',
 'REFERENCE_RADIUS_OR_MARK_UNSUPPORTED':'Нет применимой конфигурации M0/M1.',
 'EXACT_P17_PREDICTIONS_REQUIRED':'Нужны сопоставимые прогнозы A/B/C.',
 'SOURCE_TABLE_UNAVAILABLE':'Таблица отсутствует в исходном Analysis.',
 'ENDPOINT_UNAVAILABLE_FOR_DEFAULT_QUERY':'Нет измерения для выбранной области.',
}


def caption(value):
    if value and '/' in value:
        return ' / '.join(NAMES.get(k,k).split(' · ')[0] for k in value.split('/'))
    return NAMES.get(value,value or '—')


def reason(value):
    return REASONS.get(value,value or '—')


def formatted(value):
    if not number(value):return '—'
    return format(value,'.7g').replace('.',',')


def point(row,ref,field='value',*,label=None,x=None,series=None):
    return dict(label=label or str(row.get('scene_id') or row.get('target') or ''),
        x=x,value=row.get(field),state=row.get('state'),reason=row.get('reason'),
        formula=row.get('formula'),numerator=row.get('numerator'),denominator=row.get('denominator'),
        coverage=row.get('coverage'),count_rule=row.get('count_rule'),scenario_id=row.get('scenario_id'),
        target=row.get('target'),family=row.get('family'),series=series,ref=ref)


PLOT_POPULATION={'COMPLETE_P10':'Полные P10','OBSERVED_FRAGMENT':'Фрагменты','OBSERVED_OTHER':'Остальные'}
FAMILY_SOURCE={'RAW-DISTRIBUTION','RAW-CDF','RAW-VOLUME','MORPH-NET','RAW-PARTITION','RAW-FILTER','RAW-SUMMARY','RAW-Z'}
MODEL_SOURCE={'CLUSTER-PCA','CLUSTER-POPULATION','CLUSTER-FIT','CLUSTER-BIC','CLUSTER-STABILITY'}
FEATURE_LABELS=dict(context_volume='Объём CONTEXT',intersection_volume='Объём в области',
                    equivalent_diameter='Диаметр',sphericity='Сферичность',extent='Extent',
                    L1_L2='L1/L2',L2_L3='L2/L3')
COMPONENT_MODE={'MORPHOLOGY':'Морфология','MORPHOLOGY_FLUORESCENCE':'Морфология + RAW'}
SHORT_TARGET=dict(zip(TARGETS,('TH','NeuN','DAPI')))


def page(pid,title,scope,points,*,unit='',kind='bars',section='Сценарии',**extra):
    pts=list(points)
    return dict(panel_id=pid,title=title,scope=scope,unit=unit,kind=kind,points=pts,section=section,
        state='OBSERVED' if any(number(p['value']) for p in pts) else 'UNSUPPORTED',reason=extra.pop('reason',None),
        source_refs=list(dict.fromkeys(tuple(p['ref']) for p in pts if p.get('ref'))),**extra)


def _named(value):
    value=str(value or '')
    for full,name in (*SHORT_TARGET.items(),*D.PLOT_LABELS.items(),*PLOT_POPULATION.items()):
        value=value.replace(full,name)
    return value


def _space(points):
    return list(dict.fromkeys(str(p['scene_id']).rsplit('_',1)[-1] for p in points if p.get('scene_id')))


def baseline_panels(parent,snapshot,boundary):
    registry,prints,_,_=D._atlas(None,parent,snapshot,boundary,materialize=False)
    for definition in registry:
        pid=definition['id'];rows=prints[pid]['rows'];title=definition['title']
        groups=defaultdict(list)
        for row in rows:
            x,ys,series,axes,source,extra=row
            if pid in ('SPATIAL-K','SPATIAL-G','SPATIAL-F','SPATIAL-NEIGHBOURS') and (
                extra.get('population'),extra.get('representative'),extra.get('spatial_role'))!=(
                    'COUNTING','anchor','OBSERVED_FIELDS'):
                continue
            if pid in MODEL_SOURCE:
                # Never put scores on different PCA bases on one set of axes.
                k=(axes.get('target'),axes.get('family'),axes.get('mode'),axes.get('model_id'))
            elif pid in FAMILY_SOURCE:
                k=(axes.get('target'),axes.get('family'))
            else:
                k=()
            groups[k].append(row)
        if not groups:
            missing=definition['reason'] or 'ENDPOINT_UNAVAILABLE_FOR_DEFAULT_QUERY'
            if pid=='DENSITY-TISSUE' and not snapshot['summary'].get('tissue_units'):
                missing='TISSUE_SUPPORT_UNKNOWN'
            yield page(pid,title,'Исходный снимок · '+definition['source_table'],[],
                       section='Исходные измерения',unit=definition['unit'],
                       reason=missing,baseline_coverage=definition['coverage'])
        for key,items in groups.items():
            points=[]
            source_table=definition['source_table']
            for x,ys,series,axes,source,extra in items:
                ref=['Исходные / '+source[0],*source[1:]]
                target='/'.join(extra['targets']) if extra.get('targets') else axes.get('target')
                # Group by the projected series, not by repeated row order.
                label=_named(x.rsplit('_',1)[-1] if isinstance(x,str) and '_S' in x else x)
                if definition['kind']=='box':
                    if not all(number(v) for v in ys):continue
                    points.append(dict(label=label,x=label,value=ys[2],quantiles=ys,
                        series=_named(series),ref=ref,target=target,scene_id=axes.get('scene_id')))
                else:
                    for j,v in enumerate(ys):
                        if not number(v):continue
                        name=_named(series)
                        if len(ys)>1:name=' · '.join(filter(None,(name,definition['ys'][j])))
                        points.append(dict(label=label,x=x if number(x) else label,value=v,series=name,
                            ref=ref,target=target,scene_id=axes.get('scene_id'),state=extra.get('state'),
                            reason=extra.get('reason'),coverage=extra.get('coverage')))
            # Printed point/curve series keep their original axes and are never pooled.
            scene=', '.join(_space(points)) if definition['one_scene'] else ''
            dims=' · '.join(str(COMPONENT_MODE.get(k,SHORT_TARGET.get(k,k))) if len(str(k))<40 else str(k)[:12]
                            for k in key if k is not None)
            domain=definition['domain'] or ('CORE' if 'domain' not in definition['locked'] else '')
            scope=' · '.join(filter(None,('Исходный снимок',source_table,domain,dims,scene)))
            if prints[pid]['default_count']>len(rows):
                scope+=' · показана часть точек; полный набор в точных таблицах'
            style={'line':'line','scatter':'scatter','box':'box','bar':'category'}[definition['kind']]
            if pid=='TH-NEUN':style='equality'
            yield page(pid,title,scope,points,kind=style,section='Исходные измерения',
                unit=definition['unit'],x_unit=definition['x_unit'] or 'Категория / сцена',
                baseline_coverage=definition['coverage'],max_default_points=prints[pid]['default_count'])


def _unfiltered(spec):
    return spec['risk'] is None and spec['p16']=='ALL_IDS' and spec['censor']=='KEEP'


def _axis(spec):
    return tuple(spec[k] for k in ('domain','count_rule','depth','variant','family'))


def _pick(recipes):
    clean=[r for r in recipes if not r['summary'].get('reason') and r['recipe']['correction']['mode']=='OFF']
    base=next((r for r in clean if _unfiltered(r['recipe']) and _axis(r['recipe'])[:3]==
               ('COMMON_ROI','N_P10',DEPTHS[0]) and r['recipe']['scene_rule']=='FACTUAL'),None)
    if not base:
        base=next((r for r in clean if _unfiltered(r['recipe']) and r['recipe']['depth']==DEPTHS[0] and
                   r['recipe']['scene_rule']=='FACTUAL'),None)
    if base is None:return {}
    axis=_axis(base['recipe'])
    selected={'Состав QC':base['scenario_id']}
    for label,test in (
        ('Без очереди',lambda s:s['scene_rule']=='DROP_PRIORITY_QUEUE' and _unfiltered(s)),
        ('Без усечённых',lambda s:s['scene_rule']=='FACTUAL' and s['p16']=='ALL_IDS' and
                                  s['censor']=='DROP_CONFIRMED_CENSORED' and not s['risk']),
        ('Без очереди и кандидатов',lambda s:s['scene_rule']=='DROP_PRIORITY_QUEUE' and
                                               bool(s['risk']) and s['censor']!='KEEP')):
        match=next((r for r in clean if _axis(r['recipe'])==axis and test(r['recipe'])),None)
        if match and (match['summary']['retained']!=base['summary']['retained'] or match['summary']['removed_objects']):
            selected[label]=match['scenario_id']
    return selected


def _compact_metrics(metric,recipes,selection):
    base=recipes[next(iter(selection.values()))]['recipe']
    axis=_axis(base)
    roster={r['scenario_id']:r for r in recipes.values()}
    aliases={sid:name for name,sid in selection.items()}
    thickness={}
    for sid,other in roster.items():
        spec=other['recipe']
        if _axis(spec)!=(*axis[:2],DEPTHS[1],*axis[3:]):continue
        for observed,name in list(aliases.items()):
            b=roster[observed]['recipe']
            differing={k for k in b if b[k]!=spec[k]}
            if differing<={'scenario_id','depth'}:thickness[sid]=name
    groups=defaultdict(list)
    for r,ref in metric:
        sid=r['scenario_id'];mid=r['metric_id']
        if sid not in aliases and sid not in thickness:continue
        if not number(r['value']):continue
        groups[mid].append((r,ref))
    scope=' · '.join(axis[:2])
    order=list(aliases)+list(thickness)
    for mid in ('N','DENSITY','V','MASK_V'):
        rows=sorted(groups[mid],key=lambda p:order.index(p[0]['scenario_id']))
        title='Число обнаружений' if mid=='N' else METRIC_CAPTIONS[mid]
        note='Открытые маркеры — модель 40 мкм.' if mid in ('N','V','MASK_V') and thickness else 'Наблюдаемые значения.'
        yield page('SCN-'+mid,title+' по каналам',scope+' · '+note,
            (point(r,ref,label=caption(r['target']),x=caption(r['target']),
                   series=aliases[r['scenario_id']] if r['scenario_id'] in aliases
                   else thickness[r['scenario_id']]+' · 40 мкм') for r,ref in rows
             if r['scenario_id'] in aliases or mid in ('N','V','MASK_V')),
            kind='category',unit=rows[0][0]['unit'] if rows else '',x_unit='Канал')
    for depth in DEPTHS:
        pts=[]
        for mid in ('RATIO_N','RATIO_N_RESIDUAL'):
            for r,ref in groups[mid]:
                if r['depth']!=depth or r['target'] not in ('488_soma/647_soma','647_soma/DAPI_nucleus'):continue
                series=(aliases if depth==DEPTHS[0] else thickness)[r['scenario_id']]
                pts.append(point(r,ref,label=caption(r['target']),x=caption(r['target']),
                    series=series+(' · V−Vᵦ' if mid.endswith('RESIDUAL') else ' · V')))
        yield page('SCN-RATIOS','Относительные плотности · '+DEPTH[depth],scope+' · V наблюдаемой области и остаток V−Vᵦ.',
                   pts,kind='category',unit='отношение')
    # The intensity of distinct acquisition families is displayed on separate axes.
    fluorescence=defaultdict(list)
    components={'RAW_WHOLE_MEAN':'Вся область','RAW_MASK_MEAN':'В масках',
        'RAW_COMPLEMENT_MEAN':'Вне масок','RAW_MASK_ON_SUPPORT':'Маски на всю опору','NET_MASK_MEAN':'Net в масках'}
    for mid,label in components.items():
        for r,ref in groups[mid]:
            if r['scenario_id'] in aliases:
                fluorescence[r['target'],r['family']].append(point(r,ref,label=label,x=label,series=aliases[r['scenario_id']]))
    for (target,family),pts in fluorescence.items():
        yield page('SCN-RAW','Флуоресценция на измеренный объём · '+caption(target),
            scope+' · native RAW · семейство '+str(family)+' · фон и знаменатели в строках.',
            pts,kind='category',unit='ADU')
    integrals=defaultdict(list)
    for mid in ('RAW_WHOLE','RAW_MASK','RAW_COMPLEMENT','NET_MASK'):
        label=METRIC_CAPTIONS.get(mid,'Net масок')
        for r,ref in groups[mid]:
            sid=r['scenario_id']
            name=aliases[sid] if sid in aliases else thickness[sid]+' · 40 мкм'
            integrals[r['target'],r['family']].append(point(r,ref,label=label,x=label,series=name))
    for (target,family),pts in integrals.items():
        yield page('SCN-RAW-INTEGRALS','Интегральный сигнал · '+caption(target),
            scope+' · семейство '+str(family)+' · открытые маркеры: модель 40 мкм.',
            pts,kind='category',unit='ADU·мкм³')


def _shape(views,selection):
    aliases={sid:name for name,sid in selection.items()}
    for target in TARGETS:
        pts=[];morph=[];cdf=[]
        for r,ref in views.get('VIEW_OBJECT_STATISTICS',()):
            sid=r['scenario_id'];feat=r['feature']
            if r['target']!=target or sid not in aliases:continue
            # Context shape and physical mask intersections remain separate.
            if feat in ('context_volume','intersection_volume') and r['numeric']:
                pop={'COMPLETE_P10':'P10','OBSERVED_FRAGMENT':'Фрагм.','OBSERVED_OTHER':'Прочие'}[r['population']]
                x=pop+' / '+('CONTEXT' if feat=='context_volume' else 'ROI')
                label=FEATURE_LABELS[feat]+' · '+PLOT_POPULATION[r['population']]
                pts.append(point(r,ref,'median',label=label,x=x,series=aliases[sid]) |
                    dict(quantiles=[r[k] for k in ('P10','P25','median','P75','P90')]))
            if r['population']=='COMPLETE_P10' and feat in ('sphericity','extent','L1_L2','L2_L3') and r['numeric']:
                label=FEATURE_LABELS[feat]
                morph.append(point(r,ref,'median',label=label,x=label,series=aliases[sid]) |
                    dict(quantiles=[r[k] for k in ('P10','P25','median','P75','P90')]))
        for r,ref in views.get('VIEW_OBJECT_CDF',()):
            sid=r['scenario_id']
            if r['target']==target and sid in aliases and r['population']=='COMPLETE_P10':
                cdf.append(point(r,ref,'cdf',x=r['level'],series=aliases[sid]))
        yield page('SCN-MORPH-VOLUME','Распределения объёмов · '+caption(target),
            'P10/P25/медиана/P75/P90 · полный CONTEXT и его пересечение с наблюдаемой областью.',
            pts,kind='box',unit='мкм³',x_unit='Класс полноты и область')
        yield page('SCN-MORPH-SHAPE','Форма полных объектов · '+caption(target),
            'Наблюдаемые признаки CONTEXT у сохранённых P10. Охват признака зависит от доступности измерений.',
            morph,kind='box',unit='безразмерно')
        yield page('SCN-MORPH-CDF','Распределение объёма маски в области · '+caption(target),
            'Наблюдаемые объёмы полных P10. Точные значения ECDF на показанных уровнях.',
            cdf,kind='line',unit='доля',x_unit='мкм³',step=True)


def _assemblies(views,selection):
    aliases={sid:name for name,sid in selection.items()}
    clusters=defaultdict(list)
    for r,ref in views.get('VIEW_CLUSTER_POPULATIONS',()):
        if r['scenario_id'] in aliases and r['mode']=='MORPHOLOGY_FLUORESCENCE' and number(r['N']):
            clusters[r['target'],r['family'],r['model_id']].append(point(r,ref,'N',x='C'+str(r['component']),
                label='C'+str(r['component']),series=aliases[r['scenario_id']]))
    for (target,family,model),pts in clusters.items():
        yield page('SCN-CLUSTERS','Морфофлуоресцентные компоненты · '+caption(target),
            'Наблюдаемые P10 · семейство '+str(family)+' · закреплённая модель '+model[:12],
            pts,kind='category',unit='назначенные ID')
    groups=defaultdict(list)
    for r,ref in views.get('VIEW_MASK_OVERLAPS',()):
        if r['scenario_id'] in aliases and r['kind']=='AGGREGATE' and r['state']=='PARENT_RESTRICTED':
            for field,title in (('overlap_A','Доля маски A'),('overlap_B','Доля маски B'),('Dice','Dice')):
                if number(r[field]):
                    groups[r['target']].append(point(r,ref,field,x=title,label=title,series=aliases[r['scenario_id']]))
    for target,pts in groups.items():
        yield page('SCN-OVERLAP','Межканальные перекрытия · '+caption(target),
            'Пересечения из тех же масок, на совпадающей опоре. Для новых сочетаний без точного пересечения см. покрытие.',
            pts,kind='category',unit='доля')


def _raw_distributions(views,selection):
    groups=defaultdict(list)
    for r,ref in views.get('VIEW_RAW_CDF',()):
        if r['state']!='OBSERVED' or r['part']=='COMPLEMENT':continue
        # Equivalent recipes share an exact histogram. Show it once.
        names=[name for name,sid in selection.items() if sid in r['scenario_ids']]
        if not names:continue
        label=names[0]+(' (+ совп.)' if len(names)>1 else '')
        k=(r['target'],r['family'],r['analysis_group'],r['variant'],r['part'])
        groups[k].append(point(r,ref,'cdf',x=r['level'],series=label) |
                         dict(scenario_ids=r['scenario_ids']))
    for (target,family,group,variant,part),pts in groups.items():
        title='вся опора' if part=='WHOLE' else 'в масках'
        yield page('SCN-RAW-CDF','Распределение native RAW · '+caption(target)+' · '+title,
            'Наблюдаемые воксели · веса по физическому объёму · семейство '+family,
            pts,kind='line',unit='доля объёма',x_unit='ADU',step=True)


def _context(views,selection):
    aliases={sid:name for name,sid in selection.items()}
    groups=defaultdict(list)
    titles={'TH_IN_NEUN':('TH RAW внутри масок NeuN','ADU'),
            'NEUN_DAPI_LINKS':('Геометрические пары NeuN–DAPI','объём ядра / сомы')}
    for r,ref in views.get('VIEW_ENDPOINT_COVERAGE',()):
        endpoint=r['endpoint'];sid=r['scenario_id']
        if endpoint not in titles or sid not in aliases or not r['numeric']:continue
        label=aliases[sid]
        groups[endpoint,tuple(r['family'])].append(point(r,ref,'median',label=label,x=label,series=titles[endpoint][0]) |
            dict(quantiles=[r[k] for k in ('P10','P25','median','P75','P90')]))
    for (endpoint,families),pts in groups.items():
        title,unit=titles[endpoint]
        yield page('SCN-CROSS-CONTEXT',title,'Наблюдаемый CONTEXT сохранённых ID · семейства '+
                   ' / '.join(str(f) for f in families),pts,kind='box',unit=unit)


def _spatial_fields(views,selection,parent,snapshot,boundary):
    selected=set(selection.values());by_unit=defaultdict(set)
    for r,_ in views.get('VIEW_ENDPOINT_COVERAGE',()):
        if r['endpoint']=='SPATIAL_FIELD' and r['target']=='488_soma' and r['scenario_id'] in selected:
            for run in r['spatial_run_ids']:by_unit[r['unit_key'],run].add(r['scenario_id'])
    if not by_unit:return
    unit,run=min(by_unit,key=lambda k:(-len(by_unit[k]),k))
    sids=by_unit[unit,run];pts=defaultdict(list);names={'K':'K₃','g':'g','F':'F'}
    for i,(r,ref) in enumerate(D._exact_rows(parent,snapshot,'SPATIAL_SPATIAL_CURVES')):
        if i%256==0:boundary()
        if (r['unit_key'],r['spatial_run_id'])!=(unit,run) or r['spatial_role']!='OBSERVED_FIELDS':
            continue
        if r['population']!='COUNTING' or r['representative']!='anchor' or not number(r['value']):continue
        metric=r['metric'];field=r['scene_id'].rsplit('_',1)[-1]
        pts[metric].append(point(r,['Исходные / '+ref[0],*ref[1:]],x=r['radius_um'],series=field) |
                           dict(scenario_ids=sorted(sids)))
    for metric,points in pts.items():
        kept=' / '.join(name for name,sid in selection.items() if sid in sids)
        yield page('SCN-SPATIAL','Пространственная функция '+names.get(metric,metric)+' · AF488',
            'Поле '+points[0]['series']+' с той же физической опорой и ID · '+kept+'.',
            points,kind='line',x_unit='радиус, мкм',unit={'K':'мкм³','g':'безразмерно','F':'доля'}.get(metric,''))


def scenario_panels(folder,numeric,views,boundary,*,parent=None,snapshot=None):
    def exact(name):
        for i,(r,ref) in enumerate(D._exact_rows(folder,numeric,name)):
            if i%256==0:boundary()
            yield r,ref
    recipes={r['scenario_id']:r for r,_ in exact('SCENARIO_RECIPES')}
    metrics=list(exact('SCENARIO_METRICS'))
    selection=_pick(recipes.values())
    if selection:
        yield from _compact_metrics(metrics,recipes,selection)
        yield from _shape(views,selection)
        yield from _assemblies(views,selection)
        yield from _raw_distributions(views,selection)
        yield from _context(views,selection)
        if parent is not None:
            yield from _spatial_fields(views,selection,parent,snapshot,boundary)
        aliases={sid:name for name,sid in selection.items()}
        first=next(iter(selection.values()))
        for target in TARGETS:
            z=[(r,ref) for r,ref in exact('SCENARIO_Z') if r['scenario_id'] in aliases and
               r['target']==target and r['scope'].startswith('AGGREGATE')]
            yield page('SCN-Z','Представленность объектов в Z-окне · '+caption(target),
                'Теоретическое ожидание по приобретённым слоям и сохранённым якорям. Полные стеки для расчёта не нужны.',
                (point(r,ref,k,label=aliases[r['scenario_id']],x=aliases[r['scenario_id']],series=label)
                 for r,ref in z for k,label in (('observed','Наблюдаемая доля'),('expected','Ожидаемая доля'))),
                kind='category',unit='доля')
        by_roster=defaultdict(list)
        for r,_ in views.get('VIEW_P18_ROSTERS',()):
            if r['scenario_id'] in aliases:by_roster[r['rating_roster']].append(aliases[r['scenario_id']])
        history=defaultdict(list)
        for r,ref in views.get('VIEW_P18_THRESHOLDS',()):
            if r['rating_roster'] in by_roster and r['scope']=='HISTORICAL_CONTEXT' and r['M']:
                # Distinct archived scoring profiles stay separate.
                history[r['target'],r['Q_profile']].append((r,ref))
        for (target,profile),rr in history.items():
            yield page('SCN-P18','Историческое обогащение рейтинга · '+caption(target),
                'Архивный профиль '+str(profile)+' · доля сцен выше порога. Оценка по старым рейтингам.',
                (point(r,ref,field,x=r['threshold'],series=by_roster[r['rating_roster']][0]+' · '+name)
                 for r,ref in rr for field,name in (('full_fraction','стек'),('window_fraction','окно'))),
                kind='line',unit='доля сцен',x_unit='порог рейтинга',step=True)
        rows=defaultdict(list)
        for r,ref in exact('SCENARIO_DEPTH'):
            if r['scenario_id'] in aliases:
                rows[r['target'],r['family']].append(point(r,ref,x=r['source_z'],series=aliases[r['scenario_id']]))
        for (target,family),pts in rows.items():
            yield page('SCN-RAW-Z','Сигнал native RAW по слоям · '+caption(target),
                str(family)+' · интеграл всей области / её физический RAW-объём на приобретённом слое.',
                pts,kind='line',unit='ADU',x_unit='исходный Z')
        queue={r['scene_id'] for r,_ in exact('SCENARIO_SCENES') if r['scenario_id']==first and r['queue_member']}
        fields=defaultdict(list)
        for r,ref in exact('SCENARIO_SUPPORTS'):
            if r['scenario_id']==first and r['included'] is True:
                v=ratio(r[r['count_rule']],r['V'],1e9)
                if number(v):fields[r['target']].append((v,r,ref))
        for target,items in fields.items():
            yield page('SCN-FIELDS','Плотность по полям · '+caption(target),
                'Поля упорядочены по плотности. Членство в очереди AF488 показано цветом.',
                (point(dict(r,value=v),ref,label=r['scene_id'],x=i,series='Очередь' if r['scene_id'] in queue else 'Вне очереди')
                 for i,(v,r,ref) in enumerate(sorted(items,key=lambda x:(x[0],x[1]['scene_id'])),1)),
                kind='scatter',unit='обнаружения/мм³',x_unit='ранг поля')
        coverage=[(r,ref) for r,ref in exact('RISK_COVERAGE') if r['scenario_id']==first]
        for target in TARGETS:
            selected=[(r,ref) for r,ref in coverage if r['target']==target and r['total']]
            yield page('SCN-RISK','Покрытие признаков риска · '+caption(target),
                'Доли от всех ID области. Признаки могут пересекаться. UNKNOWN сохраняется.',
                (point(dict(r,value=r['counts'][key]/r['total']),ref,
                       x=r['feature_id'],label=r['feature_id'],series=series)
                 for r,ref in selected for key,series in (('TRUE','Кандидаты'),('UNKNOWN','Неопределённые'))),
                kind='category',unit='доля ID',x_unit='Признак')
    for r,ref in exact('SENSITIVITY_MAPS'):
        yield page('SCN-SENSITIVITY','Чувствительность счёта · '+caption(r['target']),
            recipes[r['scenario_id']]['label']+' · '+r['equality'],
            (point(dict(r,value=p['delta']),ref,x=p['x'],label=r['target']) | dict(y=p['y']) for p in r['points']),
            unit='Δ обнаружений',kind='map',x_unit=r['x_label'],y_unit=r['y_label'],
            declared=r['declared'],baseline=r['baseline'],N_A=r['N_A'],N_B=r['N_B'])
