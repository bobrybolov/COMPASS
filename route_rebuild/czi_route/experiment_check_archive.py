"""Recompute historical CHECK measurements from verified selective returns."""
from itertools import groupby
from math import isclose
from pathlib import Path

import numpy as np

from . import xy_volume_check as GT, xy_volume_input as XY, xy_volume_runtime as Volume
from .analysis_contracts import file_binding, read, sealed, verify_sealed
from .core import RouteError, TARGETS, file_hash
from .remote_contracts import RemoteError, digest, identifier, require, sha256
from .remote_receive import file_identity, safe_path
from .transfer_metrics import aggregate_sources, volume_metrics
from .xy_protocol import ADAPTIVE, FIXED
from .xy_volume_profiles import METHODS

SCHEMA = 'compass.experiment-check-archive-audit/1'
ADDRESS = ('scene_id', 'target', 'mode', 'method')
SELECTIVE = 'compass.operator-selective-return/1'
RECOVERY_SCHEMA = 'compass.operator-frozen-check-input/1'


def _part(root, name, expected=None):
    path = safe_path(root, name)
    if not path.is_file():
        raise FileNotFoundError(name)
    if expected is not None:
        require(file_hash(path) == sha256(expected), 'CHECK_ARCHIVE_SHA',
                'Контрольная сумма архивного файла изменилась.', file=name)
    return path


def _indexed(root, files, name, expected=None):
    if name not in files:
        raise FileNotFoundError(name)
    item = files[name]
    require(expected is None or item['sha256'] == expected, 'CHECK_ARCHIVE_SHA',
            'Индекс возврата расходится с исходным манифестом.', file=name)
    path = _part(root, name, item['sha256'])
    require(path.stat().st_size == item['bytes'], 'CHECK_ARCHIVE_SHA',
            'Размер файла расходится с индексом возврата.', file=name)
    return path


def _plan(root):
    path = _part(root, 'plan.json')
    expected = file_hash(path)
    value = read(path)
    require(value['schema'] == 'compass.xy-volume-plan/1' and value['scope'] == 'CHECK'
            and value['CHECK_used_to_select'] is False and value['biological_n'] == 1
            and value['environment_kind'] in ('REAL', 'SYNTHETIC')
            and read(_part(root, 'plan-commit.json')) == {'sha256': expected},
            'CHECK_ARCHIVE_PLAN', 'Нужен закреплённый архивный план CHECK.')
    identifier(value['project_id'])
    rows = value['units']
    require(0 < len(rows) <= 4 * len(TARGETS) * 3 * len(METHODS), 'CHECK_ARCHIVE_ROSTER',
            'Исходный план не содержит допустимый состав CHECK.')
    for row in rows:
        require(row['target'] in TARGETS and row['mode'] in ('BASE', FIXED, ADAPTIVE)
                and row['method'] in METHODS and digest({k: row[k] for k in ADDRESS}) == row['key'],
                'CHECK_ARCHIVE_ROSTER', 'Изменён адрес строки CHECK.')
        identifier(row['scene_id'])
    require(len({row['key'] for row in rows}) == len(rows), 'CHECK_ARCHIVE_ROSTER',
            'В исходном плане повторяется строка CHECK.')
    for _, group in groupby(sorted(rows, key=_variant), key=_variant):
        require(len(list(group)) == 4, 'CHECK_ARCHIVE_ROSTER',
                'Вариант должен сохранять четыре CHECK, включая ожидающие поля.')
    return value, expected


def _variant(row):
    return row['target'], row['mode'], row['method']


def _read_return(root, plan, plan_sha):
    index = _part(root, 'RETURN_INDEX.json')
    value = read(index)
    require(value['schema'] == SELECTIVE, 'CHECK_ARCHIVE_INDEX',
            'Выберите архив с индексом выборочного возврата CHECK.')
    files = value['files']
    _indexed(root, files, 'check/plan.json', plan_sha)
    require(read(_indexed(root, files, 'check/plan-commit.json')) == {'sha256': plan_sha},
            'CHECK_ARCHIVE_PLAN', 'Возврат относится к другой редакции плана.')
    report_name = 'check/report.json'
    commit_name = 'check/report-commit.json'
    origin = {'index_sha256': file_hash(index), 'plan_sha256': plan_sha, 'original_report_sha256': None}
    if not any(name in files or safe_path(root, name).exists() for name in (report_name, commit_name)):
        return files, None, origin
    commit = read(_indexed(root, files, commit_name))
    require(commit['schema'] == 'compass.xy-volume-report-commit/1', 'CHECK_ARCHIVE_REPORT',
            'Неизвестная версия исходного отчёта.')
    path = _indexed(root, files, report_name, commit['files']['report.json'])
    report = read(path)
    require(report['schema'] == 'compass.xy-volume-report/1' and report['scope'] == 'CHECK'
            and report['plan_sha256'] == plan_sha and report['CHECK_used_to_select'] is False
            and report['scientific_qualification'] is False
            and all(report[k] == plan[k] for k in ('project_id', 'environment_kind', 'biological_n')),
            'CHECK_ARCHIVE_REPORT', 'Исторический отчёт закреплён за другими CHECK.')
    rows = {r['key']: r for r in report['rows']}
    require(len(rows) == len(report['rows']) and set(rows) == {r['key'] for r in plan['units']},
            'CHECK_ARCHIVE_ROSTER', 'Состав исходного отчёта расходится с планом.')
    return files, rows, {**origin, 'original_report_sha256': file_hash(path)}


class _Recovery:
    def __init__(self, path):
        self.path = Path(path) if path else None
        self.sources = None
        self.source_sha = None
        self.last = None

    def _load(self):
        if self.path is None:
            self.sources = {}
            return
        self.source_sha = file_hash(self.path)
        value = read(self.path)
        require(value['schema'] == RECOVERY_SCHEMA and value['evaluation_only'] is True,
                'CHECK_ARCHIVE_W', 'Выберите закреплённую подготовку W для CHECK.')
        sources = {s['scene_key']: s for s in value['sources']}
        require(len(sources) == len(value['sources']), 'CHECK_ARCHIVE_W',
                'В источнике подготовки повторяется сцена CHECK.')
        self.sources = sources

    def image(self, source):
        if self.sources is None:
            self._load()
        scene, target = source['scene_id'], source['target']
        recorded = self.sources.get(scene)
        if recorded is None:
            raise RouteError('WAIT_ARCHIVE_W', 'Для этой сцены отсутствует исходная подготовка W.')
        task = recorded['targets'][target]['task']
        preparation = recorded['preparation_manifest']['sha256']
        require(recorded['role'] in ('CHECK', 'CHECK_DEVELOPMENT')
                and task['scene_key'] == scene and task['target'] == target
                and task['channel_index'] == TARGETS.index(target)
                and task['role'] == recorded['role']
                and preparation == source['provenance']['preparation_sha256'],
                'CHECK_ARCHIVE_W', 'Исходная подготовка относится к другой сцене, каналу или редакции.')
        key = (scene, target)
        if self.last is None or self.last[0] != key:
            image, _, geometry = XY.image_only(self.path, recorded, target)
            self.last = key, image, geometry
        _, image, geometry = self.last
        require(geometry == source['grid'], 'CHECK_ARCHIVE_W', 'Восстановленная W имеет другую физическую сетку.')
        return image


def _same_measurement(original, recalculated):
    if type(original) is not type(recalculated):
        return False
    if isinstance(original, dict):
        return original.keys() == recalculated.keys() and all(
            _same_measurement(original[k], recalculated[k]) for k in original)
    if isinstance(original, list):
        return len(original) == len(recalculated) and all(
            _same_measurement(a, b) for a, b in zip(original, recalculated))
    if isinstance(original, float):
        return isclose(original, recalculated, rel_tol=1e-12, abs_tol=1e-12)
    return original == recalculated


def _logits(part, unit, source):
    """An optional diagnostic sidecar is independent of the volume score."""
    from .analysis_sources import _xy_grid
    from .analysis_xy_qc_contracts import ROUTE, diagnostics
    from .xy_qc_diagnostics import ASSEMBLED_FILES

    files = unit['files']
    if not set(ASSEMBLED_FILES).intersection(files):
        return dict(state='UNAVAILABLE', reason='NOT_RECORDED_IN_UNIT')
    try:
        require(set(ASSEMBLED_FILES) <= set(files), 'QC_DIAGNOSTICS_CLOSURE',
                'Неполное обязательство возврата XY-логитов.')
        parts = {Path(n).name: part(n, files[n]) for n in ASSEMBLED_FILES}
        context = unit['grid']['extent'] == 'OBSERVED_CONTEXT'
        mask_name = 'labels_context.ome.tif' if context else 'labels_core.ome.tif'
        profile = source['provenance']
        metadata = {k: unit[k] for k in ('project_id', 'scene_id', 'target', 'environment_kind')}
        metadata.update(route=ROUTE, grid=_xy_grid(unit['grid']),
                        labels=file_binding(part(mask_name, files[mask_name])),
                        qc_diagnostics=file_binding(parts['manifest.json']),
                        profile_sha256=unit['binding']['profile_sha256'],
                        model_sha256=profile['weights_sha256'],
                        preparation_sha256=profile['preparation_sha256'],
                        prepared_input_sha256=profile['model_input_sha256'], runtime=profile['model_runtime'],
                        inference_profile_sha256=profile['inference_profile_sha256'],
                        model_input_contract_sha256=digest(dict(dtype='float32', axes='ZYX',
                                                               normalization='EXPLICIT_PROJECT_W')))
        original = read(parts['source.json'])
        if original.get('schema') == 'compass.xy-qc-source/1':
            require(original['neutral_sha256'] == unit['binding']['input_sha256'],
                    'QC_DIAGNOSTICS_BINDING', 'Логиты принадлежат другому архивному входу.')
        descriptor, values = diagnostics(metadata)
        require(np.isfinite(values).all(), 'QC_DIAGNOSTICS_INVALID', 'В XY-логитах есть нечисловые значения.')
        return dict(state='VERIFIED', reason=None, origin=descriptor['origin'],
                    sha256=files['qc_diagnostics/cellprob.npy'], profile_state='NOT_EVALUATED')
    except FileNotFoundError as error:
        return dict(state='WAIT_INPUT', reason='WAIT_ARCHIVE_LOGITS', detail=str(error))
    except (RemoteError, RouteError, KeyError, TypeError, ValueError, OSError) as error:
        return dict(state='ERROR', reason=getattr(error, 'code', 'QC_DIAGNOSTICS_INVALID'), detail=str(error))


def _measure(plan, row, archived, inputs, root, files, recovery):
    input_path = _part(inputs, row['input'], row['input_sha256'])
    recovered_w = False

    def restore_image(source):
        nonlocal recovered_w
        recovered_w = True
        return recovery.image(source)

    source, arrays = XY.read_archived_check(input_path, restore_image)
    require(source['project_id'] == plan['project_id'] and source['environment_kind'] == plan['environment_kind']
            and source['role'] == 'CHECK' and all(source[k] == row[k] for k in ADDRESS[:2])
            and source['provenance']['mode'] == row['mode'],
            'CHECK_ARCHIVE_INPUT', 'Модельный вход относится к другой строке CHECK.')
    gt_path = _part(inputs, row['GT'], row['GT_sha256'])
    reference, truth, support = GT.reference(gt_path, source)
    identity = GT.reference_identity(reference)
    folder = '/'.join(('check', *(identifier(row[k]) for k in ADDRESS)))

    def part(name, expected=None):
        return _indexed(root, files, folder + '/' + name, expected)

    unit_path = part('unit.json', archived['unit_sha256'] if archived else None)
    unit = read(unit_path)
    unit_sha = file_hash(unit_path)
    require(unit['schema'] == Volume.SCHEMA
            and read(part('commit.json')) == {'schema': Volume.SCHEMA, 'sha256': unit_sha}
            and all(unit[k] == source[k] for k in ('project_id','scene_id','target','role','environment_kind','grid'))
            and all(unit[k] == row[k] for k in ('mode', 'method'))
            and unit['binding']['input_sha256'] == row['input_sha256']
            and unit['binding']['profile_sha256'] == row['profile_sha256']
            and unit['binding']['calibration_only'] is False,
            'CHECK_ARCHIVE_UNIT', 'Объём относится к другой строке или подготовке CHECK.')
    require(unit['state'] == 'COMPLETE', 'CHECK_ARCHIVE_PARTIAL', 'Сборка не завершена.')
    profile = read(part('profile.json', unit['files']['profile.json']))
    runtime = read(part('runtime.json', unit['files']['runtime.json']))
    require(profile['method'] == row['method'] and profile['environment_kind'] == plan['environment_kind']
            and digest(profile) == row['profile_sha256'] and digest(runtime) == unit['binding']['runtime_sha256'],
            'CHECK_ARCHIVE_PROFILE', 'Профиль или среда сборки расходятся с манифестом.')
    labels_name, support_name = 'labels_core.ome.tif', 'observation_support.ome.tif'
    shape = reference['grid']['shape_zyx']
    paths = [part(name, unit['files'][name]) for name in (labels_name, support_name)]
    stamps = [file_identity(path) for path in paths]
    labels, mask = (XY.stack(path, shape) for path in paths)
    require(stamps == [file_identity(path) for path in paths], 'CHECK_ARCHIVE_SHA',
            'Маска или опора прогноза изменилась во время чтения.')
    xy_labels = arrays['labels'][source['grid']['core_indices']]
    require(labels.dtype == np.uint32 and mask.dtype == np.uint8 and np.array_equal(mask, support)
            and np.array_equal(mask, arrays['observation_support'][source['grid']['core_indices']]),
            'CHECK_ARCHIVE_SUPPORT', 'Прогноз и GT имеют разную опору.')
    require(np.array_equal(labels > 0, xy_labels > 0) if row['method'] in ('G0', 'G1')
            else not np.any((labels > 0) & (xy_labels == 0)), 'CHECK_ARCHIVE_FOOTPRINT',
            'Маска сборки расходится с исходным XY foreground.')
    count = np.count_nonzero(np.unique(labels))
    require(unit['object_count_core'] == count and unit['result'] == ('NONEMPTY' if count else 'EMPTY'),
            'CHECK_ARCHIVE_COUNT', 'Число объектов расходится с манифестом маски.')
    require((np.count_nonzero(np.unique(truth)) + 1) * (count + 1) <= 4_000_000,
            'CHECK_ARCHIVE_RESOURCE', 'Слишком много пар объектов для локальной оценки.')
    score = volume_metrics(truth, labels, support, reference['grid']['spacing_zyx_um'])
    snapshot = dict(
        input_sha256=row['input_sha256'], GT_sha256=row['GT_sha256'], GT_identity=identity,
        grid=source['grid'], profile_sha256=row['profile_sha256'], unit_sha256=unit_sha,
        model_input_sha256=source['provenance']['model_input_sha256'],
        model_runtime=source['provenance']['model_runtime'],
    )
    if archived is not None:
        require(all(archived[k] == snapshot[k] for k in ('input_sha256', 'GT_identity', 'grid',
                    'profile_sha256', 'model_input_sha256', 'model_runtime'))
                and _same_measurement(archived['metrics'], score), 'CHECK_ARCHIVE_METRICS',
                'Исходный отчёт не воспроизводится по принятым маскам и GT.')
    return {**snapshot, 'weights_sha256': source['provenance']['weights_sha256'],
            'preparation_sha256': source['provenance']['preparation_sha256'],
            'assembly_runtime_sha256': unit['binding']['runtime_sha256'], 'metrics': score,
            'prediction_sha256': unit['files'][labels_name], 'support_sha256': unit['files'][support_name],
            'W': dict(state='EXACT_ARRAY_RECOVERY' if recovered_w else 'ORIGINAL_BYTES',
                      original_tiff_sha256=source['files']['image.ome.tif'],
                      recovery_source_sha256=recovery.source_sha if recovered_w else None),
            'original_metrics_verified': archived is not None, 'XY_logits': _logits(part, unit, source)}


def audit(inputs, archive, *, recovery_path=None, boundary=lambda: None, progress=lambda *_: None):
    """Read original snapshots only. The audit cannot admit models or advance releases."""
    inputs, archive = Path(inputs).resolve(strict=True), Path(archive).resolve(strict=True)
    plan, plan_sha = _plan(inputs)
    files, archived_rows, origin = _read_return(archive, plan, plan_sha)
    recovery = _Recovery(recovery_path)
    rows = []
    ordered = sorted(plan['units'], key=lambda r: tuple(r[k] for k in ADDRESS))
    for position, request in enumerate(ordered, 1):
        boundary()
        row = {k: request[k] for k in (*ADDRESS, 'key')}
        archived = archived_rows[row['key']] if archived_rows is not None else None
        try:
            if request['blockers'] or 'GT' not in request:
                raise RouteError('WAIT_ARCHIVE_INPUT', ', '.join(request['blockers']) or 'Нет закреплённой GT.')
            if archived is not None:
                require(all(archived[k] == row[k] for k in ADDRESS), 'CHECK_ARCHIVE_ROSTER',
                        'Исходный отчёт указывает на другую строку CHECK.')
                if archived['state'] != 'COMPLETE':
                    raise RouteError('WAIT_ARCHIVE_RESULT', archived.get('reason') or archived['state'])
            row.update(_measure(plan, request, archived, inputs, archive, files, recovery),
                       state='MEASURED', reason=None, detail=None)
        except FileNotFoundError as error:
            row.update(state='WAIT_INPUT', reason='WAIT_ARCHIVE_FILE',
                       detail=error.filename or str(error), metrics=None)
        except (RemoteError, RouteError, KeyError, TypeError, ValueError, OSError) as error:
            code = getattr(error, 'code', 'CHECK_ARCHIVE_FILE')
            row.update(state='WAIT_INPUT' if code.startswith('WAIT_') else 'ERROR',
                       reason=code, detail=str(error), metrics=None)
        rows.append(row)
        progress(position, len(ordered), f"{row['target']} · {row['scene_id'][:12]}")
    boundary()
    if recovery.sources and recovery.source_sha is not None:
        require(file_hash(recovery.path) == recovery.source_sha, 'CHECK_ARCHIVE_W',
                'Описание исходной подготовки изменилось во время сверки.')
    summaries = []
    for (target, mode, method), group in groupby(sorted(rows, key=_variant), key=_variant):
        group = list(group)
        scores = [dict(source_id=r['scene_id'], state='COMPLETE', metrics=r['metrics'])
                  for r in group if r['state'] == 'MEASURED']
        summaries.append(dict(target=target, mode=mode, method=method,
                              **aggregate_sources(scores, [r['scene_id'] for r in group])))
    return sealed(dict(schema=SCHEMA, state='HISTORICAL', scientific_qualification=False,
                       CHECK_used_to_select=False, biological_n_added=0, project_id=plan['project_id'],
                       environment_kind=plan['environment_kind'], prior_CHECK_exposure=plan['prior_CHECK_exposure'],
                       origin=origin, rows=rows, summaries=summaries))


def verify_audit(value):
    value = verify_sealed(value, SCHEMA)
    require(value['state'] == 'HISTORICAL' and value['scientific_qualification'] is False
            and value['CHECK_used_to_select'] is False and value['biological_n_added'] == 0,
            'CHECK_ARCHIVE_SCOPE', 'Сверка архива сохраняется только как историческое свидетельство.')
    return value


def read_audit(path):
    return verify_audit(read(path))
