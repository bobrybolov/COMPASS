"""Closed read-only Analysis snapshots. No CZI access or RAW remeasurement."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import numpy as np
import tifffile

from . import analysis as A
from .analysis_contracts import *
from .analysis_cohorts import read_cohort


def copy_exact(source, destination):
    source, destination = Path(source), Path(destination)
    expected = file_binding(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        temporary = destination.with_name(destination.name+'.partial')
        shutil.copyfile(source, temporary)
        require(file_hash(temporary) == expected['sha256'], 'SPATIAL_SOURCE_BUSY', 'Источник изменяется.')
        temporary.replace(destination)
    require(file_hash(destination) == expected['sha256'], 'SPATIAL_CACHE_CHANGED', 'Повреждён снимок.')
    return dict(file=str(destination.name), sha256=expected['sha256'], bytes=expected['bytes'])


def prepare_unit(source, unit, destination, boundary=lambda: None):
    destination = Path(destination)
    if (destination/'commit.json').is_file():
        proof = verify_commit(destination, kind='SPATIAL_INPUT')
        value = verify_sealed(read(destination/'input.json'), 'compass.analysis-spatial-input/1')
        require(proof['binding'] == dict(source_unit_id=identity(unit))
                and value['source_unit_id'] == identity(unit), 'SPATIAL_CACHE_CHANGED', 'Чужая единица.')
        return value
    destination.mkdir(parents=True, exist_ok=True)
    boundary()
    exact_support = unit.get('support') or unit.get('source_kind') in ('XY_RETURN', 'LEGACY_P10')
    if unit['state'] != 'READY' or not exact_support:
        state = unit['state'] if unit['state'] != 'READY' else 'UNSUPPORTED'
        reason = ('OBSERVATION_SUPPORT_NOT_PROVEN' if state != unit['state']
                  else unit.get('reason') or 'EXPECTED_NOT_RECEIVED')
        value = dict(state=state, reason=reason,
                     unit=unit, source_unit_id=identity(unit), objects=None, source_bindings=[])
        files = ['input.json']
    else:
        result, rows = A.read_unit(source, unit, objects=True)
        if unit.get('labels') and unit.get('support'):
            labels = tifffile.imread(check_binding(unit['labels']))
            support = tifffile.imread(check_binding(unit['support']))
            if labels.ndim == 2: labels = labels[None]
            if support.ndim == 2: support = support[None]
        else:
            from .analysis_sources import load_unit
            labels, support = load_unit(unit)
        from .analysis_spatial_geometry import Window
        g = unit['grid']
        require(g['core_source_z'] and set(g['core_source_z']) <= set(g['context_source_z'])
                and g['core_source_z'] == sorted(set(g['core_source_z'])),
                'SPATIAL_CORE_Z', 'Неизвестный acquired CORE.')
        Window.from_grid(support, g, dict(
            lower_xyz_um=[g['origin_xyz_um'][0], g['origin_xyz_um'][1], g['origin_xyz_um'][2]+g['context_source_z'][0]*g['spacing_zyx_um'][0]],
            upper_xyz_um=[g['origin_xyz_um'][0]+labels.shape[2]*g['spacing_zyx_um'][2],
                          g['origin_xyz_um'][1]+labels.shape[1]*g['spacing_zyx_um'][1],
                          g['origin_xyz_um'][2]+(g['context_source_z'][-1]+1)*g['spacing_zyx_um'][0]]))
        require(labels.dtype == np.uint32 and labels.shape == support.shape and not np.any(labels[support == 0]),
                'SPATIAL_MASK_SUPPORT', 'Нужны исходные uint32 IDs внутри наблюдаемой опоры.')
        core = np.isin(unit['grid']['context_source_z'], unit['grid']['core_source_z'])
        require(set(np.unique(labels[core]))-{0} == {r['id'] for r in rows}
                and all(r['source_unit_key'] == unit['key'] and r['scene_id'] == unit['scene_id']
                        and r['target'] == unit['target'] for r in rows),
                'SPATIAL_OBJECT_ID', 'Не совпали source IDs, маски и объектная таблица.')
        native = unit.get('native') or {}
        minimal = {k: unit.get(k) for k in ('key', 'project_id', 'scene_id', 'target', 'variant',
                   'source_file_id', 'grid', 'analysis_group', 'generation_id', 'route', 'method',
                   'model_sha256', 'profile_sha256', 'environment_kind', 'role')}
        minimal['acquisition_family'] = native.get('acquisition_family')
        minimal['registration'] = native.get('registration')
        minimal['native'] = {k: v for k, v in native.items() if k != 'acquisition'} or None
        files = ['input.json']
        arrays = {}
        for name, array in [('labels', labels), ('support', support)]:
            original = unit.get(name)
            if original:
                check_binding(original)
            # Always produce a bounded portable TIFF with the same values.
            path = destination/(name+'.ome.tif')
            tifffile.imwrite(path, array, metadata={'axes': 'ZYX'}, compression='deflate',
                             photometric='minisblack')
            arrays[name] = dict(file=path.name, sha256=file_hash(path), bytes=path.stat().st_size)
            files.append(path.name)
        objects = write_rows(destination, 'objects', rows)
        files.extend(s['file'] for s in objects['shards'])
        bindings = [file_binding(Path(source)/'units'/unit['key']/'commit.json'),
                    file_binding(Path(source)/'units'/unit['key']/'result.json')]
        bindings.extend(file_binding(Path(source)/'units'/unit['key']/s['file'])
                        for s in result['objects']['shards'])
        bindings.extend(unit[n] for n in ('labels', 'support') if unit.get(n))
        for binding in [unit.get('upstream'), *unit.get('source_files', [])]:
            if isinstance(binding, dict) and {'path', 'bytes', 'sha256'} <= set(binding) and Path(binding['path']).suffix.casefold() != '.czi':
                bindings.append(binding)
        value = dict(state='READY', reason=None, unit=minimal, source_unit_id=identity(unit),
                     arrays=arrays, objects=objects, domains=result['domains'], guard=result['guard'],
                     geometry=result['geometry'], source_bindings=bindings,
                     original_result_id=file_hash(Path(source)/'units'/unit['key']/'result.json'),
                     numerical_id=identity(dict(unit=identity(unit), result=file_hash(Path(source)/'units'/unit['key']/'result.json'))),
                     RAW_policy='SAVED_NUMBERS_ONLY_NO_RAW_READ', scientific_qualification=False)
    value = sealed(dict(schema='compass.analysis-spatial-input/1', **value))
    atomic_json(destination/'input.json', value)
    commit(destination, files, binding=dict(source_unit_id=identity(unit)), kind='SPATIAL_INPUT')
    return value


def load_input(root, key, *, arrays=True):
    folder = Path(root)/'inputs'/key
    proof = verify_commit(folder, kind='SPATIAL_INPUT')
    value = verify_sealed(read(folder/'input.json'), 'compass.analysis-spatial-input/1')
    require(proof['binding']['source_unit_id'] == value['source_unit_id'], 'SPATIAL_INPUT', 'Чужой commit.')
    if value['state'] != 'READY':
        return value, [], None, None
    rows = list(iter_rows(folder, value['objects']))
    if not arrays:
        return value, rows, None, None
    result = []
    for n in ('labels', 'support'):
        f = inside(folder, value['arrays'][n]['file'])
        a = tifffile.imread(f)
        if a.ndim == 2:
            a = a[None]
        result.append(a)
    return value, rows, *result


def cohort_for_source(source, cohort=None):
    p = A.plan(source)
    if cohort is None:
        candidates = [read(f) for f in sorted((Path(source)/'cohorts').glob('*.json'))]
        candidates = [c for c in candidates if c.get('kind') == 'ALL_EXPECTED']
        require(candidates, 'SPATIAL_ALL_COHORT', 'Нет исходной выборки ALL_EXPECTED.')
        cohort = sorted(candidates, key=lambda c: c['id'])[0]['id']
    cohort = read_cohort(source, cohort)
    if cohort.get('kind') != 'ALL_EXPECTED':
        require(cohort.get('owner_acceptance') is not False
                and not any(str(r.get('author', '')).startswith('AUTOMATED_OWN_VNC')
                            for r in cohort['scene_rows']), 'SPATIAL_COHORT_NOT_OWNER',
                'Инженерное демонстрационное исключение не является принятой QC-выборкой.')
    require(cohort['plan_id'] == p['id'], 'SPATIAL_COHORT', 'Выборка другого Analysis.')
    return cohort


def source_freshness(root, plan, boundary=lambda: None, *, strict=True):
    offline, changed, matched = [], [], 0
    bindings = [plan['source_analysis']['binding']]
    for key in plan['inputs']:
        folder = Path(root)/'inputs'/key
        verify_commit(folder, kind='SPATIAL_INPUT')
        value = verify_sealed(read(folder/'input.json'), 'compass.analysis-spatial-input/1')
        require(value['id'] == plan['inputs'][key], 'SPATIAL_INPUT_CHANGED', 'Кэш входа другого плана.')
        bindings.extend(value['source_bindings'])
    for key in plan.get('cross_inputs', {}):
        folder = Path(root)/'cross-inputs'/key
        verify_commit(folder, kind='SPATIAL_CROSS_INPUT')
        value = verify_sealed(read(folder/'manifest.json'))
        require(value['id'] == plan['cross_inputs'][key], 'SPATIAL_CROSS_CHANGED', 'Межканальный кэш другого плана.')
        bindings.extend(value['source_bindings'])
    seen = set()
    for b in bindings:
        boundary(); pair = (b['path'], b['sha256'])
        if pair in seen:
            continue
        seen.add(pair)
        if not Path(b['path']).exists():
            offline.append(b['path']); continue
        try:
            check_binding(b); matched += 1
        except (OSError, RouteError) as error:
            if strict: raise
            changed.append(dict(path=b['path'], expected_sha256=b['sha256'], reason=getattr(error, 'code', type(error).__name__)))
    return dict(state='STALE' if changed else 'VERIFIED_PORTABLE_CACHE_ORIGINALS_OFFLINE' if offline else 'MATCHED',
                matched=matched, changed=changed, offline=offline, original_absence_is_not_staleness=True,
                RAW_policy='COMMITTED_SAVED_MEASUREMENTS_NO_CZI_REREAD')
