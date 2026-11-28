"""Project-local D06 workspace over the existing single-project Analysis route."""
from pathlib import Path
import copy
import fcntl
import numpy as np

from .analysis_contracts import (read, require, sealed, verify_sealed, identity,
                                 file_binding, check_binding, atomic_json, TARGETS)
from . import experiment_comparison as E
from . import project_analysis_handoff as H


def sources(root, project_id):
    base, state, member = H.context(root, project_id)
    out = []
    for run in base['runs'].values():
        marker = Path(run['path'])/'ANALYSIS_OFFERS.json'
        if not marker.is_file():continue
        index = read(marker)
        ref = index.get('projects', {}).get(member['project_id'])
        if not ref:continue
        from .analysis_contracts import inside, file_hash
        path = inside(marker.parent, ref['file'])
        require(file_hash(path) == ref['sha256'], 'ANALYSIS_APPLICATION_BINDING', 'Изменено предложение применения.')
        value = verify_sealed(read(path), 'compass.experiment-application-analysis/1')
        out.append(dict(path=str(path), label=value['branch']+' · '+value['application_id'][:12],
                        application_id=value['application_id'], units=len(value['rows']),
                        ready=sum(r.get('analysis_inputs_complete', False) for r in value['rows'])))
    from .experiment_onboarding import queue
    from .core import RouteError
    try:
        item=(queue(root) or {}).get('projects',{}).get(member['project_id'],{})
        if item.get('workspace') and item['workspace']['source_generation']==item['segmentation_id']:
            plan=read(check_binding(item['workspace']['plan']))
            scope=plan['profiles']['project_scope']
            path=check_binding(scope['source'])
            out.append(dict(path=str(path),label='Автоматическая очередь · '+item['segmentation_id'][:12],
                            application_id=item['segmentation_id'],units=len(plan['units']),
                            ready=sum(u['state']=='READY' for u in plan['units'])))
    except (OSError,RouteError):
        pass  # The optional M07a intake has its own queue diagnostics.
    from .experiment_local_application import folder
    from .experiment_onboarding_contracts import SOURCE
    for path in (folder(root)/'analysis'/member['project_id']).glob('*.json'):
        try:
            value=verify_sealed(read(path),SOURCE)
            require(value['project_id']==member['project_id'] and value['experiment_id']==base['experiment_id']
                    and path.stem==value['id'],'ANALYSIS_PROJECT','Опись другого проекта.')
        except (OSError,RouteError,ValueError):
            continue
        out.append(dict(path=str(path),label='Локальный датасет · '+value['id'][:12],
                        application_id=value['generation'],units=len(value['rows']),
                        ready=sum(r['result'] is not None for r in value['rows'])))
    return sorted(out, key=lambda r:(r['label'], r['path']))


def application_fields(unit, destination):
    """Repackage actual returned cellprob, never reconstruct it from labels/W."""
    from .analysis_xy_qc_contracts import DIAGNOSTICS, binding, diagnostics
    from .learning_application_return import read_unit
    from .xy_qc_diagnostics import atomic_array
    from .xy_volume_input import grid as acquired_grid
    if unit.get('source_kind') != 'EXPERIMENT_APPLICATION_V2' or unit.get('logit_basis') != 'YX_SINGLE':return None
    path = Path(check_binding(unit['upstream']))
    result = read_unit(path)
    profile = read(path.parent/'inference-profile.json')
    threshold = profile.get('inference', {}).get('cellprob_threshold')
    if threshold is None:threshold = profile.get('arguments', {}).get('cellprob_threshold')
    require(type(threshold) in (int,float) and np.isfinite(threshold),
            'QC_DIAGNOSTICS_THRESHOLD', 'В полученном профиле нет фактического порога cellprob.')
    folder = Path(destination)/identity(binding(unit));folder.mkdir(parents=True, exist_ok=True)
    manifest = folder/'manifest.json'
    if not manifest.exists():
        with np.load(check_binding(unit['application_fields']), allow_pickle=False) as arrays:
            field = arrays['cellprob']
            atomic_array(folder/'cellprob.npy', field)
        actual_grid=acquired_grid(list(field.shape),unit['grid']['context_source_z'],unit['grid']['spacing_zyx_um'],
            [unit['grid']['context_source_z'].index(z) for z in unit['grid']['core_source_z']])
        atomic_json(folder/'source.json', sealed(dict(schema='compass.xy-qc-source/1',
            provenance=dict(weights_sha256=unit['model_sha256'],preparation_sha256=unit['preparation_sha256'],
                inference_profile_sha256=unit['inference_profile_sha256'],model_input_sha256=unit['prepared_input_sha256'],
                model_runtime=unit['runtime']),
            project_id=unit['project_id'],scene_id=unit['scene_id'],target=unit['target'],grid=actual_grid,
            field_sha256=file_binding(folder/'cellprob.npy')['sha256'],threshold=threshold,
            neutral_sha256=result['source']['data']['sha256'],file='cellprob.npy',dtype='float32',axes='ZYX',sigmoid_applied=False,
            application_id=result['application_id'], unit=unit['upstream'], fields=unit['application_fields'],
            actual_inference_profile=file_binding(path.parent/'inference-profile.json'),
            model_engine=result['model_engine'], synthetic=result['data_environment']=='SYNTHETIC',
            origin='ORIGINAL_INFERENCE', logits_reconstructed=False)))
        value = sealed(dict(schema=DIAGNOSTICS, binding=binding(unit), cellprob_threshold=threshold,
            axes='ZYX', dtype='float32', origin='ORIGINAL_INFERENCE', sigmoid_applied=False,
            files={n:file_binding(folder/n)['sha256'] for n in ('cellprob.npy','source.json')},
            source_z=unit['grid']['context_source_z'], qualification='ENGINEERING_NOT_ACCURACY'))
        atomic_json(manifest, value)
        atomic_json(folder/'commit.json', dict(schema=DIAGNOSTICS, sha256=file_binding(manifest)['sha256']))
    ref = file_binding(manifest)
    diagnostics({**unit, 'qc_diagnostics':ref}, arrays=False)
    return ref


def prepare(root, project_id, source, *, expected, profiles=None, resources=None):
    """No source project writer; no training/inference. One deterministic intake."""
    from .analysis_sources import resolve_segmentation
    from .analysis_planning import prepare as prepare_plan
    from .project import Project
    base, state, member = H.context(root, project_id)
    require(tuple(expected) == E.revisions(base, state), 'COMPARISON_STALE', 'Обновите состав эксперимента.')
    pid = member['project_id'];original = base['projects'][pid]['directory']
    kind = read(source).get('schema')
    descriptor = resolve_segmentation(source, original_project=original if kind!='compass.analysis-input/1' else None)
    require(E.M.canonical(base, descriptor['project_id']) == pid, 'ANALYSIS_PROJECT', 'Результаты другого проекта.')
    require(descriptor['project_id'] == pid, 'PROJECT_ID_RECONCILIATION_REQUIRED',
            'Для нового QC используйте канонический UUID; старые сводки принимаются через согласование UUID.')
    units = descriptor['units']
    require(units and all(u['role']=='PROJECT' for u in units)
            and {u['environment_kind'] for u in units} == {member['environment']},
            'ANALYSIS_PROJECT', 'Нужен один проект и одно окружение REAL/SYN.')
    generation = descriptor['upstream'].get('application_id', descriptor['id'])
    profiles = copy.deepcopy(profiles or {})
    profiles.pop('project_scope',None)
    # Generated diagnostic locators belong to the addressed workspace, rather
    # than to the user's numerical profile. Do not create a new intake merely
    # because an already-mounted page returns those managed locators.
    managed_keys={u['key'] for u in units if u.get('source_kind')=='EXPERIMENT_APPLICATION_V2'}
    external={k:v for k,v in profiles.get('xy_qc_diagnostics',{}).items() if k not in managed_keys}
    if external:profiles['xy_qc_diagnostics']=external
    else:profiles.pop('xy_qc_diagnostics',None)
    scope = dict(schema='compass.project-analysis-context/1', experiment_id=base['experiment_id'], project_id=pid,
        biological_unit_id=member['biological_unit_id'], observation_id=member['observation_id'],
        source_generation=generation, descriptor_id=descriptor['id'], source=file_binding(source),
        priority_target='488_soma', comparison_scope='PROJECT_ALL_EXPECTED', preview=False)
    from .analysis import code_pins
    # A new immutable build creates a new addressed successor; it must not
    # return an old plan that its runtime dispatch guard cannot execute.
    key = identity(dict(context=scope, profiles=profiles, build=code_pins()))
    directory = Path(root).resolve()/'project-analysis'/pid/key
    directory.mkdir(parents=True, exist_ok=True)
    with (directory/'intake.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        profiles['project_scope'] = scope
        for unit in units:
            if unit['state']=='READY':
                ref = application_fields(unit, directory/'diagnostic-inputs')
                if ref:profiles.setdefault('xy_qc_diagnostics', {})[unit['key']] = ref
        workspace = Project(directory, title=base['projects'][pid]['title']+' · QC / Analysis', specimen=member['biological_unit_id'])
        try:
            result = prepare_plan(directory, workspace.meta('id'), [descriptor], profiles, resources or {}, None,
                                  review_required=True,experiment=root)
            for a,b,c in result['registrations']:workspace.put(a,b,c)
        finally:workspace.close()
        plan = read(Path(result['root'])/'plan.json')
        value = sealed(dict(schema=H.WORKSPACE, **{k:scope[k] for k in ('experiment_id','project_id','biological_unit_id','observation_id','source_generation')},
            directory=str(directory), analysis_root=result['root'], plan=file_binding(Path(result['root'])/'plan.json'),
            descriptor_id=descriptor['id'], priority_target='488_soma', automatic_analysis=False))
        def action(_, draft):
            history = draft.setdefault('analysis_workspaces', {}).setdefault(pid, [])
            if all(r['id'] != value['id'] for r in history):history.append(E.store(root, 'analysis-workspaces', value))
        new = E.update(root, expected, action)
    return value, new


def open_workspace(root, ref):
    value = E.load(root, ref, H.WORKSPACE)
    base, state, member = H.context(root, value['project_id'])
    require(value['observation_id']==member['observation_id'] and value['biological_unit_id']==member['biological_unit_id'],
            'ANALYSIS_OBSERVATION_CHANGED', 'Изменилась привязка наблюдения; прежнее рабочее место доступно как архив.')
    check_binding(value['plan'])
    plan = read(value['plan']['path'])
    require(plan['project_id']==value['project_id'] and plan['profiles']['project_scope']['source_generation']==value['source_generation'],
            'ANALYSIS_PROJECT', 'План другого проекта или поколения.')
    return value


def readiness(value):
    from .analysis import read_run
    from .analysis_scene_review import review_packet, require_review
    root = Path(value['analysis_root']);plan, ledger, status = read_run(root)
    packet = review_packet(root, read(root/'active-cohort.json')['cohort_id'])
    old = read(root/'scene-review.json') if (root/'scene-review.json').exists() else None
    stale = bool(old and (old.get('queue') or {}).get('id') != packet['queue']['id'])
    unresolved = [r['scene_id'] for r in packet['cohort']['scene_rows']
                  if r['scene_id'] in packet['queue']['required'] and (r['decision']=='REVIEW' or not r['reviewed'])]
    confirmed = bool(old and old['state']=='QC_REVIEW_CONFIRMED' and not stale)
    if confirmed:require_review(root, plan)
    return dict(project_id=value['project_id'], source_generation=value['source_generation'],
        confirmed=confirmed, state='STALE_QC_EVIDENCE' if stale else 'QC_REVIEW_CONFIRMED' if confirmed else 'WAIT_QC_REVIEW',
        required=len(packet['queue']['required']), unresolved=unresolved, blocked=packet['queue']['blocked'],
        expected=len(plan['units']), verified=sum(r['state']=='DONE' for r in ledger['units'].values()),
        analysis_state=status['state'])
