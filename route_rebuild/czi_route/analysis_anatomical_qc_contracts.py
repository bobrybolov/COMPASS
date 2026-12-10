"""Versioned, channel-selectable diagnostic scene QC (independent of P16).

No decision, cohort, or scientific-qualification authority is produced here.
"""
from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
import math
import re
from pathlib import Path

from .analysis_contracts import file_binding, require, sealed, verify_sealed
from .core import TARGETS, identity

PROFILE = 'compass.anatomical-scene-qc-profile/1'
SCOPE = 'compass.anatomical-scene-qc-scope/1'
EVIDENCE = 'compass.anatomical-scene-qc-evidence/1'
QUEUE = 'compass.anatomical-scene-qc-queue/1'
TRAIN = 'compass.anatomical-scene-qc-train-witness/1'
FORMULA = 'ACQUIRED_CORE_CONTEXT_ANCHOR_NATIVE_RAW_V1'
RANK = 'ASCENDING_AVERAGE_ORDINAL_RANK_ONE_BASED_V1'
GROUPINGS = ('ACQUISITION_STRATIFIED', 'ACQUISITION_ANATOMY_STRATIFIED', 'PROJECT_REPLAY')
MIN_SCENES = 20
DEFAULTS = dict(z_min=3, V_min_um3=100.0, radius_um=6.0, n_min=5, G_max=1,
                p=0.1, S_min=0.75, F_min=0.25, c_min=1.0, L_min=0.5,
                K_min=5, coverage_min=0.8)
RELEASE_KEYS = ('mode', 'model_sha256', 'route', 'method', 'assembly_profile_sha256',
                'inference_profile_sha256')
REASONS = ('FEW_CORE_ANCHORS', 'SPARSE_SUPPORT', 'CROWDED_SHORT_SMALL', 'WEAK_NATIVE_SIGNAL')
GEOMETRY_STATES = ('OBSERVED', 'VALID_EMPTY', 'BLOCKED_INPUT', 'MISSING_CHANNEL',
                   'SELECTED_VARIANT_NOT_RETURNED')


def number(v):
    if type(v) not in (int,float):return False
    try:return math.isfinite(v)
    except OverflowError:return False


def sha(v):
    return isinstance(v, str) and re.fullmatch(r'[0-9a-f]{64}', v) is not None


def nonempty(v):
    return isinstance(v, str) and bool(v.strip())


def thresholds(values):
    require(isinstance(values, dict) and set(values) == set(DEFAULTS),
            'ANATOMICAL_QC_PROFILE', 'Нужен полный набор численных порогов.')
    for k in ('z_min', 'n_min', 'K_min', 'G_max'):
        require(type(values[k]) is int and values[k] >= (0 if k == 'G_max' else 1),
                'ANATOMICAL_QC_PROFILE', 'Недопустимый целочисленный порог.', field=k)
    for k in ('V_min_um3', 'radius_um'):
        require(number(values[k]) and values[k] > 0, 'ANATOMICAL_QC_PROFILE',
                'Нужен положительный физический порог.', field=k)
    for k in ('S_min', 'F_min', 'L_min', 'coverage_min'):
        require(number(values[k]) and 0 <= values[k] <= 1, 'ANATOMICAL_QC_PROFILE',
                'Доля должна находиться в [0,1].', field=k)
    require(number(values['p']) and 0 < values['p'] <= 0.5 and number(values['c_min']),
            'ANATOMICAL_QC_PROFILE', 'Недопустимый процентиль или контраст.')
    # Uniform JSON number representation produces a stable profile identity.
    return {k: int(values[k]) if k in ('z_min', 'n_min', 'K_min', 'G_max')
            else float(values[k]) for k in DEFAULTS}


def make_profile(target, *, z_step_um=2.5, route='SLICE_2D_STITCH_ANISOTROPIC',
                 grouping='ACQUISITION_STRATIFIED', values=None, train_witness=None,
                 basis=None):
    """Create an explicit provisional profile. Never choose thresholds on CHECK.

    A different Z sampling must be explicitly specified together with a full
    threshold vector. A copied TH template for another target is provisional.
    """
    require(target in TARGETS and nonempty(route) and grouping in GROUPINGS
            and number(z_step_um) and z_step_um > 0, 'ANATOMICAL_QC_PROFILE',
            'Выберите канал, маршрут, группировку и физический Z-шаг.')
    require(values is not None or z_step_um == 2.5, 'ANATOMICAL_QC_PROFILE',
            'Для другого Z-шага явно задайте все пороги.')
    values = thresholds(deepcopy(DEFAULTS if values is None else values))
    if train_witness is not None:
        validate_train_witness(train_witness)
        require(train_witness['target'] == target
                and train_witness['z_step_um'] == float(z_step_um),
                'ANATOMICAL_QC_TRAIN_SCOPE', 'TRAIN другого канала или Z-шага.')
        train_witness = deepcopy(train_witness)
        basis = basis or 'OWNER_PROFILE_WITH_TRAIN_WITNESS'
    else:
        basis = basis or ('TH_EXPLORATORY_START' if values == DEFAULTS and target == TARGETS[0]
                          and z_step_um == 2.5 else
                          'TH_TEMPLATE_COPIED_PROVISIONAL' if values == DEFAULTS and z_step_um == 2.5
                          else 'EXPLICIT_THRESHOLDS_NO_TRAIN')
    require(nonempty(basis), 'ANATOMICAL_QC_PROFILE', 'Не указано происхождение порогов.')
    return validate_profile(sealed(dict(schema=PROFILE, target=target, formula=FORMULA,
        rank=RANK, grouping=grouping, minimum_scenes=MIN_SCENES, thresholds=values,
        applicable_grid=dict(axes='ZYX', z_step_um=float(z_step_um),
                             coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF'),
        route=route, units=dict(volume='um3', distance='um', z='acquired_planes',
                               contrast='1', fraction='1', density='records/mm3'),
        basis=basis, train_witness=train_witness, train_state='AVAILABLE' if train_witness else 'NOT_AVAILABLE',
        state='PROVISIONAL', CHECK_used=False, scientific_qualification=False,
        automatic_exclusion=False)))


def validate_profile(value):
    verify_sealed(value, PROFILE)
    require(value.get('target') in TARGETS and value.get('formula') == FORMULA
            and value.get('rank') == RANK and value.get('grouping') in GROUPINGS
            and value.get('minimum_scenes') == MIN_SCENES and value.get('state') == 'PROVISIONAL'
            and value.get('CHECK_used') is False and value.get('scientific_qualification') is False
            and value.get('automatic_exclusion') is False and nonempty(value.get('route'))
            and nonempty(value.get('basis')), 'ANATOMICAL_QC_PROFILE', 'Неизвестный контракт профиля.')
    g = value.get('applicable_grid') or {}
    require(g.get('axes') == 'ZYX' and g.get('coordinate_convention') == 'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF'
            and number(g.get('z_step_um')) and g['z_step_um'] > 0,
            'ANATOMICAL_QC_PROFILE', 'Не задан физический Z-шаг.')
    require(value.get('units') == dict(volume='um3', distance='um', z='acquired_planes',
                contrast='1', fraction='1', density='records/mm3')
            and thresholds(value.get('thresholds')) == value['thresholds'],
            'ANATOMICAL_QC_PROFILE', 'Неизвестные единицы или пороги.')
    t = value.get('train_witness')
    require(value.get('train_state') == ('AVAILABLE' if t is not None else 'NOT_AVAILABLE'),
            'ANATOMICAL_QC_PROFILE', 'Статус TRAIN не соответствует доказательству.')
    if t is not None:
        validate_train_witness(t)
        require(t['target'] == value['target'] and t['z_step_um'] == g['z_step_um'],
                'ANATOMICAL_QC_TRAIN_SCOPE', 'TRAIN другого канала или Z-шага.')
    return value


def validate_train_witness(value):
    verify_sealed(value, TRAIN)
    require(value.get('target') in TARGETS and nonempty(value.get('project_id'))
            and number(value.get('z_step_um')) and value['z_step_um'] > 0
            and value.get('role') == 'TRAIN' and value.get('CHECK_used') is False
            and value.get('scientific_qualification') is False,
            'ANATOMICAL_QC_TRAIN_SCOPE', 'Разрешена только закреплённая TRAIN-опора.')
    refs = value.get('references')
    require(isinstance(refs, list) and refs and all(isinstance(r, dict)
            and r.get('role') == 'TRAIN' and r.get('target') == value['target']
            and r.get('project_id') == value['project_id'] and nonempty(r.get('scene_id'))
            and sha(r.get('reference_id')) and isinstance(r.get('bindings'), list)
            and bool(r['bindings']) for r in refs)
            and len({r['scene_id'] for r in refs}) == len(refs),
            'ANATOMICAL_QC_TRAIN_SCOPE', 'Неполный или повторный TRAIN roster.')
    for r in refs:
        validate_bindings(r['bindings'])
        require(all(type(r.get(k)) is int for k in ('N_ids','N_complete','K'))
                and 0<=r['K']<=r['N_complete']<=r['N_ids'],
                'ANATOMICAL_QC_TRAIN_SCOPE','Некорректный знаменатель TRAIN reference.')
    N,E,K=(sum(r[k] for r in refs) for k in ('N_ids','N_complete','K'))
    hist=value.get('occupied_planes_histogram');vol=value.get('volume_um3') or {};photo=value.get('contrast') or {}
    q=[vol.get(k) for k in ('Q10','median','Q90')]
    require(value.get('environment_kind') in ('REAL','SYNTHETIC')
            and value.get('auto_profile_applied') is False and value.get('N_ids')==N and value.get('N_complete')==E
            and isinstance(hist,dict) and all(isinstance(k,str) and re.fullmatch(r'[1-9][0-9]*',k) and type(n) is int and n>0 for k,n in hist.items())
            and sum(hist.values())==E and vol.get('count')==E and vol.get('quantile')=='LINEAR'
            and (all(number(x) and x>0 for x in q) and q==sorted(q) if E else q==[None]*3)
            and value.get('suggested_V_min_um3')==q[0]
            and value.get('proposal_state')==('REVIEW_REQUIRED' if E else 'INSUFFICIENT_TRAIN_SUPPORT')
            and photo.get('K')==K and photo.get('complete')==E and photo.get('coverage')==(K/E if E else None)
            and photo.get('state')==('OBSERVED' if K else 'NOT_AVAILABLE'),
            'ANATOMICAL_QC_TRAIN_SCOPE','Не согласованы признаки, охват и proposal TRAIN.')
    return value


def grid_facts(grid):
    """Validate acquired lattice metadata without reading W/display or any images."""
    require(isinstance(grid, dict) and grid.get('axes') == 'ZYX'
            and grid.get('coordinate_convention') == 'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',
            'ANATOMICAL_QC_GRID', 'Нужна исходная физическая сетка ZYX.')
    p, origin = grid.get('spacing_zyx_um'), grid.get('origin_xyz_um')
    shape, z, core = grid.get('shape_yx'), grid.get('context_source_z'), grid.get('core_source_z')
    require(isinstance(p, list) and len(p) == 3 and all(number(v) and v > 0 for v in p)
            and isinstance(origin, list) and len(origin) == 3 and all(number(v) for v in origin)
            and isinstance(shape, list) and len(shape) == 2
            and all(type(v) is int and v > 0 for v in shape)
            and isinstance(z, list) and isinstance(core, list) and bool(z) and bool(core)
            and all(type(v) is int and v >= 0 for v in z + core)
            and z[-1] - z[0] + 1 == len(z) and core[-1] - core[0] + 1 == len(core)
            and all(b == a + 1 for a,b in zip(z,z[1:]))
            and all(b == a + 1 for a,b in zip(core,core[1:]))
            and z[0] <= core[0] <= core[-1] <= z[-1], 'ANATOMICAL_QC_GRID',
            'Нужны точные приобретённые Z и корректные физические размеры.')
    voxel = math.prod(p)
    cap = len(core) * math.prod(shape)
    require(number(voxel) and voxel > 0 and number(voxel * cap)
            and all(number(origin[i] + p[2-i] * n) for i,n in
                    enumerate([shape[1], shape[0], z[-1]+1])),
            'ANATOMICAL_QC_GRID', 'Непредставимые физические размеры.')
    return dict(voxel_um3=voxel, core_voxels_max=cap,
                context_voxels_max=len(z)*math.prod(shape), relative_core=[i-z[0] for i in core])


def compatible_grid(profile, grid):
    facts = grid_facts(grid)
    require(grid['spacing_zyx_um'][0] == profile['applicable_grid']['z_step_um'],
            'ANATOMICAL_QC_GRID_PROFILE', 'Для другого приобретённого Z-шага нужен свой профиль.')
    return facts


def lattice_index(coordinate, origin, pitch):
    """Half-open acquired voxel containing a stored physical bbox anchor.

    Snap only roundoff at an integer edge (several arithmetic ulps), not
    a physical tolerance or a changed counting-frame definition.
    """
    q=(coordinate-origin)/pitch
    require(number(q),'ANATOMICAL_QC_GRID','Невычислимая координата сетки.')
    edge=round(q)
    if abs(q-edge)<=8*math.ulp(q):q=edge
    return math.floor(q)


def threshold_voxels(grid, threshold_um3):
    """Compare integer voxels to the explicitly declared decimal physical pitch."""
    voxel = math.prod(Fraction(str(v)) for v in grid['spacing_zyx_um'])
    return math.ceil(Fraction(str(threshold_um3)) / voxel)


def volume_voxels(value, grid, *, maximum, positive=False):
    """An archived exact acquired-lattice volume must reconcile with integer voxels."""
    require(number(value) and value >= 0, 'ANATOMICAL_QC_GEOMETRY', 'Неверный объём.')
    vv = grid_facts(grid)['voxel_um3']
    ratio=value/vv
    require(number(ratio),'ANATOMICAL_QC_GEOMETRY','Число acquired вокселей непредставимо.')
    n = round(ratio)
    # Geometry volume is redundant evidence, not the floating threshold operand.
    # The tolerance absorbs float summation/footprint arithmetic, not fractions
    # of a voxel (including for very small physical voxel sizes).
    require((not positive or n > 0) and 0 <= n <= maximum
            and abs(ratio-n) <= min(1e-3, max(1e-6, 1e-10*n)),
            'ANATOMICAL_QC_GEOMETRY', 'Объём не согласуется с целыми acquired вокселями.')
    return int(n)


def normalize_release(value):
    require(isinstance(value, dict) and set(value) == set(RELEASE_KEYS)
            and all(nonempty(value[k]) for k in ('mode', 'route', 'method'))
            and all(value[k] is None or sha(value[k]) for k in
                    ('model_sha256', 'assembly_profile_sha256', 'inference_profile_sha256')),
            'ANATOMICAL_QC_RELEASE', 'Неверная поканальная identity выпуска.')
    return deepcopy(value)


def make_scope(*, project_id, plan_id, generation_id, target, roster, release,
               environment_kind, source_kind='ANALYSIS_RUN', source_binding=None, source_revision=None):
    require(target in TARGETS and nonempty(project_id) and sha(plan_id) and sha(generation_id)
            and environment_kind in ('REAL', 'SYNTHETIC')
            and source_kind in ('ANALYSIS_RUN', 'ARCHIVED_ARTICLE_REPLAY', 'SYNTHETIC_FIXTURE'),
            'ANATOMICAL_QC_SCOPE', 'Нужен один адресованный проект, выпуск и канал.')
    require(source_kind != 'SYNTHETIC_FIXTURE' or environment_kind == 'SYNTHETIC',
            'ANATOMICAL_QC_SCOPE', 'Синтетический fixture не является реальными данными.')
    require(isinstance(roster, (list,tuple)) and roster and all(isinstance(r,dict)
            and set(r) == {'scene_id','unit_key'} and nonempty(r['scene_id'])
            and (r['unit_key'] is None or nonempty(r['unit_key'])) for r in roster),
            'ANATOMICAL_QC_ROSTER', 'Нужен полный roster сцен выбранного проекта.')
    rows = sorted(deepcopy(list(roster)), key=lambda r:r['scene_id'])
    keys = [r['unit_key'] for r in rows if r['unit_key'] is not None]
    require(len({r['scene_id'] for r in rows}) == len(rows) and len(set(keys)) == len(keys),
            'ANATOMICAL_QC_ROSTER', 'Повтор сцены или единицы.')
    require(source_revision is None or sha(source_revision),'ANATOMICAL_QC_SCOPE','Неверная редакция источника.')
    require(source_kind!='ANALYSIS_RUN' or sha(source_revision),'ANATOMICAL_QC_SCOPE','Не закреплена редакция Analysis ledger.')
    if source_binding is not None:
        validate_bindings([source_binding])
    require(source_kind == 'SYNTHETIC_FIXTURE' or source_binding is not None,
            'ANATOMICAL_QC_SCOPE', 'Нет закреплённого источника roster.')
    return sealed(dict(schema=SCOPE, project_id=project_id, plan_id=plan_id,
              generation_id=generation_id, target=target, biological_n=1,
              roster=rows, roster_id=identity(rows), release=normalize_release(release),
              environment_kind=environment_kind, source_kind=source_kind,
              source_binding=source_binding, source_revision=source_revision, scientific_qualification=False))


def validate_scope(scope):
    verify_sealed(scope,SCOPE)
    expected = make_scope(**{k:scope.get(k) for k in
        ('project_id','plan_id','generation_id','target','roster','release',
         'environment_kind','source_kind','source_binding','source_revision')})
    require(scope == expected, 'ANATOMICAL_QC_SCOPE', 'Подменён roster или identity выпуска.')
    return scope


def check_scope_profile(scope, profile):
    require(scope['target'] == profile['target'] and scope['release']['route'] == profile['route'],
            'ANATOMICAL_QC_PROFILE_SCOPE', 'Профиль другого канала или маршрута.')
    if profile['train_witness']:
        require(profile['train_witness']['project_id'] == scope['project_id'],
                'ANATOMICAL_QC_TRAIN_SCOPE', 'TRAIN другого проекта.')


def typed_binding(path, role, *, expected_sha256=None, media_type='application/json'):
    binding = file_binding(path)
    require(expected_sha256 is None or binding['sha256'] == expected_sha256,
            'ANATOMICAL_QC_SOURCE_CHANGED', 'Не совпала контрольная сумма источника.')
    return dict(binding, role=role, media_type=media_type)


def validate_bindings(bindings):
    require(isinstance(bindings, list), 'ANATOMICAL_QC_BINDING', 'Неизвестный список доказательств.')
    for b in bindings:
        require(isinstance(b,dict) and nonempty(b.get('role')) and nonempty(b.get('media_type'))
                and nonempty(b.get('path')) and sha(b.get('sha256'))
                and type(b.get('bytes')) is int and b['bytes'] >= 0,
                'ANATOMICAL_QC_BINDING', 'Неполная типизированная привязка файла.')
    return bindings


def ordered_bindings(bindings):
    validate_bindings(list(bindings))
    # Multiple roles for identical content may be meaningful; order is not.
    unique = {identity(b):deepcopy(b) for b in bindings}
    return [unique[k] for k in sorted(unique)]
