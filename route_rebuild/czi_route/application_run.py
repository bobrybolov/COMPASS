"""One P09 writer, whole-unit boundaries, explicit partial denominators."""
from __future__ import annotations

import fcntl
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

from .core import RouteError, atomic_json, atomic_bytes, file_hash
from .datasets import inside
from .application import SCHEMA, read, validate_plan
from .application_outputs import completeness, verify_prediction


def _memory(path):
    return {k: int(v.split()[0])*1024 for k, v in (line.split(':', 1) for line in path.read_text().splitlines() if ':' in line)
            if v.strip().endswith('kB')}


def assert_idle(root):
    stream = (Path(root)/'owner.lock').open('a+b')
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(stream, fcntl.LOCK_UN)
    except BlockingIOError as error:
        raise RouteError('APPLICATION_ALREADY_RUNNING', 'Эта версия уже принадлежит работающему процессу.') from error
    finally:
        stream.close()


def _validate_result(project, unit, result):
    # Reuse/resume must validate actual inputs and weights, even when no model
    # child is needed. Inspecting old predictions in the GUI remains read-only.
    source = inside(project, unit['source']['artifact']['path'])
    if not source.is_file() or file_hash(source) != unit['source']['artifact']['sha256']:
        raise RouteError('APPLICATION_INPUT_CHANGED', 'Изменился frozen W/support завершённой единицы.')
    card = unit['model']; checkpoint = Path(card['checkpoint'])
    if (not checkpoint.is_file() or file_hash(checkpoint) != card['checkpoint_sha256']
            or not (checkpoint.parent/'report.json').is_file()
            or file_hash(checkpoint.parent/'report.json') != card['training_manifest_sha256']):
        raise RouteError('APPLICATION_MODEL_CHANGED', 'Изменились фактические веса или исходный отчёт модели; reuse запрещён.')
    folder = inside(project, result['result_path'])
    if file_hash(folder/'inference_manifest.json') != result['manifest_sha256']:
        raise RouteError('PREDICTION_INTEGRITY_FAILED', 'Изменился завершённый manifest результата.')
    manifest = verify_prediction(folder, unit)
    runtime = manifest.get('execution', {}).get('runtime', {})
    try:
        if any(importlib.metadata.version(name) != version for name,version in runtime.get('versions', {}).items()):
            raise ValueError('package version')
        pins = runtime.get('source_pins', {})
        if pins:
            package = Path(importlib.metadata.distribution('cellpose').locate_file('cellpose'))
            if any(file_hash(package/name) != digest for name,digest in pins.items()):
                raise ValueError('Cellpose source pin')
    except (OSError, ValueError, importlib.metadata.PackageNotFoundError) as error:
        raise RouteError('APPLICATION_RUNTIME_CHANGED', 'Среда не соответствует среде сохранённого предсказания; reuse запрещён.') from error
    return dict(result, flags=manifest['flags'], result=manifest['result'], objects_core=manifest['objects_core'])


def _owned_unit(root, plan, unit, pending, progress):
    attempt = root/'attempts'/str(uuid.uuid4()); attempt.mkdir(parents=True)
    request = {'run_directory': str(root), 'unit_key': unit['key'], 'plan_sha256': file_hash(root/'plan.json')}
    atomic_json(attempt/'request.json', request)
    # A crash anywhere after this cursor cannot authorize an automatic replay.
    pending({'attempt': str(attempt.relative_to(root)), 'unit_key': unit['key']})
    environment = dict(os.environ, MALLOC_ARENA_MAX='2', OMP_NUM_THREADS='2', MKL_NUM_THREADS='2', OPENBLAS_NUM_THREADS='1')
    started = time.monotonic(); samples = []; stop = None
    with (attempt/'worker.log').open('w') as log:
        child = subprocess.Popen([sys.executable, '-B', '-m', 'czi_route.application_step', str(attempt/'request.json')],
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=environment)
        atomic_json(attempt/'owner.json', {'pid': child.pid, 'parent_pid': os.getpid(),
                                         'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                                         'started_at': time.time(), 'unit_key': unit['key']})
        try:
            while child.poll() is None:
                try:
                    memory = _memory(Path('/proc')/str(child.pid)/'status'); system = _memory(Path('/proc/meminfo'))
                except FileNotFoundError:
                    continue
                row = {'seconds': time.monotonic()-started, 'RSS': memory.get('VmRSS', 0),
                       'swap': memory.get('VmSwap', 0), 'available': system['MemAvailable']}
                samples.append(row); limits = plan['resources']
                if time.time() >= plan['deadline_unix'] or row['seconds'] >= limits['unit_seconds']: stop = 'TIME_LIMIT'
                elif row['RSS'] > limits['RSS_limit']: stop = 'RSS_LIMIT'
                elif row['swap'] > limits['swap_limit']: stop = 'SWAP_LIMIT'
                elif row['available'] < limits['minimum_available']: stop = 'SYSTEM_RESERVE_LIMIT'
                if stop:
                    child.terminate()
                    try: child.wait(timeout=10)
                    except subprocess.TimeoutExpired: child.kill(); child.wait(timeout=5)
                    break
                if progress:
                    detail = read(attempt/'progress.json') if (attempt/'progress.json').exists() else {}
                    progress(detail)
                time.sleep(.25)
        finally:
            if child.poll() is None:
                child.terminate()
                try: child.wait(timeout=10)
                except subprocess.TimeoutExpired: child.kill(); child.wait(timeout=5)
    guardian = {'child_exit': child.returncode, 'guard_stop': stop, 'seconds': time.monotonic()-started,
                'max_RSS': max([v['RSS'] for v in samples] or [0]), 'max_swap': max([v['swap'] for v in samples] or [0]),
                'minimum_available': min([v['available'] for v in samples] or [0]), 'unit_key': unit['key']}
    atomic_json(attempt/'guardian.json', guardian)
    if stop:
        raise RouteError('APPLICATION_RESOURCE_LIMIT', 'Собственный model child остановлен ограничителем.', guardian=guardian)
    value = read(attempt/'result.json') if (attempt/'result.json').exists() else {}
    if child.returncode != 0 or value.get('ok') is not True:
        error = value.get('error', {})
        raise RouteError(error.get('code', 'APPLICATION_CHILD_FAILED'), error.get('message', 'Нет успешного terminal result model child.'),
                         guardian=guardian, worker_error=error)
    return dict(value['value'], attempt=str(attempt.relative_to(root)), guardian=guardian)


def _reconcile_pending(root, plan, ledger):
    pending = ledger['pending']
    if not pending:
        return
    attempt = inside(root, pending['attempt'])
    if not (attempt/'guardian.json').exists() or not (attempt/'result.json').exists():
        raise RouteError('APPLICATION_OUTCOME_UNKNOWN', 'Исход прежней попытки не подтверждён. Повторный запуск не выполнен.', attempt=str(attempt))
    guardian, result = read(attempt/'guardian.json'), read(attempt/'result.json')
    if guardian['child_exit'] != 0 or guardian['guard_stop'] is not None or result.get('ok') is not True:
        raise RouteError('APPLICATION_OUTCOME_UNKNOWN', 'Не подтверждён успешный terminal прежней попытки; автоматического replay нет.')
    unit = next(u for u in plan['units'] if u['key'] == pending['unit_key'])
    value = _validate_result(root.parent.parent, unit, result['value'])
    ledger['units'][unit['key']] = dict(value, state='DONE', guardian=guardian, reconciled_terminal_attempt=True)
    ledger['pending'] = None


def _reuse(root, plan, ledger):
    if not plan['reuse_from'] or ledger.get('reuse_checked'):
        return
    previous = inside(root.parent.parent, plan['reuse_from'])
    if previous.parent.name != 'application_runs' or previous == root:
        raise RouteError('APPLICATION_REUSE_SCOPE', 'Reuse относится к другой версии применения в этом проекте.')
    assert_idle(previous)
    old_plan = read(previous/'plan.json'); validate_plan(old_plan)
    if old_plan['project_id'] != plan['project_id'] or old_plan['scope'] != plan['scope']:
        raise RouteError('APPLICATION_PROJECT_MISMATCH', 'Нельзя исполнять результаты другой копии проекта.')
    old = read(previous/'ledger.json')
    for unit in plan['units']:
        saved = old['units'].get(unit['key'])
        if not unit['blockers'] and saved and saved['state'] == 'DONE':
            value = _validate_result(root.parent.parent, unit, saved)
            ledger['units'][unit['key']] = dict(value, state='DONE', reused_from=previous.name)
    ledger['reuse_checked'] = True


def report_run(root, plan, status):
    from .application_report import report_run as publish
    return publish(root, plan, status)


def execute_application(request, progress=None, *, unit_executor=None):
    root = Path(request['run_directory']).resolve(); plan = read(root/'plan.json'); validate_plan(plan)
    if root.name != plan['run_id'] or root.parent.name != 'application_runs':
        raise RouteError('APPLICATION_PLAN_CHANGED', 'Путь не соответствует frozen application run.')
    lock = (root/'owner.lock').open('a+b')
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        lock.close(); raise RouteError('APPLICATION_ALREADY_RUNNING', 'У запуска уже есть writer.') from error
    ledger = read(root/'ledger.json')
    def status(state, detail=None):
        atomic_json(root/'ledger.json', ledger)
        value = {'run_id': root.name, 'state': state, 'plan_id': plan['plan_id'], 'units': ledger['units'],
                 'completeness': completeness(plan['units'], ledger['units']), 'detail': detail,
                 'scientific_qualification': False, 'pending': ledger['pending']}
        atomic_json(root/'run.json', value)
        return value
    try:
        if ledger.get('plan_id') != plan['plan_id'] or set(ledger['units']) != {u['key'] for u in plan['units']}:
            raise RouteError('APPLICATION_LEDGER_CHANGED', 'Не совпал durable состав задач.')
        _reconcile_pending(root, plan, ledger)
        for unit in plan['units']:
            saved = ledger['units'][unit['key']]
            if saved['state'] == 'DONE': _validate_result(root.parent.parent, unit, saved)
        _reuse(root, plan, ledger)
        for unit in plan['units']:
            intent = read(root/'control.json')['intent']
            if intent in ('PAUSE', 'CANCEL'):
                result = status('PAUSED' if intent == 'PAUSE' else 'CANCELLED')
                report_run(root, plan, result); return result
            if time.time() >= plan['deadline_unix']:
                result = status('LIMIT_WALL_TIME'); report_run(root, plan, result); return result
            if ledger['units'][unit['key']]['state'] != 'PENDING':
                continue
            if shutil.disk_usage(root).free < plan['resources']['minimum_disk']:
                result = status('WAITING_STORAGE'); report_run(root, plan, result); return result
            def pending(value):
                ledger['pending'] = value; status('RUNNING', {'unit': unit['name'], 'phase': 'STARTING_CONTEXT'})
            def show(detail):
                status('RUNNING', {'unit': unit['name'], **detail})
                if progress:
                    progress(sum(v['state'] == 'DONE' for v in ledger['units'].values()), len(plan['units']),
                             unit['name']+' · полный 3D-контекст · проходов сети '+str(detail.get('forward_calls', 0)))
            try:
                executor = unit_executor or _owned_unit
                result = executor(root, plan, unit, pending, show)
                result = _validate_result(root.parent.parent, unit, result)
                ledger['units'][unit['key']] = dict(result, state='DONE')
                ledger['pending'] = None; status('RUNNING')
            except RouteError as error:
                ledger['units'][unit['key']] = {'state': 'BLOCKED' if error.code.startswith('BLOCKED_') else 'FAILED',
                                              'reasons': [error.code], 'error': error.as_dict()}
                ledger['pending'] = None
                if error.code == 'APPLICATION_RESOURCE_LIMIT':
                    result = status('LIMIT_RESOURCES'); report_run(root, plan, result); return result
                status('RUNNING')
        result = status(completeness(plan['units'], ledger['units'])['state'])
        report_run(root, plan, result)
        return result
    except Exception as error:
        status('RECOVERY_BLOCKED' if isinstance(error, RouteError) and error.code == 'APPLICATION_OUTCOME_UNKNOWN' else 'FAILED',
               error.as_dict() if isinstance(error, RouteError) else {'message': str(error)})
        raise
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN); lock.close()
