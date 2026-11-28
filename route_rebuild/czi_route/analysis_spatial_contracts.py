"""Versioned additive spatial contracts, independent of Analysis renderers 1–6."""
from __future__ import annotations

import importlib.metadata
import math
import os
import platform
import sys
from pathlib import Path

import numpy as np

from .analysis_contracts import (require, read, sealed, verify_sealed, commit,
                                 verify_commit, write_rows, iter_rows, inside)
from .core import identity, file_hash, atomic_json

TABLES = ('FIELD_DENSITY', 'DEPTH_PROFILE', 'LOCAL_MAPS', 'NEIGHBOURS',
          'SPATIAL_CURVES', 'NEIGHBOURHOODS', 'MARK_ASSOCIATION', 'DIRECTIONAL',
          'STABILITY', 'SIMULATION_SUMMARY', 'HYPOTHESES')
TARGET_NAMES = {'488_soma': 'AF488 · TH', '647_soma': 'AF647 · NeuN',
                'DAPI_nucleus': 'DAPI · все ядра'}
COLORS = {'488_soma': '#238643', '647_soma': '#ae298e', 'DAPI_nucleus': '#3266bd'}
LIMITS = ['BIOLOGICAL_N_1', 'FIELD_DETECTIONS_NOT_UNIQUE_SPECIMEN_CELLS',
          'DETECTION_COMPLETENESS_NOT_ESTABLISHED', 'FIELD_OVERLAP_UNKNOWN',
          'CONDITIONAL_NULL_ASSUMPTIONS', 'NOT_ANATOMICAL_OR_CAUSAL_INFERENCE']


def recipe():
    return sealed(dict(schema='compass.analysis-spatial-recipe/1', revision='2026-11-09.1',
        coordinate='XYZ_UM_FROM_COMMITTED_CONTEXT', support='EXACT_DISJOINT_PHYSICAL_CUBOIDS',
        counting='SAVED_GUARD_ELIGIBLE_BBOX_ANCHOR', main_domain='COMMON_ROI',
        densities='RATIO_OF_SUMS_N_OVER_PHYSICAL_SUPPORT_1E9',
        map_sizes_um=[12.5, 25., 50.], map_default_um=25., map_origin='FIELD_LOWER_EDGE',
        radii='MULTIPLES_OF_MAX_PITCH_STRICTLY_BELOW_MIN_25_HALF_MIN_EXTENT',
        K='TRANSLATION_V2_N_N_MINUS_1_ORDERED_PAIRS_EXACT_OVERLAP',
        G='REDUCED_SAMPLE_CLEARANCE_STRICT_GREATER_R',
        F=dict(sampler='SCRAMBLED_SOBOL_PHYSICAL_VOLUME', minimum_power=14,
               maximum_power=18, absolute_stabilization=.01),
        marks='MIDRANK_SEMIVARIOGRAM_TRANSLATION; SPEARMAN_NO_CELL_P_VALUES',
        M0='XY_CONDITIONAL_ON_EXACT_Z_INDIVIDUAL_GUARD_ID_MARKS_MISSINGNESS_FAMILY',
        M1='M0_AND_FIXED_FIELD_ORIGIN_50_UM_XY_BLOCK',
        TH_neighbour_model='TARGET_FIXED_TH_XY_RANDOMIZED',
        soma_nucleus_links='EXISTING_ANALYSIS_ASSOCIATE_COMPLETE_ONE_TO_ONE_OVERLAP_GT_HALF',
        linked_exclusion='DIAGNOSTIC_ONLY_NO_RANDOM_CONTROL',
        exploratory=dict(B=999, quantiles=[.025, .975], biological_confidence_interval=False),
        formal=dict(alpha=.05, envelope='TWO_SIDED_EXTREME_RANK_CONSERVATIVE_P_PLUS',
                    multiplicity='HOLM_FULL_PREREGISTERED_FAMILY_MISSING_AS_ONE',
                    minimum_B='CEIL_M_OVER_ALPHA_MINUS_ONE'),
        limitations=LIMITS, scientific_qualification=False,
        references=['https://search.r-project.org/CRAN/refmans/spatstat.explore/html/K3est.html',
                    'https://arxiv.org/abs/1307.0239',
                    'https://gksmyth.github.io/pubs/PermPValuesPreprint.pdf',
                    'https://www.jstor.org/stable/4615733']))


def runtime():
    return dict(Python=list(sys.version_info[:3]),
                system=platform.system(), machine=platform.machine(), kernel=platform.release(),
                threads={k: os.environ.get(k) for k in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS')},
                **{n: importlib.metadata.version(n) for n in ('numpy', 'scipy', 'tifffile')})


def code_pins():
    root = Path(__file__).parent
    files = [p for p in root.glob('analysis_spatial_*.py')
             if not p.name.endswith(('_ui.py', '_report.py', '_worker.py'))]
    files.extend(root/n for n in ('core.py', 'analysis_contracts.py', 'analysis.py',
        'analysis_plan_cache.py', 'analysis_cohorts.py', 'analysis_sources.py',
        'analysis_received.py', 'analysis_cross_channel.py', 'measurement_guard.py'))
    return {p.name: file_hash(p) for p in sorted(set(files))}


def configuration(value=None):
    v = dict(mode='EXPLORATORY_REFERENCE', B=999, models=['M0', 'M1'],
             formal_metrics=['K'],
             main_domain='COMMON_ROI', representative='anchor',
             resources=dict(wall_seconds=7200, RAM_MiB=3072, disk_MiB=4096, simulation_block=16))
    value = value or {}
    v.update({k: val for k, val in value.items() if k != 'resources'})
    v['resources'].update(value.get('resources', {}))
    require(v['mode'] in ('EXPLORATORY_REFERENCE', 'FORMAL_CONDITIONAL')
            and type(v['B']) is int and 0 <= v['B'] <= 1000000
            and set(v['models']) <= {'M0', 'M1'} and len(set(v['models'])) == len(v['models'])
            and set(v['formal_metrics']) <= {'K', 'G', 'g', 'F', 'Az', 'cos2theta'}
            and bool(v['formal_metrics'])
            and len(set(v['formal_metrics'])) == len(v['formal_metrics'])
            and (v['B'] == 0 or bool(v['models']))
            and v['main_domain'] == 'COMMON_ROI' and v['representative'] == 'anchor',
            'SPATIAL_CONFIGURATION', 'Неизвестный измерительный режим.')
    for key, number in v['resources'].items():
        require(type(number) in (int, float) and math.isfinite(number) and number > 0,
                'SPATIAL_RESOURCE', 'Нужны явные положительные ресурсные лимиты.', field=key)
    require(type(v['resources']['simulation_block']) is int
            and v['resources']['simulation_block'] <= 256,
            'SPATIAL_RESOURCE', 'Неверный блок моделирований.')
    # B=0 is an explicit observed-only scientific product, never 999 by implication.
    v['reference_status'] = 'NOT_RUN_EXPLICIT_OBSERVED_ONLY' if v['B'] == 0 else 'PLANNED'
    return v


def seed(*parts):
    return int(identity(list(parts))[:16], 16)


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [clean(v) for v in value]
    if isinstance(value, np.generic):
        return clean(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def datum(name, value, unit, *, numerator=None, denominator=None, reason=None,
          state=None, **context):
    value = clean(value)
    state = state or ('MISSING' if value is None else 'VALID_ZERO' if value == 0 else 'OBSERVED')
    require(value is not None or reason, 'SPATIAL_MISSING_REASON', 'Пропуск без причины.')
    return dict(metric=name, value=value, unit=unit, numerator=clean(numerator),
                denominator=clean(denominator), state=state, reason=reason,
                biological_n=1, **clean(context))


def validate_plan(root, *, executing=False):
    root = Path(root); p = verify_sealed(read(root/'plan.json'), 'compass.analysis-spatial-plan/1')
    require(p['run_id'] == root.name and p['biological_n'] == 1
            and p['configuration'] == configuration(p['configuration']), 'SPATIAL_PLAN',
            'Изменён план пространственного анализа.')
    if executing:
        require(p['runtime'] == runtime() and p['code'] == code_pins(),
                'SPATIAL_RUNTIME_CHANGED', 'Продолжение требует исходную immutable-сборку.')
    require(len(set(p['scene_ids'])) == len(p['scene_ids']), 'SPATIAL_ROSTER', 'Повторена сцена.')
    require(set(p['inputs']) == {u['key'] for u in p['roster']} and len(p['inputs']) == len(p['roster'])
            and len({h['hypothesis_id'] for h in p['hypotheses']}) == len(p['hypotheses']),
            'SPATIAL_ROSTER', 'Повторены единицы или гипотезы.')
    return p


def validate_result(root):
    root = Path(root); p = validate_plan(root)
    proof = verify_commit(root/'result', binding=dict(plan_id=p['id']), kind='SPATIAL_RESULT')
    r = verify_sealed(read(root/'result/result.json'), 'compass.analysis-spatial-result/1')
    require(r['plan_id'] == p['id'] and set(r['tables']) == set(TABLES)
            and proof['binding']['plan_id'] == r['plan_id'], 'SPATIAL_RESULT', 'Чужой результат.')
    return p, r
