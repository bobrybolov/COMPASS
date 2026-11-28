"""Required RANK3 evidence, checked before queuing or loading a model.

Missing experimental evidence remains missing. This module validates supplied
frozen nominations; it never derives them from baseline predictions or GT.
"""
from pathlib import Path
import math
from zipfile import BadZipFile

import numpy as np

from .core import RouteError, TARGETS, file_hash

COMPACT_LOG_CAPABILITY = 'COMPACT_LOG_NOMINATIONS_V1'


def require_server_capability(snapshot):
    from .remote_contracts import require
    require(snapshot is not None and COMPACT_LOG_CAPABILITY in snapshot.get('capabilities', []),
            'SCORING_SERVER_UPGRADE_REQUIRED',
            'Сервер не поддерживает независимые LoG-номинации для C. Обновите COMPASS на сервере перед запуском пригодности; существующие результаты доступны для чтения.')


def is_scoring_request(request):
    if not isinstance(request, dict):
        return False
    if request.get('operation') == 'SUITABILITY_RANK3':
        return True
    cases = request.get('cases')
    if isinstance(cases, list) and cases and all(isinstance(c, dict) and isinstance(c.get('profile'), dict) and
            c['profile'].get('schema') == 'czi-route.scoring-profile/1' for c in cases):
        return True
    return any(is_scoring_request(u.get('request')) for u in request.get('units', []) if isinstance(u, dict))


def nomination_settings(profile):
    if (not isinstance(profile, dict) or
            profile.get('schema') != 'czi-route.scoring-profile/1' or
            not isinstance(profile.get('targets'), dict) or
            set(profile['targets']) != set(TARGETS)):
        raise RouteError('FROZEN_SCORING_PROFILE_REQUIRED', 'Нужен замороженный профиль трёх target.')
    if profile.get('probe_set') != 'FULL8':
        raise RouteError('FULL8_REQUIRED', 'Нужен закреплённый FULL8 профиль.')
    required = {'working_spacing_um', 'cellprob_threshold', 'flow_threshold',
                'dynamics_iterations', 'profile_id'}
    if profile.get('automatic_nominations') is not None:
        raise RouteError('RECOVERY_PROFILE_NOT_PRODUCT',
                         'Исторический профиль восстановления C требует отдельного frozen replay, а не нового FULL8-запуска.')
    for target in TARGETS:
        settings = profile['targets'][target]
        if not isinstance(settings, dict) or not required.issubset(settings):
            raise RouteError('SCORING_PARAMETERS_MISSING', 'Профиль не фиксирует параметры baseline.', target=target)
        path, sha = settings.get('compact_nomination_masks'), settings.get('compact_nomination_sha256')
        declared = path is not None or sha is not None
        if declared and (not isinstance(path, str) or not path or not isinstance(sha, str) or
                len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha)):
            raise RouteError('COMPACT_NOMINATIONS_REQUIRED',
                'Для внешних номинаций нужны и файл, и SHA-256; автоматический LoG выбирается при отсутствии обоих полей.', target=target)
        for key in ('working_spacing_um', 'cellprob_threshold', 'flow_threshold'):
            value = settings[key]
            if type(value) not in (int, float) or not math.isfinite(value):
                raise RouteError('SCORING_PARAMETERS_MISSING', 'Неконечные параметры baseline.', target=target)
        if settings['working_spacing_um'] <= 0 or settings['flow_threshold'] < 0 or type(settings['dynamics_iterations']) is not int or settings['dynamics_iterations'] <= 0:
            raise RouteError('SCORING_PARAMETERS_MISSING', 'Неверные физический шаг, flow threshold или число итераций.', target=target)
    from .compact_nomination import resolve_profile
    resolve_profile(profile)  # Validates per-target frozen policy and score IDs without mutating the caller.
    return profile['targets']


def load_nominations(profile, scene, resolve=Path):
    """Read hash-pinned native ZYX masks once; explicit empty masks are valid."""
    settings = nomination_settings(profile)
    shape_yx, source_z = scene.get('shape_yx'), scene.get('source_z')
    if (not isinstance(shape_yx, (list, tuple)) or len(shape_yx) != 2 or
            not all(type(n) is int and n > 0 for n in shape_yx) or
            not isinstance(source_z, list) or not source_z or
            not all(type(z) is int and z >= 0 for z in source_z) or
            source_z != sorted(set(source_z))):
        raise RouteError('NOMINATION_GRID_REQUIRED', 'Нужны нативная форма YX и точный порядок source Z.')
    shape = (len(source_z), *shape_yx)
    spacing = scene.get('spacing_xyz_um')
    if (not isinstance(spacing, (list, tuple)) or len(spacing) != 3 or
            any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in spacing[:2])):
        raise RouteError('NOMINATION_GRID_REQUIRED', 'Для физических LoG-номинаций нужны положительные шаги X/Y в мкм.')
    result = {}
    for target in TARGETS:
        item = settings[target]
        if not item.get('compact_nomination_masks'):
            result[target] = None
            continue
        path = Path(resolve(item['compact_nomination_masks']))
        try:
            if not path.is_file() or file_hash(path) != item['compact_nomination_sha256']:
                raise RouteError('NOMINATION_LINEAGE_MISMATCH', 'Не совпал SHA-256 frozen compact nominations.', target=target)
            with np.load(path, allow_pickle=False) as archive:
                if 'masks' not in archive.files:
                    raise RouteError('NOMINATION_ARRAY_MISSING', 'В NPZ отсутствует массив masks.', target=target)
                masks = archive['masks']
                if masks.shape != shape or masks.dtype.kind not in 'bui' or np.any(masks < 0):
                    raise RouteError('NOMINATION_GRID_MISMATCH', 'Номинации должны быть неотрицательными целыми масками на нативной сетке ZYX.',
                                     target=target, expected_shape=list(shape), observed_shape=list(masks.shape), dtype=str(masks.dtype))
                result[target] = masks > 0
                if 'regions_z_yxryrx' in archive.files:
                    regions=archive['regions_z_yxryrx']
                    if (regions.ndim!=2 or regions.shape[1]!=5 or regions.dtype.kind!='f' or
                            not np.isfinite(regions).all() or np.any(regions[:,3:]<=0) or
                            not np.isin(regions[:,0],source_z).all() or np.any(regions[:,1:3] < -.5) or
                            np.any(regions[:,1:3] >= np.asarray(shape_yx)-.5)):
                        raise RouteError('NOMINATION_REGIONS_INVALID','Не совпали native LoG regions.',target=target)
                    expected=dict(scene_id=scene['id'],source_sha256=scene['source_sha256'],target=target)
                    if (any(k not in archive.files or archive[k].shape!=() or archive[k].item()!=v for k,v in expected.items()) or
                            'source_z' not in archive.files or archive['source_z'].tolist()!=source_z):
                        raise RouteError('NOMINATION_SCENE_MISMATCH','Номинации относятся к другой сцене, RAW или target.',target=target)
                    result[target]=dict(masks=masks>0,regions_z_yxryrx=regions)
        except (OSError, ValueError, EOFError, KeyError, BadZipFile) as error:
            raise RouteError('NOMINATION_FILE_INVALID', 'Не удалось прочитать frozen compact nominations.', target=target) from error
    return result


def require_frozen_profile(profile):
    settings = nomination_settings(profile)
    for target,item in settings.items():
        if not item.get('compact_nomination_masks') and not item.get('compact_nomination_profile'):
            raise RouteError('SCORING_PROFILE_NOT_PINNED',
                             'Перед отправкой закрепите per-target LoG-профиль новым клиентом COMPASS.',target=target)


def check_remote_request(request, files, resolve):
    """Validate direct and EXECUTE_UNITS requests before server DB mutation."""
    from .remote_contracts import RemoteError, relative, require
    if 'units' in request:
        require(request.get('operation') == 'SUITABILITY_RANK3')
        for unit in request['units']:
            check_remote_request(unit['request'], files, resolve)
        return
    require(isinstance(request.get('cases'), list) and bool(request['cases']))
    try:
        for case in request['cases']:
            require_frozen_profile(case.get('profile'))
            targets = nomination_settings(case.get('profile'))
            names = [request.get('base_checkpoint'), case.get('file_path')]
            names += [targets[t]['compact_nomination_masks'] for t in TARGETS if targets[t].get('compact_nomination_masks')]
            for name in names:
                relative(name)
                require(name in files, 'SCORING_INPUT_CLOSURE', 'Обязательный вход пригодности отсутствует в frozen closure.', file=name)
            for t in TARGETS:
                item = targets[t]
                if not item.get('compact_nomination_masks'):continue
                require(files[item['compact_nomination_masks']] == item['compact_nomination_sha256'],
                        'NOMINATION_LINEAGE_MISMATCH', 'SHA-256 номинаций отличается от frozen closure.', target=t)
            load_nominations(case['profile'], case['scene'], resolve)
    except RouteError as error:
        raise RemoteError(error.code, str(error), **error.details) from error


def numeric_completeness(rows, expected_rows=None):
    """Derived view for new and legacy reports, independent of file coverage."""
    expected = len(rows) if expected_rows is None else expected_rows
    def numeric(x):
        return type(x) in (int, float) and math.isfinite(x) and 0 <= x <= 100
    q = sum(numeric(r.get('Q3')) for r in rows)
    h = sum(numeric(r.get('H3')) for r in rows)
    keys = [(r.get('scene_key'), r.get('target')) for r in rows]
    valid_keys = all(isinstance(s, str) and s and t in TARGETS for s,t in keys)
    scenes = {}
    if valid_keys:
        for s,t in keys:
            scenes.setdefault(s,set()).add(t)
    roster = bool(type(expected) is int and expected > 0 and len(rows) == expected and
                  valid_keys and len(set(keys)) == len(keys) and expected == 3*len(scenes) and
                  all(targets == set(TARGETS) for targets in scenes.values()))
    missing = sum(o.get('reasons', {}).get('C') == 'COMPACT_NOMINATION_EXCLUSIONS_UNAVAILABLE'
                  for r in rows for p in r.get('planes', []) for o in p.get('objects', []))
    state = ('NUMERIC_COMPLETE' if roster and q == h == expected else
             'Q3_ONLY_NO_H3' if roster and q == expected and h == 0 else
             'NUMERIC_PARTIAL' if q or h else 'NUMERIC_UNAVAILABLE')
    return dict(state=state, expected_rows=expected, observed_rows=len(rows),
                numeric_Q3=q, numeric_H3=h, unique_roster_complete=roster,
                objects_missing_nomination_evidence=missing, scientific_qualification=False)
