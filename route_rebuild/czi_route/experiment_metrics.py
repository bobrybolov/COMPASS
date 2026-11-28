"""P12 scalar contracts. No images, fits, CHECK access or biological inference."""
from __future__ import annotations

import math
from .core import RouteError, TARGETS, finite, identity

WEEKS = (1, 4, 6, 8)
TREATMENTS = ('NaCl', 'MPTP')
ARM = 'C_FT3ORI_PREPARED'
METRICS = [(t, 'rho_common', 'маски/мм³') for t in TARGETS] + [
    ('488_soma', 'R_488_647', 'отношение'),
    ('647_soma', 'R_647_DAPI', 'отношение')]
POLICIES = ('model_set_hash', 'route_policy_hash', 'preparation_policy_hash',
            'guard_reference_hash', 'sampling_frame_id', 'anatomical_scope_id',
            'raw_transfer_policy_hash', 'training_scope_policy_hash')


def cells():
    return [(f'{t}_W{w:02d}', t, w) for w in WEEKS for t in TREATMENTS]


def pooled_metric(scenes, expected_ids, target, metric):
    """All expected scenes remain. QC FAIL alone never removes a scene."""
    if (target, metric) not in [(t, m) for t, m, _ in METRICS]:
        raise RouteError('EXPERIMENT_METRIC', 'Неизвестная комбинация метрики и канала.')
    if len(set(expected_ids)) != len(expected_ids) or len({s['id'] for s in scenes}) != len(scenes):
        raise RouteError('EXPERIMENT_SCENE_DUPLICATE', 'Повторная сцена в скалярной когорте.')
    if set(s['id'] for s in scenes) - set(expected_ids):
        raise RouteError('EXPERIMENT_SCENE_UNEXPECTED', 'Сцена отсутствует в ожидаемом составе.')
    pair = {'R_488_647': ('488_soma', '647_soma'),
            'R_647_DAPI': ('647_soma', 'DAPI_nucleus')}.get(metric)
    members = pair or (target,)
    contributions, counts, volumes = [], {t: 0 for t in members}, []
    by_id = {s['id']: s for s in scenes}
    for key in expected_ids:
        scene = by_id.get(key)
        if not scene or scene.get('common_support_qualified') is not True:
            continue
        if not all(t in scene.get('counts', {}) and scene['counts'][t] is not None for t in members):
            continue
        volume = finite(scene['common_volume_um3'], positive=True)
        for t in members:
            n = scene['counts'][t]
            if type(n) is not int or n < 0:
                raise RouteError('EXPERIMENT_COUNT', 'Подсчёт требует целого неотрицательного N.')
            counts[t] += n
        contributions.append(key)
        volumes.append(volume)
    result = dict(value=None, status='UNAVAILABLE', reason='INCOMPLETE_MATCHED_SCENE_SUPPORT',
                  expected_scenes=len(expected_ids), contributing_scene_ids=contributions,
                  count_numerator=counts[members[0]], component_counts=counts,
                  channel_denominator_count=counts[members[1]] if pair else None,
                  volume_denominator_um3=math.fsum(volumes) if volumes else None,
                  qualified_support_fraction=len(contributions)/len(expected_ids) if expected_ids else None)
    if not expected_ids:
        result['reason'] = 'EMPTY_EXPECTED_COHORT'
    elif len(contributions) == len(expected_ids):
        if pair and counts[pair[1]] == 0:
            result.update(status='UNDEFINED', reason='ZERO_CHANNEL_DENOMINATOR')
        else:
            value = counts[pair[0]]/counts[pair[1]] if pair else 1e9*counts[target]/math.fsum(volumes)
            result.update(value=finite(value), status='AVAILABLE', reason=None)
    return result


def same_time(control, treated, *, ratio_scale=True):
    """An n=1 same-time descriptive contrast; no pseudocount or uncertainty."""
    result = dict(absolute_delta=None, fold=None, percent_change=None, log2fold=None,
                  status='UNAVAILABLE', reason='METRIC_OR_COMPARABILITY_UNAVAILABLE',
                  fold_reason='INPUT_UNAVAILABLE', log2fold_reason='INPUT_UNAVAILABLE')
    if control is None or treated is None:
        return result
    c, t = finite(control), finite(treated)
    result.update(absolute_delta=finite(t-c), status='AVAILABLE', reason=None)
    if not ratio_scale or c <= 0 or t < 0:
        result.update(fold_reason='RATIO_DOMAIN_OR_SCALE', log2fold_reason='RATIO_DOMAIN_OR_SCALE')
        return result
    fold = finite(t/c)
    result.update(fold=fold, percent_change=finite(100*(fold-1)), fold_reason=None,
                  log2fold=finite(math.log2(fold)) if fold > 0 else None,
                  log2fold_reason=None if fold > 0 else 'ZERO_NUMERATOR_NO_LOG')
    return result


def synthetic_evidence(cell_id, index):
    """Analytic scalar fixtures, never actual acquired specimens or C weights."""
    treated = cell_id.startswith('MPTP')
    multiplier = .5 if treated else 1
    counts = [int((4+index)*multiplier), int((8+index)*multiplier)]
    if cell_id == 'MPTP_W08':
        counts = [0, 0]
    return dict(schema='czi-route.P12-synthetic-scalars/1', synthetic_only=True,
                project_id='SYN-P12-'+cell_id, biological_unit_id='SYN-UNIT-'+cell_id,
                expected_scene_ids=['field-A', 'field-B'],
                policies={k: identity({'SYN_ONLY': k}) for k in POLICIES},
                scenes=[dict(id=name, common_volume_um3=volume, common_support_qualified=True,
                             QC488='FAIL' if i else 'PASS',
                             counts={'488_soma': counts[i], '647_soma': 8+index+i,
                                     'DAPI_nucleus': 16+index+i})
                        for i, (name, volume) in enumerate([('field-A', 1000), ('field-B', 3000)])])


def derive(registry, sources):
    """Pure deterministic join. Current P11 format explicitly carries no C."""
    synthetic = registry['scope'] == 'SYNTHETIC_DEMONSTRATION'
    compatibility, policy_values = [], {k: set() for k in POLICIES}
    for row in registry['rows']:
        source = sources.get(row.get('source_id'))
        reasons = []
        if row['project_id'] is None:
            reasons.append('PROJECT_UNMAPPED')
        if row['biological_unit_id'] is None:
            reasons.append('BIOLOGICAL_UNIT_UNMAPPED')
        if source is None:
            reasons.append('REPORT_NOT_BOUND')
        elif not synthetic:
            reasons += ['PRIMARY_C_NOT_QUALIFIED', 'COMMON_MODEL_SET_UNAVAILABLE',
                        'GUARD_REFERENCE_UNAVAILABLE', 'SAMPLING_ANATOMY_UNREGISTERED',
                        'PREPARATION_NORMALIZATION_UNQUALIFIED']
        policies = source.get('policies', {}) if source else {}
        for key in POLICIES:
            value = policies.get(key)
            if value:
                policy_values[key].add(value)
            elif synthetic:
                reasons.append('UNKNOWN_'+key.upper())
        compatibility.append(dict(design_cell_id=row['design_cell_id'], reasons=reasons,
                                  primary_C_ready=False, synthetic_only=synthetic))
    global_reasons = []
    for key, values in policy_values.items():
        if len(values) > 1:
            reason = {'model_set_hash': 'MODEL_VERSION_CONFOUNDED',
                      'route_policy_hash': 'ROUTE_VERSION_CONFOUNDED'}.get(key, key.upper()+'_CONFOUNDED')
            global_reasons.append(reason)
    if not synthetic:
        global_reasons.append('REAL_PRIMARY_METRIC_ADAPTER_NOT_IMPLEMENTED')
    for v in compatibility:
        v['reasons'] = sorted(set(v['reasons'] + global_reasons))
        v['state'] = 'SYNTHETIC_ONLY' if synthetic and not v['reasons'] else 'NOT_COMPARABLE'
    comparable = synthetic and all(not c['reasons'] for c in compatibility)
    metrics = []
    for row in registry['rows']:
        source = sources.get(row.get('source_id'))
        for channel, metric, unit in METRICS:
            scalar = pooled_metric(source['scenes'], source['expected_scene_ids'], channel, metric) if source and synthetic else dict(
                value=None, status='UNAVAILABLE', reason='PRIMARY_C_NOT_QUALIFIED' if source else 'REPORT_NOT_BOUND',
                expected_scenes=source['expected_scenes'] if source else None,
                contributing_scene_ids=[], count_numerator=None, component_counts=None,
                channel_denominator_count=None, volume_denominator_um3=None,
                qualified_support_fraction=None)
            metrics.append(dict(**{k: row[k] for k in ['design_cell_id', 'project_id', 'biological_unit_id',
                                'treatment', 'weeks_after_exposure']}, channel=channel, metric_id=metric,
                                arm_id=ARM, unit=unit, synthetic_only=synthetic, **scalar,
                                biological_n=0 if synthetic or not source or source.get('validation_scope') == 'ENGINEERING_GUI_TEST' else int(row['biological_unit_id'] is not None),
                                input_release_hash=source['release_hash'] if source else None,
                                model_set_hash=source.get('policies', {}).get('model_set_hash') if source else None,
                                guard_reference_hash=source.get('policies', {}).get('guard_reference_hash') if source else None,
                                normalization_reference_id=None, eligible_objects=None))
    contrasts = []
    for week in WEEKS:
        for channel, metric, unit in METRICS:
            pair = [next(v for v in metrics if v['weeks_after_exposure'] == week and
                         v['treatment'] == treatment and v['channel'] == channel and v['metric_id'] == metric)
                    for treatment in TREATMENTS]
            values = [v['value'] for v in pair]
            contrast = same_time(*values) if comparable else same_time(None, None)
            if not comparable:
                contrast['reason'] = ';'.join(sorted({r for c in compatibility for r in c['reasons']}))
            contrasts.append(dict(weeks_after_exposure=week, channel=channel, metric_id=metric,
                                  arm_id=ARM, unit=unit, NaCl_project_id=pair[0]['project_id'],
                                  MPTP_project_id=pair[1]['project_id'], NaCl_value=values[0], MPTP_value=values[1],
                                  biological_n_NaCl=pair[0]['biological_n'],
                                  biological_n_MPTP=pair[1]['biological_n'],
                                  synthetic_only=synthetic, cohort_support_ids=[v['contributing_scene_ids'] for v in pair], **contrast))
    return dict(comparability=compatibility, project_metrics=metrics, same_time_contrasts=contrasts,
                main_biological_comparison_ready=False, synthetic_comparison_ready=comparable,
                biological_n_observed=0 if synthetic else len({r['biological_unit_id'] for r in registry['rows']
                    if r['biological_unit_id'] and r.get('source_id') in sources and
                    sources[r['source_id']].get('validation_scope') != 'ENGINEERING_GUI_TEST'}),
                registered_cells=sum(r['project_id'] is not None for r in registry['rows']))
