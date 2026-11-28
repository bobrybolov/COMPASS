"""Observed P10 density from registered manual CHECK masks."""

from collections import Counter
from itertools import combinations
from math import fsum, isclose, prod
from os import link
from pathlib import Path
from sqlite3 import Error as SQLiteError
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

import numpy as np

from . import experiment_comparison as comparison
from . import experiment_manager as manager
from . import experiment_p10 as p10
from . import learning_collections as collections, learning_data
from .analysis_input_passport import is_sha
from .analysis_field_geometry import Channel, addressed_row, measure_prepared, prepare
from .core import TARGETS, RouteError, atomic_json
from .learning_af488 import reference_binding
from .learning_catalog_contracts import read_evidence
from .prepared import ordered_z
from .analysis_contracts import identity, read, sealed, verify_sealed
from .remote_contracts import RemoteError, relative, require
from .experiment_measurement_registry import MANUAL_DENSITY_FORMULA, MANUAL_DENSITY_UNIT, MANUAL_DENSITY_VERSION
from .xy_volume_acceptance import sync


LEGACY = 'compass.experiment-check-density/1'
SCHEMA = 'compass.experiment-check-density/2'
MAX_BYTES = 8 * 1024**2
PROJECT_INPUTS = ('sample', 'scene', 'window', 'prepared', 'annotation_task')
INPUT_ERRORS = (RouteError, RemoteError, OSError, ValueError, KeyError, TypeError, EOFError, SQLiteError, BadZipFile)
DEFINITION = dict(metric='DENSITY', version=MANUAL_DENSITY_VERSION, unit=MANUAL_DENSITY_UNIT,
                  formula=MANUAL_DENSITY_FORMULA, support='INNER_P10', count_rule='N_P10',
                  filter='ALL_IDS', depth='OBSERVED_CORE', value_origin='OBSERVED')


def _file_stamp(path):
    require(not path.is_symlink(), 'EXPERIMENT_OBJECT_CHANGED', 'Ссылка вместо привязанного файла.')
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class FieldCache:
    """Session-local reuse of verified field measurements, scoped by inputs."""

    def __init__(self):
        self.rows = {}

    def resolve(self, address, pin, measure):
        if entry := self.rows.get(address):
            previous, result, paths, stamps = entry
            if previous == pin and tuple(map(_file_stamp, paths)) == stamps:
                return result
        result, paths, stamps = measure()
        if len(self.rows) >= 2048:
            self.rows.pop(next(iter(self.rows)))
        self.rows[address] = pin, result, paths, stamps
        return result


def _acquired_grid(geometry):
    """Analysis grid for the manual reference, including rectangular physical pixels."""
    shape, spacing = (geometry[k] for k in ('shape_zyx','spacing_zyx_um'))
    source_z = ordered_z(geometry['source_z'], 'CHECK_DENSITY_GEOMETRY')
    require(len(shape)==3 and all(type(size) is int and size>0 for size in shape)
            and shape[0]==len(source_z) and len(spacing)==3
            and all(comparison.finite(step) and step>0 for step in spacing),
            'CHECK_DENSITY_GEOMETRY', 'Нужны приобретённые Z, положительный шаг и форма ручной GT.')
    return dict(axes='ZYX', context_source_z=source_z, core_source_z=source_z,
                shape_yx=shape[1:], spacing_zyx_um=spacing, origin_xyz_um=[0.,0.,0.],
                coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF')


def measure_reference(labels, support, geometry, native_spacing, guard, target):
    """Use the same acquired CORE and physical P10 rule as the model CHECK."""
    require(target in TARGETS and labels.dtype == np.uint32 and labels.ndim == 3
            and min(labels.shape) > 0 and tuple(geometry['shape_zyx']) == labels.shape
            and support.shape == labels.shape and np.all(support == 1),
            'CHECK_DENSITY_GEOMETRY', 'Нужны полные объёмные ID и размеченный фон на всей сетке CHECK.')
    g = _acquired_grid(geometry)
    channel = Channel(
        dict(project_id='CHECK_GT', scene_id='CHECK_GT', target=target, unit_key='CHECK_GT', grid=g,
             native=dict(registration='VERIFIED_SAME_SOURCE_SCENE_AXES', spacing_zyx_um=native_spacing,
                         coordinate_error_xyz_um=[0., 0., 0.])),
        support.astype(bool), labels,
    )
    field = measure_prepared(
        prepare({target: channel}, guard),
        binding=dict(role='CHECK', geometry='ACQUIRED_RECTILINEAR_VOXEL_INTERSECTION/1',
                     scene_id='CHECK_GT', snapshot_id='CHECK_GT'),
        target_profile='ALL_IDS', donor_profile='ALL_IDS',
    )
    row = addressed_row(field, target)
    inner = row['values']['INNER']
    volume = inner['V_P10_um3']
    require(inner['N_P10'] is not None and volume is not None and volume > 0, 'CHECK_DENSITY_SUPPORT',
            'В этой сцене нет положительного наблюдаемого объёма рамки P10.')
    return dict(N_P10=inner['N_P10'], V_P10_um3=volume, IDs=inner['p10_ids'], frame=row['guard']['frame'])


def _records(project):
    snapshot, _ = manager.project_snapshot(project['directory'], record_kinds=PROJECT_INPUTS)
    require(snapshot['project_id'] == project['project_id'], 'CHECK_DENSITY_PROJECT',
            'По этому пути находится другой проект. Обновите привязку эксперимента.')
    return snapshot['source_revision'], {(r['kind'], r['id']): r['value'] for r in snapshot['records']}


def _roster(project, records, sources):
    sample = records.get(('sample', 'current'))
    if sample is None and project['environment'] == 'SYNTHETIC':
        missing = (f'EXPECTED_CHECK_{i}' for i in range(1, 5))
        return sorted(sources) + [s for s in missing if s not in sources][:max(0, 4-len(sources))]
    if not sample or not sample.get('frozen') or sample.get('stale'):
        return []
    return sorted(m['scene_key'] for m in sample.get('selected', ())
                  if m['role'].removeprefix('DEMO_').split('_', 1)[0] == 'CHECK')


def _field_grid(source, records, scene_id, *, volume=True):
    g = source['geometry']
    native = g['spacing_zyx_um']
    address = dict(source_sha256=(source.get('acquisition') or {}).get('source_sha256'),
                   selectors=(source.get('acquisition') or {}).get('selectors'),
                   native_spacing_zyx_um=native, prepared_sha256=None)
    if source['environment'] == 'REAL':
        scene, _, prepared = reference_binding(records, scene_id, source, volume=volume)
        manifest = prepared['manifest']
        xy = manifest['geometry']
        require(g['spacing_zyx_um'] == [manifest['spacing_z_um'], *xy['target_spacing_yx_um']]
                and g['shape_zyx'] == [len(g['source_z']), *xy['target_shape_yx']],
                'CHECK_DENSITY_GEOMETRY', 'Сетка GT отличается от зарегистрированной сетки CHECK.')
        address.update(source_sha256=scene['source_sha256'], selectors=scene.get('selectors'),
                       native_spacing_zyx_um=list(reversed(scene['spacing_xyz_um'])),
                       prepared_sha256=identity(manifest))
    _acquired_grid(g)
    return address


def _draft(project, source, records):
    task = source['provenance'].get('annotation_task_id')
    if task and source.get('catalog_evidence') and ('annotation_task', task) in records:
        return learning_data.draft_state(project['directory'], task)
    return None


def _field(root, source, project, records, scene_id, guard, target, cache=None):
    grid = _field_grid(source, records, scene_id)
    draft = _draft(project, source, records)
    draft_sha = identity({k:draft.get(k) for k in ('labels','support','review','lineage_hash')}) if draft else None
    inputs = sealed(dict(schema='compass.check-density-field-input/1', scene_id=scene_id,
        project_id=project['project_id'], biological_unit_id=project['biological_unit_id'],
        environment=project['environment'], role='CHECK', target=target, geometry=source['geometry'],
        source_id=source['id'], data_sha256=source['data']['sha256'],
        GT_sha256=source['provenance'].get('GT_sha256'), draft_sha256=draft_sha,
        W_sha256=source['provenance'].get('W_sha256'),
        registered_preparation_sha256=source['provenance'].get('preparation_sha256'),
        authority_sha256=(source.get('catalog_evidence') or {}).get('sha256'), p10_id=guard['id'], **grid))

    def measure():
        # Record stamps around validation and computation. A retry must never
        # use a cached number after a bound file has been replaced or edited.
        paths = [root / relative(source['data']['file'])]
        if row := source.get('catalog_evidence'):
            evidence = root / relative(row['file'])
            paths.append(evidence)
            evidence_stamp = _file_stamp(evidence)
            paths.extend(root / relative(item['file']) for item in read(manager.checked(root,row))['files'])
            require(evidence_stamp == _file_stamp(evidence), 'CHECK_DENSITY_STALE',
                    'Свидетельство разметки изменилось во время чтения.')
        stamps = tuple(map(_file_stamp, paths))
        _, labels, support = _reference_arrays(root, source, draft=draft)
        measured = measure_reference(labels, support, source['geometry'],
                                     grid['native_spacing_zyx_um'], guard, target)
        require(stamps == tuple(map(_file_stamp, paths)), 'CHECK_DENSITY_STALE',
                'Сохранённая разметка изменилась во время расчёта.')
        return dict(measured, native_spacing_zyx_um=grid['native_spacing_zyx_um'],
                    source_sha256=grid['source_sha256'], authority_sha256=inputs['authority_sha256'],
                    inputs=inputs), tuple(paths), stamps

    # Legacy sources may depend on mutable files outside the registry. Their
    # existing freshness checks must run even when the registered copy matches.
    origin = source.get('origin')
    cacheable = not origin or isinstance(origin,dict) and origin.get('kind') == 'CATALOG_FROZEN_SOURCE_V1'
    if cache is not None and cacheable:
        return cache.resolve((str(root.resolve()),project['project_id'],target,scene_id), inputs['id'], measure)
    return measure()[0]


def _reference_arrays(root, source, *, draft=None, volume=True):
    if volume:
        learning_data.require_volume_reference(source)
    learning_data.fresh(source)
    proof = read_evidence(root, source)
    arrays = learning_data.arrays(root, source)
    if proof and draft is not None:
        _, labels, support = arrays
        _check_draft(draft, labels, support)
    return arrays


def _check_draft(state, labels, support):
    """A catalogue copy can still have a newer local draft."""
    from .annotation import decode_array

    require(np.array_equal(decode_array(state['labels']), labels)
            and np.array_equal(decode_array(state['support']), support)
            and decode_array(state['review']).all(),
            'LEARNING_DRAFT_CHANGED', 'Аннотация изменилась. Закрепите и подключите текущую GT CHECK.')


def _duplicate_regions(base, sources):
    """A confirmed repeat or second name for one field may not add support."""
    linked = {s['id']: collections._linked_sources(base, [s]) for s in sources}
    repeats = set()
    for left, right in combinations(sources, 2):
        if any(collections._same_region(base, s, right) for s in linked[left['id']]):
            repeats.update((left['id'], right['id']))
    return repeats


def _measure_animal(root, project, records, roster, sources, guard, guard_issue, repeats, target, boundary, cache):
    fields = []
    for scene_id in roster:
        boundary()
        source = sources.get(scene_id)
        scene = records.get(('scene', scene_id), {})
        row = dict(scene_id=scene_id, scene_label=scene.get('name') or scene_id, target=target, role='CHECK')
        if source is None:
            row.update(state='WAIT_GT', detail='Нет зарегистрированной GT CHECK.')
        else:
            row.update(source_id=source['id'], data_sha256=source['data']['sha256'],
                       GT_sha256=source['provenance'].get('GT_sha256'), geometry=source['geometry'])
            try:
                require(source['environment'] == project['environment']
                        and source['biological_unit_id'] == project['biological_unit_id'],
                        'CHECK_DENSITY_SCOPE', 'Разметка относится к другой среде или животному.')
                require(source['reference_ready'], 'WAIT_GT', 'Нет завершённой разметки CHECK.')
                require(source['id'] not in repeats, 'REPEAT_CHECK_REGION',
                        'Это поле повторяется в составе CHECK. Проверьте привязку съёмки.')
                if guard_issue:
                    raise guard_issue
                row.update(_field(root, source, project, records, scene_id, guard, target, cache), state='READY')
            except INPUT_ERRORS as error:
                row.update(state=getattr(error, 'code', 'CHECK_FILES_UNAVAILABLE'), detail=str(error))
        fields.append(row)
    return fields


def summarize(fields):
    """Keep the available subtotal visible while holding an incomplete animal."""
    valid = [r for r in fields if r['state'] == 'READY']
    n = sum(r['N_P10'] for r in valid) if valid else None
    volume = fsum(r['V_P10_um3'] for r in valid) if valid else None
    complete = bool(fields and len(valid) == len(fields))
    return dict(expected=len(fields), ready=len(valid), N_P10=n, V_P10_um3=volume,
                density_mm3=10**9 * n / volume if complete else None,
                state='READY' if complete else 'PARTIAL' if valid else 'UNAVAILABLE')


def _sources(base):
    sources = {}
    for source in manager.latest_sources(base):
        if source['role'] == 'CHECK':
            pid, scene_id = manager.scene_key(base, source['project_id'], source['scene_id'])
            sources.setdefault((pid, source['target']), {})[scene_id] = source
    return sources


def project_passport(project, member, design):
    factors = {f['factor_id']:f for f in design['factors']}
    labels = {}
    for k,value in member['values'].items():
        factor = factors.get(k,{})
        labels[factor.get('label',k)] = next((v['label'] for v in factor.get('levels',())
                                             if v['level_id']==value),value)
    return dict(condition=project.get('condition'),timepoint=project.get('timepoint'),
                values=member['values'],factors=labels)


def _subset(value):
    require(isinstance(value,dict) and set(value)=={'label','fields'} and
            isinstance(value['fields'],dict) and value['fields'] and all(
                isinstance(pid,str) and isinstance(ids,list) and ids and
                all(isinstance(sid,str) and sid for sid in ids) and len(set(ids))==len(ids)
                for pid,ids in value['fields'].items()),
            'CHECK_DENSITY_SUBSET', 'Укажите вопрос и объявленный набор полей каждого участника.')
    return dict(label=comparison.text(value['label']), fields={pid:sorted(ids) for pid,ids in value['fields'].items()})


def calculate(root, target, *, subset=None, cache=None, boundary=lambda: None, progress=lambda *_: None):
    """Read the current CHECK rosters without dispatching inference or writing to projects."""
    require(target in TARGETS, 'CHECK_DENSITY_TARGET', 'Выберите канал для сравнения CHECK.')
    root = Path(root)
    base, registry = comparison.inspection_context(root)
    revision = comparison.revisions(base, registry)
    projects = {pid: p for pid, p in base['projects'].items() if not p['archived']}
    members = comparison.members(base, registry)
    sources = _sources(base)
    if subset is not None:
        subset = _subset(subset)
        require(set(subset['fields']) <= set(projects), 'CHECK_DENSITY_SUBSET',
                'Состав вопроса отличается от текущего эксперимента.')
        projects = {p:projects[p] for p in subset['fields']}

    environments = {project['environment'] for project in projects.values()}
    guards, issues = {}, {}
    for env in environments:
        try:
            guards[env] = p10.active(root, base, registry, env)
        except INPUT_ERRORS as error:
            issues[env] = error
    results = []
    pins = {}
    for done, (pid, project) in enumerate(sorted(projects.items(), key=lambda p: (p[1]['title'], p[0])), 1):
        boundary()
        env = project['environment']
        guard = guards.get(env)
        scope, guard_issue = None, issues.get(env)
        if guard:
            try:
                scope = p10.scope_for(guard, root, base, registry, pid, env)
            except INPUT_ERRORS as error:
                guard_issue = error
        if not scope and not guard_issue:
            guard_issue = RouteError('WAIT_COMMON_P10', 'Нужна закреплённая общая рамка P10.')
        member = dict(project_id=pid, biological_unit_id=project['biological_unit_id'],
                      title=project['title'], environment=env,
                      p10_id=scope['reference_id'] if scope else None,
                      passport=project_passport(project,members[pid],registry['design']),
                      observation_id=members[pid]['observation_id'])
        retained = sources.get((pid,target), {})
        fields, issue = [], None
        try:
            snapshot_revision, records = _records(project)
            known = {sid:s for t in TARGETS for sid,s in sources.get((pid,t),{}).items()}
            roster = _roster(project, records, known)
            require(roster and len(roster) == len(set(roster)), 'WAIT_FROZEN_CHECK_ROSTER',
                    'Нужна актуальная выборка сцен CHECK.')
            repeats = _duplicate_regions(base, [retained[sid] for sid in roster if sid in retained])
            if subset:
                require(set(subset['fields'][pid]) <= set(roster), 'CHECK_DENSITY_SUBSET',
                        'Поле вопроса больше не входит в закреплённый CHECK.')
                roster = subset['fields'][pid]
        except INPUT_ERRORS as error:
            fields, issue = [], dict(code=getattr(error, 'code', 'CHECK_PROJECT_UNAVAILABLE'), detail=str(error))
            if subset:
                fields = [dict(scene_id=sid, scene_label=sid, target=target, role='CHECK',
                               state=issue['code'], detail=issue['detail']) for sid in subset['fields'][pid]]
        else:
            fields = _measure_animal(root, project, records, roster, retained, guard, guard_issue,
                                     repeats, target, boundary, cache)
            pins[pid] = snapshot_revision
        results.append(dict(member, **summarize(fields), fields=fields, issue=issue))
        progress(done, len(projects), project['title'])
    boundary()
    current, current_registry = comparison.inspection_context(root)
    require(comparison.revisions(current,current_registry) == revision,
            'CHECK_DENSITY_STALE', 'Эксперимент или эталон изменился. Обновите расчёт.')
    from .experiment_identity import project_revision
    for animal in results:
        boundary()
        pid = animal['project_id']
        if pid not in pins:
            continue
        try:
            same = project_revision(projects[pid]['directory']) == pins[pid]
        except INPUT_ERRORS:
            same = False
        if not same:
            fields = [{k:v for k,v in f.items() if k not in ('N_P10','V_P10_um3','IDs','frame','inputs')}
                      | dict(state='CHECK_DENSITY_STALE', detail='Проект изменился. Обновите расчёт.')
                      for f in animal['fields']]
            animal.update(**summarize(fields), fields=fields)
    design = registry['design']
    references = {g['id']:dict(role='TRAIN', method=g['automatic_method'], source_ids=g['source_ids'],
                               D95_xyz_um=g['D95_xyz_um'][target])
                  for g in guards.values() if g is not None}
    return dict(experiment_id=base['experiment_id'], revision=list(revision), target=target, animals=results,
                design_id=design['id'], definition=dict(DEFINITION), subset=subset, reference_inputs=references)


def contrast(animals, left, right):
    """Use an equal weight per animal, regardless of its number of CHECK fields."""
    by_project = {item['project_id']: item for item in animals}
    require(isinstance(left,(list,tuple)) and isinstance(right,(list,tuple))
            and len(by_project) == len(animals) and set(left).union(right) <= set(by_project),
            'CHECK_DENSITY_SELECTION', 'Состав групп не совпадает со снимком CHECK.')
    a, b = ([by_project[i] for i in group] for group in (left, right))
    result = dict(A=list(left), B=list(right), n_A=len(a), n_B=len(b),
                  density_A_mm3=None, density_B_mm3=None, difference_B_minus_A_mm3=None)
    selected = a + b
    if not a or not b:
        return dict(result, state='WAIT_TWO_GROUPS')
    if len(Counter(x['biological_unit_id'] for x in selected)) != len(selected):
        return dict(result, state='DUPLICATE_ANIMAL')
    refs = {x['p10_id'] for x in selected if x['p10_id'] is not None}
    if len({x['environment'] for x in selected}) != 1 or len(refs) > 1:
        return dict(result, state='INCOMPATIBLE_SUPPORT')
    if any(x['density_mm3'] is None or x['p10_id'] is None for x in selected):
        return dict(result, state='WAIT_CHECK')
    da = fsum(x['density_mm3'] for x in a) / len(a)
    db = fsum(x['density_mm3'] for x in b) / len(b)
    return dict(result, state='DESCRIPTIVE_CHECK_GT', density_A_mm3=da, density_B_mm3=db,
                difference_B_minus_A_mm3=db - da)


def source_for_view(root, animal, field, target):
    """Resolve the live row to the same CHECK bytes advertised by the table."""
    base, registry = comparison.inspection_context(root)
    source = base['sources'].get(field.get('source_id'))
    project = base['projects'].get(animal['project_id'])
    require(project and not project['archived'] and source
            and source['id'] in {s['id'] for s in manager.latest_sources(base)}
            and source['role']=='CHECK' and source['target']==target
            and source['data']['sha256']==field.get('data_sha256')
            and source['geometry']==field.get('geometry')
            and manager.scene_key(base,source['project_id'],source['scene_id'])==(project['project_id'],field['scene_id']),
            'CHECK_DENSITY_STALE', 'Готовая разметка поля изменилась или не подключена. Обновите расчёт.')
    _, records = _records(project)
    attached = {sid:s for (p,_), rows in _sources(base).items() if p==project['project_id'] for sid,s in rows.items()}
    require(field['scene_id'] in _roster(project,records,attached),
            'WAIT_FROZEN_CHECK_ROSTER', 'Стек больше не входит в текущий состав CHECK.')
    current_grid = _field_grid(source,records,field['scene_id'])
    if field.get('inputs'):
        guard = p10.scoped(root,base,registry,project['project_id'],project['environment'])
        require(guard and guard[0]['id']==animal['p10_id'], 'CHECK_DENSITY_STALE',
                'Общая рамка P10 изменилась. Обновите расчёт.')
        require(all(field['inputs'][k]==v for k,v in current_grid.items()), 'CHECK_DENSITY_STALE',
                'Изменились исходная съёмка, подготовка или физические координаты поля.')
    arrays = _reference_arrays(root, source, draft=_draft(project, source, records))
    return source, arrays


def publication(value, selection):
    doc = sealed(dict(schema=SCHEMA, source='MANUAL_CHECK_GT', scope='OBSERVED_CORE_INNER_P10',
                      scientific_qualification=False, **value, contrast=selection))
    return validate_publication(doc)


def _validate_origins(value, target):
    require(value['definition']==DEFINITION and is_sha(value['design_id']) and isinstance(value['reference_inputs'],dict),
            'CHECK_DENSITY_ARCHIVE', 'Неизвестное определение, дизайн или эталон измерения.')
    subset = value['subset']
    if subset is not None:
        require(_subset(subset)==subset and subset['fields']=={
            a['project_id']:[f['scene_id'] for f in a['fields']] for a in value['animals']},
            'CHECK_DENSITY_ARCHIVE', 'Состав отдельного вопроса отличается от сохранённых полей.')
    for animal in value['animals']:
        ref = animal['p10_id']
        require(isinstance(animal['passport'],dict) and animal['observation_id']
                and (ref is None or value['reference_inputs'][ref]['role']=='TRAIN'),
                'CHECK_DENSITY_ARCHIVE', 'Не подтверждён паспорт участника или происхождение P10.')
        for field in animal['fields']:
            if field['state'] != 'READY':
                continue
            inputs = verify_sealed(field['inputs'],'compass.check-density-field-input/1')
            basis = value['reference_inputs'][ref]
            margin = field['frame']['margin_xyz_um']
            epsilon = field['frame']['epsilon_xyz_um']
            d95 = basis['D95_xyz_um']
            require(inputs['p10_id']==ref and len(d95)==3 and all(
                comparison.finite(d) and d>0 and isclose(m,e+d/2,rel_tol=1e-12,abs_tol=1e-8)
                for m,e,d in zip(margin,epsilon,d95))
                and all(inputs[k]==animal[k] for k in ('project_id','biological_unit_id','environment'))
                and target==inputs['target'] and inputs['role']=='CHECK'
                and all(inputs[k]==field.get(k) for k in ('scene_id','geometry','source_id','data_sha256',
                        'GT_sha256','source_sha256','authority_sha256','native_spacing_zyx_um'))
                and all(inputs[k] is None or is_sha(inputs[k]) for k in (
                    'draft_sha256','prepared_sha256','W_sha256','registered_preparation_sha256')),
                'CHECK_DENSITY_ARCHIVE', 'Исходное поле или границы не совпали с закреплёнными входами.')


def _frame_volume(field):
    frame, geometry = field['frame'], field['geometry']
    shape, z, pitch = (geometry[k] for k in ('shape_zyx', 'source_z', 'spacing_zyx_um'))
    _acquired_grid(geometry)
    lo, hi, epsilon, margin = (frame[k] for k in ('lower_xyz_um','upper_xyz_um',
                                                 'epsilon_xyz_um','margin_xyz_um'))
    finite = comparison.finite
    require(all(len(v)==3 and all(finite(x) for x in v) for v in (lo,hi,epsilon,margin))
            and frame['empty'] is False and all(b>a for a,b in zip(lo,hi)),
            'CHECK_DENSITY_ARCHIVE', 'Недействительная физическая рамка P10.')
    edge = (0., 0., z[0]*pitch[0])
    widths = [d*p for d,p in zip(reversed(shape),reversed(pitch))]
    require(all(isclose(a,e+m,rel_tol=1e-12,abs_tol=1e-8)
                and isclose(b,e+w-m,rel_tol=1e-12,abs_tol=1e-8)
                and m>=s>0 for a,b,e,w,m,s in zip(lo,hi,edge,widths,margin,epsilon)),
            'CHECK_DENSITY_ARCHIVE', 'Границы рамки расходятся с приобретённой сеткой CHECK.')
    native = field.get('native_spacing_zyx_um')
    if native is not None:
        require(len(native)==3 and all(finite(n) and n>0 for n in native)
                and all(isclose(e,max(p,n)/2,rel_tol=1e-12,abs_tol=1e-8)
                        for e,p,n in zip(epsilon,reversed(pitch),reversed(native))),
                'CHECK_DENSITY_ARCHIVE', 'Допуск рамки расходится с нативным шагом.')
    volume = prod(b-a for a,b in zip(lo,hi))
    require(finite(frame['volume_um3']) and isclose(volume,frame['volume_um3'],rel_tol=1e-12,abs_tol=1e-7),
            'CHECK_DENSITY_ARCHIVE', 'Закреплённый объём расходится с границами рамки.')
    return volume


def _validate_fields(animal, target):
    require(isinstance(animal['fields'], list) and animal['environment'] in ('REAL','SYNTHETIC')
            and (animal['p10_id'] is None or is_sha(animal['p10_id']))
            and all(isinstance(animal[k],str) and animal[k] for k in ('project_id','biological_unit_id','title')),
            'CHECK_DENSITY_ARCHIVE', 'Неверная идентичность животного или рамки P10.')
    issue = animal.get('issue')
    require(issue is None or isinstance(issue,dict) and isinstance(issue.get('detail'),str),
            'CHECK_DENSITY_ARCHIVE', 'Нет читаемой причины недоступности проекта.')
    scenes = set()
    for field in animal['fields']:
        sid = field['scene_id']
        require(isinstance(sid,str) and sid and sid not in scenes and isinstance(field['scene_label'],str)
                and field.get('target',target)==target and field.get('role','CHECK')=='CHECK'
                and isinstance(field['state'],str) and field['state']
                and isinstance(field.get('detail',''),str)
                and all(field.get(k) is None or is_sha(field[k])
                        for k in ('source_id','source_sha256','data_sha256','GT_sha256','authority_sha256')),
                'CHECK_DENSITY_ARCHIVE', 'Повтор поля или чужой канал, роль либо SHA источника.')
        scenes.add(sid)
        if field['state']=='READY':
            ids, volume = field['IDs'], field['V_P10_um3']
            require(animal['p10_id'] and type(field['N_P10']) is int and isinstance(ids,list)
                    and all(type(i) is int and 0<i<=2**32-1 for i in ids)
                    and len(set(ids))==len(ids)==field['N_P10']
                    and comparison.finite(volume) and volume>0
                    and isclose(volume,_frame_volume(field),rel_tol=1e-12,abs_tol=1e-7),
                    'CHECK_DENSITY_ARCHIVE', 'Неверный числитель или объём P10.')
        else:
            require(all(field.get(k) is None for k in ('N_P10','V_P10_um3','IDs','frame')),
                    'CHECK_DENSITY_ARCHIVE', 'Недоступному полю присвоен численный результат.')
            geometry = field.get('geometry')
            if 'geometry' in field:
                require(isinstance(geometry,dict), 'CHECK_DENSITY_ARCHIVE', 'Повреждено описание сетки CHECK.')
                if geometry:
                    _acquired_grid(geometry)
    require(all(animal.get(k)==v and type(animal.get(k)) is type(v) for k,v in summarize(animal['fields']).items()),
            'CHECK_DENSITY_ARCHIVE', 'Итог животного отличается от его полей CHECK.')


def validate_publication(doc):
    try:
        require(isinstance(doc,dict), 'CHECK_DENSITY_ARCHIVE', 'Неверный формат расчёта CHECK.')
        schema = doc.get('schema')
        require(schema in (LEGACY,SCHEMA), 'CHECK_DENSITY_ARCHIVE', 'Неизвестная версия расчёта CHECK.')
        value = verify_sealed(doc, schema)
        target = value['target']
        require(target in TARGETS and isinstance(value['experiment_id'],str) and value['experiment_id']
                and value['source']=='MANUAL_CHECK_GT' and value['scope']=='OBSERVED_CORE_INNER_P10'
                and value['scientific_qualification'] is False and isinstance(value['animals'],list),
                'CHECK_DENSITY_ARCHIVE', 'Неверный канал или область расчёта CHECK.')
        for animal in value['animals']:
            _validate_fields(animal,target)
        if schema==SCHEMA:
            _validate_origins(value,target)
        effect = value['contrast']
        require(identity(effect)==identity(contrast(value['animals'],effect['A'],effect['B'])),
                'CHECK_DENSITY_ARCHIVE', 'Итог групп отличается от сохранённых вкладов животных.')
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise RouteError('CHECK_DENSITY_ARCHIVE', 'Неполный или повреждённый расчёт CHECK.') from error
    return value


def save_publication(path, doc):
    """Publish an immutable JSON and accept a repeated identical save."""
    validate_publication(doc)
    path = Path(path)
    with TemporaryDirectory(prefix='.check-density-', dir=path.parent) as tmp:
        candidate = Path(tmp)/'snapshot.json'
        atomic_json(candidate, doc)
        require(candidate.stat().st_size<=MAX_BYTES, 'CHECK_DENSITY_ARCHIVE',
                'Сохранённый расчёт превышает размер формата.')
        try:
            link(candidate,path)
        except FileExistsError:
            require(not path.is_symlink() and path.is_file() and path.stat().st_size<=MAX_BYTES and read(path)==doc,
                    'CHECK_DENSITY_EXISTS', 'По этому адресу сохранён другой снимок. Выберите новое имя.')
        sync(path.parent)
    return path


def read_publications(path):
    path = Path(path)
    require(path.is_file() and path.stat().st_size <= MAX_BYTES, 'CHECK_DENSITY_ARCHIVE',
            'Выберите доступный JSON-расчёт CHECK.')
    value = read(path)
    require(isinstance(value, dict), 'CHECK_DENSITY_ARCHIVE', 'Неверный формат расчёта CHECK.')
    docs = value.get('reports', [value])
    require(isinstance(docs, list) and 0 < len(docs) <= len(TARGETS),
            'CHECK_DENSITY_ARCHIVE', 'Архив должен содержать расчёты плотности по CHECK.')
    output = {}
    for doc in docs:
        doc = validate_publication(doc)
        target = doc['target']
        require(target not in output, 'CHECK_DENSITY_ARCHIVE', 'В архиве повторяется канал.')
        output[target] = doc
    require(len({d['experiment_id'] for d in output.values()}) == 1,
            'CHECK_DENSITY_ARCHIVE', 'В архиве смешаны разные эксперименты.')
    return output
