"""Stable addresses and additive measurements for frozen dataset tables."""
from __future__ import annotations

import csv
from io import StringIO
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .analysis_contracts import TARGETS, read, require, sealed, verify_sealed
from .analysis_input_passport import is_number, is_sha
from .core import atomic_bytes, canonical, check_cancel, identity
from .experiment_measurement_registry import endpoint

REQUEST = 'compass.dataset-measurement-request/1'
RESULT = 'compass.dataset-measurement-result/1'
CONTRIBUTION = 'compass.dataset-field-contribution/1'
FIELD = 'compass.dataset-field-measurement/1'
ANIMAL = 'compass.dataset-animal-row/1'
BINDING = 'compass.dataset-measurement-binding/1'
SCENARIO = 'compass.dataset-measurement-scenario/1'
METRICS = ('V', 'MASK_V', 'MASK_FRACTION', 'N', 'DENSITY')
DONORS = {'488_soma': '647_soma', '647_soma': 'DAPI_nucleus'}
COUNTS = ('N_anchor', 'N_intersect', 'N_P10')
DEPTHS = ('OBSERVED_CORE', 'SCENARIO_40_FROM_CORE')
REASONS = {
    'EMPTY_SUPPORT': 'Объём опоры равен нулю.',
    'NO_SUPPORT': 'Совместимая запись геометрии отсутствует.',
    'PROFILE_UNAVAILABLE': 'Нет сохранённой геометрии для этих профилей.',
    'DONOR_IDS_UNBOUND': 'Для условного счёта нужны связанные маски и адреса донорских объектов.',
    'P10_NOT_AVAILABLE': 'В снимке нет пригодной оценки P10.',
    'P10_SUPPORT_UNBOUND': 'Для плотности P10 нужна отдельно привязанная внутренняя опора.',
    'NO_ELIGIBLE_FIELDS': 'В выбранном составе нет полей.',
    'PARTIAL_FIELDS': 'Агрегированы поля с доступными числителем и знаменателем.',
    'LEGACY_NOT_COMPUTED': 'В исходном снимке нет этой оценки.',
}


def _scope(source, cohort, scene):
    require(cohort in source.cohorts, 'MEASUREMENT_COHORT', 'Неизвестный состав полей.')
    fields = sorted(source.cohorts[cohort]['scene_ids'])
    if scene is not None:
        require(scene in fields, 'MEASUREMENT_FIELD', 'Поле отсутствует в выбранном составе.')
        return [scene]
    return fields


def _operator(source, group, fields, targets):
    keys = set(fields)
    geometry, actual = {}, {}
    for (g, scene, target), row in sorted(source.units.items()):
        if g != group or scene not in keys or target not in targets:
            continue
        key = row.data['unit_key']
        geometry[key] = dict(grid=row.data.get('grid'), support=row.data.get('support'),
                             authority=row.data.get('observed_support_authority'))
        actual[key] = {k: row.data.get(k) for k in (
            'target', 'mode', 'method', 'route', 'profile_sha256', 'model_sha256',
            'inference_profile_sha256', 'preparation_sha256', 'prepared_input_sha256',
            'model_input_contract_sha256')}
    # Hash the actual revisions only. Where paths exist, their digests are authoritative.
    for row in geometry.values():
        if isinstance(row['support'], dict):
            row['support'] = row['support'].get('sha256')
    return identity(geometry), identity(actual)


def request(source, *, target, metric, group=None, cohort='ALL_EXPECTED', scene=None,
            support='COMMON_CORE', object_profile='ALL_IDS', donor_profile='ALL_IDS',
            count_rule='N_anchor', depth='OBSERVED_CORE', family=None):
    seen = source.passport
    require(target in TARGETS and metric in METRICS and count_rule in COUNTS and depth in DEPTHS
            and support in ('COMMON_CORE', 'DONOR_MASK') and isinstance(object_profile, str) and object_profile
            and isinstance(donor_profile, str) and donor_profile
            and (family is None or isinstance(family, str)),
            'MEASUREMENT_QUERY', 'Недопустимое правило запроса измерения.')
    if group is None and len(source.groups) == 1:
        group = source.groups[0]
    require(group in source.groups, 'MEASUREMENT_GROUP', 'Выберите поколение и режим из снимка.')
    _scope(source, cohort, scene)
    fields = _scope(source, cohort, None)
    donor = DONORS.get(target) if support == 'DONOR_MASK' else None
    require(support != 'DONOR_MASK' or donor, 'MEASUREMENT_DONOR', 'Для канала нет такой донорской опоры.')
    geometry, operator = _operator(source, group, fields, (target, donor))
    field_profile = source.cohorts[cohort]['id']
    binding = sealed(dict(schema=BINDING, numeric_id=seen['numeric_id'],
        snapshot_id=seen['snapshot_id'], source_project_id=seen['source_project_id'],
        canonical_project_id=seen['project']['canonical_project_id'],
        biological_unit_id=seen['project']['biological_unit_id'],
        source_manifest_sha256=seen['manifest_sha256'], source_commit_sha256=seen['commit_sha256'],
        identity_authority=seen['project']['authority']))
    scenario = sealed(dict(schema=SCENARIO, field_profile=field_profile, cohort=cohort,
        object_profile=object_profile, donor_profile=donor_profile if donor else None,
        zone='WHOLE', depth=depth, parent_k_support='COMMON_CORE', count_rule=count_rule,
        analysis_group=group, acquisition_family=family, geometry=geometry,
        p10_revision=seen['channels'][target]['p10_revisions'],
        p10_source_measurement=seen['measurement_id'] if count_rule == 'N_P10' else None))
    support_key = identity(dict(snapshot_id=seen['snapshot_id'], group=group, target=target,
        type=support, donor=donor, donor_profile=scenario['donor_profile'], geometry=geometry))
    return sealed(dict(schema=REQUEST, binding=binding, scenario=scenario,
        aggregation_unit='FIELD' if scene is not None else 'BIOLOGICAL_N', scene_id=scene,
        target=target, support_type=support, support_id=support_key, donor_target=donor,
        donor_reference=operator if donor else None, endpoint=endpoint(metric), applied_operator=operator))


def _series(query):
    return identity({k: v for k, v in query.items() if k not in ('id', 'scene_id', 'aggregation_unit')})


def _contribution(source, query, scene):
    t, donor = query['target'], query['donor_target']
    s = query['scenario']
    group, depth, profile = s['analysis_group'], s['depth'], s['object_profile']
    base = source.supports.get((group, scene, t, profile, depth))
    operand = base
    reason = None
    if donor is not None:
        if profile == s['donor_profile']:
            operand = source.pairs.get((group, scene, t, donor, profile, depth))
        else:
            operand = None
            reason = 'PROFILE_UNAVAILABLE'
    if s['acquisition_family'] is not None:
        # An unavailable family cannot be inferred from the file name or channel.
        if not base or base.data['family'] != s['acquisition_family']:
            return None
    revisions = dict(geometry=s['geometry'], measurement=source.passport['measurement_id'],
                     p10=s['p10_revision'], operator=query['applied_operator'])
    base_fields = dict(schema=CONTRIBUTION, query_id=_series(query), scene_id=scene,
                       revisions=revisions, physical_support_id=query['support_id'])
    operands = {}
    if operand is None:
        return sealed(dict(base_fields, V=None, Vm=None, N=None, parent_scale=None,
                           reason=reason or 'NO_SUPPORT', count_reason=reason or 'NO_SUPPORT',
                           source_ids=[], sources=operands))
    row = operand.data
    unit = source.units.get((group, scene, t))
    if unit:
        operands['operator'] = unit.address
    if base:
        operands['common_core'] = base.address
    operands['value'] = operand.address
    v = row['V'] if donor is None else row['V_B']
    vm = row['Vm'] if donor is None else row['V_intersect']
    for value in (v, vm):
        require(value is None or is_number(value) and value >= 0,
                'MEASUREMENT_VOLUME', 'В записи опоры недопустимый объём.')
    require(v is None or vm is None or vm <= v or math.isclose(vm, v, rel_tol=1e-9, abs_tol=1e-6),
            'MEASUREMENT_VOLUME', 'Объём масок превышает объём опоры.')
    if donor is None:
        n = row[s['count_rule']]
        n_reason = 'P10_NOT_AVAILABLE' if s['count_rule'] == 'N_P10' else None
        ids = [row['support_key']]
    else:
        # N_A/N_B in the paired table count whole CORE. They cannot measure the
        # anchor or instance count inside the donor mask.
        n = 0 if v == 0 and s['count_rule'] != 'N_P10' else None
        n_reason = 'DONOR_IDS_UNBOUND'
        ids = row['source_ids'] or []
        donor_base = source.supports.get((group, scene, donor, profile, depth))
        if base and donor_base:
            require({base.data['support_key'], donor_base.data['support_key']} == set(ids),
                    'MEASUREMENT_DONOR_LINK', 'Парная строка относится к другой ревизии опоры.')
            operands['donor_common_core'] = donor_base.address
        donor_unit = source.units.get((group, scene, donor))
        if donor_unit:
            operands['donor_operator'] = donor_unit.address
    require(n is None or is_number(n) and n >= 0 and (depth != 'OBSERVED_CORE' or int(n) == n),
            'MEASUREMENT_COUNT', 'В записи опоры недопустимое число обнаружений.')
    scale = base.data['scale'] if base else None
    support_reason = 'EMPTY_SUPPORT' if v == 0 else None
    if v is None:
        support_reason = row.get('reason') or 'NO_SUPPORT'
    return sealed(dict(base_fields, field_domain_id=row['domain_id'], V=v, Vm=vm, N=n,
        parent_scale=scale, acquisition_family=base.data['family'] if base else None, reason=support_reason,
        count_reason=(n_reason or row.get('reason') or 'LEGACY_NOT_COMPUTED') if n is None else None,
        source_ids=sorted(set(ids)), sources=operands))


def _components(row, metric, rule):
    if metric == 'V':
        return row['V'], None, row['reason']
    if metric == 'MASK_V':
        return row['Vm'], None, row['reason']
    if metric == 'MASK_FRACTION':
        return row['Vm'], row['V'], row['reason']
    if metric == 'N':
        return row['N'], None, row['count_reason']
    if rule == 'N_P10':
        return None, None, row['count_reason'] or 'P10_SUPPORT_UNBOUND'
    return row['N'], row['V'], row['count_reason'] or row['reason']


def _cell(query, contributions, expected, *, boundary=lambda: None):
    metric = query['endpoint']['metric']
    ratio = metric in ('MASK_FRACTION', 'DENSITY')
    values, denominators, available_n, available_d, reasons, used = [], [], [], [], set(), []
    for row in contributions:
        boundary()
        n, d, reason = _components(row, metric, query['scenario']['count_rule'])
        if n is not None:
            available_n.append(n)
        if d is not None:
            available_d.append(d)
        if n is None or ratio and d is None:
            reasons.add(reason or 'LEGACY_NOT_COMPUTED')
            continue
        if ratio:
            denominators.append(d)
        values.append(n)
        used.append(row['id'])
    if expected == 0:
        reasons.add('NO_ELIGIBLE_FIELDS')
    numerator = math.fsum(values) if values else None
    denominator = math.fsum(denominators) if denominators else None
    if ratio and not used:
        numerator = math.fsum(available_n) if available_n else None
        denominator = math.fsum(available_d) if available_d else None
    if ratio and denominator == 0:
        reasons.add('EMPTY_SUPPORT')
    value = (numerator * (1e9 if metric == 'DENSITY' else 1) / denominator
             if ratio and used and denominator else None if ratio else numerator)
    if value is None:
        state = 'UNDEFINED' if denominator == 0 else 'MISSING'
    elif len(used) < expected:
        state = 'PARTIAL'
        reasons.add('PARTIAL_FIELDS')
    elif all(row['V'] == 0 for row in contributions):
        state = 'VALID_EMPTY'
    elif query['scenario']['depth'] != 'OBSERVED_CORE':
        state = 'EXTRAPOLATED'
    else:
        state = 'VALID_ZERO' if value == 0 else 'OBSERVED'
    return dict(value=value, numerator=numerator, denominator=denominator, unit=query['endpoint']['unit'],
        coverage=dict(expected=expected, eligible=len(used), numeric=len(used) if value is not None else 0,
                      numerator_known=len(available_n), denominator_known=len(available_d) if ratio else None),
        state=state, reason='; '.join(sorted(reasons)) or None, source_ids=used,
        applicability='SUPPORTED' if used else 'UNAVAILABLE',
        comparability='NOT_ASSESSED', freshness='FROZEN_SOURCE',
        revisions=dict(binding=query['binding']['id'], scenario=query['scenario']['id'],
                       endpoint=query['endpoint']['id'], operator=query['applied_operator']))


def _result_rows(query, contributions, cancel):
    field_rows = []
    for row in contributions:
        check_cancel(cancel)
        field_rows.append(sealed(dict(schema=FIELD, level='FIELD', scene_id=row['scene_id'],
            contribution_id=row['id'], query_id=row['query_id'], **_cell(query, [row], 1))))
    if query['aggregation_unit'] == 'FIELD':
        return field_rows, field_rows
    animal = sealed(dict(schema=ANIMAL, level='BIOLOGICAL_N', scene_id=None,
        biological_unit_id=query['binding']['biological_unit_id'], query_id=query['id'],
        **_cell(query, contributions, len(contributions), boundary=lambda: check_cancel(cancel))))
    return [animal], field_rows


def evaluate(source, query, *, cancel=None):
    verify_sealed(query, REQUEST)
    s = query['scenario']
    check_cancel(cancel)
    rebuilt = request(source, target=query['target'], metric=query['endpoint']['metric'],
        group=s['analysis_group'], cohort=s['cohort'], scene=query['scene_id'], support=query['support_type'],
        object_profile=s['object_profile'], donor_profile=s['donor_profile'] or 'ALL_IDS',
        count_rule=s['count_rule'], depth=s['depth'], family=s['acquisition_family'])
    require(rebuilt == query, 'MEASUREMENT_REQUEST_STALE', 'Запрос закреплён за другой редакцией входа.')
    fields = _scope(source, s['cohort'], query['scene_id'])
    contributions = []
    for scene in fields:
        check_cancel(cancel)
        row = _contribution(source, query, scene)
        if row is not None:
            contributions.append(row)
    rows, field_rows = _result_rows(query, contributions, cancel)
    check_cancel(cancel)
    return sealed(dict(schema=RESULT, query=query, rows=rows, field_rows=field_rows, contributions=contributions))


def open_result(path, *, cancel=None):
    check_cancel(cancel)
    value = verify_sealed(read(path), RESULT)
    query = verify_sealed(value['query'], REQUEST)
    for key, schema in (('binding', BINDING), ('scenario', SCENARIO), ('endpoint', 'compass.experiment-endpoint/2')):
        verify_sealed(query[key], schema)
    require(query['target'] in TARGETS and query['endpoint']['metric'] in METRICS
            and query['endpoint'] == endpoint(query['endpoint']['metric'])
            and query['aggregation_unit'] in ('FIELD', 'BIOLOGICAL_N'),
            'MEASUREMENT_RESULT_BINDING', 'Недопустимый запрос в сохранённом результате.')
    series = _series(query)
    scenes = []
    for row in value['contributions']:
        check_cancel(cancel)
        verify_sealed(row, CONTRIBUTION)
        require(row['query_id'] == series and row['physical_support_id'] == query['support_id'],
                'MEASUREMENT_RESULT_BINDING', 'Чужая строка в результате.')
        scenes.append(row['scene_id'])
        for ref in row['sources'].values():
            require(is_sha(ref['file_sha256']) and is_sha(ref['row_sha256'])
                    and type(ref['line']) is int and ref['line'] > 0,
                    'MEASUREMENT_RESULT_SOURCE', 'Строка результата без проверяемого адреса таблицы.')
    require(scenes == sorted(set(scenes)) and (query['aggregation_unit'] != 'FIELD'
            or scenes == [query['scene_id']] or not scenes),
            'MEASUREMENT_RESULT_FIELDS', 'Состав полей сохранённого результата изменился.')
    rows, fields = _result_rows(query, value['contributions'], cancel)
    require(rows == value['rows'] and fields == value['field_rows'],
            'MEASUREMENT_RESULT_CELLS', 'Числа не воспроизводятся из сохранённых вкладов.')
    return value


def export(value, path, *, cancel=None):
    """Publish one complete file, or detect a conflict with a prior revision."""
    path = Path(path)
    check_cancel(cancel)
    if path.suffix.lower() == '.json':
        data = canonical(value) + b'\n'
    else:
        require(path.suffix.lower() == '.csv', 'MEASUREMENT_FORMAT', 'Выберите JSON или CSV.')
        out = StringIO(newline='')
        columns = ('id', 'query_id', 'request_id', 'contribution_id', 'level', 'scene_id',
            'value', 'numerator', 'denominator', 'unit', 'state', 'reason', 'coverage',
            'applicability', 'comparability', 'freshness', 'source_ids', 'revisions', 'binding', 'scenario', 'metric',
            'applied_operator', 'support_type', 'support_id', 'target', 'donor_target', 'donor_reference', 'sources')
        writer = csv.DictWriter(out, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        q = value['query']
        references = {k: q[k] for k in (
            'applied_operator', 'support_type', 'support_id', 'target', 'donor_target', 'donor_reference')}
        references.update(binding=q['binding'], scenario=q['scenario'], metric=q['endpoint']['metric'], request_id=q['id'])
        addressed = {v['id']: v['sources'] for v in value['contributions']}
        for row in (value['rows'] + value['field_rows'] if q['aggregation_unit'] == 'BIOLOGICAL_N' else value['rows']):
            check_cancel(cancel)
            v = dict(row, **references, sources=addressed.get(row.get('contribution_id')))
            writer.writerow({k: canonical(s).decode() if isinstance(s, (list, dict)) else s for k, s in v.items()})
        data = out.getvalue().encode('utf-8-sig')
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.measurement-', dir=path.parent) as staging:
        staged = Path(staging) / 'content'
        atomic_bytes(staged, data)
        check_cancel(cancel)
        try:
            os.link(staged, path)
        except FileExistsError:
            require(not path.is_symlink() and path.is_file() and path.stat().st_size == len(data)
                    and path.read_bytes() == data, 'MEASUREMENT_EXPORT_CONFLICT',
                    'В этом файле сохранена другая редакция. Выберите новое имя.')
        else:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
