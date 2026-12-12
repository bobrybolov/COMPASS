#!/usr/bin/env python3
"""Fixed-dose follow-up to the frozen eight-TRAIN COMPASS article run."""
import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty

from czi_route import article_yx_server as server
from czi_route import article_yx_train as source
from czi_route import xy_experiment_roster as roster
from czi_route import xy_experiment_selection as selection
from czi_route.article_yx_gpu import require_gpu
from czi_route.core import MODEL_SHA256, TARGETS, atomic_json, file_hash
from czi_route.learning_channel_worker import writer
from czi_route.remote_contracts import digest, read_json, require
from czi_route.server.control import Boundary


G0_REPORTS = {
    '488_soma': '76d0ba2f1846801f0cd92a5f0c1fd698eca26db01fcdfb82dd5fb99069ee5148',
    '647_soma': '8ab10cb9a6702a3a69292b3e49a1d1929c719c6f90f8b007d356234891cbbdc6',
    'DAPI_nucleus': '7781ad44f9c83e9b09042c63533db43f4e4116a671fb64407d11361037d6e16a',
}
BASE_CODE = 'b5f87342ef63b4fea3fc576ebeac606c66540cbf1fecc8c5fa411ea5798db8ab'


def store_once(path, record):
    if path.exists():
        require(read_json(path) == record, 'FIXED100_BINDING', 'Сохранённая запись относится к другой версии.', file=str(path))
    else:
        atomic_json(path, record)


def fixed_plan(args, target):
    base = source.frozen(args.root, target)
    require(base['source_hash'] == BASE_CODE and base['start'] == 'FRESH_BASE'
            and base['route'] == 'XY' and not base['CHECK_used'] and len(base['sources']) == 8
            and base['dose'][target]['updates_per_epoch'] == 72
            and len({s['biological_unit_id'] for s in base['sources']}) == 4,
            'FIXED100_INPUT', 'Изменились версия, маршрут, состав TRAIN или доза.')
    init, = base['initializations'][target]
    require(init['weights']['sha256'] == MODEL_SHA256 and init['model_id'] is None,
            'FIXED100_BASE', 'Начальные веса отличаются от базовой CPSAM.')
    return dict(base, schema='compass.article-pooled-fixed-yx/2', mode='FIXED_100',
                run_id='ARTICLE_P8_FIXED100_' + target, source_plan_sha256=digest(base),
                orchestration_sha256=file_hash(Path(__file__)), frozen_G0_sha256=G0_REPORTS[target])


def bind_g0(args, target):
    original = args.prior / 'selection' / target / 'method-report.json'
    report = selection.validate_report(read_json(original))
    require(report['sha256'] == G0_REPORTS[target] and report['winner'] == 'G0'
            and report['binding']['roster']['target'] == target and report['CHECK_used'] is False,
            'FIXED100_G0', 'Нужен сохранённый общий G0 этого канала.')
    train_roster, pairs = source.inputs(args.root, target)
    ordered, env, spacing = selection.inspect(train_roster, pairs)
    binding = report['binding']
    require(binding['roster'] == train_roster and binding['inputs'] == [x[2] for x in ordered]
            and binding['environment'] == env and binding['spacing'] == spacing,
            'FIXED100_G0_SOURCE', 'Привязки TRAIN или физическая сетка изменились.')
    store_once(args.out / 'selection' / target / 'method-report.json', report)
    return report


def hooks(args, target, stage):
    stopped = [False]
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.__setitem__(0, True))
    def intent():
        if stopped[0] or (args.out / 'PAUSE').exists():
            return 'PAUSED'
        return 'PAUSED_LIMIT' if time.time() >= args.deadline else None
    def boundary():
        reason = intent()
        if reason:
            raise Boundary(reason)
    previous = [0.]
    def progress(**values):
        now = time.monotonic()
        if now - previous[0] >= 2 or values.get('stage') in ('CHECKPOINT_SAVED', 'FINAL_MODEL_READY'):
            atomic_json(args.out / 'progress' / (stage + '-' + target + '.json'), dict(at=time.time(), **values))
            previous[0] = now
    return intent, boundary, progress


def train(args, profile):
    from czi_route.learning_backend import FullBackend
    from czi_route.learning_data import prepare
    from czi_route.learning_engine import Engine
    from czi_route.learning_models import accept
    from czi_route.server.qualification import runtime_inventory
    from czi_route.server.resources import admit
    target = args.target
    plan = fixed_plan(args, target)
    require(roster.verified(read_json(args.out / 'plans' / (target + '.json'))) == roster.seal(plan),
            'FIXED100_PLAN', 'Изменён фиксированный план.')
    root = args.root / 'train'
    parent = source.pinned(root, 'base.weights', MODEL_SHA256)
    pool, md = root / 'pool', args.out / 'models' / target
    fit = args.out / 'fit' / target
    intent, boundary, progress = hooks(args, target, 'fit')
    boundary()
    require_gpu(args.workspace, profile, 'FINETUNE_EXPERIMENT')
    lease, _ = admit(args.workspace, profile, 'FINETUNE_EXPERIMENT')
    try:
        runtime = runtime_inventory(profile)
        store_once(fit / 'runtime.json', roster.seal(dict(plan=digest(plan), runtime=runtime, profile=profile)))
        data = fit / 'dataset'
        prepare(pool, plan['sources'], data, 'XY', boundary=boundary, progress=progress)
        def backend(_):
            return FullBackend(parent, MODEL_SHA256, pool, data, target, 'XY', runtime, execution_profile=profile,
                               boundary=boundary, progress=progress, recipe=plan['recipe'])
        result = Engine(md, plan, target, backend, intent=intent, progress=progress, pool_root=pool).run()
        card = accept(md, plan)
        require(result['state'] == 'FINAL_MODEL_READY' and card['epochs'] == 100 and card['updates'] == 7200,
                'FIXED100_DOSE', 'Нет принятой модели ровно на 7200 обновлений.')
    finally:
        lease.close()


def dispatch(args, stage, devices, script):
    private, shared = server.affinity(args.out, stage, devices)
    def stream(profile):
        personal = private[profile['id']]
        while True:
            try:
                target = personal.get_nowait()
            except Empty:
                try:
                    target = shared.get_nowait()
                except Empty:
                    return
            require(time.time() < args.deadline and not (args.out / 'PAUSE').exists(),
                    'FIXED100_LIMIT', 'Достигнут предел или запрошена пауза.')
            argv = [profile['python'], '-B', str(script), 'worker', '--root', str(args.root),
                    '--prior', str(args.prior), '--out', str(args.out), '--workspace', str(args.workspace),
                    '--deadline', str(args.deadline), '--target', target, '--profile', profile['id'], '--stage', stage]
            dest = args.out / 'logs' / (stage + '-' + target + '.log')
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open('a') as log:
                subprocess.run(argv, env=server.env_for(profile), check=True, stdout=log, stderr=subprocess.STDOUT)
    with ThreadPoolExecutor(max_workers=len(devices)) as workers:
        futures = [workers.submit(stream, p) for p in devices]
        for future in futures:
            future.result()


def arguments():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('action', choices=['run', 'worker'])
    for key in ('root', 'prior', 'out', 'workspace'):
        cli.add_argument('--' + key, type=lambda s: Path(s).resolve(), required=True)
    cli.add_argument('--deadline', type=float, required=True)
    cli.add_argument('--profile')
    cli.add_argument('--target', choices=TARGETS)
    cli.add_argument('--stage', choices=['fit', 'predict', 'score'])
    return cli.parse_args()


def devices(args):
    profiles, cpu = server.profiles(args.workspace, [], None)
    require(len(profiles) == 2, 'FIXED100_GPU', 'Требуются две зарегистрированные разные GPU.')
    return profiles, cpu


def main():
    from czi_route.learning_models import accept
    args = arguments()
    require(time.time() < args.deadline, 'FIXED100_LIMIT', 'Истёк предел запуска.')
    for original in (args.root, args.prior, args.workspace):
        require(not args.out.is_relative_to(original) and not original.is_relative_to(args.out),
                'FIXED100_OUTPUT', 'Нужен самостоятельный каталог запуска.')
    if args.action == 'worker':
        profile, = [p for p in read_json(args.workspace / 'profiles.json') if p['id'] == args.profile]
        require(args.stage == 'fit' and args.target, 'FIXED100_STAGE', 'Неверный этап обучения.')
        train(args, profile)
        return
    args.out.mkdir(parents=True, exist_ok=True)
    with writer(args.out):
        gpus, _ = devices(args)
        active = sum(not (args.out / 'models' / t / 'model-commit.json').exists() for t in TARGETS)
        budget = server.resource_budget(args.root, len(gpus), active)
        require(shutil.disk_usage(args.out).free >= budget['required_free_after_upload'],
                'FIXED100_DISK', 'Недостаточно места для обучения.')
        for t in TARGETS:
            bind_g0(args, t)
            store_once(args.out / 'plans' / (t + '.json'), roster.seal(fixed_plan(args, t)))
        dispatch(args, 'fit', gpus, Path(__file__).resolve())
        cards = {t: accept(args.out / 'models' / t, fixed_plan(args, t))['sha256'] for t in TARGETS}
        store_once(args.out / 'TRAIN_COMPLETE.json', roster.seal(dict(mode='FIXED_100', epochs=100,
                   updates_per_channel=7200, initialization=MODEL_SHA256, CHECK_used=False, weights=cards)))
        print('Three fixed models released', flush=True)


if __name__ == '__main__':
    main()
