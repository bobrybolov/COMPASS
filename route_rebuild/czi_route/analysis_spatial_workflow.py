"""Checkpointed local spatial runs; separate file ledger, no SQLite writer."""
from __future__ import annotations

import contextlib
import fcntl
import io
import os
import shutil
import time
import uuid
from pathlib import Path

import numpy as np

from .analysis_contracts import *
from .analysis_spatial_contracts import (TABLES, LIMITS, configuration, recipe, runtime,
    code_pins, clean, datum, seed, validate_plan, validate_result)
from .analysis_spatial_inputs import prepare_unit, load_input, copy_exact, cohort_for_source, source_freshness
from .analysis_spatial_geometry import Window
from .analysis_spatial_measure import box_for, population, field_rows, observed, directed, sensitivity
from .analysis_spatial_kernels import radii
from .analysis_spatial_statistics import required_B, holm
from .analysis_spatial_resources import foreign_heavy_processes, estimate, heavy_slot
from .analysis_spatial_controls import control


class Hold(Exception):
    def __init__(self, state, reason):
        self.state, self.reason = state, reason
        super().__init__(reason)


def create(source, destination, config=None, *, cohort=None, scenes=None, workspace_uuid=None, analysis_group=None):
    from . import analysis as A
    source, destination = Path(source).resolve(), Path(destination).resolve()
    p = A.plan(source); A.assert_idle(source)
    chosen = cohort_for_source(source, cohort)
    groups = sorted({u['analysis_group'] for u in p['units']})
    if analysis_group is None:
        require(len(groups) == 1, 'SPATIAL_VARIANT_REQUIRED', 'Выберите один вариант моделей/сборки; разные варианты не объединяются.')
        analysis_group = groups[0]
    require(analysis_group in groups, 'SPATIAL_VARIANT_REQUIRED', 'Вариант отсутствует в исходном Analysis.')
    all_scenes = sorted({u['scene_id'] for u in p['units'] if u['analysis_group'] == analysis_group})
    scenes = all_scenes if scenes is None else sorted(set(scenes))
    require(scenes and set(scenes) <= set(all_scenes), 'SPATIAL_ROSTER', 'Чужая или пустая выборка сцен.')
    destination.mkdir(parents=True, exist_ok=True)
    root = destination/str(uuid.uuid4()); root.mkdir()
    config = configuration(config)
    request = sealed(dict(schema='compass.analysis-spatial-request/1', run_id=root.name,
        source=str(source), source_plan=file_binding(source/'plan.json'), source_plan_id=p['id'],
        project_id=p['project_id'], cohort=chosen, scene_ids=scenes,
        source_scene_count=len(all_scenes), configuration=config, created_utc=time.time()))
    request = sealed({**request, 'workspace_uuid': workspace_uuid, 'analysis_group': analysis_group})
    atomic_json(root/'request.json', request)
    atomic_json(root/'control.json', dict(intent='RUN'))
    atomic_json(root/'budget.json', dict(seconds=config['resources']['wall_seconds'],
                deadline_utc=time.time()+config['resources']['wall_seconds'], consumed_seconds=0.))
    atomic_json(root/'state.json', dict(state='READY', phase='PREPARE', run_id=root.name,
                completed=0, expected=len(scenes), heartbeat_utc=time.time()))
    return root


class Boundary:
    def __init__(self, root, request, progress):
        self.root, self.request, self.progress = Path(root), request, progress
        self.phase, self.completed, self.expected = 'PREPARE', 0, len(request['scene_ids'])
        self.last = 0.; self.started = time.monotonic(); self.previous = read(self.root/'budget.json')['consumed_seconds']
        self.ram = request['configuration']['resources']['RAM_MiB']*1024**2
        self.disk = request['configuration']['resources']['disk_MiB']*1024**2
        self.last_resources = 0.
        self.heavy = len(request['scene_ids']) > 10 or request['configuration']['B'] >= 100
        self.phase_times = read(self.root/'phase-times.json') if (self.root/'phase-times.json').exists() else {}
        self.timing_phase = self.phase; self.timing_at = time.monotonic()

    def save(self, state='RUNNING', reason=None):
        now = time.monotonic()
        self.phase_times[self.timing_phase] = self.phase_times.get(self.timing_phase, 0.)+now-self.timing_at
        self.timing_phase, self.timing_at = self.phase, now
        atomic_json(self.root/'phase-times.json', self.phase_times)
        budget = read(self.root/'budget.json')
        budget['consumed_seconds'] = self.previous+time.monotonic()-self.started
        atomic_json(self.root/'budget.json', budget)
        value = dict(state=state, reason=reason, phase=self.phase, completed=self.completed,
                     expected=self.expected, run_id=self.root.name, heartbeat_utc=time.time(),
                     consumed_seconds=budget['consumed_seconds'], remaining_seconds=max(0, budget['deadline_utc']-time.time()))
        simulation = self.root/'simulation-progress.json'
        if self.phase == 'CONDITIONAL_MODELS' and simulation.is_file():
            value['model_progress'] = read(simulation)
        compute = self.phase_times.get('OBSERVED', 0.)+self.phase_times.get('CONDITIONAL_MODELS', 0.)
        value['phase_eta_seconds'] = compute/self.completed*(self.expected-self.completed) if self.completed and self.phase in ('OBSERVED', 'CONDITIONAL_MODELS') else None
        value['ETA_scope'] = 'OBSERVED_SCENE_RATE_NOT_A_DEADLINE_PROMISE'
        atomic_json(self.root/'state.json', value); self.progress(**value)

    def __call__(self):
        intent = read(self.root/'control.json')['intent']
        if intent != 'RUN':
            raise Hold('CANCELLED' if intent == 'CANCEL' else 'PAUSED', 'OWNER_'+intent)
        if time.time() >= read(self.root/'budget.json')['deadline_utc']:
            raise Hold('PAUSED', 'WALL_TIME_LIMIT')
        now = time.monotonic()
        if now-self.last_resources >= 3:
            self.last_resources = now
            if self.heavy:
                foreign = foreign_heavy_processes()
                if foreign:
                    atomic_json(self.root/'resource-hold.json', dict(state='OBSERVED_FOREIGN_HEAVY_PROCESS', rows=foreign))
                    raise Hold('PAUSED', 'FOREIGN_HEAVY_PROCESS')
            status = Path('/proc/self/status')
            if status.is_file():
                rss = next(int(l.split()[1])*1024 for l in status.read_text().splitlines() if l.startswith('VmRSS:'))
                if rss > self.ram:
                    raise Hold('PAUSED', 'RAM_BUDGET')
            used = sum(p.stat().st_size for p in self.root.rglob('*') if p.is_file())
            if used > self.disk or shutil.disk_usage(self.root).free < 64*1024**2:
                raise Hold('PAUSED', 'DISK_BUDGET_OR_FREE_SPACE')
        if now-self.last >= 1:
            self.last = now; self.save()


def prepare(root, request, boundary):
    from . import analysis as A
    root = Path(root)
    if (root/'plan.json').is_file():
        return validate_plan(root, executing=True)
    source = Path(request['source']); check_binding(request['source_plan'])
    p = A.plan(source); require(p['id'] == request['source_plan_id'], 'SPATIAL_SOURCE_CHANGED', 'Изменён Analysis.')
    chosen = [u for u in p['units'] if u['scene_id'] in request['scene_ids'] and u['analysis_group'] == request['analysis_group']]
    boundary()
    preflight = estimate(chosen, request['configuration'], root)
    atomic_json(root/'resource-preflight.json', preflight)
    if not (preflight['fits_declared_RAM'] and preflight['fits_declared_disk']):
        raise Hold('PAUSED', 'DECLARED_RAM_OR_DISK_BELOW_ESTIMATE')
    inputs, roster, hypotheses = {}, [], []
    numerical_recipe = recipe()
    boundary.phase, boundary.expected = 'VALIDATE_AND_SNAPSHOT', len(chosen)
    for i, unit in enumerate(sorted(chosen, key=lambda u: (u['scene_id'], u['analysis_group'], u['target'], u['key']))):
        boundary.completed = i; boundary()
        value = prepare_unit(source, unit, root/'inputs'/unit['key'], boundary)
        inputs[unit['key']] = value['id']
        roster.append({k: unit[k] for k in ('key', 'scene_id', 'target', 'analysis_group', 'source_file_id')})
        roster[-1].update(state=value['state'], included=unit['scene_id'] in request['cohort']['included_scenes'])
        rs = []
        if value['state'] == 'READY':
            _, rows, labels, support = load_input(root, unit['key'])
            roster[-1].update(objects=len(rows), known_empty=not rows,
                guard_known=sum(r['guard']['eligible'] is not None for r in rows),
                guard_unknown=sum(r['guard']['eligible'] is None for r in rows),
                raw_numeric=sum(((r.get('fluorescence') or {}).get('context') or {}).get('mean') is not None for r in rows),
                net_numeric=sum(((((r.get('fluorescence') or {}).get('net') or {}).get('context')) or {}).get('q_net') is not None for r in rows),
                common_domain='READY' if box_for(value['unit'], value, 'COMMON_ROI') else 'MISSING',
                observation_support='VERIFIED_EXACT_ACQUIRED_PHYSICAL_CELLS')
            frame = box_for(value['unit'], value, 'COMMON_ROI')
            if frame and np.all(np.asarray(frame['upper_xyz_um']) > frame['lower_xyz_um']):
                core = support.astype(bool); core[~np.isin(unit['grid']['context_source_z'], unit['grid']['core_source_z'])] = False
                rs = radii(Window.from_grid(core, unit['grid'], frame), unit['grid']['spacing_zyx_um']).tolist()
        for model in request['configuration']['models']:
            for metric in request['configuration']['formal_metrics']:
                hypotheses.append(dict(hypothesis_id=identity([unit['key'], model, metric, 'COMMON_ROI_COUNTING_ANCHOR']),
                    unit_key=unit['key'], scene_id=unit['scene_id'], target=unit['target'],
                    model=model, metric=metric, radii_um=rs, state='PREREGISTERED',
                    family_fixed_before_observed_curves=True))
    copy_exact(source/'plan.json', root/'source-analysis/plan.json')
    atomic_json(root/'source-analysis/cohort.json', request['cohort'])
    # Saved cross-channel signal is copied as numerical data, never remeasured.
    cross = {}
    for group, scene in sorted({(u['analysis_group'], u['scene_id']) for u in chosen}):
        boundary(); old = source/'cross-channel'/identity(dict(group=group, scene=scene))
        if not (old/'commit.json').exists():
            continue
        proof = verify_commit(old, kind='CROSS')
        require(proof['binding']['plan_id'] == p['id'], 'SPATIAL_CROSS_CHANGED', 'Чужие сохранённые измерения.')
        summary = read(old/'summary.json'); th = summary.get('tables', {}).get('TH_in_NeuN')
        if th:
            rows = list(iter_rows(old, th)); name = identity([group, scene])
            folder = root/'cross-inputs'/name; folder.mkdir(parents=True, exist_ok=True)
            manifest = write_rows(folder, 'TH-in-NeuN', rows)
            source_bindings = [file_binding(old/n) for n in proof['files']]+[file_binding(old/'commit.json')]
            value = sealed(dict(source_commit=proof['id'], source_bindings=source_bindings,
                                scene_id=scene, analysis_group=group, table=manifest))
            atomic_json(folder/'manifest.json', value)
            commit(folder, ['manifest.json']+[s['file'] for s in manifest['shards']],
                   binding=dict(source_plan_id=p['id']), kind='SPATIAL_CROSS_INPUT')
            cross[name] = value['id']
    plan = sealed(dict(schema='compass.analysis-spatial-plan/1', run_id=root.name,
        project_id=p['project_id'], biological_n=1, request_id=request['id'],
        markers=p['markers'],
        source_analysis=dict(id=p['id'], run_id=p['run_id'], binding=request['source_plan']),
        source_scene_count=request['source_scene_count'], scene_ids=request['scene_ids'],
        analysis_group=request['analysis_group'],
        cohort=request['cohort'], inputs=inputs, roster=roster, cross_inputs=cross,
        recipe=numerical_recipe, configuration=request['configuration'], runtime=runtime(), code=code_pins(),
        producer=dict(version=__import__('czi_route').__version__,
                      code_identity=__import__('czi_route.server.qualification', fromlist=['code_identity']).code_identity()),
        hypotheses=hypotheses, minimum_formal_B=required_B(len(hypotheses)), preflight=preflight,
        scientific_qualification=False, server_contacted=False,
        created_utc=request['created_utc'], limitations=LIMITS))
    atomic_json(root/'plan.json', plan)
    return plan


def write_npz(path, **arrays):
    buffer = io.BytesIO(); np.savez_compressed(buffer, **arrays)
    from .core import atomic_bytes
    atomic_bytes(path, buffer.getvalue())


def write_part(folder, plan_id, tables, metadata=None, arrays=None):
    folder = Path(folder); folder.mkdir(parents=True, exist_ok=True)
    manifests = {name: write_rows(folder, name.lower(), clean(tables.get(name, []))) for name in TABLES}
    result = sealed(dict(schema='compass.analysis-spatial-part/1', plan_id=plan_id,
                         tables=manifests, metadata=clean(metadata or {})))
    atomic_json(folder/'part.json', result)
    files = ['part.json']+[s['file'] for m in manifests.values() for s in m['shards']]
    if arrays is not None:
        write_npz(folder/'arrays.npz', **arrays); files.append('arrays.npz')
    commit(folder, files, binding=dict(plan_id=plan_id), kind='SPATIAL_PART')
    return result


def read_part(folder, plan_id):
    verify_commit(folder, binding=dict(plan_id=plan_id), kind='SPATIAL_PART')
    return verify_sealed(read(Path(folder)/'part.json'), 'compass.analysis-spatial-part/1')


def primary_from_input(value, rows, support):
    from .analysis_spatial_measure import context
    frame = box_for(value['unit'], value, 'COMMON_ROI')
    if frame is None or np.any(np.asarray(frame['upper_xyz_um']) <= frame['lower_xyz_um']):
        return None
    core = support.astype(bool); g = value['unit']['grid']
    core[~np.isin(g['context_source_z'], g['core_source_z'])] = False
    w = Window.from_grid(core, g, frame); pop = population(rows, w)
    why = 'UNKNOWN_INDIVIDUAL_GUARD' if pop['unknown_guard'] else 'ZERO_OBSERVED_VOLUME' if not w.volume else None
    return dict(window=w, population=pop, frame=frame, context=context(value['unit']),
                source=value, supported=why is None, reason=why)


def execute(root, *, progress=lambda **kw: None, owner=lambda: None):
    root = Path(root); request = verify_sealed(read(root/'request.json'), 'compass.analysis-spatial-request/1')
    with (root/'owner.lock').open('a+b') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RouteError('SPATIAL_RUNNING', 'Этот запуск уже имеет worker.') from error
        b = Boundary(root, request, progress)
        resources = contextlib.ExitStack()
        def boundary():
            owner(); b()
        try:
            try: resources.enter_context(heavy_slot(b.heavy))
            except BlockingIOError: raise Hold('PAUSED', 'OTHER_COMPASS_HEAVY_WORKER')
            owner(); p = prepare(root, request, b)
            if (root/'result/commit.json').is_file():
                validate_result(root)
                from .analysis_spatial_report import create_report
                b.phase = 'REPORT'
                b.completed = b.expected = len(p['scene_ids'])
                create_report(root, boundary=boundary)
                b.save('COMPLETE'); return read(root/'state.json')
            source_freshness(root, p, boundary)
            if len(p['scene_ids']) > 10:
                from .analysis_spatial_resources import canary_estimate
                canary = canary_estimate(root, p)
                atomic_json(root/'canary-estimate.json', canary)
                if not canary['ready']: raise Hold('PAUSED', 'CANARY_REQUIRED_FOR_FULL_PROJECT')
            groups = sorted({(u['analysis_group'], u['scene_id']) for u in p['roster']})
            b.expected = len(groups)
            for index, (group, scene) in enumerate(groups):
                b.completed = index; b.phase = 'OBSERVED'; boundary()
                data = {}; primaries = {}; outputs = {}
                cross_name = identity([group, scene]); cross_folder = root/'cross-inputs'/cross_name
                th_marks = {}
                if cross_name in p['cross_inputs']:
                    verify_commit(cross_folder, kind='SPATIAL_CROSS_INPUT')
                    cross_manifest = verify_sealed(read(cross_folder/'manifest.json'))
                    require(cross_manifest['id'] == p['cross_inputs'][cross_name], 'SPATIAL_CROSS_CHANGED', 'Изменён TH-сигнал.')
                    th_marks = {r['neun_object_key']: r['TH_fluorescence'] for r in iter_rows(cross_folder, cross_manifest['table'])}
                for item in [u for u in p['roster'] if u['analysis_group'] == group and u['scene_id'] == scene]:
                    key = item['key']; value, rows, labels, support = load_input(root, key)
                    require(value['id'] == p['inputs'][key], 'SPATIAL_INPUT_CHANGED', 'Изменён кэш входа.')
                    for row in rows:
                        if row['object_key'] in th_marks:
                            row['saved_TH_fluorescence'] = th_marks[row['object_key']]
                    if value['unit']['target'] == '647_soma' and th_marks:
                        value['numerical_id'] = identity([value['numerical_id'], cross_manifest['id']])
                    data[value['unit']['target']] = (value, rows, labels, support)
                    folder = root/'parts'/key/'observed'
                    if (folder/'commit.json').exists():
                        part = read_part(folder, p['id'])
                        primary = primary_from_input(value, rows, support) if value['state'] == 'READY' else None
                        details = part['metadata']
                    elif value['state'] == 'READY':
                        tables, primary = field_rows(value, rows, labels, support,
                                                     included=item['included'], boundary=boundary)
                        if primary:
                            more, raw = observed(primary, p['recipe']['id'], boundary)
                            for name in TABLES: tables[name].extend(more[name])
                        else:
                            raw = dict(radii=[], values={}, reason='COMMON_ROI_UNAVAILABLE')
                        details = dict(radii=raw['radii'], values=raw['values'], reason=raw.get('reason'), recipe_id=p['recipe']['id'],
                                       F_state=raw.get('F', {}).get('state') if raw.get('F') else None)
                        tables['STABILITY'].extend(sensitivity(value, rows, support, primary, details, boundary))
                        arrays = dict(probes=raw['F']['points'], clearance=raw['F']['clearance']) if raw.get('F') else None
                        write_part(folder, p['id'], tables, details, arrays)
                    else:
                        primary = None; details = dict(radii=[], values={}, reason=value['reason'])
                        from .analysis_spatial_measure import context
                        tables = {name: [] for name in TABLES}
                        tables['FIELD_DENSITY'] = [datum('density', None, 'objects/mm3', reason=value['reason'], **context(value['unit']))]
                        write_part(folder, p['id'], tables, details)
                    outputs[value['unit']['target']] = details
                    if primary and primary['supported']:
                        primaries[value['unit']['target']] = primary
                cross_outputs(root, p, group, scene, data, primaries, boundary)
                from .analysis_spatial_simulation import simulate_unit
                for target, primary in primaries.items():
                    b.phase = 'CONDITIONAL_MODELS'; boundary()
                    simulate_unit(root, p, primary, outputs[target], primaries, boundary)
                b.completed = index+1; b.save()
            b.phase = 'AGGREGATE_AND_VERIFY'; boundary()
            finalize(root, p, boundary)
            from .analysis_spatial_report import create_report
            b.phase = 'REPORT'; create_report(root, boundary=boundary)
            b.completed = len(groups); b.save('COMPLETE')
            return read(root/'state.json')
        except Hold as error:
            b.save(error.state, error.reason); return read(root/'state.json')
        except BaseException as error:
            b.save('STALE' if getattr(error, 'code', '').endswith(('CHANGED', 'SOURCE_BUSY')) else 'FAILED',
                   getattr(error, 'code', type(error).__name__))
            raise
        finally:
            resources.close()


def cross_outputs(root, p, group, scene, data, primaries, boundary):
    folder = root/'cross-parts'/identity([group, scene])
    if (folder/'commit.json').is_file():
        read_part(folder, p['id']); return
    tables = {name: [] for name in TABLES}
    for a, b in [('488_soma', '647_soma'), ('488_soma', 'DAPI_nucleus'),
                 ('647_soma', '488_soma'), ('DAPI_nucleus', '488_soma')]:
        if a not in primaries or b not in primaries:
            tables['NEIGHBOURHOODS'].append(datum('directed_neighbourhood', None, 'objects/um3',
                reason='CHANNEL_COMMON_SUPPORT_OR_REGISTRATION_UNAVAILABLE', scene_id=scene,
                analysis_group=group, target=a, target_channel=b, domain='COMMON_ROI'))
            continue
        ua, ub = primaries[a]['source']['unit'], primaries[b]['source']['unit']
        registered = (ua['grid'] == ub['grid'] and ua['source_file_id'] == ub['source_file_id']
                      and ua.get('registration') == ub.get('registration') == 'VERIFIED_SAME_SOURCE_SCENE_AXES')
        if not registered:
            tables['NEIGHBOURHOODS'].append(datum('directed_neighbourhood', None, 'objects/um3',
                reason='CROSS_CHANNEL_REGISTRATION_UNKNOWN', scene_id=scene, target=a,
                target_channel=b, analysis_group=group, domain='COMMON_ROI'))
            continue
        if not primaries[a]['window'].same_support(primaries[b]['window']):
            tables['NEIGHBOURHOODS'].append(datum('directed_neighbourhood', None, 'objects/um3',
                reason='CROSS_CHANNEL_OBSERVATION_SUPPORT_DIFFERS', scene_id=scene, target=a,
                target_channel=b, analysis_group=group, domain='COMMON_ROI'))
            continue
        more, _ = directed(primaries[a], primaries[b], boundary=boundary)
        for name in TABLES: tables[name].extend(more[name])
        if 'DAPI_nucleus' in (a, b):
            from .analysis_cross_channel import associate
            soma, nucleus = ('488_soma', 'DAPI_nucleus')
            if soma in data and nucleus in data:
                assoc = associate(data[soma][2], data[nucleus][2], data[soma][1], data[nucleus][1],
                                  registration='VERIFIED_SAME_SOURCE_SCENE_AXES', threshold=.5)
                links = {(r['soma_object_key'], r['nucleus_object_key']) for r in assoc['pairs'] if r['complete_pair']}
                if a == 'DAPI_nucleus': links = {(y, x) for x, y in links}
                more, _ = directed(primaries[a], primaries[b], boundary=boundary, excluded_links=links)
                for name in TABLES: tables[name].extend(more[name])
    write_part(folder, p['id'], tables)


def finalize(root, p, boundary):
    from .analysis_spatial_aggregate import aggregate
    tables, meta = aggregate(root, p, boundary)
    folder = root/'result'; folder.mkdir(exist_ok=True)
    manifests = {}
    for name in TABLES:
        boundary()
        manifests[name] = write_rows(folder, name.lower(), tables[name])
    freshness = source_freshness(root, p, boundary)
    boundary()
    result = sealed(dict(schema='compass.analysis-spatial-result/1', plan_id=p['id'],
        run_id=p['run_id'], project_id=p['project_id'], tables=manifests, summary=meta,
        source_freshness=freshness, biological_n=1, scientific_qualification=False,
        expected_scenes=len(p['scene_ids']), expected_units=len(p['roster']), limitations=LIMITS,
        original_Analysis_unchanged=True, new_inference=False, new_training=False))
    atomic_json(folder/'result.json', result)
    commit(folder, ['result.json']+[s['file'] for m in manifests.values() for s in m['shards']],
           binding=dict(plan_id=p['id']), kind='SPATIAL_RESULT')
    return result
