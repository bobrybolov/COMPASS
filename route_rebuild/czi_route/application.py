"""Frozen P09 application plans; metadata inventory never reads human GT."""
from __future__ import annotations

import copy
import json
import time
from pathlib import Path
import uuid

import numpy as np

from .core import RouteError, TARGETS, atomic_json, file_hash, identity
from .datasets import inside
from .project import now
from .application_outputs import validate_grid

SCHEMA = 'czi-route.project-application/1'
SYN_SCOPE = 'ENGINEERING_SYNTHETIC_APPLICATION'
REAL_SCOPE = 'REAL_PROJECT_PREFLIGHT_BLOCKED'


def read(path):
    return json.loads(Path(path).read_text())


def code_hashes():
    names = ['application.py', 'application_outputs.py', 'application_run.py', 'application_report.py', 'application_step.py',
             'core.py', 'full_cellpose.py', 'full_route_data.py', 'training_plan.py']
    return {n: file_hash(Path(__file__).with_name(n)) for n in names}


def engineering_profile():
    from .full_cellpose import inference_profile
    profile = inference_profile()
    profile['route'] = 'DENSE_ORTHOGONAL_3D_REFERENCE'
    return {'route_id': profile.pop('route'), 'route_revision': '0.3',
            'qualification': 'SYNTHETIC_ENGINEERING_ONLY_NOT_SCIENTIFIC_O15',
            'logit_basis': 'THREE_ORIENTATION_SUM', 'arguments': profile,
            'anisotropy_rule': 'ACTUAL_DZ_DIVIDED_BY_SQUARE_XY_PITCH',
            'size_policy': 'PINNED_STOCK_CONTEXT_FILTER_BEFORE_CORE_CROP_NO_SECOND_FILTER',
            'normalization': {'domain': 'CORE_PLUS_OBSERVED_HALO_2', 'halo_planes': 2,
                              'incomplete_halo_policy': 'AVAILABLE_OBSERVED_CONTEXT_FLAGGED',
                              'quantiles': [1., 99.8], 'method': 'linear_float64',
                              'clip': None, 'model_normalize': False}}


def full_model_options(project):
    """Small metadata only. Actual checkpoint bytes are verified by the child."""
    result = []
    if project is None:
        return result
    for record in project.list('full_cellpose_route'):
        if record.get('state') != 'COMPLETE' or record.get('scope') != 'FULL_CELLPOSE_SYNTHETIC_ONLY':
            continue
        try:
            folder = inside(project.directory, record['path'])
            plan = read(folder/'plan.json'); state = read(folder/'run.json')
            model = read(folder/'final_model.json'); report = read(folder/'report.json')
            if (state['state'] != 'COMPLETE' or model['scientific_model_C'] is not False
                    or model['model_kind'] != 'FULL_CPSAM_V2_SYNTHETIC_FINETUNED'
                    or report['final_model'] != model or type(plan['clip']) is not bool):
                continue
            checkpoint = (folder/model['file']).resolve(strict=True)
            if not checkpoint.is_relative_to(folder) or not checkpoint.is_file():
                continue
            profile = engineering_profile(); profile['normalization']['clip'] = plan['clip']
            result.append({'id': record['id'], 'target': '488_soma', 'scope': SYN_SCOPE,
                           'checkpoint': str(checkpoint), 'checkpoint_sha256': model['sha256'],
                           'model_kind': model['model_kind'], 'training_manifest_sha256': file_hash(folder/'report.json'),
                           'profile': profile, 'profile_sha256': identity(profile),
                           'normalization_policy_sha256': identity(profile['normalization']),
                           'selection': report['selection'],
                           'quality_status': 'NOT_ACCEPTED_SYNTHETIC_ONLY', 'scientific_model_C': False,
                           'runtime': {'cellpose': '4.2.1.1', 'torch': '2.14.0+cpu', 'device': 'cpu',
                                       'dtype': 'float32', 'threads': 2, 'AMP': False}})
        except (OSError, KeyError, ValueError, RouteError):
            continue
    return sorted(result, key=lambda m: m['id'])


def _unit(source, target, model=None, blockers=None):
    blockers = list(blockers or [])
    profile = model['profile'] if model else None
    grid = source.get('grid')
    route_plan = None
    if grid:
        try:
            validate_grid(grid)
            route_plan = {'route_id': 'DENSE_ORTHOGONAL_3D_REFERENCE', 'revision': '0.3',
                          'context_source_z': grid['context_source_z'],
                          'YX': 'ALL_ACQUIRED_CONTEXT_PLANES', 'ZX': 'ALL_FIXED_Y', 'ZY': 'ALL_FIXED_X',
                          'shape_zyx': [len(grid['context_source_z']), *grid['shape_yx']],
                          'anisotropy': grid['spacing_zyx_um'][0]/grid['spacing_zyx_um'][1],
                          'grid_sha256': identity(grid)}
        except RouteError as error:
            blockers.append(error.code)
    if not model:
        blockers.append('MISSING_TARGET_SPECIFIC_FINAL_MODEL')
    if source['data_kind'] != 'SYNTHETIC_DEMONSTRATION':
        if model and model['scope'] == SYN_SCOPE: blockers.append('SYNTHETIC_MODEL_FOR_REAL_DATA_FORBIDDEN')
        blockers.extend(['BLOCKED_NORMALIZATION_PROFILE', 'O15_ROUTE_NOT_QUALIFIED'])
    if model and model['target'] != target:
        blockers.append('MODEL_TARGET_MISMATCH')
    binding = {'source_id': source['id'], 'source_sha256': source.get('source_sha256'),
               'selectors': source.get('selectors', {}), 'target': target, 'arm': 'ENGINEERING_C' if model else 'C_UNAVAILABLE',
               'working_sha256': source.get('artifact', {}).get('sha256'),
               'preparation_sha256': source.get('preparation_sha256'), 'grid_sha256': identity(grid) if grid else None,
               'checkpoint_sha256': model['checkpoint_sha256'] if model else None,
               'profile_sha256': identity(profile) if profile else None,
               'normalization_policy_sha256': model['normalization_policy_sha256'] if model else None,
               'route_plan_sha256': identity(route_plan) if route_plan else None}
    value = {'binding': binding, 'source': source, 'target': target, 'name': source['name'],
             'role': source['role'], 'data_kind': source['data_kind'], 'grid': grid, 'model': model,
             'route_plan': route_plan, 'blockers': sorted(set(blockers)),
             'incomplete_halo': source.get('incomplete_halo', False)}
    value['key'] = identity(value)
    return value


def real_inventory(project):
    """All registered scenes × targets; no rating cutoff and no image/GT I/O."""
    units = []
    sample = project.get('sample', 'current') or {}
    members = {s['scene_key']: s for s in sample.get('selected', [])}
    for scene in sorted(project.list('scene'), key=lambda v: v['id']):
        window = project.get('window', scene['id'])
        prepared = project.get('prepared', scene['id'])
        blockers = []
        if not window or window.get('stale'): blockers.append('MISSING_OR_STALE_COMMON_WINDOW')
        if not prepared or prepared.get('stale'): blockers.append('WAITING_UPSTREAM_P05_PREPARATION')
        if prepared and prepared.get('manifest', {}).get('method') != 'P05/3.0': blockers.append('PREPARATION_LINEAGE_INCOMPLETE')
        if prepared:
            try:
                from .prepared import validate_binding
                validate_binding(prepared['manifest'], scene, record_scene=prepared.get('scene_key'))
            except (RouteError, KeyError): blockers.append('PREPARATION_BINDING_MISMATCH')
        source = {'id': scene['id'], 'name': scene.get('file_name', '')+' · '+scene.get('name', scene['id']),
                  'source_sha256': scene.get('source_sha256'), 'selectors': scene.get('selectors', {}),
                  'role': members.get(scene['id'], {}).get('role', 'OTHER_PROJECT_SCENE'),
                  'data_kind': 'REAL_CZI', 'grid': None,
                  'artifact': copy.deepcopy((prepared or {}).get('artifact', {})),
                  'preparation_sha256': identity(prepared['manifest']) if prepared else None,
                  'accepted_core_source_z': (window or {}).get('source_z')}
        blockers.append('PREDICTION_GRID_NOT_QUALIFIED')
        for target in TARGETS:
            reasons = blockers+([] if target in scene.get('channel_map', {}) else ['MISSING_SOURCE_CHANNEL'])
            units.append(_unit(source, target, blockers=reasons))
    return units


def synthetic_inventory(project, model, seed=42):
    if type(seed) is not int or not 0 <= seed < 2**31-1024:
        raise RouteError('APPLICATION_PLAN_ARGUMENT', 'Нужен целочисленный seed.')
    if not model or model.get('scope') != SYN_SCOPE or model.get('target') != '488_soma':
        raise RouteError('APPLICATION_MODEL_REQUIRED', 'Выберите сохранённую полную SYN-модель AF488.')
    from .full_route_data import compact_phantom
    units = []
    for i in range(3):
        # Generator labels never enter the stored inputs, request or executor.
        volume = compact_phantom(seed+1009+i*97)
        W = volume['W'] if i < 2 else np.full((7, 16, 16), 500., np.float32)
        artifact = project.save_arrays({'W': W, 'support': np.ones(W.shape, np.uint8)},
                                       {'scope': SYN_SCOPE, 'generator': 'compact_phantom', 'seed': seed+1009+i*97})
        grid = {'axes': 'ZYX', 'context_source_z': list(range(7)), 'core_source_z': [2, 3, 4],
                'master_source_z': list(range(7)), 'spacing_zyx_um': [2., 1., 1.], 'shape_yx': [16, 16],
                'origin_xyz_um': [0., 0., 0.], 'coordinate_convention': 'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF'}
        source = {'id': 'SYN_APPLICATION_'+str(i+1), 'name': '3D-фантом '+str(i+1)+(' · постоянный сигнал' if i == 2 else ''),
                  'source_sha256': artifact['sha256'], 'artifact': artifact, 'grid': grid,
                  'role': 'ENGINEERING_APPLY_NOT_TRAIN_OR_CHECK', 'data_kind': 'SYNTHETIC_DEMONSTRATION',
                  'preparation_sha256': identity({'generator': 'compact_phantom', 'seed': seed+1009+i*97,
                                                'flat_control': i == 2, 'XY512': 'NOT_APPLICABLE_COMPACT_PHANTOM'})}
        for target in TARGETS:
            reasons = ['BLOCKED_NORMALIZATION_DEGENERATE'] if i == 2 else []
            if target != '488_soma': reasons.append('MISSING_SOURCE_CHANNEL')
            units.append(_unit(source, target, model=model if target == '488_soma' else None, blockers=reasons))
    return units


def load_unit_image(project_directory, unit):
    if unit['blockers'] or unit['data_kind'] != 'SYNTHETIC_DEMONSTRATION' or unit['model']['scope'] != SYN_SCOPE:
        raise RouteError('APPLICATION_UNIT_BLOCKED', 'Единица не допущена к инженерному исполнению.')
    source = unit['source']; artifact = source['artifact']; path = inside(project_directory, artifact['path'])
    if file_hash(path) != artifact['sha256']:
        raise RouteError('APPLICATION_INPUT_CHANGED', 'Изменились frozen W/support входы применения.')
    with np.load(path, allow_pickle=False) as arrays:
        if set(arrays.files) != {'W', 'support'}:
            raise RouteError('APPLICATION_INPUT_REPRESENTATION', 'В model input допускаются только W и support, без V/GT.')
        W, support = arrays['W'], arrays['support']
    validate_grid(unit['grid'])
    shape = (len(unit['grid']['context_source_z']), *unit['grid']['shape_yx'])
    if W.dtype != np.float32 or W.shape != shape or not np.isfinite(W).all():
        raise RouteError('APPLICATION_INPUT_LAYOUT', 'Нужен конечный float32 W на frozen acquired grid.')
    if support.dtype != np.uint8 or support.shape != shape or not np.all(support == 1):
        raise RouteError('BLOCKED_UNKNOWN_SUPPORT', 'Политика unknown support не квалифицирована; фон не выдумывается.')
    policy = unit['model']['profile']['normalization']
    if (policy['domain'] != 'CORE_PLUS_OBSERVED_HALO_2' or policy['halo_planes'] != 2
            or policy['method'] != 'linear_float64' or policy['quantiles'] != [1., 99.8]
            or type(policy['clip']) is not bool or policy['model_normalize'] is not False):
        raise RouteError('BLOCKED_NORMALIZATION_PROFILE', 'Нужен полный явный профиль нормализации модели.')
    core = unit['grid']['core_source_z']; master = unit['grid']['master_source_z']
    expected = list(range(max(master[0], core[0]-2), min(master[-1], core[-1]+2)+1))
    if unit['grid']['context_source_z'] != expected:
        raise RouteError('BLOCKED_NORMALIZATION_PROFILE', 'Context не совпадает с declared observed halo 2.')
    lo, hi = np.percentile(W.astype(np.float64), [1, 99.8], method='linear')
    if hi <= lo:
        raise RouteError('BLOCKED_NORMALIZATION_DEGENERATE', 'Нулевой диапазон квантилей не является пустой сегментацией.')
    from .training_plan import explicit_normalization
    image = explicit_normalization(W, float(lo), float(hi), clip=policy['clip'])
    return image, dict(policy, actual_P1=float(lo), actual_P99_8=float(hi),
                       support_source_z=expected, support_pixels=int(W.size),
                       bounds_recomputed_on_this_stack=True, TRAIN_numeric_bounds_reused=False)


def validate_plan(plan):
    body = {k: v for k, v in plan.items() if k != 'plan_id'}
    if (plan.get('schema') != SCHEMA or plan.get('plan_id') != identity(body)
            or plan.get('code') != code_hashes() or plan.get('scope') not in (SYN_SCOPE, REAL_SCOPE)
            or len({u['key'] for u in plan['units']}) != len(plan['units'])
            or any(identity({k: v for k, v in u.items() if k != 'key'}) != u['key'] for u in plan['units'])):
        raise RouteError('APPLICATION_PLAN_CHANGED', 'Изменился immutable план, программа или состав задач.')
    for unit in plan['units']:
        model = unit.get('model')
        if model and (identity(model['profile']) != model['profile_sha256'] or model['profile_sha256'] != unit['binding']['profile_sha256']
                      or model['scientific_model_C'] is not False or model['target'] != unit['target']):
            raise RouteError('APPLICATION_MODEL_CHANGED', 'Не совпадают frozen target model/profile.')
        if model:
            expected = engineering_profile(); expected['normalization']['clip'] = model['profile']['normalization']['clip']
            if (model['profile'] != expected or model['scope'] != SYN_SCOPE
                    or identity(model['profile']['normalization']) != model['normalization_policy_sha256']
                    or unit['binding']['checkpoint_sha256'] != model['checkpoint_sha256']
                    or unit['binding']['normalization_policy_sha256'] != model['normalization_policy_sha256']):
                raise RouteError('APPLICATION_PROFILE_INCOMPLETE', 'Профиль не совпадает с frozen инженерным контекстом модели.')
        if not unit['blockers']:
            validate_grid(unit['grid'])
            if plan['scope'] != SYN_SCOPE or unit['data_kind'] != 'SYNTHETIC_DEMONSTRATION':
                raise RouteError('REAL_APPLICATION_NOT_QUALIFIED', 'Научный реальный маршрут ещё не квалифицирован.')


def create_application(project, *, scope, model_id=None, seed=42, reuse=None, wall_seconds=5400):
    if type(wall_seconds) is not int or not 60 <= wall_seconds <= 7200:
        raise RouteError('APPLICATION_PLAN_ARGUMENT', 'Нужно конечное окно применения 60–7200 секунд.')
    if reuse:
        from .application_run import assert_idle
        previous = inside(project.directory, reuse)
        if previous.parent != project.directory/'application_runs':
            raise RouteError('APPLICATION_REUSE_SCOPE', 'Нужна версия применения в этом проекте.')
        assert_idle(previous)
        old_plan = read(previous/'plan.json'); validate_plan(old_plan)
        if old_plan['project_id'] != project.meta('id') or old_plan['scope'] != scope:
            raise RouteError('APPLICATION_PROJECT_MISMATCH', 'История другой копии проекта доступна только для просмотра.')
    if scope == SYN_SCOPE:
        candidates = [m for m in full_model_options(project) if m['id'] == model_id]
        if len(candidates) != 1:
            raise RouteError('APPLICATION_MODEL_REQUIRED', 'Нет выбранного полного frozen SYN checkpoint.')
        units = synthetic_inventory(project, candidates[0], seed)
    elif scope == REAL_SCOPE:
        units = real_inventory(project)
    else:
        raise RouteError('APPLICATION_SCOPE', 'Неизвестная область применения.')
    universe = identity([u['binding'] for u in units]); code = code_hashes()
    for unit in units:
        unit['binding'].update(project_id=project.meta('id'), project_snapshot_sha256=universe,
                               code_runtime_sha256=identity({'code':code,'runtime':(unit.get('model') or {}).get('runtime')}))
        unit['key'] = identity({k: v for k, v in unit.items() if k != 'key'})
    root = project.directory/'application_runs'/str(uuid.uuid4())
    root.mkdir(parents=True, exist_ok=False)
    plan = {'schema': SCHEMA, 'scope': scope, 'run_id': root.name, 'project_id': project.meta('id'),
            'created_at': now(), 'units': units, 'universe_sha256': universe,
            'code': code, 'seed': seed, 'deadline_unix': time.time()+wall_seconds,
            'resources': {'threads': 2, 'RSS_limit': 6*1024**3, 'swap_limit': 2*1024**3,
                          'minimum_available': 256*1024**2, 'minimum_disk': 2*1024**3,
                          'unit_seconds': 1800, 'dtype': 'float32', 'device': 'cpu', 'AMP': False},
            'reuse_from': str(reuse) if reuse else None, 'scientific_model_C': False,
            'CHECK_used_for_tuning': False, 'human_GT_array_access': False}
    plan['plan_id'] = identity(plan)
    validate_plan(plan)
    atomic_json(root/'plan.json', plan)
    atomic_json(root/'control.json', {'intent': 'RUN', 'sequence': 0})
    states = {u['key']: {'state': 'BLOCKED' if u['blockers'] else 'PENDING', 'reasons': u['blockers']} for u in units}
    atomic_json(root/'ledger.json', {'plan_id': plan['plan_id'], 'units': states, 'pending': None})
    atomic_json(root/'run.json', {'run_id': root.name, 'state': 'PENDING', 'plan_id': plan['plan_id'],
                                'expected': len(units), 'units': states, 'scientific_qualification': False})
    project.put('project_application', root.name, {'id': root.name, 'path': str(root.relative_to(project.directory)),
                'state': 'PENDING', 'scope': scope, 'created_at': plan['created_at'], 'plan_id': plan['plan_id']})
    return root


def control_application(root, intent):
    if intent not in ('RUN', 'PAUSE', 'CANCEL'):
        raise RouteError('APPLICATION_CONTROL', 'Недопустимая команда управления.')
    root = Path(root); current = read(root/'control.json'); state = read(root/'run.json')
    if current['intent'] == 'CANCEL' or state['state'] == 'CANCELLED':
        raise RouteError('APPLICATION_CANCELLED', 'Отменённая версия не возобновляется; создайте новую.')
    if intent == 'RUN' and time.time() >= read(root/'plan.json')['deadline_unix']:
        raise RouteError('APPLICATION_DEADLINE', 'Исходный срок истёк; нужна новая версия.')
    atomic_json(root/'control.json', {'intent': intent, 'sequence': current['sequence']+1})
