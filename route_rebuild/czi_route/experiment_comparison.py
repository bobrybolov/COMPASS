"""Versioned comparison registry over the existing experiment manager."""
from __future__ import annotations

from copy import deepcopy
import csv
import math
from pathlib import Path
import re

from . import experiment_manager as M
from .analysis_contracts import file_hash, read, require, sealed, verify_sealed
from .xy_volume_acceptance import durable_json, sync

REGISTRY = 'compass.experiment-comparison-registry/1'
DESIGN = 'compass.experiment-design/1'
MEMBERSHIP = 'compass.experiment-membership/1'
PLAN = 'compass.experiment-comparison-plan/1'
SNAPSHOT = 'compass.experiment-comparison-snapshot/1'
PLAN_V2 = 'compass.experiment-comparison-plan/2'
SNAPSHOT_V2 = 'compass.experiment-comparison-snapshot/2'
KINDS = ('categorical', 'ordered_categorical', 'continuous')
ROLES = ('FACTOR', 'COVARIATE', 'BLOCK', 'BATCH', 'REPEAT')
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')


def identifier(value):
    require(isinstance(value, str) and ID.fullmatch(value), 'COMPARISON_ID',
            'Нужен постоянный идентификатор из латинских букв, цифр, точки, дефиса или подчёркивания.')
    return value


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def text(value, *, maximum=240):
    require(isinstance(value, str) and 0 < len(value.strip()) <= maximum, 'COMPARISON_LABEL',
            'Нужна непустая подпись или причина.')
    return value.strip()


def design(factors=(), cells=()):
    require(len(factors) <= 32 and len(cells) <= 2000, 'COMPARISON_DESIGN_BUDGET', 'Слишком большой паспорт дизайна.')
    facts = {}
    for f in factors:
        id_ = identifier(f['factor_id'])
        require(id_ not in facts and f['kind'] in KINDS and f['role'] in ROLES,
                'COMPARISON_FACTOR', 'Повтор или неизвестный тип фактора.')
        item = dict(factor_id=id_, label=text(f['label']), kind=f['kind'], role=f['role'],
                    unit=text(f['unit']) if f.get('unit') else None,
                    origin=text(f['origin']) if f.get('origin') else None,
                    assignment=f.get('assignment', 'UNKNOWN'))
        require(item['assignment'] in ('UNKNOWN', 'ANIMAL', 'CAGE', 'WITHIN_UNIT', 'NOT_APPLICABLE'),
                'COMPARISON_FACTOR', 'Неизвестный уровень назначения.')
        if f['kind'] == 'continuous':
            bounds = f.get('bounds')
            require(bounds is None or len(bounds) == 2 and all(map(finite, bounds)) and bounds[0] < bounds[1],
                    'COMPARISON_FACTOR_RANGE', 'Нужен возрастающий диапазон численного фактора.')
            item.update(bounds=bounds)
        else:
            levels = [dict(level_id=identifier(v['level_id']), label=text(v['label']), numeric=v.get('numeric'))
                      for v in f.get('levels', ())]
            require(0 < len(levels) <= 128 and len({v['level_id'] for v in levels}) == len(levels)
                    and all(v['numeric'] is None or finite(v['numeric']) for v in levels),
                    'COMPARISON_LEVELS', 'Уровни должны иметь уникальные ID и конечные численные значения.')
            item.update(levels=levels)
        facts[id_] = item
    matrix = {}
    axes=None
    for cell in cells:
        values = assignments(facts, cell['values'], unknown=False)
        expected = cell.get('expected')
        require(type(expected) is int and 0 <= expected <= 10000 and values, 'COMPARISON_CELL',
                'Укажите факторы ячейки и ожидаемое число единиц.')
        require(axes is None or set(values)==axes, 'COMPARISON_CELL_AXES',
                'Во всех ячейках матрицы укажите один набор факторов.')
        axes=set(values)
        key = tuple(sorted(values.items()))
        require(key not in matrix, 'COMPARISON_CELL', 'Повтор ячейки дизайна.')
        matrix[key] = dict(values=values, expected=expected)
    return sealed(dict(schema=DESIGN, factors=list(facts.values()), cells=list(matrix.values())))


def assignments(factors, values, *, unknown=True):
    require(isinstance(values, dict) and set(values) <= set(factors), 'COMPARISON_ASSIGNMENT',
            'Назначение содержит неизвестный фактор.')
    for key, value in values.items():
        f = factors[key]
        if value is None and unknown:
            continue
        if f['kind'] == 'continuous':
            bounds = f.get('bounds')
            good = finite(value) and (bounds is None or bounds[0] <= value <= bounds[1])
        else:
            good = isinstance(value,str) and value in {v['level_id'] for v in f['levels']}
        require(good, 'COMPARISON_ASSIGNMENT', 'Значение фактора вне заданных уровней или диапазона.', factor=key)
    return dict(values)


def members(base, state):
    """New manager projects are visible immediately, with unknown assignments."""
    values = {}
    for pid, p in base['projects'].items():
        saved = state['membership']['projects'].get(pid)
        if saved:
            require(saved['biological_unit_id'] == p['biological_unit_id'], 'COMPARISON_MEMBERSHIP_CHANGED',
                    'У проекта изменилась биологическая идентичность.')
            values[pid] = dict(saved, archived=p['archived'])
        else:
            values[pid] = dict(project_id=pid, biological_unit_id=p['biological_unit_id'],
                               sample_id=pid, observation_id=pid, label=p['title'], values={},
                               experimental_unit_id=None, pair_id=None, repeat_subject_id=None,
                               environment=p['environment'], archived=p['archived'])
    return values


def root_path(root):
    root = Path(root).resolve()
    path = root/'comparison'
    require(not path.is_symlink(), 'COMPARISON_PATH', 'Каталог сравнений должен принадлежать эксперименту.')
    return path


def read_registry(root, base=None):
    base = M.read(root) if base is None else base
    from . import experiment_state as S
    if S.managed(root):return S.read(root,base.get('_composite_commit'))['comparison']
    path = root_path(root)
    head = path/'HEAD.json'
    require(not head.is_symlink(), 'COMPARISON_HEAD', 'Ссылка вместо редакции сравнений.')
    if not head.exists():
        return dict(schema=REGISTRY, experiment_id=base['experiment_id'], revision=0,
                    design=design(), membership=sealed(dict(schema=MEMBERSHIP, projects={})),
                    aliases={}, bindings={}, plans={}, snapshots={}, profiles={})
    h = read(head)
    ref = path/'revisions'/(identifier(h['id'])+'.json')
    require(not ref.is_symlink() and ref.resolve().is_relative_to(path) and file_hash(ref) == h['sha256'],
            'COMPARISON_HEAD', 'Изменена редакция сравнений.')
    state = verify_sealed(read(ref), REGISTRY)
    require(state['id'] == h['id'] and state['revision'] == h['revision']
            and state['experiment_id'] == base['experiment_id'], 'COMPARISON_HEAD', 'Реестр другого эксперимента.')
    verify_sealed(state['design'], DESIGN)
    verify_sealed(state['membership'], MEMBERSHIP)
    return state


def revisions(base, state):
    return base['revision'], state['revision']


def inspection_context(root):
    """A read-only index. A missing linked summary must not hide manual CHECK."""
    from . import experiment_state as S

    root = Path(root).expanduser().resolve()
    if not S.managed(root):
        base = M.read(root)
        return base,read_registry(root,base)
    bundle = S.read_components(root)
    base = S.manager_view(bundle)
    if (root/'PORTABLE.json').exists():
        from .experiment_portable import view
        base = view(root,base)
    return base,bundle['comparison']


def update(root, expected, action):
    """Use the same writer as manager/1. The comparison HEAD is the final write."""
    root = Path(root).resolve()
    from . import experiment_state as S
    if S.managed(root):return S.update_comparison(root,expected,action)
    with M.writer(root):
        base = M.read(root)
        state = read_registry(root, base)
        require(tuple(expected) == revisions(base, state), 'COMPARISON_STALE',
                'Состав эксперимента изменился. Обновите просмотр и повторите действие.')
        draft = deepcopy(state)
        action(base, draft)
        if draft == state:
            return state
        draft.update(revision=state['revision']+1, manager_revision=base['revision'])
        value = sealed(draft)
        path = root_path(root)
        history = path/'revisions'
        require(not history.is_symlink(),'COMPARISON_PATH','Ссылка вместо хранилища редакций.')
        history.mkdir(parents=True, exist_ok=True)
        sync(root)
        sync(path)
        ref = history/(value['id']+'.json')
        durable_json(ref, value)
        durable_json(path/'HEAD.json', dict(id=value['id'], revision=value['revision'], sha256=file_hash(ref)))
        return value


def read_strata(path):
    path=Path(path)
    require(path.stat().st_size<=16*1024**2, 'COMPARISON_STRATA', 'Карта страт слишком велика.')
    mapping={}
    with path.open(encoding='utf-8-sig',newline='') as stream:
        reader=csv.DictReader(stream)
        require(reader.fieldnames==['scene_id','stratum'], 'COMPARISON_STRATA', 'Нужны поля scene_id,stratum.')
        for row in reader:
            scene=text(row['scene_id'])
            require(scene not in mapping and len(mapping)<100000,
                    'COMPARISON_STRATA','Повтор сцены или превышение лимита карты.')
            mapping[scene]=text(row['stratum'])
    require(mapping, 'COMPARISON_STRATA', 'Пустая карта страт.')
    return mapping


def save_design(root, value, changes, *, expected):
    checked = design(value['factors'], value['cells'])
    factors = {f['factor_id']: f for f in checked['factors']}
    for patch in changes.values():
        if 'strata' in patch:
            require(patch.get('strata_evidence') and patch['strata']==read_strata(M.checked(root,patch['strata_evidence'])),
                    'COMPARISON_STRATA','Карта страт отличается от закреплённого файла.')
    def action(base, state):
        registered = members(base, state)
        require(set(changes) <= set(registered), 'COMPARISON_PROJECT', 'Проект отсутствует в реестре.')
        for pid, member in registered.items():
            patch = changes.get(pid, {})
            if 'label' in patch:
                member['label'] = text(patch['label'])
            member['values'] = assignments(factors, patch.get('values', member['values']))
            for key in ('experimental_unit_id', 'pair_id', 'repeat_subject_id'):
                if key in patch:
                    member[key] = text(patch[key]) if patch[key] else None
            if 'strata' in patch:
                member['strata'] = patch['strata']
                member['strata_evidence'] = patch.get('strata_evidence')
        absent=[c['values'] for c in checked['cells'] if c['expected']==0]
        require(not any(all(m['values'].get(k)==v for k,v in cell.items())
                    for m in registered.values() if not m['archived'] for cell in absent),
                'COMPARISON_CELL', 'Подключённый проект назначен структурно отсутствующей ячейке.')
        state['design'] = checked
        state['membership'] = sealed(dict(schema=MEMBERSHIP, projects=registered))
    return update(root, expected, action)


def cell_coverage(base, state):
    all_members = [v for v in members(base, state).values() if not v['archived']]
    result = []
    for cell in state['design']['cells']:
        selected = [m for m in all_members if all(m['values'].get(k) == v for k, v in cell['values'].items())]
        ready = [m for m in selected if state['bindings'].get(m['project_id'])]
        result.append(dict(**cell, registered=len(selected), bound=len(ready),
                           biological_n=len({m['biological_unit_id'] for m in selected if m['environment']=='REAL'}),
                           experimental_n=len({m['experimental_unit_id'] for m in selected})
                           if selected and all(m['experimental_unit_id'] for m in selected) else None,
                           state='STRUCTURAL_ABSENCE' if not cell['expected'] else
                           'BOUND' if ready else 'MEASUREMENT_PENDING' if selected else 'PLANNED_EMPTY'))
    return result


def store(root, folder, value):
    """Address immutable documents beneath the experiment."""
    require(not (Path(root)/'PORTABLE.json').exists(),'EXPERIMENT_READ_ONLY_REPLICA','Новые редакции не записываются в переносимый снимок.')
    path = root_path(root)/identifier(folder)
    require(not path.is_symlink(),'COMPARISON_PATH','Ссылка вместо хранилища результатов.')
    path.mkdir(parents=True, exist_ok=True)
    ref = path/(identifier(value['id'])+'.json')
    require(not ref.is_symlink(), 'COMPARISON_PATH', 'Ссылка вместо сохранённого результата.')
    if ref.exists():
        require(read(ref) == value, 'COMPARISON_CHANGED', 'Изменены байты закреплённого результата.')
    else:
        sync(path.parent)
        durable_json(ref, value)
    return dict(id=value['id'], file=str(ref.relative_to(root_path(root))), sha256=file_hash(ref))


def load(root, ref, schema):
    path = root_path(root)
    rel = Path(ref['file'])
    f = path/rel
    require(len(rel.parts) == 2 and not rel.is_absolute() and '..' not in rel.parts
            and not f.is_symlink() and f.resolve().is_relative_to(path)
            and file_hash(f) == ref['sha256'], 'COMPARISON_CHANGED', 'Изменился закреплённый результат.')
    value = verify_sealed(read(f), schema)
    require(value['id'] == ref['id'], 'COMPARISON_CHANGED', 'Подменена идентичность результата.')
    return value


def save_profile(root, profile, *, expected, label=None):
    from .experiment_comparison_metrics import normalization, verify_evidence
    value = normalization(profile)
    if value['schema']=='compass.experiment-normalization-profile/2':
        from .experiment_measurement import verify_evidence as verify_current
        verify_current(root,value)
    else:verify_evidence(root, value)
    def action(_, state):
        ref=store(root, 'profiles', value)
        state['profiles'][value['id']] = dict(ref,label=text(label) if label else value['mode'])
    return value, update(root, expected, action)


def load_plan(root,ref):
    value=load(root,ref,None)
    require(value['schema'] in (PLAN,PLAN_V2),'COMPARISON_VERSION','Неизвестная версия плана сравнения.')
    return value


def load_snapshot(root,ref):
    value=load(root,ref,None)
    if value['schema']==SNAPSHOT_V2:
        from .experiment_question import validate_manifest
        return validate_manifest(value)
    require(value['schema']==SNAPSHOT,'COMPARISON_VERSION','Неизвестная версия снимка сравнения.')
    return value


def freeze(root, request, *, expected):
    from .experiment_comparison_metrics import compare
    base = M.read(root)
    state = read_registry(root, base)
    require(revisions(base, state) == tuple(expected), 'COMPARISON_STALE', 'Обновите состав перед расчётом.')
    plan, snapshot = compare(root, base, state, request)
    def action(_, draft):
        draft['plans'][plan['id']] = store(root, 'plans', plan)
        draft['snapshots'][snapshot['id']] = store(root, 'snapshots', snapshot)
    update(root, expected, action)
    return snapshot
