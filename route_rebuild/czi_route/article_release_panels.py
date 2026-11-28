"""F08 panel and row contract. A translated caption never identifies a measurement."""
from math import isfinite

from .analysis_contracts import require
from .article_domain_math import DONORS
from .core import identity

# Key, authority, Russian and English title, scientific definition.
FAMILIES = {
    'coverage': ('F03', 'Поля, CZI и отбор сцен', 'Fields, CZI and scene review', 'Distinct acquired fields and CZI per animal and cohort.'),
    'density': ('F03', 'Плотность по физическим опорам', 'Density on physical supports', '1e9 × sum(paired anchors) / sum(paired volume in µm³).'),
    'depth': ('F03', 'Наблюдаемый счёт и модель 40 мкм', 'Observed count and 40 µm model', 'N and sum(40/h × N) on the corresponding observed or modelled support.'),
    'pairs': ('F03', 'Пересечения и связи масок', 'Mask intersection and associations', 'Intersection volume divided separately by target and donor mask volume.'),
    'fields': ('F03', 'Вариация по полям и CZI', 'Field and CZI variation', 'Field density and the pooled density per source CZI within one animal.'),
    'quality': ('F04', 'Чувствительность к QC объектов', 'Object QC sensitivity', 'Paired anchors and volumes before and after the four object diagnostics.'),
    'raw': ('F04', 'Флуоресценция на объём', 'Fluorescence per volume', 'Native RAW integral divided by its physical exposure within an acquisition mode.'),
    'background': ('F04', 'Фон и скорректированный сигнал', 'Background and corrected signal', 'Median measured local background and net object signal with measured coverage.'),
    'amplitude': ('F04', 'Калиброванная амплитуда', 'Calibrated amplitude', 'Registered field measurements on the specified calibrated scale.'),
    'shape': ('F05', 'Морфология и относительная яркость', 'Morphology and relative brightness', 'Quantiles of measured object features on the selected support. Ranks are within animal, marker and mode.'),
    'clusters': ('F05', 'Кластеры и охват назначения', 'Clusters and assignment coverage', 'Frozen component counts and assignment coverage on an addressed feature space.'),
    'strata': ('F05', 'Структура по режиму, CZI и Z', 'Structure by mode, CZI and Z', 'Number of observed objects per mode, CZI and acquired axial extent.'),
    'comparison': ('F05', 'Сопоставление отдельных животных', 'Named animal contrasts', 'Right minus left and right / left for two named animals on a shared definition.'),
    'matched': ('F04', 'Общее подмножество режимов', 'Matched acquisition modes', 'Separate point for each animal on shared acquisition modes, with the number of contributing fields.'),
    'windows': ('F06', 'Выбор окна Z', 'Z window selection', 'Recommended, central and selected acquired planes with channel-specific diagnostics.'),
    'history': ('F06', 'Истории локального обучения', 'Local training histories', 'Per project and channel TRAIN histories, stopping and model identity.'),
    'factorial': ('F06', 'Факторные CHECK и ошибки измерений', 'Factorial CHECK and endpoint errors', 'Paired RAW/W × BASE/local effects and P10 errors on the same CHECK fields.'),
    'stitch': ('F06', 'Выбор сшивки и границы Z', 'Stitch selection and Z extents', 'TRAIN-frozen choices and independent CHECK outcomes with GT extent.'),
    'transfer': ('F06', 'Перенос между животными', 'Cross-animal transfer', 'Donor weights applied to the same recipient CHECK; BASE reference included.'),
    'dose': ('F07', 'Доза обучения A–D', 'Training exposure A–D', 'Recorded updates by model, channel and source animal including inherited exposure.'),
    'cumulative': ('F07', 'Парные CHECK A–D', 'Paired CHECK A–D', 'Paired field endpoints at recorded update counts; CHECK did not select a checkpoint.'),
    'spatial': ('DATASET', 'Прежние пространственные панели', 'Prior spatial panels', 'Original committed publication or numerical dataset, pinned to the same project and numeric revision.'),
}
TARGETS = ('488_soma', '647_soma', 'DAPI_nucleus')
LABELS = dict(zip(TARGETS, ('AF488 · TH', 'AF647 · NeuN', 'DAPI')))
COLUMNS = ('row_id','animal','target','cohort','region','domain','rule','space','mode','series','address',
           'metric','value','unit','numerator','denominator','covered','expected','status')
DIMENSIONS = COLUMNS[1:12]


def common_masks(conditions, target, domain='GEOMETRY'):
    """A mask-derived denominator also depends on its donor's segmentation."""
    markers = [target]
    if domain in ('DONOR_UNION', 'HISTORICAL_RESIDUAL'):
        markers.append(DONORS.get(target))
    elif domain in TARGETS:
        markers.append(domain)
    return all((c := conditions.get(t, {})).get('state') == 'COMMON_OPERATOR' and c.get('operator')
               for t in markers)


class Rows:
    def __init__(self):
        self.families = {k: [] for k in FAMILIES}
        self.keys = set()

    def add(self, family, metric, value, unit, *, status=None, numerator=None, denominator=None,
            covered=None, expected=None, **dimensions):
        require(set(dimensions) <= set(DIMENSIONS), 'ARTICLE_PANEL_DIMENSION')
        require(value is None or type(value) in (int, float) and isfinite(value), 'ARTICLE_PANEL_VALUE')
        row = {key: dimensions.get(key, '') for key in DIMENSIONS}
        row['metric'] = metric
        key = identity([family, row])
        require(key not in self.keys, 'ARTICLE_PANEL_DUPLICATE', str([family,row]))
        self.keys.add(key)
        row.update(row_id=key,value=value,unit=unit,numerator=numerator,denominator=denominator,
                   covered=covered,expected=expected,status=status or ('OBSERVED' if value is not None else 'UNAVAILABLE'))
        self.families[family].append(row)
