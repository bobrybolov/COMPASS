"""Finite local resource admission; foreign jobs are observed, never signalled."""
from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .analysis_contracts import require
from .analysis_contracts import read, verify_sealed, verify_commit


def foreign_heavy_processes():
    if not Path('/proc').is_dir(): return []
    result = subprocess.run(['ps', '-eo', 'pid,pcpu,rss,args'], capture_output=True, text=True, check=True)
    rows = []
    for line in result.stdout.splitlines()[1:]:
        fields = line.split(None, 3)
        if len(fields) != 4: continue
        pid, cpu, rss, command = fields
        if int(pid) in (os.getpid(), os.getppid()): continue
        science = next((name for name in ('maria.project_analysis', 'maria.specimen_corrected',
                       'czi_route.real_train', 'czi_route.xy_volume_pipeline_cli', 'cellpose.train')
                        if '-m '+name in command or '/'+name.replace('.', '/') in command), None)
        tests = ' -m pytest ' in command and float(rss) > 512*1024
        if (science and float(cpu) > 5 or tests and float(cpu) > 20) and ' -c ' not in command:
            rows.append(dict(pid=int(pid), cpu_percent=float(cpu), RSS_bytes=int(rss)*1024,
                             kind=science or 'FOREIGN_LARGE_TEST_SUITE'))
    return rows


@contextlib.contextmanager
def heavy_slot(required):
    if not required:
        yield; return
    path = Path(tempfile.gettempdir())/('compass-local-spatial-heavy-'+str(os.getuid())+'.lock')
    fd = os.open(path, os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW, 0o600)
    try:
        require(os.fstat(fd).st_uid == os.getuid(), 'SPATIAL_RESOURCE_OWNER', 'Чужой resource lock.')
        fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def estimate(units, configuration, destination):
    r = configuration['resources']; B = configuration['B']
    points = sum(u.get('expected_object_count', 0) for u in units)
    largest = max((len(u.get('grid', {}).get('context_source_z', []))
                   *int(__import__('math').prod(u.get('grid', {}).get('shape_yx', [0]))) for u in units), default=0)
    model_count = len(configuration['models'])
    bins = max((min(25, len(u['grid']['core_source_z'])*u['grid']['spacing_zyx_um'][0]/2)
                /max(u['grid']['spacing_zyx_um']) for u in units if u.get('grid')), default=0)
    if configuration['mode'] == 'FORMAL_CONDITIONAL':
        from .analysis_spatial_statistics import required_B
        if B < required_B(len(units)*model_count*len(configuration['formal_metrics'])): B = 0
    simulations = int(len(units)*model_count*B*max(1, bins)*40*8*2)
    disk = int(sum((u.get(k) or {}).get('bytes', 0) for u in units for k in ('labels', 'support'))
               +points*16384+len(units)*256000+simulations+128*1024**2)
    ram = int(max(512*1024**2, largest*48+384*1024**2, simulations/max(1, len(units))))
    return dict(estimated_RAM_bytes=ram, estimated_disk_bytes=disk,
                available_disk_bytes=shutil.disk_usage(destination).free,
                fits_declared_RAM=ram <= r['RAM_MiB']*1024**2,
                fits_declared_disk=disk <= r['disk_MiB']*1024**2,
                duration_seconds=None, duration_reason='ADDRESS_CANARY_REQUIRED',
                assumptions='CONSERVATIVE_STORAGE_OF_RAW_SIMULATION_BLOCKS_AND_FULL_RESULTS')


def canary_estimate(root, plan):
    candidates = []
    for path in Path(root).parent.glob('*/plan.json'):
        if path.parent == Path(root) or not (path.parent/'result/commit.json').is_file(): continue
        p = verify_sealed(read(path), 'compass.analysis-spatial-plan/1')
        if (len(p['scene_ids']) != 1 or p['source_analysis']['id'] != plan['source_analysis']['id']
                or p['analysis_group'] != plan['analysis_group'] or p['cohort']['id'] != plan['cohort']['id']
                or p['runtime'] != plan['runtime'] or p['code'] != plan['code']
                or p['configuration']['B'] != plan['configuration']['B']
                or p['configuration']['models'] != plan['configuration']['models']
                or p['configuration']['mode'] != plan['configuration']['mode']): continue
        proof = verify_commit(path.parent/'result', binding=dict(plan_id=p['id']), kind='SPATIAL_RESULT')
        result = verify_sealed(read(path.parent/'result/result.json'), 'compass.analysis-spatial-result/1')
        if result['summary']['ready_units'] != len(p['roster']) or {u['target'] for u in p['roster']} != {'488_soma','647_soma','DAPI_nucleus'}: continue
        timings = read(path.parent/'phase-times.json')
        compute = sum(timings.get(k, 0.) for k in ('OBSERVED', 'CONDITIONAL_MODELS'))
        if compute > 0:
            candidates.append(dict(run_id=p['run_id'], plan_id=p['id'], result_commit=proof['id'],
                canary_compute_seconds=compute, estimated_project_compute_seconds=compute*len(plan['scene_ids']),
                phases=timings, extrapolation='ONE_ADDRESSED_SCENE_LINEAR_WITH_FIELD_COUNT_NOT_GUARANTEE'))
    return dict(ready=bool(candidates), evidence=sorted(candidates, key=lambda x: x['run_id']),
                reason=None if candidates else 'COMPATIBLE_COMPLETED_THREE_CHANNEL_CANARY_REQUIRED')


def choose_canary(source, analysis_group=None):
    """Select only by pre-existing workload and 3D prerequisites, never a metric."""
    from .analysis import plan
    p = plan(source); scenes = {}
    groups = sorted({u['analysis_group'] for u in p['units']})
    if analysis_group is None:
        require(len(groups) == 1, 'SPATIAL_VARIANT_REQUIRED', 'Сначала выберите вариант моделей/сборки.')
        analysis_group = groups[0]
    for u in p['units']:
        if u['analysis_group'] == analysis_group: scenes.setdefault(u['scene_id'], []).append(u)
    candidates = sorted(scenes, key=lambda s: (-sum(u.get('expected_object_count', 0) for u in scenes[s]), s))
    for scene in candidates:
        units = scenes[scene]
        if len(units) != 3 or {u['target'] for u in units} != {'488_soma','647_soma','DAPI_nucleus'} or any(u['state'] != 'READY' for u in units): continue
        ready = True
        for u in units:
            f = Path(source)/'units'/u['key']/'result.json'
            if not f.is_file(): ready = False; break
            d = read(f).get('domains', {}).get('COMMON_ROI')
            if not d or not d['count_supported'] or (d['summary'].get('count') or 0) < 2:
                ready = False; break
            span = min(b-a for a,b in zip(d['frame']['lower_xyz_um'],d['frame']['upper_xyz_um']))
            if span/2 <= max(u['grid']['spacing_zyx_um']): ready = False; break
        if ready: return [scene]
    require(False, 'SPATIAL_CANARY_UNAVAILABLE', 'Нет сцены с тремя пригодными COMMON_ROI и поддержанными 3D-радиусами.')
