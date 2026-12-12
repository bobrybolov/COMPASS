"""Versioned per-channel operators, deployment policy and per-animal assignments."""
from copy import deepcopy

from . import experiment_manager as E
from . import learning_collections as L
from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS, RouteError
from .learning_catalog_history import describe, independent
from .learning_channel_domain import check_training_domain, project_input
from .remote_contracts import RemoteError, digest, require

SCHEMA = 'compass.learning-channel-catalog/1'
RELEASE = 'compass.learning-channel-release/1'
POLICY = 'compass.learning-channel-policy/1'
COMPOSITION = 'compass.learning-channel-composition/1'
ASSIGNMENT = 'compass.learning-channel-assignment/1'
CHECK = 'compass.learning-channel-check-request/1'
KINDS = ('PROJECT_VOLUME','PROJECT_VOLUME_FIELDS')


def index(v):
    return v.get('catalog', {}).get('channels', dict(schema=SCHEMA, releases={}, policy={}, policy_history={},
                                                     compositions={}, assignments={}, check_requests={}))


def _writable(v):
    L.writable_index(v)
    return v['catalog'].setdefault('channels', index(v))


def _key(environment, target):
    return environment + '/' + target


def _scope(v, row):
    return row['experiment_id'] == v['experiment_id'] and row['target'] in TARGETS and row['environment'] in L.ENVIRONMENTS


def _fixed_assembly(root, v, model, authority, project_ids):
    from .learning_assembly import freshness, synthetic, validate_authority

    row = model['row']
    if row['route'] != 'XY':
        require(authority is None, 'CHANNEL_ASSEMBLY_SCOPE', 'Этот маршрут создаёт объёмные маски без сборки XY.')
        return None
    t = row['target']
    if authority is None and row['data_environment'] == 'SYNTHETIC':
        source = next(s for s in v['sources'].values() if s['target'] == t and s['role'] == 'TRAIN'
                      and E.canonical(v, s['project_id']) in project_ids)
        authority = synthetic(v['experiment_id'], project_ids, [t], source['geometry']['spacing_zyx_um'])
    require(authority and t in authority['profiles'], 'WAIT_ASSEMBLY_PROFILE', 'Выберите замороженный профиль Z-сборки канала.')
    validate_authority(authority)
    require(authority['experiment_id'] == v['experiment_id'], 'CHANNEL_ASSEMBLY_SCOPE', 'Комплект сборки другого эксперимента.')
    profile = authority['profiles'][t]
    require(profile['environment_kind'] == row['data_environment'] and
            (row['data_environment'] == 'SYNTHETIC' or profile['calibration']['target'] == t),
            'CHANNEL_ASSEMBLY_SCOPE', 'Профиль Z-сборки относится к другому каналу или типу данных.')
    from .learning_assembly import COMMON_SCHEMA,restrict
    if authority['schema']==COMMON_SCHEMA:
        require(set(project_ids)<=set(authority['allowed_project_ids']),'LEARNING_ASSEMBLY_SCOPE','Комплект Z не покрывает TRAIN выпуска.')
        fixed=restrict(authority,authority['allowed_project_ids'],[t]);freshness(root,fixed)
        return fixed
    fixed = deepcopy(authority)
    fixed['profiles'] = {t: deepcopy(profile)}
    fixed['calibration_sources'] = [r for r in fixed['calibration_sources'] if r['target'] == t]
    if row['data_environment'] == 'REAL':
        require(fixed['calibration_sources'], 'WAIT_ASSEMBLY_PROFILE', 'Нет TRAIN-источников Z-сборки этого канала.')
    freshness(root, fixed)
    fixed.pop('allowed_project_ids')
    return fixed


def _legacy(root, v, legacy_id, target):
    from . import learning_af488 as AF, learning_common as Common

    row = v['common_sets'].get(legacy_id)
    require(row and digest(row) == legacy_id and target in row['models'], 'CHANNEL_LEGACY_SCOPE',
            'Выпуск этого канала отсутствует в старой карточке.')
    if row['schema'] == AF.RELEASE:
        operator = AF.read_release(row)
        AF.verify_model(v, operator)
        parts = AF.parts(root, v, row, row['candidate']['check_projects'])
        return row, parts['assembly']
    require(row['schema'] == 'compass.experiment-common-model-set/1', 'CHANNEL_LEGACY_SCOPE', 'Неизвестная старая карточка.')
    parts = Common.validate(root, row['conditions'], row['models'])
    return row, parts['assembly'] if parts['assembly']['schema'] == 'compass.experiment-assembly/1' else None


def import_legacy(root, row, *, expected_revision):
    """Attach exact original bytes and validate all references before indexing."""
    from . import learning_af488 as AF, learning_common as Common
    from .learning_application_models import resolve

    v = E.read(root)
    require(row.get('experiment_id') == v['experiment_id'] and row.get('CHECK_selection') is False,
            'CHANNEL_LEGACY_SCOPE', 'Карточка другого эксперимента или происхождения.')
    if row.get('schema') == AF.RELEASE:
        operator = AF.read_release(row)
        AF.verify_model(v, operator)
        AF.validate_candidate_inputs(root, v, row['candidate'])
    else:
        require(row.get('schema') == 'compass.experiment-common-model-set/1' and set(row['models']) == set(TARGETS),
                'CHANNEL_LEGACY_SCOPE', 'Выберите исходную карточку AF488 или D11.')
        Common.validate(root, row['conditions'], row['models'])
    weights = {}
    for target, mid in row['models'].items():
        m = resolve(root, mid)['row']
        require(target == m['target'], 'CHANNEL_RELEASE_TARGET', 'Другой канал весов.')
        weights[target] = m['weights']['sha256']
    require(weights == row['weights'], 'CHANNEL_MODEL_CHANGED', 'SHA весов не совпали с архивной карточкой.')
    key = digest(row)
    E.update(root, lambda cur: cur['common_sets'].setdefault(key, deepcopy(row)), expected_revision=expected_revision)
    return key


def publish(root, model_id, *, title, assembly=None, legacy_id=None, target=None, expected_revision):
    from .learning_application_models import resolve

    v = E.read(root)
    require(v['revision'] == expected_revision, 'EXPERIMENT_STALE', 'Эксперимент изменился. Обновите каталог.')
    model = resolve(root, model_id)
    row = model['row']
    target = row['target'] if target is None else target
    require(target == row['target'] and title.strip(), 'CHANNEL_RELEASE_TARGET', 'Укажите название и модель нужного канала.')
    history = describe(root, v, model_id)
    require(history['history_state'] == 'KNOWN', 'WAIT_MODEL_ANCESTRY',
            'Для выпуска нужны подтверждённые W/GT и происхождение всех предшественников.')
    train = [v['sources'][sid] for sid in history['TRAIN']]
    train_fields = {}
    for s in train:
        project = E.canonical(v, s['project_id'])
        scene = E.scene_key(v, s['project_id'], s['scene_id'])[1]
        train_fields.setdefault(project, set()).add(scene)
    project_ids = sorted(train_fields)
    inputs = {pid: project_input(root, v, pid, target, scenes=sorted(train_fields[pid])) for pid in project_ids}
    domains = check_training_domain(v, train, inputs)
    policies = {digest(i['preparation']): i['preparation'] for i in inputs.values()}
    require(len(policies) == 1, 'COMMON_PREPARATION_MISMATCH', 'TRAIN подготовлены разными закреплёнными рецептами.')
    if row['data_environment'] == 'REAL':
        from .learning_af488 import freeze_geometry
        freeze_geometry(root, v, train, target=target)
    if legacy_id:
        legacy, frozen = _legacy(root, v, legacy_id, target)
        require(legacy['models'][target] == model_id and assembly is None,
                'CHANNEL_LEGACY_SCOPE', 'Архивный профиль закреплён за другими весами.')
        assembly = frozen
    fixed = _fixed_assembly(root, v, model, assembly, project_ids)
    if fixed and row['data_environment'] == 'REAL':
        calibration = fixed['profiles'][target]['calibration']
        require(all(domain['spacing'] == calibration['spacing_zyx_um'] for domain in domains),
                'CHANNEL_ASSEMBLY_GRID', 'Физический шаг профиля Z отличается от TRAIN.')
    ancestry = [{k: r[k] for k in ('id', 'weights', 'card', 'parent', 'selection_parents', 'parent_weights',
                 'base_sha256', 'TRAIN', 'training_recipe', 'initialization_sha256', 'runtime')} for r in history['ancestry']]
    revisions = sorted(rev['id'] for rev in L.index(v)['revisions'].values()
                       if rev['role'] == 'TRAIN' and rev['source_ids'] == history['TRAIN'])
    result = sealed(dict(schema=RELEASE, experiment_id=v['experiment_id'], target=target, title=title.strip(),
        environment=row['data_environment'], route=row['route'], model_id=model_id, model_engine=row['model_engine'],
        weights=row['weights'], card=row['card'], inference=model['profile'], assembly=fixed,
        preparation=next(iter(policies.values())), domains=domains, TRAIN=history['TRAIN'], TRAIN_revisions=revisions,
        ancestry=ancestry, legacy_id=legacy_id, eligibility='TECHNICAL_ONLY',
        CHECK_selection=False, scientific_qualification=False))
    E.update(root, lambda cur: _writable(cur)['releases'].setdefault(result['id'], result),
             expected_revision=expected_revision)
    return result


def publish_policy(root, environment, target, priorities, *, expected_revision):
    """The minimum priority number wins; a tie is an explicit WAIT."""
    require(environment in L.ENVIRONMENTS and target in TARGETS
            and all(type(p) is int and 1 <= p <= 1000 for p in priorities.values()),
            'CHANNEL_POLICY_SCOPE', 'Укажите тип данных, канал и приоритет от 1 до 1000.')
    key = _key(environment, target)
    result = {}

    def change(v):
        data = _writable(v)
        previous = data['policy'].get(key)
        for rid in priorities:
            release = data['releases'].get(rid)
            require(release and (release['target'], release['environment']) == (target, environment),
                    'CHANNEL_POLICY_SCOPE', 'Приоритет относится к другому каналу или типу данных.')
        if previous and data['policy_history'][previous]['priorities'] == priorities:
            result.update(data['policy_history'][previous])
            return
        row = sealed(dict(schema=POLICY, experiment_id=v['experiment_id'], target=target,
                          environment=environment, priorities=dict(priorities), parent=previous))
        data['policy_history'][row['id']] = row
        data['policy'][key] = row['id']
        result.update(row)
    E.update(root, change, expected_revision=expected_revision)
    return result


def compose(root, title, environment, releases, *, expected_revision):
    require(title.strip() and releases and set(releases) <= set(TARGETS) and environment in L.ENVIRONMENTS,
            'CHANNEL_COMPOSITION_SCOPE', 'Выберите поканальные выпуски общего комплекта.')
    result = {}

    def change(v):
        data = _writable(v)
        row = sealed(dict(schema=COMPOSITION, experiment_id=v['experiment_id'], title=title.strip(),
                          environment=environment, channels={t: releases.get(t) for t in TARGETS}))
        data['compositions'].setdefault(row['id'], row)
        result.update(row)
    E.update(root, change, expected_revision=expected_revision)
    return result


def _admit(root, v, row, checked_input):
    from .learning_application_models import resolve
    from .learning_assembly import freshness

    require(checked_input['preparation'] == row['preparation'], 'WAIT_COMMON_PREPARATION',
            'У проекта другой закреплённый рецепт подготовки или окна Z.')
    require(all(domain in row['domains'] for domain in checked_input['domains']), 'WAIT_ACQUISITION_DOMAIN',
            'У проекта другая модальность, оптика или физическая сетка.')
    model = resolve(root, row['model_id'])
    require(model['row']['weights'] == row['weights'] and model['row']['card'] == row['card']
            and model['profile'] == row['inference'] and model['row']['target'] == row['target'],
            'CHANNEL_MODEL_CHANGED', 'Фактические веса или численный профиль изменились.')
    pid = checked_input['project_id']
    def train_key(source):
        return (*E.scene_key(v, source['project_id'], source['scene_id']), source['target'],
                source['data']['sha256'])
    latest_train = {train_key(s) for s in E.latest_sources(v) if s['role'] == 'TRAIN'}
    require(all(train_key(v['sources'][sid]) in latest_train for sid in row['TRAIN']), 'WAIT_TRAIN_REVISION',
            'В каталоге изменились W или GT исходного TRAIN этого выпуска.')
    from .learning_assembly import COMMON_SCHEMA,restrict
    assembly = (restrict(row['assembly'],[pid],[row['target']]) if row['assembly']['schema']==COMMON_SCHEMA
                else dict(deepcopy(row['assembly']),allowed_project_ids=[pid])) if row['assembly'] else None
    if assembly:freshness(root,assembly)
    if row['legacy_id']:
        from . import learning_af488 as AF
        legacy = v['common_sets'][row['legacy_id']]
        if legacy['schema'] == AF.RELEASE:
            AF.parts(root, v, legacy, [pid])
    return assembly


def _local_check(root, value, release, checked_input):
    target, pid = release['target'], checked_input['project_id']
    from .learning_channel_validation import local_status
    calculated=local_status(root,value,release,checked_input)
    if calculated is not None:
        return calculated
    proofs = []
    requests = index(value)['check_requests']
    for row in requests.values():
        if row.get('release_id') == release['id'] and pid in row['project_ids']:
            proofs.append(row['id'])
    legacy = value['common_sets'].get(release['legacy_id'])
    if legacy:
        from . import learning_af488 as AF
        if legacy['schema'] == AF.RELEASE:
            frozen = [s for s in legacy['candidate']['check_sources']
                      if legacy['candidate']['check_geometry'][s['id']]['project_id'] == pid]
            checks = [s for s in E.latest_sources(value) if s['role'] == 'CHECK' and s['target'] == target
                      and E.canonical(value, s['project_id']) == pid]
            info = AF.local_check_status(value, L._records(value['projects'][pid]), checks, frozen)
            eligibility = independent(value, dict(TRAIN=release['TRAIN'], history_state='KNOWN'), checks)
            if any(row['state'] != 'ELIGIBLE' for row in eligibility):
                return dict(state='WAIT_CHECK_INDEPENDENCE', rows=eligibility, requests=sorted(proofs))
            return dict(state=info['state'], rows=info['rows'], requests=sorted(proofs))
    checks = [s for s in E.latest_sources(value) if s['role'] == 'CHECK' and s['target'] == target
              and E.canonical(value, s['project_id']) == pid and s['reference_ready']]
    rows = independent(value, dict(TRAIN=release['TRAIN'], history_state='KNOWN'), checks)
    return dict(state='LOCAL_CHECK_AVAILABLE' if any(r['state'] == 'ELIGIBLE' for r in rows) else
                ('WAIT_CHECK_INDEPENDENCE' if rows else 'WAIT_GT'), rows=rows, requests=sorted(proofs))


def selection(root, v, project_id, target, *, scenes=None, checked_input=None, check_local=True):
    """Resolve the active policy and return a technical proposal or exact WAIT."""
    require(target in TARGETS, 'CHANNEL_RELEASE_TARGET', 'Неизвестный канал.')
    pid = E.canonical(v, project_id)
    project = v['projects'].get(pid)
    require(project and not project['archived'], 'WAIT_PROJECT_SCOPE', 'Выберите действующего участника.')
    environment = project['environment']
    data = index(v)
    revision = data['policy'].get(_key(environment, target))
    candidates = data['policy_history'][revision]['priorities'] if revision else {}
    try:
        require(candidates, 'WAIT_CHANNEL_RELEASE', 'Назначьте приоритеты выпусков этого канала.')
        inputs = checked_input if checked_input is not None else project_input(root, v, pid, target, scenes=scenes)
        require(inputs['project_id']==pid and inputs['target']==target
                and (scenes is None or set(scenes)=={r['scene_id'] for r in inputs['rows']}),
                'CHANNEL_ASSIGNMENT_SCOPE','Другой набор полей или канал назначения.')
        compatible = [rid for rid in candidates if data['releases'][rid]['preparation'] == inputs['preparation']
                      and all(d in data['releases'][rid]['domains'] for d in inputs['domains'])]
        require(compatible, 'WAIT_COMPATIBLE_CHANNEL_RELEASE',
                'Нет выпуска с такой подготовкой, модальностью, оптикой и сеткой.')
        priority = min(candidates[rid] for rid in compatible)
        winners = sorted(rid for rid in compatible if candidates[rid] == priority)
        require(len(winners) == 1, 'WAIT_CHANNEL_POLICY_TIE',
                'Несколько совместимых выпусков с одинаковым приоритетом. Уточните порядок.', releases=winners)
        release = data['releases'][winners[0]]
        assembly = _admit(root, v, release, inputs)
        key = dict(experiment_id=v['experiment_id'], environment=environment, target=target, project_id=pid,
                   release_id=release['id'], input_sha256=digest(inputs), kind=KINDS[scenes is not None])
        existing = data['assignments'].get(digest(key))
        return dict(state='TECHNICAL_READY', reason='Совместимые входы, уникальный приоритет '+str(priority),
                    policy=revision, release=release, key=key, input=inputs, assembly=assembly,
                    existing=existing, check=_local_check(root, v, release, inputs) if check_local else None)
    except (RouteError, RemoteError, ValueError, OSError) as error:
        return dict(state=getattr(error, 'code', 'CHANNEL_INPUT_ERROR'), reason=str(error), policy=revision,
                    candidates=sorted(candidates), details=getattr(error, 'details', {}))


def assign(root, project_id, targets, *, expected_revision, scene_scopes=None):
    v = E.read(root)
    require(v['revision'] == expected_revision and targets and set(targets) <= set(TARGETS),
            'EXPERIMENT_STALE', 'Обновите каталог или выберите каналы.')
    proposals = {t: selection(root, v, project_id, t, scenes=(scene_scopes or {}).get(t))
                 for t in TARGETS if t in targets}
    assigned = {}
    for target, proposal in proposals.items():
        if proposal['state'] != 'TECHNICAL_READY':
            continue
        key = digest(proposal['key'])
        assigned[target] = proposal['existing'] or sealed(dict(schema=ASSIGNMENT, **proposal['key'],
            key=key, policy=proposal['policy'], input=proposal['input'], reason=proposal['reason'],
            biological_qualification=False))
    # A pending channel is reported to the caller; other channels proceed.
    if any(row['key'] not in index(v)['assignments'] for row in assigned.values()):
        def change(value):
            data = _writable(value)
            for row in assigned.values():
                data['assignments'].setdefault(row['key'], row)
        E.update(root, change, expected_revision=expected_revision)
    return assigned, proposals


def application_parts(root, v, assignment_keys):
    require(assignment_keys and len(assignment_keys) == len(set(assignment_keys)),
            'CHANNEL_ASSIGNMENT_MISSING', 'Выберите закреплённые назначения для применения.')
    data = index(v)
    assigned = [data['assignments'].get(key) for key in assignment_keys]
    require(all(assigned) and len({row['project_id'] for row in assigned}) == 1
            and len({row['target'] for row in assigned}) == len(assigned),
            'CHANNEL_ASSIGNMENT_SCOPE', 'Назначения должны относиться к разным каналам одного участника.')
    pid = assigned[0]['project_id']
    releases, authorities, current = {}, [], {}
    for row in assigned:
        target = row['target']
        release = data['releases'][row['release_id']]
        scenes = tuple(r['scene_id'] for r in row['input']['rows']) if row['kind']==KINDS[1] else None
        inputs = project_input(root, v, pid, target, scenes=scenes)
        require(digest(inputs) == row['input_sha256'], 'CHANNEL_ASSIGNMENT_STALE', 'Входы проекта изменились. Подготовьте новое назначение.')
        proposal = selection(root, v, pid, target, scenes=scenes, checked_input=inputs)
        require(proposal['state'] == 'TECHNICAL_READY' and proposal['release']['id'] == release['id']
                and proposal['key']['input_sha256'] == row['input_sha256'],
                'CHANNEL_ASSIGNMENT_STALE', 'Действующая политика или входы изменились. Обновите предпросмотр.', state=proposal['state'])
        releases[target] = release
        if proposal['assembly']:
            authorities.append(proposal['assembly'])
        current[target] = dict(assignment=row, release=release, check=proposal['check'])
    require(len({(r['model_engine'], r['route'], r['environment']) for r in releases.values()}) == 1,
            'CHANNEL_ASSIGNMENT_SCOPE', 'Маршруты или движки различаются. Запустите каналы отдельно.')
    assembly = None
    if authorities:
        # Each operator retains its own complete numerical profile and calibration.
        from .learning_assembly import combine
        assembly=combine(authorities)
    return dict(project_id=pid, models={t: r['model_id'] for t, r in releases.items()},
                assembly=assembly, channels=current)


def verify_application(plan):
    bindings = plan['catalog_channels']
    require(set(bindings) == set(plan['targets']) and len(plan['project_ids']) == 1
            and plan['common_set_id'] is None and not plan['xy_only'],
            'CHANNEL_ASSIGNMENT_SCOPE', 'Нарушен состав применения поканального комплекта.')
    for target, binding in bindings.items():
        row = verify_sealed(binding['assignment'], ASSIGNMENT)
        release = verify_sealed(binding['release'], RELEASE)
        model = plan['models'][target]
        require(row['experiment_id'] == release['experiment_id'] == plan['experiment_id']
                and row['target'] == release['target'] == target and row['release_id'] == release['id']
                and row['project_id'] == plan['project_ids'][0] and row['input_sha256'] == digest(row['input'])
                and release['model_id'] == plan['model_ids'][target]
                and row['environment'] == release['environment'] == plan['data_environment']
                and release['route'] == plan['route'] and release['model_engine'] == plan['model_engine']
                and release['weights']['sha256'] == model['row']['weights']['sha256']
                and release['card']['sha256'] == model['row']['card']['sha256']
                and release['inference'] == model['profile'],
                'CHANNEL_ASSIGNMENT_CHANGED', 'Модель, выпуск или снимок входов изменились.')
        if release['assembly']:
            from .learning_assembly import COMMON_SCHEMA,restrict
            require(plan['assembly'] and plan['assembly']['profiles'][target] == release['assembly']['profiles'][target]
                    and (release['assembly']['schema']!=COMMON_SCHEMA or
                         restrict(plan['assembly'],plan['project_ids'],[target])==
                         restrict(release['assembly'],plan['project_ids'],[target])),
                    'CHANNEL_ASSIGNMENT_CHANGED', 'Изменился профиль сборки Z.')
        entries = {r['scene_id']: r for r in row['input']['rows']}
        require(set(entries) == {r['scene_id'] for r in plan['roster'] if r['target'] == target},
                'CHANNEL_ASSIGNMENT_CHANGED', 'В плане потеряна сцена из снимка назначения.')
        for source in plan['sources']:
            if source['target'] != target:
                continue
            unit = entries.get(source['scene_id'])
            require(unit and (unit.get('source_id') == source['id'] if row['environment']=='SYNTHETIC' else
                    unit['W_sha256'] == source['provenance']['W_sha256']
                    and unit['prepared_sha256'] == source['origin']['prepared_sha256']
                    and unit['window_sha256'] == source['origin']['window_sha256']),
                    'CHANNEL_ASSIGNMENT_CHANGED', 'Опубликованные W не соответствуют снимку назначения.')


def prepare_check(root, model_id, check_revision, *, release_id=None, expected_revision):
    v = E.read(root)
    model = v['models'].get(model_id)
    require(model, 'LEARNING_MODEL_MISSING', 'Выберите модель из каталога.')
    if release_id:
        release = index(v)['releases'].get(release_id)
        require(release and release['model_id'] == model_id, 'CHANNEL_CHECK_SCOPE', 'Чужие веса выпуска.')
    from .learning_catalog_history import check_preview
    rows = check_preview(root, v, model_id, check_revision)
    require(rows, 'WAIT_GT', 'В закреплённом CHECK нет выбранного канала.')
    projects = sorted({E.canonical(v, r['project_id']) for r in rows})
    run = v['runs'].get(model['run_id'])
    from pathlib import Path
    ready_run = run and (Path(run['path'])/'targets'/model['target']/'model-commit.json').is_file()
    state = ('WAIT_CHECK_INDEPENDENCE' if any(r['state'] != 'ELIGIBLE' for r in rows)
             else 'READY_D04_CHECK' if ready_run else 'WAIT_CHECK_EXECUTION_LINK')
    row = sealed(dict(schema=CHECK, experiment_id=v['experiment_id'], target=model['target'],
        environment=model['data_environment'], weights=model['weights'], model_id=model_id,
        release_id=release_id, check_revision=check_revision, rows=rows, project_ids=projects, state=state))
    E.update(root, lambda data: _writable(data)['check_requests'].setdefault(row['id'], row),
             expected_revision=expected_revision)
    return row


def validate(v, data):
    require(data['schema'] == SCHEMA, 'CHANNEL_CATALOG_SCHEMA', 'Неизвестная версия каталога операторов.')
    releases = data['releases']
    for key, row in releases.items():
        verify_sealed(row, RELEASE)
        model = v['models'].get(row['model_id'])
        require(key == row['id'] and _scope(v, row) and model
                and row['target'] == model['target'] and row['environment'] == model['data_environment']
                and row['weights'] == model['weights'] and row['card'] == model['card']
                and digest(row['inference']) == model['profile_sha256']
                and set(row['TRAIN']) <= v['sources'].keys()
                and set(row['TRAIN_revisions']) <= L.index(v)['revisions'].keys()
                and (not row['legacy_id'] or v['common_sets'].get(row['legacy_id'], {}).get('models', {}).get(row['target']) == row['model_id']),
                'CHANNEL_RELEASE_TARGET', 'Нарушен адрес поканального выпуска.')
    policy = data['policy_history']
    for key, row in policy.items():
        verify_sealed(row, POLICY)
        require(key == row['id'] and _scope(v, row) and all(rid in releases
                and (releases[rid]['environment'], releases[rid]['target']) == (row['environment'], row['target'])
                for rid in row['priorities'])
                and (row['parent'] is None or row['parent'] in policy and
                     (policy[row['parent']]['environment'], policy[row['parent']]['target']) == (row['environment'], row['target'])),
                'CHANNEL_POLICY_SCOPE', 'Нарушена ссылка редакции политики.')
    for key, pointer in data['policy'].items():
        require(pointer in policy and key == _key(policy[pointer]['environment'], policy[pointer]['target']),
                'CHANNEL_POLICY_SCOPE', 'Указатель политики другого канала.')
    for key, row in data['compositions'].items():
        verify_sealed(row, COMPOSITION)
        require(key == row['id'] and row['experiment_id'] == v['experiment_id'] and set(row['channels']) == set(TARGETS)
                and all(rid is None or rid in releases and target == releases[rid]['target']
                        and row['environment'] == releases[rid]['environment'] for target, rid in row['channels'].items()),
                'CHANNEL_COMPOSITION_SCOPE', 'Комплект содержит выпуск другого канала или среды.')
    for key, row in data['assignments'].items():
        verify_sealed(row, ASSIGNMENT)
        release, rule = releases.get(row['release_id']), policy.get(row['policy'])
        address = {k: row[k] for k in ('experiment_id', 'environment', 'target', 'project_id', 'release_id', 'input_sha256', 'kind')}
        require(key == row['key'] == digest(address) and _scope(v, row) and release and rule
                and row['release_id'] in rule['priorities'] and row['project_id'] in v['projects']
                and (row['target'], row['environment']) == (release['target'], release['environment'])
                and digest(row['input']) == row['input_sha256'] and row['kind'] in KINDS,
                'CHANNEL_ASSIGNMENT_SCOPE', 'Неверный адрес назначения.')
    for key, row in data['check_requests'].items():
        verify_sealed(row, CHECK)
        model = v['models'].get(row['model_id'])
        collection = L.index(v)['revisions'].get(row['check_revision'])
        require(key == row['id'] and _scope(v, row) and model and collection and collection['role'] == 'CHECK'
                and model['target'] == row['target'] and model['weights'] == row['weights']
                and all(item['target'] == row['target'] and item['source_id'] in collection['source_ids'] for item in row['rows'])
                and (not row['release_id'] or releases.get(row['release_id'], {}).get('model_id') == row['model_id']),
                'CHANNEL_CHECK_SCOPE', 'Запрос CHECK другого канала или редакции.')


def bind_check(root, request_id):
    """Prepare an existing D04 run for a fresh CHECK of its exact final weights."""
    from pathlib import Path
    from .learning_catalog_history import check_preview
    from .learning_models import accept
    from .learning_results import add_check
    from .learning_run import plan

    v = E.read(root)
    request = index(v)['check_requests'].get(request_id)
    require(request and request['state'] == 'READY_D04_CHECK',
            'CHANNEL_CHECK_WAIT', 'Нужны независимый CHECK и доступный исходный запуск D04.')
    mid, target = request['model_id'], request['target']
    model = v['models'][mid]
    run = Path(v['runs'][model['run_id']]['path'])
    require((run/'plan.json').is_file() and (run/'targets'/target/'model-commit.json').is_file(),
            'WAIT_CHECK_EXECUTION_LINK', 'Восстановите сохранённый запуск D04 с этими весами.')
    frozen = plan(run)
    require(frozen['schema'].endswith('/2') and frozen['experiment_id'] == v['experiment_id']
            and frozen['run_id'] == model['run_id'] and target in frozen['targets']
            and accept(run/'targets'/target, frozen)['sha256'] == request['weights']['sha256'],
            'CHANNEL_CHECK_SCOPE', 'Сохранённый запуск ссылается на другие веса или другой канал.')
    rows = check_preview(root, v, mid, request['check_revision'])
    require(rows == request['rows'] and all(r['state'] == 'ELIGIBLE' for r in rows),
            'CHANNEL_CHECK_STALE', 'CHECK изменился после закрепления запроса.')
    add_check(run, root, [r['source_id'] for r in rows], targets=[target], catalog_request=request_id)
    return run
