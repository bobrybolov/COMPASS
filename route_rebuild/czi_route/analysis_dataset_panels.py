"""One catalogue supplies the HTML selectors, print pages and exact row links."""
from dataclasses import dataclass
from functools import lru_cache
from .analysis_dataset_math import COUNTS, FILTERS, DEPTHS, kept, number, ratio
from .analysis_dataset_collect import _object_features

GROUPS=(
    'Состав и QC','Наблюдаемая область и guard','Сценарий толщины 40 мкм',
    'Плотность и ткань','Нативная флуориметрия','Морфометрия',
    'CHECK и варианты моделей','TH–NeuN и чувствительность','Выбор окна Z',
    'Кластеры','Межканальные и пространственные связи')
NAMES={'488_soma':'AF488 · TH','647_soma':'AF647 · NeuN','DAPI_nucleus':'DAPI · ядра'}
DEFAULT=dict(cohort='QC_SELECTED',domain='CORE',filter=FILTERS[0],count_rule=COUNTS[1],depth=DEPTHS[0],
             target='',family='',variant='',scene_id='',model_id='',mode='')
AXES=('cohort','domain','filter','count_rule','depth','target','family','variant','scene_id','model_id','mode')
COLORS=['#1a724e','#9a3277','#2b61a8','#be670b','#5a4b96','#116f7f']


@dataclass(frozen=True)
class Panel:
    id: str
    group: int
    title: str
    table: str
    x: str
    ys: tuple
    unit: str
    kind: str='line'
    domain: str=''
    locked: tuple=()
    select: tuple=()
    x_unit: str=''
    one_scene: bool=False


PANELS=(
    Panel('QC-SCENES',0,'Состав и происхождение решений','SCENE_ACCOUNTING','decision_origin',('N_scenes',),'сцены','bar'),
    Panel('QC-OBJECTS',0,'Диагностика P16 по исходным ID','QC_AGGREGATES','target',('GOOD','WARN','BAD','UNKNOWN'),'ID','bar',locked=('filter','depth','count_rule')),
    Panel('QC-COVERAGE',0,'Охват P16 и границы доли BAD','QC_AGGREGATES','target',('coverage','BAD_low','BAD_high'),'доля','bar',locked=('filter','depth','count_rule')),
    Panel('QC-FILTER-COUNT',0,'Счёт с диагностическими фильтрами масок','METRICS','filter',('value',),'обнаружения','bar',
          locked=('filter',),select=(('metric_id','N'),)),
    Panel('QC-FILTER-DENSITY',0,'Плотность с диагностическими фильтрами масок','METRICS','filter',('value',),'обнаружения/мм³','bar',
          locked=('filter',),select=(('metric_id','DENSITY'),)),
    Panel('QC-FILTER-VOLUME',0,'Объём масок до и после фильтров','METRICS','filter',('value',),'мкм³','bar',
          locked=('filter',),select=(('metric_id','MASK_V'),)),
    Panel('QC-COHORT-VOLUME',0,'Физическая опора по составам сцен','METRICS','cohort',('value',),'мкм³','bar',
          locked=('cohort',),select=(('metric_id','V'),)),
    Panel('CORE-Z-COUNT',1,'Обнаружения по приобретённым слоям','DEPTH','source_z',('count',),'обнаружения',locked=('depth',),x_unit='source Z',one_scene=True),
    Panel('CORE-Z-VOLUME',1,'Опора и маски по приобретённым слоям','DEPTH','source_z',('V_um3','V_mask_um3'),'мкм³',locked=('depth','count_rule'),x_unit='source Z',one_scene=True),
    Panel('CORE-PARTITION',1,'CORE, guard и край','REGION_COMPARISON','domain',('V','Vm'),'мкм³','bar',locked=('domain',)),
    Panel('DEPTH-COUNT',2,'Наблюдаемый и сценарный счёт','SUPPORTS','scene_id',('count',),'обнаружения','line',locked=('depth',)),
    Panel('DEPTH-VOLUME',2,'Наблюдаемый и сценарный объём','SUPPORTS','scene_id',('V','Vm'),'мкм³','line',locked=('depth','count_rule')),
    Panel('DEPTH-SCALE',2,'Эффективная глубина и множитель 40 мкм','SUPPORTS','scene_id',('effective_depth',),'мкм',locked=('depth','count_rule'),select=(('depth',DEPTHS[0]),)),
    Panel('DENSITY-SCENE',3,'Плотность обнаружений в полях','SUPPORTS','scene_id',('density',),'обнаружения/мм³'),
    Panel('DENSITY-PROJECT',3,'Проектная плотность и объём масок','METRICS','target',('value',),'обнаружения/мм³','bar',select=(('metric_id','DENSITY'),)),
    Panel('DENSITY-RESIDUAL',3,'Обычная и остаточная плотность TH–NeuN и NeuN–DAPI','PAIRS','pair',('ratio_N','ratio_N_residual','ratio_V','ratio_V_residual'),'отношение','bar','COMMON_ROI'),
    Panel('DENSITY-TISSUE',3,'Обычная и остаточная плотность на ткани','PAIRS','pair',('ratio_N','ratio_N_residual','ratio_V','ratio_V_residual'),'отношение','bar','T_COMMON',locked=('domain',)),
    Panel('RAW-PARTITION',4,'RAW во всей области, в масках и вне масок','SUPPORTS','scene_id',('Jw','Jm','Jc'),'ADU·мкм³',locked=('count_rule',)),
    Panel('RAW-FILTER',4,'Нативный сигнал в масках до и после фильтров','METRICS','filter',('value',),'ADU·мкм³','bar',
          locked=('filter','count_rule'),select=(('metric_id',('RAW_MASK','NET_MASK')),)),
    Panel('RAW-SUMMARY',4,'RAW и net на измеренный объём','METRICS','target',('value',),'ADU','bar',locked=('count_rule',),select=(('metric_id',('RAW_WHOLE_MEAN','RAW_MASK_MEAN','NET_MASK_MEAN','RAW_MASK_ON_SUPPORT','NET_ON_SUPPORT')),)),
    Panel('RAW-Z',4,'Интеграл RAW и net по source Z','DEPTH','source_z',('J_whole_raw','J_mask_raw','J_net'),'ADU·мкм³',locked=('depth','count_rule'),x_unit='source Z',one_scene=True),
    Panel('RAW-DISTRIBUTION',4,'Объёмное распределение native RAW','RAW_DISTRIBUTIONS','part',('P10','P25','median','P75','P90'),'ADU','box',locked=('depth','count_rule')),
    Panel('RAW-CDF',4,'Эмпирическая функция распределения RAW','RAW_CDF','level',('cdf',),'доля',locked=('depth','count_rule'),x_unit='ADU'),
    Panel('RAW-VOLUME',4,'Интеграл net и объём маски объекта','OBJECTS','intersection_volume',('J_net',),'ADU·мкм³','scatter',locked=('depth','count_rule'),x_unit='мкм³'),
    Panel('MORPH-VOLUMES',5,'Объёмы полных объектов и фрагментов','OBJECT_STATISTICS','feature',('P10','P25','median','P75','P90'),'мкм³','box',locked=('depth','count_rule'),select=(('feature',('context_volume','intersection_volume')),)),
    Panel('MORPH-AXES',5,'Эквивалентный диаметр и главные оси','OBJECT_STATISTICS','feature',('P10','P25','median','P75','P90'),'мкм','box',locked=('depth','count_rule'),select=(('feature',('equivalent_diameter','L1','L2','L3')),)),
    Panel('MORPH-SHAPE',5,'Сферичность, extent и отношения осей','OBJECT_STATISTICS','feature',('P10','P25','median','P75','P90'),'безразмерно','box',locked=('depth','count_rule'),select=(('feature',('sphericity','extent','L1_L2','L2_L3')),)),
    Panel('MORPH-CDF',5,'Эмпирическая функция распределения объёма','OBJECT_CDF','level',('cdf',),'доля',locked=('depth','count_rule'),select=(('feature','intersection_volume'),),x_unit='мкм³'),
    Panel('MORPH-AXIAL',5,'Объём и число приобретённых слоёв объекта','OBJECTS','acquired_Z',('context_volume',),'мкм³','scatter',locked=('depth','count_rule'),x_unit='слои'),
    Panel('MORPH-NET',5,'Форма и флуоресценция по объектам','OBJECTS','context_volume',('q_net',),'ADU','scatter',locked=('depth','count_rule'),x_unit='мкм³'),
    Panel('CHECK-AP',6,'AP50 и AP75 на сохранённых CHECK','CHECK_SCORES','scene_id',('value',),'TP/(TP+FP+FN)','bar',locked=('cohort','domain','filter','depth','count_rule','variant','family')),
    Panel('CHECK-COUNTS',6,'GT и предсказания, FP и FN на CHECK','CHECK_SCORES','scene_id',('N_GT','N_pred','FP','FN'),'ID','bar',locked=('cohort','domain','filter','depth','count_rule','variant','family'),select=(('metric_id','AP50'),)),
    Panel('CHECK-TOPOLOGY',6,'Разделения и слияния на CHECK','CHECK_SCORES','scene_id',('N_split_GT','N_merge_pred'),'события','bar',locked=('cohort','domain','filter','depth','count_rule','variant','family'),select=(('metric_id','AP50'),)),
    Panel('CHECK-EFFECT',6,'Парные разницы BASE и FT на тех же CHECK','CHECK_BASE_FT','scene_id',('delta_pp',),'п.п.','bar',locked=('cohort','domain','filter','depth','count_rule','variant','family')),
    Panel('ABC-COVERAGE',6,'Доступность A/B/C по их каноническим ролям','ABC_COVERAGE','arm',('ready','expected'),'ячейки','bar',locked=('cohort','domain','filter','depth','count_rule','variant','family')),
    Panel('ABC-AP',6,'Канонические эффекты A/B/C на CHECK','ABC_PAIRS','scene_id',('delta',),'п.п.','bar',locked=('domain','filter','depth','count_rule','variant','family'),select=(('scope','CHECK'),('metric_id',('AP50','AP75')))),
    Panel('ABC-PROJECT-N',6,'Канонические разности числа по сценам PROJECT','ABC_PAIRS','scene_id',('delta',),'обнаружения','line',locked=('domain','filter','depth','count_rule','variant','family'),select=(('scope','PROJECT'),('metric_id','N_pred'))),
    Panel('XY-ABC-AP',6,'XY на четырёх CHECK · RAW → W → adaptive','XY_ABC_PAIRS','scene_id',('delta',),'п.п.','bar',
          locked=('cohort','domain','filter','depth','count_rule','variant','family'),select=(('metric_id',('AP50','AP75')),)),
    Panel('XY-ABC-COVERAGE',6,'Охват парного сравнения XY на CHECK','XY_ABC_SUMMARY','contrast',('numeric','expected'),'сцены','bar',
          locked=('cohort','domain','filter','depth','count_rule','variant','family')),
    Panel('TH-NEUN',7,'Посценовое сравнение TH и NeuN','PAIRED_SCENES','N_B',('N_A',),'TH · обнаружения','scatter','COMMON_ROI',select=(('A','488_soma'),('B','647_soma')),x_unit='NeuN · обнаружения'),
    Panel('TH-NEUN-DIFFERENCE',7,'Разность TH и NeuN по сценам','PAIRED_SCENES','scene_id',('delta',),'TH − NeuN · обнаружения','line','COMMON_ROI',select=(('A','488_soma'),('B','647_soma'))),
    Panel('TH-CHECK-BIAS',7,'Разложение наблюдаемой разности на CHECK','CHECK_BIAS','name',('GT_difference','bias_difference','prediction_difference'),'обнаружения','bar',locked=AXES),
    Panel('TH-SENSITIVITY',7,'Линия равенства при заданных ошибках счёта','SENSITIVITY','extra_TH',('missing_NeuN',),'пропущенные NeuN','line',locked=('depth',),x_unit='лишние TH'),
    Panel('TH-SENSITIVITY-P10',7,'Чувствительность счёта на общей опоре','SENSITIVITY','extra_TH',('missing_NeuN',),'пропущенные NeuN','line','COMMON_ROI',locked=('depth',),x_unit='лишние TH'),
    Panel('Z-Q',8,'Приобретённые плоскости и выбранное Z-окно','P18_WINDOWS','source_z',('Q',),'Q · 0–100',locked=('domain','filter','count_rule','depth','variant'),x_unit='source Z',one_scene=True),
    Panel('Z-H',8,'Полный стек и окно · сохранённый рейтинг','P18_WINDOWS','H_full',('H_window',),'H окна','scatter',locked=('domain','filter','count_rule','depth','variant'),x_unit='H полного стека'),
    Panel('Z-THRESHOLDS',8,'Представленность сцен на порогах рейтинга','P18_CURVES','threshold',('full_fraction','window_fraction'),'K/M',locked=('domain','filter','count_rule','depth','variant'),select=(('subset','CHANNEL'),),x_unit='порог Q'),
    Panel('Z-ENRICHMENT',8,'Кратность обогащения P18','P18_CURVES','threshold',('ER',),'K окна / K полного',locked=('domain','filter','count_rule','depth','variant'),select=(('subset','CHANNEL'),),x_unit='порог Q'),
    Panel('Z-PP',8,'Изменение представленности в процентных пунктах','P18_CURVES','threshold',('delta_pp',),'п.п.',
          locked=('domain','filter','count_rule','depth','variant'),select=(('subset','CHANNEL'),),x_unit='порог Q'),
    Panel('Z-GAIN-LOSS',8,'Сцены, пересёкшие порог после выбора окна','P18_CURVES','threshold',('N_gained','N_lost'),'сцены',
          locked=('domain','filter','count_rule','depth','variant'),select=(('subset','CHANNEL'),),x_unit='порог Q'),
    Panel('Z-ANCHORS',8,'Фактическая и ожидаемая доля представимых якорей','Z_WINDOW_REPRESENTATION','scene_id',('observed','expected'),'доля',locked=('count_rule','depth','variant')),
    Panel('CLUSTER-PCA',9,'PCA и назначения закреплённой модели','CLUSTER_ASSIGNMENTS','PC1',('PC2',),'PC2','scatter',locked=('count_rule','depth','variant'),x_unit='PC1'),
    Panel('CLUSTER-POPULATION',9,'Численность и охват кластеров','CLUSTER_POPULATIONS','component',('N',),'обнаружения','bar','COMMON_ROI',locked=('count_rule','depth','variant')),
    Panel('CLUSTER-FIT',9,'Профили модели, BIC и устойчивость','CLUSTER_MODELS','family',('numeric','expected'),'объекты','bar',locked=('cohort','domain','filter','count_rule','depth','variant')),
    Panel('CLUSTER-BIC',9,'Критерий BIC и допустимые числа компонент','CLUSTER_MODELS','components',('bic',),'BIC',
          locked=('cohort','domain','filter','count_rule','depth','variant'),x_unit='число компонент'),
    Panel('CLUSTER-STABILITY',9,'Устойчивость назначений по повторным оценкам','CLUSTER_MODELS','validation_group',('agreement','ARI'),'доля / ARI','scatter',
          locked=('cohort','domain','filter','count_rule','depth','variant')),
    Panel('CROSS-OVERLAP',10,'Перекрытия масок, включая Dice','PAIRS','pair',('overlap_A','overlap_B','Dice'),'доля','bar','COMMON_ROI'),
    Panel('CROSS-TH-NEUN',10,'TH RAW внутри масок NeuN','TH_IN_NEUN','neun_volume_um3',('TH_mean',),'ADU','scatter',locked=('domain','count_rule','depth','variant'),x_unit='мкм³'),
    Panel('CROSS-NEUN-DAPI',10,'Геометрические пары NeuN–DAPI','NEUN_DAPI_LINKS','nucleus_volume_um3',('nucleus_soma_volume_ratio',),'объём ядра / сомы','scatter',locked=('domain','count_rule','depth','variant'),x_unit='мкм³'),
    Panel('SPATIAL-XY',10,'XY-карта наблюдаемых якорей','OBJECTS','X',('Y',),'Y, мкм','scatter',locked=('count_rule','depth'),x_unit='X, мкм',one_scene=True),
    Panel('SPATIAL-NEIGHBOURS',10,'Расстояние до ближайшего объекта','SPATIAL_NEIGHBOURS','clearance_um',('value',),'мкм','scatter','COMMON_ROI',locked=('filter','count_rule','depth','variant'),select=(('metric','nearest_distance'),),x_unit='до границы, мкм'),
    Panel('SPATIAL-K',10,'Функция K₃','SPATIAL_SPATIAL_CURVES','radius_um',('value',),'мкм³','line','COMMON_ROI',locked=('filter','count_rule','depth','variant'),select=(('metric','K'),),x_unit='радиус, мкм',one_scene=True),
    Panel('SPATIAL-G',10,'Парная корреляция g','SPATIAL_SPATIAL_CURVES','radius_um',('value',),'безразмерно','line','COMMON_ROI',locked=('filter','count_rule','depth','variant'),select=(('metric','g'),),x_unit='радиус, мкм',one_scene=True),
    Panel('SPATIAL-F',10,'Расстояния от свободных точек F','SPATIAL_SPATIAL_CURVES','radius_um',('value',),'доля','line','COMMON_ROI',locked=('filter','count_rule','depth','variant'),select=(('metric','F'),),x_unit='радиус, мкм',one_scene=True),
    Panel('SPATIAL-NULLS',10,'Референсы M0/M1 и охват','SPATIAL_SIMULATION_SUMMARY','model',('completed','B'),'симуляции','bar','COMMON_ROI',locked=('filter','count_rule','depth','variant')),
)


def _axis_row(row, axes=None, **extra):
    return dict({k:row[k] for k in AXES if k in row}, **(axes or {}), **extra)


def project(panel, row, source):
    """Compact points point back to an exact portable shard, including nulls."""
    if any(row.get(k) not in value if isinstance(value,tuple) else row.get(k)!=value for k,value in panel.select):
        return
    b=dict(row)
    if panel.id=='CHECK-EFFECT':
        b['delta_pp']=None if b.get('delta') is None else 100*b['delta']
    if panel.table in ('PAIRS','PAIRED_SCENES'):
        b['pair']='/'.join(NAMES.get(b[k],k).split(' · ')[0] for k in ('A','B'))
        b['delta']=b['N_A']-b['N_B'] if number(b.get('N_A')) and number(b.get('N_B')) else None
        b['targets']=[b['A'],b['B']]
    if panel.table=='SUPPORTS':
        b['effective_depth']=(b.get('scale') or {}).get('depth_um')
    if panel.table in ('SUPPORTS','DEPTH'):
        for rule in COUNTS:
            z=dict(b,count_rule=rule,count=b.get(rule))
            if panel.id=='DENSITY-SCENE':z['density']=ratio(z.get(rule),z['V'],1e9)
            yield from _point(panel,z,source)
            if 'count_rule' in panel.locked:break
        return
    if panel.table=='OBJECTS':
        xyz=b['context']['anchor_xyz_um']
        for domain,region in b['domains'].items():
            if not region['V_um3']:continue
            pop='COMPLETE_P10' if region['P10'] else 'OBSERVED_FRAGMENT' if b['censored'] else 'OBSERVED_OTHER'
            data=dict(b,**_object_features(b,domain))
            data.update(domain=domain,X=xyz[0],Y=xyz[1],population=pop,depth=DEPTHS[0],
                        filters=[f for f in FILTERS if kept(b,f)],family=b['acquisition_family'])
            if panel.id=='SPATIAL-XY' and not region['anchor']:continue
            yield from _point(panel,data,source)
        return
    if panel.table=='P18_WINDOWS' and panel.id=='Z-Q':
        for r in b.get('planes',[]):
            yield from _point(panel,dict(b,source_z=r['source_z'],Q=r.get('Q',r.get('Q_target')),
                series=('Окно' if r.get('in_core',r['source_z'] in b.get('core_source_z',[])) else 'Вне окна')+
                ' · '+str(b.get('Q_profile') or '')),source)
        if not b.get('planes'):yield from _point(panel,b,source)
        return
    if panel.id.startswith('TH-SENSITIVITY'):
        delta=b['delta'];threshold=b.get('equality_threshold')
        for u in sorted({0,min(b['N_TH'],max(0,threshold or 0)),b['N_TH']}):
            yield from _point(panel,dict(b,extra_TH=u,missing_NeuN=delta-u,depth=DEPTHS[0]),source)
        return
    if panel.table=='CHECK_BIAS':b['name']='Адаптивные XY · IoU 0,50'
    if panel.table=='CLUSTER_ASSIGNMENTS':
        b.update(PC1=b['PCA'][0],PC2=b['PCA'][1] if len(b['PCA'])>1 else None,model_id=b['reference_model_id'])
    if panel.table=='TH_IN_NEUN':b['TH_mean']=(b.get('TH_fluorescence',{}).get('context') or {}).get('mean')
    if panel.table in ('TH_IN_NEUN','NEUN_DAPI_LINKS'):b['filters']=b['supported_filters']
    if panel.table=='CLUSTER_MODELS':
        b['family']=b.get('family') or 'Морфология';b['model_id']=b.get('model_id')
        if panel.id=='CLUSTER-BIC':
            for item in b.get('BIC_candidates',()):
                yield from _point(panel,dict(b,components=item['K'],bic=item['BIC'] if item['admissible'] else None,
                    reason=item.get('reason')),source)
            if not b.get('BIC_candidates'):yield from _point(panel,b,source)
            return
        if panel.id=='CLUSTER-STABILITY':
            for item in b.get('stability') or ():
                yield from _point(panel,dict(b,validation_group=item['kind']+' · '+item['group'],
                    agreement=item.get('agreement'),ARI=item.get('ARI'),reason=item.get('reason')),source)
            if not b.get('stability'):yield from _point(panel,b,source)
            return
    if panel.table=='P18_CURVES':
        b.update(N_gained=len(b['gained']) if b['M'] else None,N_lost=len(b['lost']) if b['M'] else None)

    if panel.table.startswith('SPATIAL_'):
        b.setdefault('domain',panel.domain);b.setdefault('model',b.get('model_id'))
    yield from _point(panel,b,source)


def _point(panel,row,source):
    x=row.get(panel.x);y=[row.get(k) if number(row.get(k)) else None for k in panel.ys]
    axes={k:row[k] for k in AXES if row.get(k) is not None}
    label=row.get('series') or ' · '.join(str(row[k]) for k in
        ('target','metric_id','mode','method','part','population','scope','Q_profile','model','metric','contrast')
        if row.get(k) is not None)
    if panel.id in ('DEPTH-COUNT','DEPTH-VOLUME'):label+=' · '+('40 мкм' if row['depth']==DEPTHS[1] else 'наблюдение')
    if panel.table in ('CLUSTER_ASSIGNMENTS','CLUSTER_POPULATIONS'):label+=' · C'+str(row['component'])
    if row.get('family') and (panel.group==4 or panel.group==9):label+=' · '+row['family']
    if row.get('domain') and panel.id=='CORE-PARTITION':label+=' · '+row['domain']
    extra={k:row[k] for k in ('filters','targets','state','reason','coverage','source_unit_key','unit_key','object_key',
          'support_key','denominator','population','representative','spatial_role','N_TH','N_NeuN','delta',
          'spatial_run_id','model_path') if row.get(k) is not None}
    yield [x,y,label,axes,source,extra]


def settings(panel, values):
    return {**values,'domain':panel.domain or values['domain']} if panel.domain and (values['domain']=='CORE' or 'domain' in panel.locked) else values


def matches(panel, point, values, rosters):
    x,y,series,axes,source,extra=point;v=settings(panel,values)
    if panel.domain and 'domain' in panel.locked and axes.get('domain')!=panel.domain:return False
    for name in AXES:
        if name in panel.locked or not v.get(name):continue
        if name in axes and axes[name]!=v[name]:return False
    if v['target'] and 'target' not in panel.locked and extra.get('targets') and v['target'] not in extra['targets']:return False
    if v['cohort'] and 'cohort' not in panel.locked and 'cohort' not in axes and axes.get('scene_id') and axes['scene_id'] not in rosters[v['cohort']]:return False
    if 'filter' not in panel.locked and extra.get('filters') is not None and v['filter'] not in extra['filters']:return False
    if panel.table=='CLUSTER_ASSIGNMENTS':
        return v['domain'] in extra.get('domains',())
    return True
