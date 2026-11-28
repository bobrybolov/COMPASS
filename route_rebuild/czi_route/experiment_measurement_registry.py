"""Typed D07 endpoint registry. Labels never participate in semantic identity."""
from .analysis_contracts import sealed,identity,require
from .analysis_scenario_metrics import FORMULAS

VERSION='compass.experiment-measurement/2'
PAIR=('RATIO_N','RATIO_N_RESIDUAL','RATIO_V','RATIO_V_RESIDUAL','DELTA_N','DICE','OVERLAP_A','OVERLAP_B')
TECHNICAL=('Z_N','Z_O','Z_E','Z_ER','Z_DELTA_PP','P16_COVERAGE','P16_BAD_K','P16_BAD_LOWER','P16_BAD_UPPER')
EXTRA=('MORPH_MEDIAN','OBJECT_RAW_MEDIAN','CLUSTER_SHARE','NN_MEDIAN','SPATIAL_K','SPATIAL_g','SPATIAL_F')
METRICS=tuple(dict.fromkeys((*FORMULAS,*PAIR,*TECHNICAL,*EXTRA)))
SAVED = 'SAVED_SUMMARY'
MANUAL = 'MANUAL_CHECK_GT'
MODEL = 'CHECK_PREDICTION'
RAW = 'NATIVE_RAW'
FULL = 'FULL_PROJECT'
SOURCE_NAMES = {
    SAVED: 'Сохранённые сводки',
    MANUAL: 'Ручная GT CHECK',
    MODEL: 'Предсказания на CHECK',
    RAW: 'Native RAW',
    FULL: 'Полные датасеты',
}
# Stable names of existing technical outputs. These are outside the 45 D07
# measures and carry their own purpose, units and input rules.
MODEL_CHECK = ('AP50', 'AP75', 'TP_FP_FN', 'PRECISION_RECALL', 'SPLIT_MERGE', 'P10_COUNT_ERROR')
DONOR = ('M02_SUPPORTS', 'M02_ANCHORS_IN_DONOR')
RAW_EXTRA = ('RAW_ZONE_RATIO', 'RAW_CONTRAST_C')
MANUAL_DENSITY_VERSION = 1
MANUAL_DENSITY_UNIT = 'объекты/мм³'
MANUAL_DENSITY_FORMULA = '10⁹ × Σ N_P10 / Σ V_P10, V_P10 в мкм³'
METRIC_NAMES = {
    'DENSITY':'3D-плотность', 'N':'Число объектов', 'V':'Объём опоры', 'MASK_V':'Объём масок',
    'MASK_FRACTION':'Доля масок', 'M02_SUPPORTS':'Пять опор M02', 'M02_ANCHORS_IN_DONOR':'Якоря в маске донора',
    'RAW_CONTRAST_C':'Контраст C', 'RAW_ZONE_RATIO':'Контраст зон RAW',
    'TP_FP_FN':'TP, FP, FN', 'PRECISION_RECALL':'Точность и полнота', 'SPLIT_MERGE':'Разделения и слияния',
    'P10_COUNT_ERROR':'Ошибка счёта P10',
    'RAW_WHOLE':'Интеграл RAW всей опоры', 'RAW_MASK':'Интеграл RAW в масках',
    'RAW_COMPLEMENT':'Интеграл RAW вне масок', 'RAW_WHOLE_MEAN':'Средний RAW всей опоры',
    'RAW_MASK_MEAN':'Средний RAW в масках', 'NET_MASK':'Интеграл после вычитания фона',
    'NET_MASK_MEAN':'Средний NET в масках', 'RATIO_N':'Отношение плотностей A/B',
    'RATIO_N_RESIDUAL':'Отношение с остаточным объёмом',
    'DICE':'Объёмное совпадение Dice', 'OVERLAP_A':'Объём A внутри B', 'OVERLAP_B':'Объём B внутри A',
    'P16_COVERAGE':'Охват диагностики P16', 'MORPH_MEDIAN':'Медиана морфометрии',
    'CLUSTER_SHARE':'Доля компоненты кластера', 'NN_MEDIAN':'Ближайший сосед, медиана',
    'Z_ER':'Представленность Z · O/E',
}
DEFINITIONS={
 'RATIO_V':('1','ΣVm_A / ΣVm_B on the same Ω_AB'),
 'RATIO_V_RESIDUAL':('1','(ΣVm_A / Σ(V−Vm_B)) / (ΣVm_B / ΣV)'),
 'DICE':('1','2ΣV_AB / (ΣVm_A + ΣVm_B)'),
 'OVERLAP_A':('1','ΣV_AB / ΣVm_A'),'OVERLAP_B':('1','ΣV_AB / ΣVm_B'),
 'Z_N':('объекты','N observed retained anchors'),'Z_O':('объекты','Σ1(anchor in admissible acquired intervals)'),
 'Z_E':('объекты','Σ|admissible intervals|/|observed column intervals|'),
 'Z_ER':('1','O/E'),'Z_DELTA_PP':('п.п.','100(O−E)/N'),
 'P16_COVERAGE':('1','N_known/N_total'),'P16_BAD_K':('1','N_BAD/N_known'),
 'P16_BAD_LOWER':('1','N_BAD/N_total'),'P16_BAD_UPPER':('1','(N_BAD+N_UNKNOWN)/N_total'),
 'MORPH_MEDIAN':('FEATURE_UNIT','Median intrinsic feature on exact retained IDs; no coordinate scaling'),
 'OBJECT_RAW_MEDIAN':('ADU','Median J_RAW_covered/V_RAW_object on retained IDs'),
 'CLUSTER_SHARE':('1','Σk·1(component=c)/Σk for retained assignments to ONE frozen reference and mode'),
 'NN_MEDIAN':('мкм','Median NN with complete search ball in exact support; retained anchors'),
 'SPATIAL_K':('мкм³','ΣV_s K_s(r)/ΣV_s; exact support and translation correction'),
 'SPATIAL_g':('1','ΣV_s g_s([r/2,r])/ΣV_s; exact support and translation correction'),
 'SPATIAL_F':('1','Volume-weighted border-corrected empty-space probe numerator/denominator')}


def endpoint(metric,query=None):
    require(metric in METRICS,'MEASUREMENT_ENDPOINT','Неизвестный показатель D07.')
    signal=metric.startswith(('RAW','NET','OBJECT_RAW')) and metric not in (
        'RAW_SUPPORT_VOLUME','RAW_MASK_VOLUME','RAW_SUPPORT_COVERAGE','NET_VOLUME_COVERAGE')
    family='Z' if metric.startswith('Z_') else 'P16' if metric.startswith('P16') else 'CLUSTERS' if metric=='CLUSTER_SHARE' else 'SPATIAL' if metric.startswith(('NN_','SPATIAL_')) else 'MORPHOLOGY' if metric=='MORPH_MEDIAN' else 'PAIR' if metric in PAIR else 'SIGNAL' if signal else 'GEOMETRY'
    common=metric not in ('V','RAW_WHOLE','RAW_WHOLE_MEAN','RAW_SUPPORT_VOLUME','RAW_SUPPORT_COVERAGE')
    unit,formula=FORMULAS.get(metric,DEFINITIONS.get(metric,('1',metric)))
    if metric=='MORPH_MEDIAN' and query:
        feature=query.get('feature','volume_um3');unit='1' if feature.startswith('axis_ratio') else 'мкм³' if feature=='volume_um3' else 'мкм'
    return sealed(dict(schema='compass.experiment-endpoint/2',metric=metric,version=2,
        formula=formula,unit=unit,
        family=family,requires_common_model=common,requires_RAW_bridge=signal,
        requires_reference=family in ('CLUSTERS','SPATIAL','P16','Z'),
        aggregation='EXACT_ID_DISTRIBUTION' if metric in EXTRA else 'RATIO_OF_SUMS_WITHIN_BIOLOGICAL_N',
        depth_model='OBSERVED_DESCRIPTOR_ONLY' if family in ('Z','SPATIAL','MORPHOLOGY') or metric=='OBJECT_RAW_MEDIAN' else 'ADDITIVE_PARENT_SCALE',
        support='EXACT_PHYSICAL_SUPPORT',count_rule='EXPLICIT',filters='EXACT_RETAINED_ID',
        missing='NULL_WITH_REASONS',depth='PARENT_SCALE_FOR_ADDITIVE_ONLY',biological_n='ONE_PROJECT_ONE_N'))


def semantics(q,profile):
    definition=endpoint(q['metric'],q)
    chosen={k:v for k,v in profile.items() if k not in ('id','raw_calibration','references')}
    if definition['requires_RAW_bridge']:chosen['raw_calibration']=profile['raw_calibration']
    chosen['references']={k:v for k,v in profile['references'].items() if k==definition['family']}
    return identity(dict(endpoint=definition,query=q,normalization=chosen))


def source_contract(metric):
    """Routing metadata is versioned separately from old D07 endpoint hashes."""
    if metric in METRICS:
        old = endpoint(metric)
        family = old['family']
        version, formula, unit = old['version'], old['formula'], old['unit']
    else:
        require(metric in (*MODEL_CHECK, *DONOR, *RAW_EXTRA), 'MEASUREMENT_ENDPOINT',
                'Неизвестный показатель сравнения.')
        family = 'MODEL' if metric in MODEL_CHECK else 'PAIR' if metric in DONOR else 'SIGNAL'
        version, formula, unit = 1, None, None
    pair = family == 'PAIR'
    technical = family in ('P16', 'MODEL')
    maskless = metric in ('V', 'RAW_WHOLE', 'RAW_WHOLE_MEAN', 'RAW_SUPPORT_VOLUME', 'RAW_SUPPORT_COVERAGE')
    signal = (metric.startswith(('RAW_', 'NET_', 'OBJECT_RAW')) or metric in RAW_EXTRA)
    # A compact, explicit dependency description for each supported route.
    # Acquisition effects and optional filters are addressed per field later.
    extra = []
    if signal:
        extra += ['NATIVE_RAW']
        if metric.startswith('NET_'):
            extra += ['BACKGROUND']
        if metric != 'RAW_SUPPORT_COVERAGE' and metric not in ('RAW_MASK_VOLUME', 'RAW_SUPPORT_VOLUME', 'NET_VOLUME_COVERAGE'):
            extra += ['RAW_SCALE_OR_QUALIFIED_RELATIVE_PROFILE']
    if family in ('Z', 'P16', 'CLUSTERS', 'SPATIAL'):
        extra += [{'Z': 'Z_INTERVALS', 'P16': 'P16_PROFILE_AND_COMPATIBLE_LOGITS',
                   'CLUSTERS': 'FROZEN_CLUSTER_REFERENCE', 'SPATIAL': 'FIXED_RADII_AND_EDGE_RULE'}[family]]
    if metric == 'RAW_CONTRAST_C':
        extra += ['INDEPENDENT_NOMINATIONS']
    if family == 'MORPHOLOGY' or metric == 'CLUSTER_SHARE':
        extra += ['COMPLETE_PHYSICAL_IDS']
    if family == 'MODEL':
        extra += ['INDEPENDENCE', 'MATCHED_EVALUATION_GRID']
    uses_count_rule = metric in ('N', 'DENSITY', 'RATIO_N', 'RATIO_N_RESIDUAL',
                                 'DELTA_N', 'M02_ANCHORS_IN_DONOR', 'P10_COUNT_ERROR')
    p10_dep = ['P10_IF_SELECTED'] if uses_count_rule else []
    support = 'COMMON_REGISTERED_CORE' if pair else 'ACQUIRED_OBSERVED_CORE'
    masks = ['MASKS', 'CHANNEL_RELEASE', 'WEIGHTS', 'PREPARATION', 'ASSEMBLY_IF_XY'] if not maskless else []

    def route(kind, purpose, roles, dependencies, *, filters=('ALL_IDS',), executor='REGISTERED_READER'):
        return dict(source=kind, purpose=purpose, field_roles=roles, dependencies=dependencies,
                    support=support, filters=filters, executor=executor)

    routes = {}
    if family != 'MODEL':
        routes[SAVED] = route(SAVED, 'OBSERVATION', ('PROJECT',), ['BOUND_ANALYSIS_REVISION', 'QC'],
                              filters=('SAVED_FILTER_ONLY',))
        routes[FULL] = route(FULL, 'COMPARABLE_IF_QUALIFIED', ('PROJECT',),
                             ['BOUND_ANALYSIS_REVISION', 'QC', 'NORMALIZATION_PROFILE', *masks, *p10_dep, *extra],
                             filters=('ALL_IDS', 'EXACT_COMMITTED_FILTER'), executor='D07_D08')
    if not technical and (not signal or not maskless) and metric not in RAW_EXTRA:
        deps = ['PHYSICAL_GRID', *([] if maskless else ['GT_3D_IDS']), *extra, *p10_dep]
        if metric == 'DENSITY':
            deps = ['PHYSICAL_GRID', 'GT_3D_IDS', 'COMMON_P10']
        routes[MANUAL] = route(MANUAL, 'COMPARABLE_IF_QUALIFIED', ('CHECK',), deps,
                               executor='MANUAL_P10_DENSITY' if metric == 'DENSITY' else 'M09B_MEASUREMENT')
    if technical:
        routes[MODEL] = route(MODEL, 'TECHNICAL_CHECK', ('CHECK',),
                              ['PREDICTION', 'GT', 'ACTUAL_WEIGHTS_AND_PROFILES', *p10_dep, *extra],
                              executor='M07B_MODEL_MATRIX' if family == 'MODEL' else 'M09B_MEASUREMENT')
    if signal:
        routes[RAW] = route(RAW, 'OBSERVATION', ('CHECK', 'PROJECT'),
                            ['PHYSICAL_GRID', *([] if maskless or metric in RAW_EXTRA else ['REGISTERED_MASKS']),
                             *extra], executor='M06B_FLUOROMETRY' if metric in RAW_EXTRA else 'M09B_MEASUREMENT')
    return dict(metric=metric, version=version, unit=unit, formula=formula, family=family,
                channels='ORDERED_PAIR' if pair else 'SINGLE', missing='NULL_WITH_REASON_AND_COVERAGE',
                value_origins=('OBSERVED', 'SCENARIO_ESTIMATE'), routes=routes)
