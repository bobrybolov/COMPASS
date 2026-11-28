"""Owned CPU execution of one SYN T52 cell with full-state safe points.

The model/dose profile is an engineering qualification, not CPSAM/P19 science.
No CHECK reader exists here. Only outer TRAIN arrays can enter the data store.
"""
from __future__ import annotations

import copy
import fcntl
import io
import os
from pathlib import Path
import time
import uuid

import numpy as np

from .core import RouteError, atomic_bytes, atomic_json, file_hash
from . import grouped_run as api, grouped_data as inputs
from .research_checks import complete_project_score
from .synthetic_route import miniature_model, predict_volume, tensor_identity
from .synthetic_3d import instance_metrics
from .training_runtime import masked_loss, optimizer_for, torch_runtime


class StopAtSafePoint(Exception):
    def __init__(self, state): self.state = state


def weighted_update(net, optimizer, phase, data, arrays, lr):
    """Exact complete-manifest objective; each scalar loss uses valid pixels."""
    import torch
    for group in optimizer.param_groups: group['lr'] = lr
    optimizer.zero_grad(set_to_none=True)
    net.train()
    total, tiles = 0., 0
    for _, weight, (image, labels, support, flow) in inputs.objective_items(phase, data, arrays):
        prediction = net(torch.from_numpy(image[None]).float())
        loss, _ = masked_loss(prediction, torch.from_numpy(flow[None]).float(),
            torch.from_numpy((labels > 0)[None]).float(), torch.from_numpy(support[None]).float())
        scaled = loss*float(weight)
        scaled.backward()
        total += float(scaled.detach())
        tiles += 1
    gradients = [p.grad for p in net.parameters() if p.grad is not None]
    if not gradients or not all(torch.isfinite(g).all() for g in gradients):
        raise RouteError('GROUP_NUMERICAL', 'Неконечный градиент; update не выполнен.')
    norm = torch.nn.utils.clip_grad_norm_(net.parameters(), 1., error_if_nonfinite=True, foreach=False)
    optimizer.step()
    if not all(torch.isfinite(p).all() for p in net.parameters()):
        raise RouteError('GROUP_NUMERICAL', 'Неконечные веса после update.')
    return dict(loss=total, gradient_norm_before_clip=float(norm), lr=lr, tiles=tiles,
        objective='project/source/orientation/valid_tile', gradient_cells=phase['gradient_cells'])


def evaluate(net, root, data, cells, poll=lambda: None):
    projects = {}
    for sid, source in data['sources'].items():
        key = source['design_cell_id']
        if key not in cells: continue
        poll()
        with np.load(root/'data'/source['file'], allow_pickle=False) as a:
            _, predicted = predict_volume(net, a['image'])
            metrics = instance_metrics(a['labels'], predicted, a['support'])
        projects.setdefault(key, []).append(dict(source_id=sid, metrics=metrics))
    expected = {key: [s for s, v in data['sources'].items() if v['design_cell_id'] == key] for key in cells}
    result = {}
    for metric in ('AP50', 'AP75'):
        observations = {key: [dict(source_id=r['source_id'], status='COMPLETE',
            **{n: r['metrics']['counts'][metric][n] for n in ('TP', 'FP', 'FN')}) for r in rows]
            for key, rows in projects.items()}
        result[metric] = complete_project_score(cells, observations, expected_sources=expected)
        if result[metric]['value'] is None:
            raise RouteError('GROUP_VALIDATION_INCOMPLETE', 'Полная внутренняя 3D-оценка не определена; это не ноль и не plateau.')
    result['source_observations'] = projects
    return result


def paired_score(evaluations, cell):
    rows = []
    for key in cell['train_cells']:
        matched = [v for v in evaluations.values() if any(r['project_id'] == key for r in v['AP50']['projects'])]
        if len(matched) != 1:
            raise RouteError('GROUP_VALIDATION_INCOMPLETE', 'Каждый outer TRAIN проект должен валидироваться ровно один раз.')
        metrics = matched[0]
        a = next(r for r in metrics['AP50']['projects'] if r['project_id'] == key)
        b = next(r for r in metrics['AP75']['projects'] if r['project_id'] == key)
        if a['AP50'] is None or b['AP50'] is None:
            raise RouteError('GROUP_VALIDATION_INCOMPLETE', 'Неопределённая проектная оценка.')
        rows.append(dict(design_cell_id=key, AP50=a['AP50'], AP75=b['AP50'], expected_sources=a['expected_sources']))
    return dict(value=sum(r['AP50'] for r in rows)/len(rows), projects=rows)


def select(events, baseline):
    if not events: raise RouteError('GROUP_VALIDATION_INCOMPLETE', 'Нет синхронной пары inner-проверок.')
    base = {r['design_cell_id']: r for r in baseline['projects']}
    good = [e for e in events if all(r[m] >= base[r['design_cell_id']][m]-.02-1e-12
            for r in e['score']['projects'] for m in ('AP50', 'AP75'))]
    if not good:
        raise RouteError('GROUP_NO_ADMISSIBLE_DOSE', 'Все inner-дозы ухудшают проектный AP guard; final не запускается.')
    best = max(e['score']['value'] for e in good)
    chosen = min((e for e in good if e['score']['value'] >= best-.005-1e-12), key=lambda e: e['cycle'])
    return dict(cycles=chosen['cycle'], score=chosen['score'],
        state='INNER_GAIN' if best >= baseline['value']+.005-1e-12 else 'NO_INNER_GAIN',
        policy='ENGINEERING_EARLIEST_WITHIN_0.005_BEST_PROJECT_GUARD_0.02', CHECK_used=False)


def execute(request, progress=None):
    import torch
    root = Path(request['run_directory']).resolve()
    lock = (root/'owner.lock').open('a+b')
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise RouteError('GROUP_RUN_OWNED', 'Запуск уже принадлежит другому процессу.')
    status = api.read(root/'run.json')
    saved = None
    started = time.monotonic()
    def write_status(state, phase=None, **extra):
        status.update(state=state, pid=os.getpid(), CHECK_released=False, scientific_model_C=False,
                      duration_this_segment_seconds=time.monotonic()-started, **extra)
        if phase: status['phase'] = phase
        atomic_json(root/'run.json', status)
    def poll():
        intent = api.read(root/'control.json')['intent']
        if intent in ('PAUSE', 'CANCEL'): raise StopAtSafePoint('PAUSED' if intent == 'PAUSE' else 'CANCELLED')
        if time.time() >= plan['deadline_unix'] or time.monotonic()-started >= plan['wall_seconds']:
            raise StopAtSafePoint('TIME_LIMIT')
    def snapshot():
        saved['torch_rng'] = torch.get_rng_state()
        stream = io.BytesIO()
        torch.save(saved, stream)
        payload = stream.getvalue()
        import hashlib
        digest = hashlib.sha256(payload).hexdigest()
        path = root/'checkpoints'/digest
        path.mkdir(parents=True, exist_ok=True)
        if not (path/'state.pt').exists(): atomic_bytes(path/'state.pt', payload)
        if file_hash(path/'state.pt') != digest:
            raise RouteError('GROUP_RECOVERY_BLOCKED', 'Повреждён checkpoint.')
        atomic_json(root/'latest.json', dict(payload_sha256=digest, path=f'checkpoints/{digest}/state.pt',
            plan_sha256=status['plan_sha256'], runtime=runtime, dataset_sha256=saved['dataset_sha256']))
        write_status('RUNNING', saved['phase'], updates=saved['updates'], checkpoint_generation=digest,
                     validation_pairs=len(saved['events']), selection=saved.get('selection'))
        atomic_json(root/'view.json', dict(events=[dict(cycle=e['cycle'], score=e['score']) for e in saved['events']],
                     baseline=saved.get('baseline'), selection=saved.get('selection')))
    def model(name):
        net = miniature_model()
        net.load_state_dict(saved['models'][name])
        opt = optimizer_for(net)
        opt.load_state_dict(saved['optimizers'][name])
        return net, opt
    try:
        plan, parent, cell = api.validate_run(root, execution=True)
        if status['state'] == 'CANCELLED' or api.read(root/'control.json')['intent'] == 'CANCEL':
            raise RouteError('GROUP_CANCELLED', 'Отменённый запуск не возобновляется.')
        if (root/'result/manifest.json').exists():
            api.validate_result(root)
            write_status('COMPLETE', 'COMPLETE')
            return status
        poll()
        runtime = torch_runtime(1)
        if not (root/'data/manifest.json').exists():
            write_status('RUNNING', 'PREPARE')
            inputs.prepare(root, parent, cell, plan['seed'], poll, progress)
        data = inputs.validate(root, parent, cell)
        data_hash = file_hash(root/'data/manifest.json')
        arrays = inputs.load_tiles(root)
        torch.manual_seed(plan['seed'])
        base = miniature_model()
        base_hash = tensor_identity(base.state_dict())
        names = [p['id'] for p in cell['phases']]
        if (root/'latest.json').exists():
            pointer = api.read(root/'latest.json')
            path = root/pointer['path']
            if (not path.resolve().is_relative_to(root) or file_hash(path) != pointer['payload_sha256']
                    or pointer['plan_sha256'] != status['plan_sha256'] or pointer['runtime'] != runtime
                    or pointer['dataset_sha256'] != data_hash):
                raise RouteError('GROUP_RECOVERY_BLOCKED', 'Checkpoint/runtime/данные не совпадают.')
            saved = torch.load(path, map_location='cpu', weights_only=True)
            if (saved['plan_sha256'] != status['plan_sha256'] or saved['dataset_sha256'] != data_hash
                    or saved['base_tensor_sha256'] != base_hash or saved['runtime'] != runtime):
                raise RouteError('GROUP_RECOVERY_BLOCKED', 'Payload не совпадает с привязками.')
            torch.set_rng_state(saved['torch_rng'])
            status['resumed_from_updates'] = dict(saved['updates'])
        else:
            saved = dict(phase='BASELINE', plan_sha256=status['plan_sha256'], runtime=runtime,
                dataset_sha256=data_hash, base_tensor_sha256=base_hash, events=[], diagnostics=[],
                updates={n: 0 for n in names}, models={}, optimizers={}, initialization={})
            for name in names:
                net = miniature_model()
                saved['models'][name] = copy.deepcopy(net.state_dict())
                saved['optimizers'][name] = optimizer_for(net).state_dict()
                saved['initialization'][name] = dict(base_tensor_sha256=tensor_identity(net.state_dict()),
                    fresh_optimizer=True, initial_optimizer_state_entries=0)
            snapshot()
        if saved['phase'] == 'BASELINE':
            poll()
            baseline = {}
            for phase in cell['phases'][:2]:
                baseline[phase['id']] = evaluate(base, root, data, phase['validation_cells'], poll)
            saved['baseline'] = paired_score(baseline, cell)
            saved['phase'] = 'INNER'
            snapshot()
        if saved['phase'] == 'INNER':
            for cycle in range(1, plan['cycles']+1):
                if len(saved['events']) >= cycle: continue
                for phase in cell['phases'][:2]:
                    poll()
                    name = phase['id']
                    if saved['updates'][name] >= cycle: continue
                    net, opt = model(name)
                    diagnostic = weighted_update(net, opt, phase, data, arrays, plan['learning_rates'][cycle-1])
                    saved['models'][name] = net.state_dict()
                    saved['optimizers'][name] = opt.state_dict()
                    saved['updates'][name] += 1
                    saved['diagnostics'].append(dict(phase=name, cycle=cycle, **diagnostic))
                    snapshot()
                    if progress: progress(cycle, plan['cycles'], 'T52 SYN: '+name+' · полный взвешенный проход')
                evaluations = {}
                for phase in cell['phases'][:2]:
                    net, _ = model(phase['id'])
                    evaluations[phase['id']] = evaluate(net, root, data, phase['validation_cells'], poll)
                saved['events'].append(dict(cycle=cycle, score=paired_score(evaluations, cell), evaluations=evaluations))
                snapshot()
            saved['selection'] = select(saved['events'], saved['baseline'])
            saved['phase'] = 'FINAL'
            snapshot()
        if saved['phase'] == 'FINAL':
            phase = cell['phases'][2]
            for cycle in range(saved['updates']['FINAL_OUTER']+1, saved['selection']['cycles']+1):
                poll()
                net, opt = model('FINAL_OUTER')
                diagnostic = weighted_update(net, opt, phase, data, arrays, plan['learning_rates'][cycle-1])
                saved['models']['FINAL_OUTER'] = net.state_dict()
                saved['optimizers']['FINAL_OUTER'] = opt.state_dict()
                saved['updates']['FINAL_OUTER'] += 1
                saved['diagnostics'].append(dict(phase='FINAL_OUTER', cycle=cycle, **diagnostic))
                snapshot()
                if progress: progress(cycle, saved['selection']['cycles'], 'T52 SYN: новое итоговое обучение outer TRAIN')
            poll()
            building = root/('.result-'+uuid.uuid4().hex)
            building.mkdir()
            stream = io.BytesIO()
            torch.save(saved['models']['FINAL_OUTER'], stream)
            atomic_bytes(building/'model.pt', stream.getvalue())
            project_ids = {r['design_cell_id']: r['project_id'] for r in parent['catalog']['rows']}
            report = dict(schema='czi-route.grouped-report/1', profile=api.PROFILE, run_id=plan['run_id'],
                scenario_id=plan['scenario_id'], target=plan['target'], M=cell['M'],
                selected_cycles=saved['selection']['cycles'], selection_state=saved['selection']['state'],
                selected_score=saved['selection']['score']['value'],
                selected_inner_projects=[dict(r, project_id=project_ids[r['design_cell_id']]) for r in saved['selection']['score']['projects']],
                final_tensor_sha256=tensor_identity(saved['models']['FINAL_OUTER']),
                final_weights_file_sha256=file_hash(building/'model.pt'),
                base_tensor_sha256=base_hash, initialization=saved['initialization'],
                dataset_sha256=data_hash, parent_plan_id=parent['id'],
                source_GT_array_hashes={s: r['actual_SYN_array_release_sha256'] for s, r in data['sources'].items()},
                gradient_cells=cell['train_cells'], excluded_cells=cell['excluded_cells'],
                updates=saved['updates'], lr_prefix=plan['learning_rates'][:saved['selection']['cycles']],
                diagnostics=saved['diagnostics'], actual_training_trajectories=3,
                CHECK_released=False, CHECK_arrays_read=0, remaining_cells_NOT_RUN=41,
                scientific_model_C=False, actual_CPSAM_recipe_execution=False, qualification='ENGINEERING_SYN_ONLY',
                human_GT_created=False, real_biological_n_added=0)
            atomic_json(building/'report.json', report)
            atomic_bytes(building/'report.html', api.report_html(report))
            atomic_json(building/'manifest.json', dict(schema='czi-route.grouped-result/1',
                run_plan_sha256=file_hash(root/'plan.json'), files={f.name: dict(bytes=f.stat().st_size, sha256=file_hash(f))
                    for f in sorted(building.iterdir()) if f.is_file()}))
            building.rename(root/'result')
            api.validate_result(root)
            saved['phase'] = 'COMPLETE'
            snapshot()
        write_status('COMPLETE', 'COMPLETE', actual_training_trajectories=3, remaining_cells_NOT_RUN=41)
        return status
    except StopAtSafePoint as stop:
        # Tensor state was committed only after complete accumulation steps.
        write_status(stop.state, checkpoint_generation=status.get('checkpoint_generation'))
        return status
    except Exception as error:
        write_status('FAILED', error=dict(code=getattr(error, 'code', type(error).__name__), message=str(error)))
        raise
    finally:
        lock.close()
