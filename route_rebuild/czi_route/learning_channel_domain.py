"""Physical and preparation conditions for technical channel assignment."""
from copy import deepcopy

from . import experiment_manager as E
from .learning_collections import _records
from .learning_common import preparation
from .remote_contracts import digest, require


def _field(fields, key, *, channel=None, count=None):
    record = fields.get(key, {})
    values = record.get('values', [])
    if record.get('state') != 'RECORDED' or not values or any(not isinstance(v, str) or not v.strip() for v in values):
        return None
    if channel is None:
        return values[0] if len(set(values)) == 1 else None
    return values[channel] if len(values) == count and 0 <= channel < count else None


def _optics(file, target, scene):
    fields = file.get('field_dictionary', {})
    rows = file.get('channels', [])
    channel = scene['channel_map'][target]
    if [r.get('index') for r in rows] != list(range(len(rows))):
        return None
    values = {key: _field(fields, key) for key in ('objective_Name', 'objective_LensNA',
              'objective_NominalMagnification', 'objective_Immersion')}
    values['modality'] = _field(fields, 'channel_AcquisitionMode', channel=channel, count=len(rows))
    return values if all(values.values()) else None


def _synthetic(project_id, target, value, scenes=None):
    sources = [s for s in E.latest_sources(value) if E.canonical(value, s['project_id']) == project_id
               and s['role'] == 'PROJECT' and s['target'] == target
               and (scenes is None or s['scene_id'] in scenes)]
    require(sources, 'WAIT_PROJECT_SOURCE', 'Нет W выбранного канала.')
    return [dict(scene_id=s['scene_id'], source_id=s['id'],
                 domain=dict(acquisition='SYNTHETIC', spacing=s['geometry']['spacing_zyx_um'],
                             shape_yx=s['geometry']['shape_zyx'][1:])) for s in sorted(sources, key=lambda s: s['scene_id'])]


def _real(project, target, prepared, scenes=None, records=None):
    if records is None:
        records = _records(project)
    rows = []
    pins = {b['scene_id']: b for b in prepared['bindings']}
    for (kind, sid), scene in sorted(records.items()):
        if kind != 'scene' or scenes is not None and sid not in scenes:
            continue
        require(target in scene.get('channel_map', {}) and sid in pins and ('prepared', sid) in records,
                'WAIT_PROJECT_SOURCE', 'Нужны текущие W и Z выбранного канала по всем сценам.', scene=sid)
        file = records.get(('file', scene['file_id']), {})
        optics = _optics(file, target, scene)
        require(optics and file.get('content_sha256') == scene.get('source_sha256'), 'WAIT_ACQUISITION_DOMAIN',
                'В native-метаданных пока не подтверждены модальность и оптика выбранного канала.', scene=sid)
        row = records['prepared', sid]
        require(pins[sid]['prepared_sha256'] == digest(row) and pins[sid]['window_sha256'] == digest(records['window', sid]),
                'PROJECT_INPUT_CHANGED', 'Изменилась подготовка W или окно Z при сверке.', scene=sid)
        p = row['manifest']
        domain = dict(acquisition=optics, native_spacing=scene['spacing_xyz_um'],
                      spacing=[p['spacing_z_um'], *p['geometry']['target_spacing_yx_um']], shape_yx=[512, 512])
        rows.append(dict(scene_id=sid, source_sha256=scene['source_sha256'], selectors=scene['selectors'],
                         domain=domain, prepared_sha256=pins[sid]['prepared_sha256'],
                         window_sha256=pins[sid]['window_sha256'], W_sha256=row['artifact']['sha256']))
    require(rows, 'WAIT_PROJECT_SOURCE', 'Сцены проекта ещё не подключены.')
    return rows


def project_input(root, value, project_id, target, *, scenes=None, records=None):
    pid = E.canonical(value, project_id)
    project = value['projects'].get(pid)
    require(project and not project['archived'], 'WAIT_PROJECT_SCOPE', 'Нужен действующий участник эксперимента.')
    prep = preparation(root, [pid], af488=True, scene_scope=scenes, records_by_project={pid:records}, snapshot=value)
    rows = (_synthetic(pid, target, value, scenes) if project['environment'] == 'SYNTHETIC'
            else _real(project, target, prep, scenes, records))
    require(scenes is None or {r['scene_id'] for r in rows}==set(scenes),
            'WAIT_PROJECT_SOURCE','Часть адресованных полей больше не имеет W.')
    domains = {digest(r['domain']): r['domain'] for r in rows}
    return dict(project_id=pid, biological_unit_id=project['biological_unit_id'], environment=project['environment'],
                target=target, preparation=dict(policy=deepcopy(prep['policy']), window_method=prep.get('window_method')),
                domains=[domains[k] for k in sorted(domains)], rows=rows)


def check_training_domain(value, training, project_inputs):
    """Bind the release to observed TRAIN grids in their verified acquisition domain."""
    selected = {}
    for source in training:
        pid = E.canonical(value, source['project_id'])
        sid = E.scene_key(value, source['project_id'], source['scene_id'])[1]
        require(E.scene_scope(value, source['project_id']) == pid, 'WAIT_TRAIN_ACQUISITION',
                'Нужна отдельная документированная область для предыдущей съёмки TRAIN.')
        inputs = project_inputs[pid]
        row = next((r for r in inputs['rows'] if r['scene_id'] == sid), None)
        require(row and row['domain']['spacing'] == source['geometry']['spacing_zyx_um']
                and row['domain']['shape_yx'] == source['geometry']['shape_zyx'][1:],
                'WAIT_TRAIN_ACQUISITION', 'Не подтверждена общая физическая сетка TRAIN и W.', source=source['id'])
        if source['environment'] == 'REAL':
            address = source.get('acquisition', {})
            require(row['source_sha256'] == address.get('source_sha256')
                    and all(address.get('selectors', {}).get(k) == v for k, v in row['selectors'].items()),
                    'WAIT_TRAIN_ACQUISITION', 'TRAIN не связан с исходной съёмкой.', source=source['id'])
        selected[digest(row['domain'])] = row['domain']
    return [selected[k] for k in sorted(selected)]
