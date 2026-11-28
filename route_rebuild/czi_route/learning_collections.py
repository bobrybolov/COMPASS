"""Versioned TRAIN/CHECK selections on top of the D03 evidence catalogue."""
from collections import defaultdict
from copy import deepcopy
from pathlib import Path

from . import experiment_comparison as C, experiment_manager as E
from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS, RouteError
from .learning_catalog_contracts import read_evidence
from .remote_contracts import RemoteError, digest, require

SCHEMA = 'compass.learning-collections/1'
DRAFT = 'compass.learning-collection-draft/1'
REVISION = 'compass.learning-collection/1'
OVERLAP = 'compass.learning-acquisition-overlap/1'
ROLES = ('TRAIN', 'CHECK')
ENVIRONMENTS = ('REAL', 'SYNTHETIC')


def index(value):
    return value.get('catalog', {}).get('collections',
        dict(schema=SCHEMA, series={}, revisions={}, overlaps={}))


def writable_index(value):
    catalog = value.setdefault('catalog', dict(schema='compass.experiment-catalog/1',
                                             imports={}, locators={}, model_evidence={}))
    return catalog.setdefault('collections', index(value))


def spec(name, role, environment, source_ids):
    name = name.strip()
    require(0 < len(name) <= 120 and role in ROLES and environment in ENVIRONMENTS,
            'LEARNING_COLLECTION_SCOPE', 'Задайте название, роль и тип данных набора.')
    require(len(source_ids) == len(set(source_ids)), 'LEARNING_COLLECTION_DUPLICATE', 'Выберите одну редакцию каждой записи.')
    return dict(name=name, role=role, environment=environment, source_ids=sorted(source_ids))


def series_id(specification):
    return digest({k: specification[k] for k in ('name', 'role', 'environment')})


def _source(value, sid, selection):
    source = value['sources'].get(sid)
    require(source and source['role'] == selection['role'] and source['environment'] == selection['environment'],
            'LEARNING_COLLECTION_SOURCE', 'Запись относится к другой роли или типу данных.', source_id=sid)
    return source


def _observation(value, source):
    project, scene = E.scene_key(value, source['project_id'], source['scene_id'])
    return dict(project_id=E.canonical(value, source['project_id']), observation_id=project,
                scene_id=scene, target=source['target'])


def _physical(source):
    address = source.get('acquisition') or {}
    if address.get('source_sha256') and address.get('selectors'):
        return dict(sha256=address['source_sha256'], selectors=deepcopy(address['selectors']))
    return None


def _same_region(value, left, right):
    if left['environment'] != right['environment']:
        return False
    if left['native_identity'] == right['native_identity'] or E.scene_key(
            value, left['project_id'], left['scene_id']) == E.scene_key(value, right['project_id'], right['scene_id']):
        return True
    a, b = _physical(left), _physical(right)
    # An incomplete selector cannot prove separation on that axis.
    return bool(a and b and a['sha256'] == b['sha256']
                and all(a['selectors'][k] == b['selectors'][k] for k in a['selectors'].keys() & b['selectors'].keys()))


def _linked_sources(value, sources):
    """Close over checked repeat/crop groups, including previous revisions."""
    pool = value['sources']
    known = {s['id']: s for s in sources}
    groups = list(index(value)['overlaps'].values())
    while groups:
        pending = []
        for group in groups:
            members = [pool[sid] for sid in group['source_ids']]
            if any(_same_region(value, m, s) for m in members for s in known.values()):
                known.update((m['id'], m) for m in members)
            else:
                pending.append(group)
        if len(pending) == len(groups):
            break
        groups = pending
    return list(known.values())


def physical_evidence(value, source_id):
    source = value['sources'][source_id]
    return sorted(s['id'] for s in _linked_sources(value, [source]) if s['id'] != source_id)


def register_overlap(root, source_ids, *, explanation, evidence, confirmed, expected_revision):
    """Record reviewed physical overlap for distinct acquisitions or derivatives."""
    v = E.read(root)
    ids = sorted(set(source_ids))
    require(len(ids) >= 2 and set(ids) <= v['sources'].keys() and confirmed is True and explanation.strip(),
            'LEARNING_OVERLAP_EVIDENCE', 'Подтвердите повторное наблюдение и укажите основание.')
    path = Path(evidence).expanduser()
    require(path.is_file() and path.stat().st_size > 0, 'LEARNING_OVERLAP_EVIDENCE',
            'Выберите файл с доказательством физического перекрытия.')
    rows = [v['sources'][sid] for sid in ids]
    require(len({(s['environment'], s['biological_unit_id']) for s in rows}) == 1,
            'LEARNING_OVERLAP_OWNER', 'Связь относится к одному биологическому образцу.')
    ref = E.capture(root, path)
    row = sealed(dict(schema=OVERLAP, experiment_id=v['experiment_id'], source_ids=ids,
                      explanation=explanation.strip(), evidence=ref))
    E.update(root, lambda current: writable_index(current)['overlaps'].setdefault(row['id'], row),
             expected_revision=expected_revision)
    return row


def _review_state(source):
    if source['environment'] == 'SYNTHETIC':
        return 'SYNTHETIC'
    if source['geometry'].get('reference_completion') == 'ALL_PLANES_REVIEWED':
        return 'ALL_PLANES_REVIEWED'
    if source.get('reference_ready'):
        return 'REGISTERED_GT'
    return 'WAIT_GT'


def _metadata_problems(v, source, records, *, current_sample=None):
    from .reference_windows import current_core

    problems = []
    if v['projects'][source['project_id']]['archived']:
        problems.append('PROJECT_ARCHIVED')
    if not source['reference_ready']:
        problems.append('WAIT_GT')
    if not records or source['environment'] == 'SYNTHETIC':
        return problems
    same_observation = E.scene_scope(v, source['project_id']) == E.canonical(v, source['project_id'])
    if not same_observation:
        return problems  # The canonical project's newer observation has a different acquisition.
    sid = E.scene_key(v, source['project_id'], source['scene_id'])[1]
    scene, window = records.get(('scene', sid)), records.get(('window', sid))
    if scene and window:
        try:
            core = current_core(scene, window)
        except (RemoteError, RouteError, ValueError) as error:
            problems.append(getattr(error, 'code', 'REFERENCE_Z_WINDOW_CHANGED'))
        else:
            if core != source['geometry']['source_z']:
                problems.append('REFERENCE_Z_WINDOW_CHANGED')
    if current_sample and (current_sample.get('stale') or not current_sample.get('frozen')):
        problems.append('WAIT_SAMPLE')
    if current_sample and current_sample.get('frozen') and not current_sample.get('stale'):
        assigned = {s['role'].split('_')[0] for s in current_sample.get('selected', []) if s['scene_key'] == sid}
        if source['role'] not in assigned:
            problems.append('REFERENCE_ROLE_CHANGED')
    task_id = source['provenance'].get('annotation_task_id')
    task = records.get(('annotation_task', task_id), {})
    gt = task.get('owner_snapshot', {}).get('snapshot', {}).get('sha256')
    if task.get('stale'):
        problems.append('REFERENCE_GT_CHANGED')
    if gt and source['provenance'].get('GT_sha256') not in (None, gt):
        problems.append('REFERENCE_GT_CHANGED')
    return problems


def _records(project):
    path = Path(project['directory'])
    if not (path / 'project.sqlite3').is_file():
        return {}
    snapshot, _ = E.project_snapshot(path)
    return {(r['kind'], r['id']): r['value'] for r in snapshot['records']}


def _inspect(root, v, source, records, member):
    from .learning_data import arrays, fresh, draft_state
    from .xy_volume_input import image_hash

    sample = records.get(('sample', 'current'))
    problems = _metadata_problems(v, source, records, current_sample=sample)
    require(not problems, 'LEARNING_COLLECTION_STALE', 'Подключите актуальную редакцию W/GT.', problems=problems)
    fresh(source)
    evidence = read_evidence(root, source)
    image, gt, support = arrays(root, source)
    observation = _observation(v, source)
    scene = records.get(('scene', observation['scene_id']), {}) if observation['observation_id'] == observation['project_id'] else {}
    provenance = source['provenance']
    task = records.get(('annotation_task', provenance.get('annotation_task_id')), {})
    completion = (evidence or {}).get('verified_facts', {}).get('reference_completion')
    signature = None
    if task.get('id') and provenance.get('GT_sha256'):
        state = draft_state(v['projects'][observation['project_id']]['directory'], task['id'])
        if state:
            from numpy import array_equal
            from .annotation import decode_array
            from .core import identity
            require(array_equal(decode_array(state['labels']), gt)
                    and array_equal(decode_array(state['support']), support)
                    and decode_array(state['review']).all(), 'LEARNING_DRAFT_CHANGED',
                    'В проекте сохранена другая разметка. Закрепите и добавьте текущую GT.', source_id=source['id'])
            signature = identity({k: state[k] for k in ('labels','support','review','lineage_hash')})
    address = source.get('acquisition') or {}
    return dict(source_id=source['id'], **observation, biological_unit_id=source['biological_unit_id'],
        role=source['role'], acquisition=deepcopy(address) or None, native_identity=source['native_identity'],
        acquired_z=address.get('source_z', scene.get('source_z', source['geometry']['source_z'] if source['environment']=='SYNTHETIC' else None)),
        reference_z=source['geometry']['source_z'], geometry=deepcopy(source['geometry']),
        member_factors=deepcopy(member['values']), experimental_unit_id=member.get('experimental_unit_id'),
        reference_state='READY' if source['positive_reference'] else 'VALID_EMPTY',
        coordinates={k: scene[k] for k in ('shape_yx', 'spacing_xyz_um', 'selectors', 'stage_xyz_um', 'name',
                       'file_name', 'section', 'field', 'stratum', 'section_id', 'field_id', 'anatomical_stratum') if k in scene},
        W_sha256=provenance.get('W_sha256'), GT_sha256=provenance.get('GT_sha256'),
        W_array_sha256=image_hash(image), GT_array_sha256=image_hash(gt), support_sha256=image_hash(support),
        source_bundle_sha256=source['data']['sha256'], review=_review_state(source), review_evidence=completion,
        volume_IDs_confirmed=provenance.get('volume_IDs_confirmed') is True,
        annotation_draft_sha256=signature,
        overlap_source_ids=physical_evidence(v, source['id']),
        previous_roles=sorted({s['role'] for s in v['sources'].values()
                               if s['id'] != source['id'] and _same_region(v, source, s)}))


def save_draft(root, name, role, environment, source_ids, *, expected_revision):
    selection = spec(name, role, environment, source_ids)
    key = series_id(selection)

    def change(v):
        for sid in selection['source_ids']:
            _source(v, sid, selection)
        series = writable_index(v)['series'].setdefault(key, dict(head=None, draft=None))
        series['draft'] = sealed(dict(schema=DRAFT, **selection, parent=series['head'],
                                      series_id=key, experiment_id=v['experiment_id']))
    v = E.update(root, change, expected_revision=expected_revision)
    return index(v)['series'][key]['draft']


def _diff(before, after):
    fields = ('project_id', 'observation_id', 'scene_id', 'target', 'role')
    key = lambda row: tuple(row[k] for k in fields)
    old, new = ({key(row): row['source_id'] for row in rows} for rows in (before, after))
    return dict(added=[new[k] for k in sorted(new.keys() - old.keys())],
                removed=[old[k] for k in sorted(old.keys() - new.keys())],
                replaced=[dict(previous=old[k], current=new[k]) for k in sorted(old.keys() & new.keys()) if old[k] != new[k]])


def freeze(root, draft, *, expected_revision):
    v = E.read(root)
    require(v['revision'] == expected_revision, 'EXPERIMENT_STALE', 'Черновик изменился. Откройте текущую редакцию.')
    key = draft['series_id']
    namespace = index(v)
    current = namespace['series'].get(key)
    require(current and draft == current['draft'] and draft['source_ids'],
            'LEARNING_COLLECTION_DRAFT', 'Сохраните непустой актуальный черновик.')
    latest = {s['id'] for s in E.latest_sources(v)}
    require(set(draft['source_ids']) <= latest, 'LEARNING_COLLECTION_STALE', 'Выберите текущие редакции источников.')
    records = {}
    members = C.members(v, C.read_registry(root, v))
    rows = []
    for sid in draft['source_ids']:
        source = _source(v, sid, draft)
        pid = E.canonical(v, source['project_id'])
        if pid not in records:
            records[pid] = _records(v['projects'][pid])
        rows.append(_inspect(root, v, source, records[pid], members[pid]))
    require(len({(r['observation_id'], r['scene_id'], r['target']) for r in rows}) == len(rows),
            'LEARNING_COLLECTION_DUPLICATE', 'Один физический стек этого канала указан несколько раз.')
    for i, left in enumerate(rows):
        family = _linked_sources(v, [v['sources'][left['source_id']]])
        require(not any(left['target'] == right['target'] and any(_same_region(
                v, s, v['sources'][right['source_id']]) for s in family) for right in rows[:i]),
                'LEARNING_COLLECTION_DUPLICATE', 'Подтверждено физическое перекрытие входов канала.')
    previous = namespace['revisions'].get(current['head'])
    if previous and previous['rows'] == rows:
        return previous
    selection = {k: draft[k] for k in ('experiment_id', 'series_id', 'name', 'role', 'environment', 'source_ids')}
    row = sealed(dict(schema=REVISION, **selection, parent=current['head'], rows=rows,
                      diff=_diff(previous['rows'] if previous else [], rows)))

    def save(value):
        data = writable_index(value)
        require(data['series'][key]['draft'] == draft, 'EXPERIMENT_STALE', 'Черновик изменился во время проверки W/GT.')
        data['revisions'][row['id']] = row
        data['series'][key] = dict(head=row['id'], draft=sealed(dict(draft, parent=row['id'])))
    E.update(root, save, expected_revision=expected_revision)
    return row


def current_sources(root, v, revision_id, *, role=None, target=None):
    """Read a frozen collection and reject a stale selection for new work."""
    from .learning_data import draft_signature, fresh

    revision = index(v)['revisions'].get(revision_id)
    require(revision and (role is None or revision['role'] == role), 'LEARNING_COLLECTION_MISSING',
            'Нужна замороженная редакция набора выбранной роли.')
    latest = {s['id'] for s in E.latest_sources(v)}
    bound = []
    records = {}
    for row in revision['rows']:
        if target and row['target'] != target:
            continue
        sid, pid = row['source_id'], row['project_id']
        require(sid in latest, 'LEARNING_COLLECTION_STALE', 'В наборе есть заменённая редакция W/GT.', source_id=sid)
        source = v['sources'][sid]
        if pid not in records:
            records[pid] = _records(v['projects'][pid])
        current = records[pid]
        problems = _metadata_problems(v, source, current, current_sample=current.get(('sample', 'current')))
        require(not problems, 'LEARNING_COLLECTION_STALE', 'Изменилась область или разметка стека.', problems=problems)
        signature = row.get('annotation_draft_sha256')
        if signature and current:
            require(signature == draft_signature(v['projects'][pid]['directory'], source['provenance']['annotation_task_id']),
                    'LEARNING_COLLECTION_STALE', 'Пользователь изменил черновик GT. Зарегистрируйте новую редакцию.', source_id=sid)
        require(row['overlap_source_ids'] == physical_evidence(v, sid), 'LEARNING_COLLECTION_STALE',
                'Изменились сведения о физическом перекрытии. Выпустите редакцию набора.', source_id=sid)
        fresh(source)
        E.checked(root, source['data'])
        read_evidence(root, source)
        bound.append(source)
    return bound


def proposals(root, v, *, comparison=None):
    """Shared selected scenes with independent channel readiness for each stack."""
    comparison = C.read_registry(root, v) if comparison is None else comparison
    latest = defaultdict(dict)
    for source in E.latest_sources(v):
        pid, sid = E.scene_key(v, source['project_id'], source['scene_id'])
        if source['role'] in ROLES:
            latest[pid][sid, source['role'], source['target']] = source
    result = []
    for pid, member in C.members(v, comparison).items():
        project = v['projects'][pid]
        records = _records(project)
        sample = records.get(('sample', 'current'))
        if sample and sample.get('frozen') and not sample.get('stale'):
            roles = sorted({(s['role'].split('_')[0], s['scene_key']) for s in sample.get('selected', [])
                            if s['role'].split('_')[0] in ROLES}, key=lambda r: (ROLES.index(r[0]), r[1]))
            basis = 'CURRENT_SAMPLE'
        else:
            roles = sorted({(role, scene) for scene, role, _ in latest[pid]}, key=lambda r: (ROLES.index(r[0]), r[1]))
            basis = 'SYNTHETIC' if project['environment'] == 'SYNTHETIC' else 'REGISTERED_HISTORY'
            if sample and sample.get('stale'):
                basis = 'STALE_SAMPLE'
        rows = []
        for role, scene in roles:
            for target in TARGETS:
                source = latest[pid].get((scene, role, target))
                blockers = _metadata_problems(v, source, records, current_sample=sample) if source else []
                if basis == 'STALE_SAMPLE':
                    blockers.append('WAIT_SAMPLE')
                if not source:
                    tasks = [r for (kind, _), r in records.items() if kind == 'annotation_task'
                             and r.get('scene_key') == scene and r.get('target') == target]
                    blockers.append('WAIT_SOURCE_REGISTRATION' if any(r.get('owner_snapshot') for r in tasks) else 'WAIT_GT')
                source_label = records.get(('scene', scene), {}).get('name') or scene
                rows.append(dict(role=role, scene_id=scene, label=source_label, target=target,
                                 source_id=source['id'] if source else None, reasons=blockers))
        result.append(dict(project=project, member=member, basis=basis, sample_sha256=digest(sample) if sample else None,
                           required=dict(TRAIN=2, CHECK=4), rows=rows))
    return dict(participants=result, coverage=C.cell_coverage(v, comparison),
                design=comparison['design'], expected_n=v['expected_n'])


def validate(v, data):
    require(data['schema'] == SCHEMA, 'LEARNING_COLLECTION_SCHEMA', 'Неподдерживаемый каталог выборок.')
    for key, row in data['overlaps'].items():
        verify_sealed(row, OVERLAP)
        require(key == row['id'] and row['experiment_id'] == v['experiment_id']
                and len(row['source_ids']) >= 2 and set(row['source_ids']) <= v['sources'].keys()
                and len({(v['sources'][sid]['environment'], v['sources'][sid]['biological_unit_id']) for sid in row['source_ids']}) == 1,
                'LEARNING_OVERLAP_EVIDENCE', 'Несогласованное доказательство повторного наблюдения.')
    for key, series in data['series'].items():
        draft = verify_sealed(series['draft'], DRAFT)
        require(key == draft['series_id'] == series_id(draft) and draft['parent'] == series['head']
                and draft['experiment_id'] == v['experiment_id'] and (not series['head'] or series['head'] in data['revisions']),
                'LEARNING_COLLECTION_DRAFT', 'Другая редакция черновика.')
        for sid in draft['source_ids']:
            _source(v, sid, draft)
    for key, row in data['revisions'].items():
        verify_sealed(row, REVISION)
        parent = data['revisions'].get(row['parent'])
        require(key == row['id'] and row['series_id'] in data['series'] and row['series_id'] == series_id(row)
                and row['experiment_id'] == v['experiment_id'] and row['source_ids'] == [r['source_id'] for r in row['rows']]
                and (not row['parent'] or parent and parent['series_id'] == row['series_id']),
                'LEARNING_COLLECTION_REVISION', 'Несогласованный состав редакции.')
        for entry in row['rows']:
            _source(v, entry['source_id'], row)
