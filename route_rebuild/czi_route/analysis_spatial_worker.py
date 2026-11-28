"""Owned subprocess operations; GUI keeps the only Project/SQLite writer."""
from __future__ import annotations

import ctypes
import json
import os
import select
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

from .analysis_contracts import read, atomic_json, require, verify_sealed


def launch(authority, action, arguments, progress=lambda **kw: None):
    require(action in ('PREPARE', 'RUN', 'EXPORT', 'IMPORT', 'CSV', 'PDF', 'SVG'),
            'SPATIAL_OPERATION', 'Неизвестная операция.')
    if action in ('PREPARE', 'RUN'):
        require(authority is not None, 'SPATIAL_WRITER', 'Для расчёта нужен текущий Project writer.')
    if authority: authority.guard()
    import tempfile
    folder = Path(tempfile.mkdtemp(prefix='compass-spatial-launch-'))
    request = dict(action=action, arguments=arguments, parent_pid=os.getpid(),
                   lock_fd=authority.lock.fileno() if authority else None,
                   workspace=str(authority.directory) if authority else None)
    request['workspace_uuid'] = authority.uuid if authority else None
    atomic_json(folder/'request.json', request)
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parent.parent),
               PYTHONDONTWRITEBYTECODE='1', OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1')
    with (folder/'stderr.log').open('wb') as errors:
        process = subprocess.Popen([sys.executable, '-B', '-m', __name__, str(folder)],
            pass_fds=(authority.lock.fileno(),) if authority else (), stdout=subprocess.PIPE,
            stderr=errors, text=True, env=env)
        last, phase, current = 0., action, None
        started = time.monotonic()
        try:
            while True:
                available, _, _ = select.select([process.stdout], [], [], .1)
                if available:
                    line = process.stdout.readline()
                    if line:
                        value = json.loads(line); phase = value.get('phase', phase)
                        current = value.get('root', current); progress(**value)
                    elif process.poll() is not None: break
                if process.poll() is not None:
                    for line in process.stdout: progress(**json.loads(line))
                    break
                if authority: authority.guard()
                if time.monotonic()-last >= 1:
                    last = time.monotonic()
                    progress(phase=phase, state='WORKER_HEARTBEAT', root=current, elapsed_seconds=last-started)
            process.wait()
            require((folder/'result.json').is_file(), 'SPATIAL_WORKER_INTERRUPTED',
                    'Worker прерван. Перед продолжением будут сверены commits.', launch=str(folder))
            result = read(folder/'result.json')
            require(process.returncode == 0 and result['state'] == 'RETURNED', 'SPATIAL_WORKER_FAILED',
                    result.get('error') or 'Дочерняя операция не завершена.', launch=str(folder))
            return result['result']
        finally:
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired: process.kill(); process.wait()
            process.stdout.close()
            atomic_json(folder/'terminal.json', dict(pid=process.pid, exit_code=process.returncode))


def child(folder):
    import traceback
    folder = Path(folder); request = read(folder/'request.json'); parent = request['parent_pid']
    require(os.getppid() == parent, 'SPATIAL_OWNER', 'Изменился владелец операции.')
    if sys.platform.startswith('linux'):
        require(ctypes.CDLL(None).prctl(1, signal.SIGTERM) == 0 and os.getppid() == parent,
                'SPATIAL_OWNER', 'Не закреплено завершение worker вместе с владельцем.')
    def owner():
        require(os.getppid() == parent, 'SPATIAL_OWNER', 'Владелец завершился.')
        if request['lock_fd'] is not None:
            a = os.fstat(request['lock_fd']); b = (Path(request['workspace'])/'.writer.lock').stat()
            require((a.st_dev, a.st_ino) == (b.st_dev, b.st_ino), 'SPATIAL_OWNER', 'Изменился writer lock.')
    def progress(**value): print(json.dumps(value, ensure_ascii=False, allow_nan=False), flush=True)
    from . import analysis_spatial_workflow as W
    args = request['arguments']; action = request['action']
    try:
        owner()
        if action == 'PREPARE':
            source = Path(args['source']).resolve(); workspace = Path(request['workspace']).resolve()
            if args.get('canary'):
                from .analysis_spatial_resources import choose_canary
                args['scenes'] = choose_canary(source, args.get('analysis_group'))
            root = W.create(source, workspace/'spatial_runs', args.get('configuration'),
                            cohort=args.get('cohort'), scenes=args.get('scenes'), workspace_uuid=request['workspace_uuid'], analysis_group=args.get('analysis_group'))
            progress(root=str(root), phase='SPATIAL_CREATED', state='PREPARING')
            bound = W.Boundary(root, read(root/'request.json'), progress)
            try:
                from .analysis_spatial_resources import heavy_slot
                with heavy_slot(bound.heavy):
                    plan = W.prepare(root, read(root/'request.json'), bound)
                bound.completed = len(plan['roster'])
                bound.save('READY')
                result = dict(root=str(root), state='READY', plan_id=plan['id'],
                              scenes=len(plan['scene_ids']), units=len(plan['roster']),
                              minimum_formal_B=plan['minimum_formal_B'],
                              source_scene_count=plan['source_scene_count'], configuration=plan['configuration'])
            except (W.Hold, BlockingIOError) as held:
                if isinstance(held, BlockingIOError): held = W.Hold('PAUSED', 'OTHER_COMPASS_HEAVY_WORKER')
                bound.save(held.state, held.reason); result = dict(root=str(root), **read(root/'state.json'))
        elif action == 'RUN':
            root = Path(args['root']).resolve()
            require(root.parent == Path(request['workspace']).resolve()/'spatial_runs', 'SPATIAL_WRITER', 'Чужой запуск.')
            saved = verify_sealed(read(root/'request.json'), 'compass.analysis-spatial-request/1')
            require(saved['workspace_uuid'] == request['workspace_uuid'], 'SPATIAL_WRITER', 'Запуск другого Project writer.')
            result = dict(root=str(root), **W.execute(root, progress=progress, owner=owner))
        elif action == 'IMPORT':
            from .analysis_spatial_report import import_bundle
            root = import_bundle(args['archive'], args['destination'], boundary=owner)
            result = dict(root=str(root), state='IMPORTED_READ_ONLY')
        elif action == 'EXPORT':
            from .analysis_spatial_report import export_bundle
            result = export_bundle(args['root'], args['destination'], boundary=owner)
        elif action == 'CSV':
            from .analysis_spatial_report import export_csv
            result = export_csv(args['root'], args['spec'], args['destination'])
        elif action == 'SVG':
            from .analysis_spatial_exports import export_svg
            result = export_svg(args['root'], args['destination'], args['payload'])
        else:
            from .analysis_spatial_exports import export_pdf
            result = export_pdf(args['root'], args['destination'], boundary=owner)
        atomic_json(folder/'result.json', dict(state='RETURNED', result=result))
    except BaseException as error:
        atomic_json(folder/'result.json', dict(state='FAILED', error=str(error), traceback=traceback.format_exc()))
        raise


def recover(project):
    """Index durable PREPARING/paused requests; never replay a numerical task."""
    for record in recovery_candidates(project.directory, project.meta('id')):
        if project.get('analysis_spatial_run', record['id']) != record:
            project.put('analysis_spatial_run', record['id'], record)


def recovery_candidates(directory, workspace_uuid):
    import fcntl
    directory = Path(directory); records = []
    for path in sorted((directory/'spatial_runs').glob('*/request.json')):
        value = verify_sealed(read(path), 'compass.analysis-spatial-request/1')
        require(value.get('workspace_uuid') == workspace_uuid and value['run_id'] == path.parent.name,
                'SPATIAL_RECOVERY_FOREIGN', 'Чужой запрос восстановления.')
        state = read(path.parent/'state.json')['state']
        if state == 'RUNNING':
            with (path.parent/'owner.lock').open('a+b') as lock:
                try: fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError: pass
                else: state = 'INTERRUPTED'
        record = dict(id=path.parent.name, path=str(path.parent.relative_to(directory)),
                      state=state, source_run_id=Path(value['source']).name)
        records.append(record)
    return records


if __name__ == '__main__':
    require(len(sys.argv) == 2, 'SPATIAL_OPERATION', 'Нужен запрос операции.')
    child(sys.argv[1])
