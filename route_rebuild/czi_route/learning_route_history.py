"""L01 readers and immutable catalogue observations, not a training executor.

Historical numerical contracts remain owned by their original readers.  An
observation can describe a completed search or unavailable weights without
creating a model.  Detached research evidence is never a scientific release.
"""
from copy import deepcopy
from pathlib import Path

from . import experiment_manager as E
from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS, MODEL_SHA256, RouteError, file_hash
from .remote_contracts import RemoteError, digest, read_json, require, relative
from .learning_catalog_contracts import read_bound, pointer, verify_pointer, supplement
from .learning_epoch_history import audit

SCHEMA = 'compass.learning-route-history/1'
ENTRY = 'compass.learning-history-observation/1'
INDEX = 'compass.learning-history-index/1'
MODERN = ('compass.experiment-learning-run/1', 'compass.experiment-learning-run/2',
          'compass.article-pooled-yx/2', 'compass.article-pooled-fixed-yx/2')
ARTICLE = MODERN[2:]
ERRORS = (OSError, ValueError, KeyError, TypeError, RemoteError, RouteError)


def index(value):
    return value.get('catalog', {}).get('training_history', dict(schema=INDEX, entries={}))


def validate(value, history):
    require(history.get('schema') == INDEX, 'CATALOG_SCHEMA', 'Неизвестная версия истории обучения.')
    for key, row in history['entries'].items():
        verify_sealed(row, ENTRY)
        require(key == row['key'] and row['experiment_id'] == value['experiment_id']
                and row['target'] in TARGETS and row['route'] in ('XY', 'ORTHOGONAL')
                and row.get('model_id') in (None, *value['models'])
                and row['scientific_qualification'] is False and row['training_started'] is False,
                'CATALOG_REFERENCE', 'Нарушена привязка истории обучения.')
        if row.get('model_id'):
            m = value['models'][row['model_id']]
            require(row['terminal'] == 'FINAL_MODEL_READY' and m['target'] == row['target']
                    and m['weights']['sha256'] == row['weights_sha256'],
                    'MODEL_PROVENANCE_CONFLICT', 'История относится к другим весам.')
        if row['terminal'] == 'NO_INNER_GAIN':
            require(row.get('model_id') is None and row.get('weights_sha256') is None,
                    'MODEL_PROVENANCE_CONFLICT', 'Поиск без прироста не является моделью.')


def _plan(path):
    value, ref = read_bound(path)
    if value.get('schema') in ARTICLE:
        # The exported article wrapper seals the engine plan with sha256; the
        # Engine receives the *unwrapped* plan. Never change the historical hash.
        verify_sealed(value, value['schema'], field='sha256')
        value = {k: v for k, v in value.items() if k != 'sha256'}
    return value, ref


def _read_optional(path, refs):
    if not Path(path).is_file():
        return None
    result, ref = read_bound(path)
    refs.append(ref)
    return result


def _roles_and_dose(plan, target):
    from . import learning_protocol as P
    recipe = P.recipe_for(plan['recipe'])
    require(plan['recipe_sha256'] == digest(recipe) and plan['route'] in ('XY', 'ORTHOGONAL')
            and target in plan['targets'] and plan['mode'] in ('ADAPTIVE', 'FIXED_100')
            and all(s['role'] == 'TRAIN' and s['target'] in plan['targets'] for s in plan['sources']),
            'CHECK_TRAINING_FORBIDDEN', 'План содержит не только объявленные TRAIN.')
    rows = [s for s in plan['sources'] if s['target'] == target]
    require(rows and len({s['id'] for s in rows}) == len(rows)
            and len({s['native_identity'] for s in rows}) == len(rows)
            and all(s['environment'] == plan['data_environment'] and s['reference_ready'] for s in rows),
            'LEARNING_SOURCE_REVISIONS', 'Повторная acquisition/канал.')
    current = P.dose(rows, plan['route'], recipe=recipe)
    # Earlier isolated /2 plans freeze the sources and recipe but omit the
    # duplicated dose projection. Derive it; the original final card reader
    # still requires the exact computed dose and number of updates.
    if 'dose' in plan:
        require(plan['dose'][target] == current, 'LEARNING_MODEL_DOSE', 'Изменён состав TRAIN или равновесная доза n.')
    else:
        require(plan.get('schema') in MODERN[:2] and plan.get('only_gradient_role')=='TRAIN'
                and plan.get('CHECK_used_for_selection') is False,
                'LEARNING_MODEL_DOSE','Изменён состав TRAIN или равновесная доза n.')
    candidates = plan['initializations'][target]
    require(candidates and len(candidates) <= 8 and (plan['data_environment'] != 'REAL' or
            all((i['model_id'] is None) == (i['weights']['sha256'] == MODEL_SHA256) for i in candidates)), 'LEARNING_MODEL_INITIAL', 'Не совпало происхождение исходных весов.')
    # The released offline P8 fixed plan kept its source adaptive fold
    # declaration. It was not executed by the fixed engine; retain the
    # declared plan and verify that inherited roster rather than rewrite it.
    inherited_folds = plan.get('schema') == 'compass.article-pooled-fixed-yx/2'
    if plan['mode'] == 'ADAPTIVE' or len(candidates) > 1 or inherited_folds:
        known = dict(history_known=all(i['ancestry']['history_known'] for i in candidates),
                     source_identities=sorted({s for i in candidates for s in i['ancestry']['source_identities']}),
                     biological_units=sorted({s for i in candidates for s in i['ancestry']['biological_units']}))
        require(P.folds(rows, known, base_seed=plan['seed']) == plan['folds'][target],
                'WAIT_TRAIN_VALIDATION', 'Изменены закреплённые TRAIN folds.')
    else:
        require(not plan['folds'][target], 'LEARNING_MODEL_SELECTION', 'У фиксированной дозы нет TRAIN подбора.')
    return rows, current


def verify_pooled_intake(plan, target, pool_root):
    """Verify the actual archived TRAIN-only neutral W and volume GT closure.

    The P8 article adapter is a reader of its exact historical contract;
    the common Z selector and model application remain future L04/L05 work.
    """
    import numpy as np
    from .learning_data import arrays
    from . import xy_volume_input as X, xy_volume_check as C
    from .learning_protocol import MULTIPROJECT_RECIPE
    root = Path(pool_root).resolve()
    train = root.parent
    intake, origin = read_bound(train/'intake.json')
    verify_sealed(intake,field='sha256')
    require(intake['sha256']==plan['intake_sha256'] and intake['experiment_id']==plan['experiment_id']
            and intake['recipe_sha256']==digest(MULTIPROJECT_RECIPE)
            and intake['CHECK_used'] is False and intake['base_sha256']==MODEL_SHA256
            and all(s['role']=='TRAIN' for s in intake['sources']),
            'LEARNING_MODEL_BINDING','Отчёт другого плана.')
    selected=[s for s in intake['sources'] if s['target']==target]
    require(selected==[s for s in plan['sources'] if s['target']==target],
            'LEARNING_MODEL_DOSE','Изменён состав TRAIN или равновесная доза n.')
    declared=[r for r in intake['refs'] if r['target']==target]
    mapping={r['source_id']:r for r in declared}
    require(len(mapping)==len(declared)==len(selected) and set(mapping)=={s['id'] for s in selected},
            'CATALOG_ROSTER','Неверная объявленная выборка.')
    roster, roster_ref=read_bound(train/'rosters'/(target+'.json'))
    verify_sealed(roster,field='sha256')
    require(roster['sha256']==plan['roster_sha256'] and {f['source_id'] for f in roster['fields']}==set(mapping),
            'CATALOG_ROSTER','Неверная объявленная выборка.')
    refs=[origin,roster_ref]
    verified=[]
    for source in selected:
        row=mapping[source['id']]
        paths=[]
        for name,sha_key in [('input','input_sha256'),('gt','reference_sha256')]:
            path=train/relative(row[name])
            require(path.resolve().is_relative_to(train) and not path.is_symlink(),
                    'CATALOG_PATH','Файл выходит за пределы выбранного комплекта.')
            ref=pointer(path)
            require(ref['sha256']==row[sha_key], 'CATALOG_INPUT_CHANGED','Вход изменился после предпросмотра.')
            refs.append(ref);paths.append(path)
        manifest=read_json(paths[0])
        require(manifest['role']=='TRAIN' and manifest['target']==target and
                manifest['project_id']==source['project_id'] and manifest['scene_id']==source['scene_id']
                and manifest['provenance']['weights_sha256']==MODEL_SHA256
                and manifest['provenance']['preparation_sha256']==source['provenance']['preparation_sha256'],
                'CHECK_TRAINING_FORBIDDEN','План содержит не только объявленные TRAIN.')
        image,labels,support=arrays(root,source)
        m,raw=X.read(paths[0]);gt,truth,observed=C.reference(paths[1],m)
        require(m['grid']==X.grid(list(image.shape),source['geometry']['source_z'],source['geometry']['spacing_zyx_um'])
                and np.array_equal(image,raw['image']) and np.array_equal(labels,truth)
                and np.array_equal(support,raw['observation_support']) and np.array_equal(support,observed),
                'CATALOG_SOURCE_CHANGED','Дополнение относится к другой W/GT.')
        verified.append(source['id'])
    base=train/'base.weights'
    base_state='BYTES_VERIFIED' if base.is_file() and file_hash(base)==MODEL_SHA256 else 'NOT_VERIFIED'
    return dict(source_ids=sorted(verified),BASE=base_state,refs=refs,CHECK_arrays_read=0)


def _bindings(root, value, rows, pool_root=None):
    """Exact historical revisions; never reinterpret an ID using a newer GT.

    A matching registered source may be stale for a new run while remaining
    exact evidence of a past exposure.  Missing provenance stays unknown.
    """
    from .learning_collections import _same_region, _linked_sources
    result = []
    for source in rows:
        pid = source.get('project_id')
        possible = []
        if pid in value['projects']:
            for candidate in value['sources'].values():
                if (candidate['role'] == 'TRAIN' and candidate['target'] == source['target']
                        and candidate['environment']==source['environment'] and candidate['reference_ready']
                        and candidate['biological_unit_id'] == source['biological_unit_id']
                        and E.canonical(value, candidate['project_id']) == E.canonical(value, pid)
                        and _same_region(value, candidate, source)
                        and candidate['data']['sha256'] == source['data']['sha256']
                        and candidate['geometry'] == source['geometry']
                        and all(candidate.get('provenance', {}).get(k) == source.get('provenance', {}).get(k)
                                for k in ('W_sha256', 'GT_sha256', 'preparation_sha256'))):
                    possible.append(candidate)
        candidate = next((s for s in possible if s['id'] == source['id']),
                         min(possible, key=lambda s: s['id']) if possible else None)
        status = 'REGISTERED_SOURCE_UNKNOWN'
        if candidate:
            try:
                E.checked(root, candidate['data'])
                from .learning_catalog_contracts import read_evidence
                proof = read_evidence(root, candidate)
                # Legacy exact registered data remain observable, but REAL
                # W/GT lineage must have its original evidence, not SHA alone.
                if candidate['environment'] == 'REAL' and not proof:
                    _, gaps = training_evidence_readonly(candidate)
                    status = 'BYTES_VERIFIED' if not gaps else 'W_GT_LINEAGE_UNKNOWN'
                else:
                    status = 'BYTES_VERIFIED'
            except ERRORS:
                status = 'SOURCE_DATA_UNAVAILABLE'
        if candidate and any(_same_region(value,a,b) for a in _linked_sources(value,[candidate])
                             for b in value['sources'].values() if b['role']=='CHECK'):
            status='TRAIN_CHECK_OVERLAP'
        external = 'NOT_CHECKED'
        if pool_root is not None:
            try:
                E.checked(pool_root, source['data'])
                external = 'BYTES_VERIFIED'
            except ERRORS:
                external = 'SOURCE_DATA_UNAVAILABLE'
        result.append(dict(source_id=source['id'], registered_source_id=candidate['id'] if candidate else None,
                           project_id=pid, biological_unit_id=source['biological_unit_id'],
                           scene_id=source['scene_id'], target=source['target'], native_identity=source['native_identity'],
                           W_sha256=source.get('provenance', {}).get('W_sha256'),
                           GT_sha256=source.get('provenance', {}).get('GT_sha256'),
                           data_sha256=source['data']['sha256'], reference_z=source['geometry']['source_z'],
                           binding_state=status, external_pool=external))
    return result


def training_evidence_readonly(source):
    """Legacy origins can prove bytes, but cannot invent pre-D03 metadata."""
    from .learning_data import fresh
    origin = source.get('origin') or {}
    refs = list(origin.get('files', {}).values())
    if not refs or not origin.get('annotation_signature'):
        return [], ['W_GT_LINEAGE_UNKNOWN']
    fresh(source)
    return refs, []


def _optimizer(folder, plan_sha, refs):
    """Full-state *bytes* availability, never deserialize arbitrary pickle.

    Lightweight event history alone is not a resumable checkpoint.
    """
    events = []
    for path in sorted((folder/'checkpoint-history').glob('*.json')):
        row = _read_optional(path, refs)
        require(row['plan_sha256'] == plan_sha and type(row['update']) is int and row['update'] > 0,
                'LEARNING_RESUME_DOSE', 'Контрольная точка относится к другому запуску.')
        events.append(row)
    state = _read_optional(folder/'state.json', refs)
    if state is None:
        state = _read_optional(folder/'run-state.json', refs)
    candidates = []
    if state:
        require(state.get('plan_sha256')==plan_sha,'LEARNING_RESUME_DOSE','Контрольная точка относится к другому запуску.')
        for key in ('stages', 'folds'):
            for stage, row in (state.get(key) or {}).items():
                if isinstance(row, dict) and isinstance(row.get('checkpoint'), dict):
                    candidates.append((stage, row['checkpoint'], row.get('update')))
    count = len(events)
    if state:
        count += sum(len(rows) for rows in (state.get('checkpoint_history') or {}).values()
                     if isinstance(rows, list))
    return _optimizer_bytes(folder, candidates, count)


def _optimizer_bytes(folder, candidates, events):
    available = []
    missing = []
    for stage, ref, update in candidates:
        try:
            p = Path(folder)/relative(ref['file'])
            require(not p.is_symlink() and p.resolve().is_relative_to(Path(folder).resolve())
                    and p.is_file() and file_hash(p) == ref['sha256']
                    and ref.get('bytes', p.stat().st_size) == p.stat().st_size,
                    'LEARNING_RESUME_DOSE', 'Не совпадает полный checkpoint.')
            available.append(dict(stage=stage, update=update, bytes=p.stat().st_size, sha256=ref['sha256']))
        except ERRORS:
            missing.append(dict(stage=stage, update=update))
    return dict(state=('PARTIAL_STATE_BYTES_VERIFIED' if missing else 'FULL_STATE_BYTES_VERIFIED')
                if available else 'HISTORY_ONLY' if events or missing else 'NOT_RECORDED',
                events=events, available=available, missing=missing, exact_resume_qualified=False)


def _legacy_xy_no_gain(folder, plan, report):
    from .xy_protocol import ADAPTIVE, Controller, recipe_for
    recipe_for(plan['recipe_sha256'])
    require(plan['mode'] == ADAPTIVE and report['model'] is None and report['plan_sha256'] == digest(plan)
            and report['state'] == 'NO_INNER_GAIN'
            and Controller.restore(report['controller']).selection() == report['selection']
            and report['selection']['state'] == 'NO_INNER_GAIN'
            and read_json(folder/'selection.json') == report['selection'],
            'LEARNING_MODEL_SELECTION', 'Не воспроизводится отказ по TRAIN; незавершённость не является отсутствием прироста.')


def _unit_base(plan, target, terminal, refs, *, kind, route, mode, experiment_id, project_id=None):
    return dict(kind=kind, experiment_id=experiment_id, project_id=project_id, target=target, route=route, mode=mode,
                terminal=terminal, plan_sha256=digest(plan), plan_schema=plan.get('schema'),
                recipe_sha256=plan.get('recipe_sha256', plan.get('protocol_sha256')), refs=refs,
                weights_sha256=None, card=None, weight_ref=None, source_bindings=[], current_TRAIN=[],
                gradient_n=None, trained_n=None, selected_parent=None, selection_parents=[], replay_TRAIN=[],
                ancestry_known=False, epochs=None, updates=None, dose=None, epoch_history=[],
                CHECK_algorithm_selection=False, CHECK_human_use='UNKNOWN', optimizer={},
                model_ready=False, initial_eligible=False, reasons=[], scientific_qualification=False)


def inspect_unit(root, report_path, plan_path, *, target=None, pool_root=None, weight_path=None, value=None):
    """Read a detached or project-owned terminal report with its exact plan."""
    root = Path(root)
    v = E.read(root) if value is None else value
    plan, plan_ref = _plan(plan_path)
    report, report_ref = read_bound(report_path)
    folder = Path(report_path).parent.resolve()
    card = report.get('model')
    target = target or (card or {}).get('target') or report.get('target') or plan.get('target')
    if target is None and folder.name in TARGETS:
        target = folder.name
    if target is None and len(plan.get('targets', [])) == 1:
        target = plan['targets'][0]
    require(target in TARGETS, 'CATALOG_TARGET', 'Выберите канал.')
    refs = [plan_ref, report_ref]
    weight=Path(weight_path).expanduser() if weight_path is not None else folder/'last_model.pt'
    terminal = report.get('state')
    require(terminal in ('FINAL_MODEL_READY', 'NO_INNER_GAIN'), 'LEARNING_MODEL_REPORT', 'Отчёт не содержит завершённое обучение или поиск.')
    if plan.get('schema') in MODERN:
        from . import learning_models as M
        require(plan.get('schema') not in ARTICLE or plan.get('CHECK_used') is False,
                'CHECK_TRAINING_FORBIDDEN', 'CHECK не допускается к подбору.')
        rows, current = _roles_and_dose(plan, target)
        data = _unit_base(plan, target, terminal, refs, kind='POOLED' if plan['schema'] in ARTICLE else 'EXPERIMENT',
                          route=plan['route'], mode=plan['mode'], experiment_id=plan['experiment_id'])
        matching = plan['experiment_id'] == v['experiment_id']
        data.update(source_bindings=_bindings(root, v, rows, pool_root), current_TRAIN=sorted(s['id'] for s in rows),
                    gradient_n=sorted({s['biological_unit_id'] for s in rows}), dose=current,
                    environment=plan['data_environment'])
        if plan['schema'] in ARTICLE and pool_root and (Path(pool_root).parent/'intake.json').is_file():
            proof=verify_pooled_intake(plan,target,pool_root)
            refs.extend(proof['refs'])
            data['original_TRAIN_closure']={k:v for k,v in proof.items() if k!='refs'}
        require(report.get('plan_sha256') == digest(plan), 'LEARNING_MODEL_BINDING', 'Отчёт другого плана.')
        if terminal == 'NO_INNER_GAIN':
            M.no_gain(folder, plan, target)
            require(card is None and not (folder/'model-card.json').exists() and not (folder/'last_model.pt').exists(),
                    'MODEL_PROVENANCE_CONFLICT', 'Поиск без прироста не является моделью.')
            data['state'] = 'VERIFIED_NO_INNER_GAIN'
        else:
            require(card and card.get('target') == target, 'LEARNING_MODEL_BINDING', 'Карта другого канала.')
            for name in ('model-card.json', 'model-commit.json', 'inference-profile.json'):
                _read_optional(folder/name, refs)
            if weight.is_file():
                accepted = M.accept_archived_weights(folder,plan,weight) if weight_path is not None else M.accept(folder,plan)
                require(accepted == card, 'LEARNING_MODEL_BINDING', 'Карта другого канала.')
                data.update(model_ready=True, state='VERIFIED_MODEL', weight_ref=pointer(weight))
            else:
                data.update(state='WEIGHTS_MISSING', reasons=['MODEL_NOT_RETURNED'])
            initial = plan['initializations'][target][card['selected_candidate']]
            data.update(card=card, weights_sha256=card['sha256'], epochs=card['epochs'], updates=card['updates'],
                        selected_parent=card['parent_model_id'], selection_parents=card['selection_model_ids'],
                        trained_n=card['trained_biological_units'],
                        replay_TRAIN=sorted(s['id'] for s in rows if s['native_identity'] in initial['ancestry']['source_identities']))
            parents_ok = True
            for candidate in plan['initializations'][target]:
                mid = candidate['model_id']
                if mid:
                    parent = v['models'].get(mid)
                    if not parent or parent['status']!='FINAL_MODEL_READY' or parent['target'] != target or parent['route'] != plan['route'] or parent['data_environment'] != plan['data_environment'] or parent['model_engine'] != plan['model_engine'] or parent['weights']['sha256'] != candidate['weights']['sha256']:
                        parents_ok = False
                        continue
                    try:
                        E.checked(root, parent['weights'])
                        actual=E.exposures(v,mid);prior=candidate['ancestry']
                        require(actual['history_known']==prior['history_known']
                                and actual['biological_units']==prior['biological_units']
                                and set(prior['source_identities'])<=set(actual['source_identities']),
                                'LEARNING_MODEL_LINEAGE','История TRAIN предшественника не совпала.')
                        if prior['history_known']:
                            from .learning_catalog_history import describe
                            require(describe(root,v,mid)['history_state']=='KNOWN',
                                    'LEARNING_MODEL_LINEAGE','История TRAIN предшественника не совпала.')
                    except ERRORS:
                        parents_ok = False
            known = matching and parents_ok and card['exposure']['history_known'] and all(
                b['binding_state'] == 'BYTES_VERIFIED' for b in data['source_bindings'])
            data['ancestry_known'] = known
            data['initial_eligible'] = data['model_ready'] and known
            if not parents_ok:
                data['reasons'].append('MODEL_PARENT_MISSING')
        data['experiment_matches'] = matching
    elif report.get('schema') == 'compass.adaptive-result/1':
        from .adaptive_model import validate_evidence
        from .adaptive_protocol import AdaptiveController
        data = _unit_base(plan, target, terminal, refs, kind='LEGACY_3D', route='ORTHOGONAL',
                          mode='ADAPTIVE', experiment_id=v['experiment_id'], project_id=plan.get('project_id'))
        require(plan.get('target') == target and report['plan_sha256'] == digest(plan)
                and report['CHECK_arrays_read'] == 0, 'LEARNING_MODEL_BINDING', 'Отчёт другого плана.')
        if terminal == 'NO_INNER_GAIN':
            require(card is None and AdaptiveController.restore(report['controller']).select() == report['selection']
                    and report['selection']['state'] == 'NO_INNER_GAIN',
                    'LEARNING_MODEL_SELECTION', 'Не воспроизводится отказ по TRAIN; незавершённость не является отсутствием прироста.')
            data['state'] = 'VERIFIED_NO_INNER_GAIN'
        else:
            validate_evidence(card, plan, report)
            _read_optional(folder/'model_manifest.json', refs)
            require(read_json(folder/'model_manifest.json') == card and card['target'] == target
                    and card['updates'] == 50*card['epochs'] and card['CHECK_arrays_read'] == 0,
                    'LEARNING_MODEL_DOSE', 'Нужна завершённая final-модель с точной дозой.')
            if weight.is_file():
                data['weight_ref'] = pointer(weight)
                require(data['weight_ref']['sha256'] == card['sha256'],
                        'LEARNING_MODEL_CHANGED', 'Изменились финальные веса.')
            data.update(state='HISTORICAL_3D_NEEDS_SET' if data['weight_ref'] else 'WEIGHTS_MISSING',
                        card=card, weights_sha256=card['sha256'], epochs=card['epochs'], updates=card['updates'],
                        reasons=['LEGACY_FINAL_SET_REQUIRED'])
        data['current_TRAIN'] = list(plan['sources'])
        data['experiment_matches'] = bool(data['project_id'] in v['projects'])
        if data['experiment_matches']:
            data['gradient_n']=[v['projects'][data['project_id']]['biological_unit_id']]
            if terminal=='FINAL_MODEL_READY':data['trained_n']=data['gradient_n']
    else:
        from .xy_models import accept,accept_archived_weights
        from .xy_protocol import FIXED, ADAPTIVE, recipe_for
        require(plan.get('mode') in (FIXED, ADAPTIVE) and plan.get('target') == target,
                'CATALOG_MODEL_FORMAT', 'Выберите отчёт и его исходный план обучения.')
        recipe_for(plan['recipe_sha256'])
        pid = plan.get('project_id')
        env = plan.get('environment_kind')
        launch = _read_optional(folder.parent.parent/'launch-plan.json', refs) if folder.parent.name=='targets' else None
        if launch and launch.get('schema') == 'compass.xy-run/1':
            require(target in launch['targets'] and launch['mode'] == plan['mode']
                    and launch['recipe_sha256'] == plan['recipe_sha256']
                    and plan['input_sha256'] == launch['input_sha256'],
                    'LEARNING_MODEL_BINDING', 'Отчёт другого плана.')
            pid, env = launch['project_id'], launch['environment_kind']
        if env is None and card:
            env = 'REAL' if card['model_kind']=='FULL_CPSAM_V2_REAL_XY' else 'SYNTHETIC' if card['model_kind']=='SYNTHETIC_XY_NOT_CPSAM' else None
        data = _unit_base(plan, target, terminal, refs, kind='LOCAL_XY', route='XY',
                          mode=plan['mode'], experiment_id=v['experiment_id'], project_id=pid)
        require(len(set(plan['sources'])) == len(plan['sources']) == 2,
                'XY_GROUPS', 'Нужны два различных TRAIN.')
        _read_optional(folder/'selection.json', refs)
        data['current_TRAIN'] = list(plan['sources'])
        if terminal == 'NO_INNER_GAIN':
            _legacy_xy_no_gain(folder, plan, report)
            require(not (folder/'last_model.pt').exists() and not (folder/'model_manifest.json').exists(),
                    'MODEL_PROVENANCE_CONFLICT', 'Поиск без прироста не является моделью.')
            data['state'] = 'VERIFIED_NO_INNER_GAIN'
        else:
            _read_optional(folder/'model_manifest.json', refs)
            if weight.is_file():
                kwargs=dict(target=target,mode=plan['mode'],input_sha256=plan['input_sha256'],environment=env)
                accepted=accept_archived_weights(folder,weight,**kwargs) if weight_path is not None else accept(folder,**kwargs)
                require(accepted == card,
                        'MODEL_PROVENANCE_CONFLICT', 'Карта модели не совпала с отчётом.')
                data.update(state='VERIFIED_MODEL', model_ready=True, weight_ref=pointer(weight))
            else:
                data.update(state='WEIGHTS_MISSING', reasons=['MODEL_NOT_RETURNED'])
            data.update(card=card, weights_sha256=card['sha256'], epochs=card['epochs'], updates=card['updates'],
                        dose=dict(updates_per_epoch=18, fold_updates_per_epoch=9))
            if pid in v['projects']:
                from .learning_models import legacy_history
                rows, known, reason = legacy_history(v, pid, target, card['source_TRAIN'], folder.parent.parent,
                                                       card['training_input_sha256'])
                data['source_bindings'] = _bindings(root, v, rows)
                data['gradient_n'] = data['trained_n'] = [v['projects'][pid]['biological_unit_id']]
                data['ancestry_known'] = bool(known and all(b['binding_state'] == 'BYTES_VERIFIED' for b in data['source_bindings']))
                # Existing strict collection importer remains the authority
                # for legacy weights and their exact project input closure.
                data['reasons'].append('LEGACY_COLLECTION_REQUIRED')
        data['experiment_matches'] = pid in v['projects'] and v['projects'][pid]['environment']==env
        data['environment'] = env
        if data['experiment_matches']:
            data['gradient_n']=[v['projects'][pid]['biological_unit_id']]
    data['epoch_history'] = audit(report.get('epoch_history', []))
    final = [r for r in data['epoch_history'] if r['fold'] == 'FINAL']
    data['terminal_verified']=data['model_ready'] or data['state']=='VERIFIED_NO_INNER_GAIN'
    data['observed_final_updates'] = sum(r['updates_observed'] for r in final) if final else None
    data['observed_search_updates'] = sum(r['updates_observed'] for r in data['epoch_history'] if r['fold'] != 'FINAL') if data['epoch_history'] else None
    if terminal == 'NO_INNER_GAIN':
        require(not final, 'LEARNING_MODEL_DOSE', 'Не воспроизводится финальная доза.')
    elif data['model_ready'] and final:
        require(final[-1]['last_measured'] == data['updates'] and
                data['observed_final_updates'] <= data['updates'],
                'LEARNING_MODEL_DOSE', 'Не воспроизводится финальная доза.')
    if plan.get('schema') == 'compass.article-pooled-fixed-yx/2':
        require(not data['observed_search_updates'], 'LEARNING_MODEL_DOSE', 'У фиксированной дозы нет TRAIN подбора.')
    data['optimizer'] = _optimizer(folder, data['plan_sha256'], refs)
    data['report_ref'] = report_ref
    data['plan_ref'] = plan_ref
    data['source_folder'] = str(folder)
    data['pool_root'] = str(Path(pool_root).resolve()) if pool_root else None
    data['explicit_weight_path'] = str(Path(weight_path).resolve()) if weight_path else None
    if not data['experiment_matches']:
        data['reasons'].append('FOREIGN_EXPERIMENT')
    if data['state'] == 'VERIFIED_MODEL' and not data['ancestry_known']:
        data['reasons'].append('ANCESTRY_UNKNOWN')
    data['reasons'] = sorted(set(data['reasons']))
    # Recheck all small metadata after the strict readers (no mutable file can
    # change between the normalized view and the identity we preserve).
    for ref in refs:
        verify_pointer(ref)
    return sealed(dict(schema=SCHEMA, **data))


def f07_job(job_path, cursor_path):
    """New F07 job/cursor format; historical published F07 is read separately."""
    from .learning_cumulative import validate_job
    job, job_ref = read_bound(job_path)
    validate_job(job)
    cursor, cursor_ref = read_bound(cursor_path)
    folder = Path(cursor_path).parent.resolve()
    require(cursor['job'] == job['id'] and type(cursor['update']) is int and 0 <= cursor['update'] <= job['updates']
            and set(cursor['exposures']) == set(job['animals']) and
            all(type(n) is int and n >= 0 for n in cursor['exposures'].values())
            and sum(cursor['exposures'].values()) == cursor['update']
            and set(cursor['releases']) == {str(u) for u in job['milestones'] if u <= cursor['update']},
            'LEARNING_MODEL_DOSE', 'Некорректный журнал накопительной дозы.')
    require(cursor.get('state') != 'COMPLETE' or cursor['update'] == job['updates'],
            'LEARNING_MODEL_DOSE', 'Неполная доза не является завершённой моделью.')
    refs = [job_ref, cursor_ref]
    optimizer = _optimizer_bytes(folder, [('FINAL', cursor['state_file'], cursor['update'])] if cursor.get('state_file') else [], 0)
    points = []
    for step, publication in sorted(cursor['releases'].items(), key=lambda p: int(p[0])):
        u = int(step)
        require(publication['job'] == job['id'] and publication['update'] == u and
                set(publication['exposures']) == set(job['animals']) and
                sum(publication['exposures'].values()) == u,
                'LEARNING_MODEL_DOSE', 'Некорректная накопительная точка.')
        weight = folder/relative(publication['file'])
        present = weight.is_file()
        ref = pointer(weight) if present else None
        require(ref is None or ref['sha256'] == publication['sha256'],
                'LEARNING_MODEL_CHANGED', 'Изменились финальные веса.')
        row = dict(schema=SCHEMA, kind='F07_MATCHED_DOSE', experiment_id=job['experiment_id'],
                   target=job['target'], route='XY', mode='MATCHED_DOSE_'+job['branch'],
                   terminal='FINAL_MODEL_READY', state='RESEARCH_WEIGHT_VERIFIED' if present else 'WEIGHTS_MISSING',
                   plan_sha256=job['id'], recipe_sha256=job['recipe_sha256'], current_TRAIN=job['sources'],
                   gradient_n=job['animals'], trained_n=None, selected_parent=job['parent_card'] if job['initial'] == 'A' else None,
                   epochs=u/job['updates_per_epoch'], updates=u,
                   dose=dict(updates_per_epoch=job['updates_per_epoch'], schedule_epoch=job['schedule_epoch']),
                   weights_sha256=publication['sha256'], weight_ref=ref, refs=refs, optimizer=optimizer,
                   ancestry_known=False, model_ready=False, initial_eligible=False,
                   reasons=['RESEARCH_ONLY'], CHECK_algorithm_selection=False, CHECK_human_use='UNKNOWN',
                   job_ref=job_ref, cursor_ref=cursor_ref, scientific_qualification=False)
        points.append(sealed(row))
    return points


def _model_row(root, value, item, files):
    """Only exact compatible modern cards are admitted by this adapter."""
    if not item['initial_eligible']:
        return None
    card = item['card']
    require(card['schema'] == 'compass.experiment-model/1' and item['experiment_id'] == value['experiment_id'],
            'CATALOG_MODEL_FORMAT', 'Выберите совместимую карту эксперимента.')
    weight = item['weight_ref'];verify_pointer(weight)
    weights = E.capture(root, weight['path'], expected_sha256=weight['sha256'])
    cardref = next(r for r in item['refs'] if Path(r['path']).name == 'model-card.json')
    descriptor = E.capture(root, cardref['path'], expected_sha256=cardref['sha256'])
    from .learning_catalog_contracts import read_evidence, capture_closure
    closure = list(files)
    for binding in item['source_bindings']:
        source = value['sources'][binding['registered_source_id']]
        closure.append(source['data'])
        proof = read_evidence(root, source)
        if proof:
            closure.extend([source['catalog_evidence'], *proof['files']])
        elif source['environment']=='REAL':
            original, gaps=training_evidence_readonly(source)
            require(not gaps,'CATALOG_SOURCE_CHANGED','Дополнение относится к другой W/GT.')
            closure.extend(E.capture(root,r['path'],expected_sha256=r['sha256']) for r in original)
    evidence = supplement(root, kind='MODEL', original=dict(weights_sha256=weights['sha256'], card_sha256=descriptor['sha256']),
        files=list({r['sha256']: r for r in closure}.values()),
        facts=dict(epochs=card['epochs'], updates=card['updates'], source_TRAIN=card['source_TRAIN'],
                   current_TRAIN=item['source_bindings'], current_TRAIN_evidence='VERIFIED', ancestry='KNOWN',
                   CHECK_algorithm_selection=False, CHECK_human_use='UNKNOWN'), missing=[])
    row = dict(experiment_id=value['experiment_id'], target=card['target'], route=card['route'],
               parent_model_id=card['parent_model_id'], selection_model_ids=card['selection_model_ids'],
               weights=weights, card=descriptor, model_engine=card['model_engine'],
               data_environment=card['data_environment'], exposure=deepcopy(card['exposure']),
               trained_biological_units=card['trained_biological_units'], run_id=card['run_id'],
               model_kind=card['model_kind'], status='FINAL_MODEL_READY', runtime=card['runtime'],
               profile_sha256=card['inference_profile_sha256'], origin='CATALOG_VERIFIED_EVIDENCE_V1',
               catalog_evidence=evidence, history_reason='KNOWN', scientific_qualification=False)
    row['id'] = digest(row)
    return row


def register_observation(root, observation, *, expected_revision, adopt_model=False):
    """Capture small metadata and optionally accepted weight bytes; no run starts."""
    item = verify_sealed(deepcopy(observation), SCHEMA)
    root = Path(root)
    value = E.read(root)
    require(value['revision'] == expected_revision and item['experiment_id'] == value['experiment_id']
            and item.get('experiment_matches', True), 'CATALOG_PREVIEW_STALE', 'Изменились входы или эксперимент.')
    if item.get('plan_ref') and item.get('report_ref'):
        current = inspect_unit(root, item['report_ref']['path'], item['plan_ref']['path'],
                               target=item['target'], value=value, pool_root=item.get('pool_root'),weight_path=item.get('explicit_weight_path'))
    elif item.get('job_ref') and item.get('cursor_ref'):
        current = next((r for r in f07_job(item['job_ref']['path'], item['cursor_ref']['path'])
                        if r['updates'] == item['updates'] and r['target'] == item['target']), None)
    elif item.get('archive_directory'):
        current=next((r for r in f07_archive(item['archive_directory']) if
                      r['target']==item['target'] and r['mode']==item['mode'] and r['updates']==item['updates']),None)
    else:
        current = None
    require(current == item, 'CATALOG_PREVIEW_STALE', 'Изменились входы или эксперимент.')
    key = digest(dict(plan=item['plan_sha256'], target=item['target'], terminal=item['terminal'],
                      weight=item.get('weights_sha256'), updates=item.get('updates'),
                      report=(item.get('report_ref') or {}).get('sha256')))
    previous = index(value)['entries'].get(key)
    if previous and (not adopt_model or previous.get('model_id')):
        for ref in previous['files']:
            E.checked(root, ref)
        # Relocation of the same evidence is not a new model or history.
        # New verified evidence can extend the same immutable history seat.
        same = {r['sha256'] for r in previous['files']} >= {r['sha256'] for r in item['refs']}
        facts=('state','optimizer','source_bindings','ancestry_known','gradient_n','trained_n',
               'initial_eligible','reasons','terminal_verified','original_TRAIN_closure')
        if same and all(previous.get(field)==item.get(field) for field in facts):
            return dict(previous, idempotent=True)
    for ref in item['refs']:
        verify_pointer(ref)
    require(not adopt_model or item.get('initial_eligible'), 'LEARNING_MODEL_INITIAL',
            'Исходные веса не допущены для этого маршрута.')
    files = [E.capture(root, r['path'], expected_sha256=r['sha256']) for r in item['refs']]
    model = _model_row(root, value, item, files) if adopt_model else None
    mid = previous.get('model_id') if previous else None
    if model:
        E.check_model_conflict(value, model)
        existing = [m for m in value['models'].values() if m['card']['sha256'] == model['card']['sha256']
                    and m['weights']['sha256'] == model['weights']['sha256']]
        require(len(existing) <= 1 and all(all(m[k] == model[k] for k in ('target', 'route', 'data_environment', 'model_engine', 'parent_model_id'))
                    for m in existing), 'MODEL_PROVENANCE_CONFLICT', 'Те же веса имеют противоречащую карту или маршрут. Прежняя запись сохранена.')
        mid = existing[0]['id'] if existing else model['id']
    report = {k: deepcopy(v) for k, v in item.items() if k not in
              ('id', 'schema', 'refs', 'card', 'weight_ref', 'plan_ref', 'report_ref', 'source_folder', 'job_ref', 'cursor_ref', 'pool_root', 'archive_directory', 'explicit_weight_path')}
    if previous:
        files=list({r['sha256']:r for r in [*previous['files'],*files]}.values())
    row = sealed(dict(schema=ENTRY, key=key, **report, files=files, model_id=mid,
                      weight_locator=item.get('weight_ref'), training_started=False))
    def publish(v):
        catalogue = v.setdefault('catalog', dict(schema='compass.experiment-catalog/1', imports={}, locators={}, model_evidence={}))
        history = catalogue.setdefault('training_history', dict(schema=INDEX, entries={}))
        if model:
            v['models'].setdefault(mid, model)
            proofs = catalogue['model_evidence'].setdefault(mid, [])
            if model['catalog_evidence'] not in proofs:
                proofs.append(model['catalog_evidence'])
        history['entries'][key] = row
    E.update(root, publish, expected_revision=expected_revision)
    return dict(row, idempotent=False)


def _registered_mode(card, run_plan=None):
    schema = card.get('schema')
    if schema == 'compass.remote-fixed-model/1':
        return 'LEGACY_FIXED50'
    if schema == 'compass.adaptive-model/1':
        return 'LEGACY_3D_ADAPTIVE'
    return card.get('mode') or (run_plan or {}).get('mode') or 'UNKNOWN'


def _route_history(root, value):
    """Read sealed route receipts, including completed searches without a model.

    Verify the frozen intent and small report, not every weights/optimizer file.
    This is a history projection; it cannot authorize a new initialization.
    """
    from . import learning_route as R, learning_route_execution as X
    result = {}
    for op, entry in R.index(value)['entries'].items():
        try:
            folder = Path(root)/relative(entry['run_directory'])
            if not (folder/'route-terminal.json').is_file():
                continue
            bound = R.read_intent(root, op, value=value)
            intent, plan = bound['intent'], bound['plan']
            terminal = verify_sealed(read_json(folder/'route-terminal.json'), X.TERMINAL)
            require(terminal['operation_id']==op and terminal['intent_id']==intent['id']
                    and terminal['plan_sha256']==digest(plan) and set(terminal['targets'])==set(intent['targets'])
                    and terminal['CHECK_arrays_read']==0,
                    'LEARNING_ROUTE_BINDING', 'Изменена связь плана, запуска или CHECK.')
            for t, row in terminal['targets'].items():
                if row['state'] not in ('FINAL_MODEL_READY','NO_INNER_GAIN'):
                    continue
                try:
                    current = [r for r in intent['source_bindings'] if r['target']==t]
                    require(row['current_TRAIN']==[r['id'] for r in current] and row['replay_TRAIN']==intent['replay_roster'][t]
                            and row['initial_sha256']==intent['initializations'][t]['weights_sha256']
                            and row['parent']==intent['initializations'][t]['model_id'],
                            'LEARNING_ROUTE_BINDING', 'Изменена связь плана, запуска или CHECK.')
                    E.checked(folder,row['report'])
                    ready = row['state']=='FINAL_MODEL_READY'
                    dose = row.get('dose')
                    if dose is not None:
                        require(all(type(dose[k]) is int and dose[k]>=0 for k in ('search','final','total'))
                                and dose['total']==dose['search']+dose['final']
                                and (ready or dose['final']==0),
                                'LEARNING_MODEL_DOSE','Не воспроизводится финальная доза.')
                    weights = row.get('weights')
                    require(bool(weights)==ready and (ready or row.get('model_id') is None),
                            'MODEL_PROVENANCE_CONFLICT','Поиск без прироста не является моделью.')
                    present = False
                    if weights:
                        path=folder/relative(weights['file'])
                        present=path.resolve().is_relative_to(folder.resolve()) and path.is_file() and not path.is_symlink() and path.stat().st_size==weights['bytes']
                    result[(op,t)]=dict(id=terminal['id']+'-'+t,run_id=op,model_id=row.get('model_id'),
                        target=t,route=intent['route'],mode=intent['mode'],environment=intent['request']['environment'],
                        kind='FROZEN_ROUTE_TERMINAL',terminal=row['state'],
                        state=('REGISTERED_NOT_RECHECKED' if row.get('model_id') else 'ARCHIVE_RESULT_NOT_REGISTERED') if ready and present
                            else 'WEIGHTS_MISSING' if ready else 'VERIFIED_NO_INNER_GAIN',
                        weights_sha256=weights['sha256'] if weights else None,epochs=row.get('epochs'),
                        updates=dose['final'] if ready and dose is not None else None,
                        observed_search_updates=dose['search'] if dose is not None else None,
                        plan_sha256=terminal['plan_sha256'],recipe_sha256=intent['recipe_sha256'],
                        current_TRAIN=row['current_TRAIN'],source_bindings=current,replay_TRAIN=row['replay_TRAIN'],
                        gradient_n=sorted({r['biological_unit_id'] for r in current}),
                        trained_n=None,ancestry_known=False,selected_parent=row['parent'],
                        optimizer=dict(state='NOT_CHECKED'),initial_eligible=False,
                        CHECK_algorithm_selection=False,CHECK_human_use='UNKNOWN',
                        reasons=[] if present or not ready else ['MODEL_NOT_RETURNED'])
                except ERRORS:
                    # No unsupported dose or weight state inferred from a broken report.
                    continue
        except ERRORS:
            continue
    return result


def registered_rows(root, value):
    """Small metadata projection for browsing. Never hash every model weight."""
    from .learning_catalog_contracts import read_evidence_header
    from .learning_route import index as route_index
    observations = list(index(value)['entries'].values())
    managed = _route_history(root, value)
    rows = []
    for mid, model in sorted(value['models'].items()):
        row = dict(model_id=mid, target=model['target'], route=model['route'], kind='REGISTERED_MODEL',
                   environment=model['data_environment'], weights_sha256=model['weights']['sha256'],
                   terminal=model['status'], trained_n=model['trained_biological_units'],
                   gradient_n=model['exposure']['biological_units'], ancestry_known=E.exposures(value, mid)['history_known'],
                   selected_parent=model.get('parent_model_id'), selection_parents=model.get('selection_model_ids', []),
                   mode='UNKNOWN', epochs=None, updates=None, optimizer=dict(state='NOT_CHECKED'),
                   state='REGISTERED_NOT_RECHECKED', reasons=[], source_bindings=[], current_TRAIN=[])
        try:
            card = read_json(E.checked(root, model['card']))
            require(card['target'] == model['target'] and card['sha256'] == model['weights']['sha256'],
                    'LEARNING_MODEL_CHANGED', 'Карта указывает другие веса или канал.')
            run = value['runs'].get(model['run_id'])
            plan = None
            if run:
                path = Path(run['path'])/'plan.json'
                if path.is_file():
                    raw = read_json(path)
                    if raw.get('run_id') == model['run_id'] and raw.get('experiment_id') == value['experiment_id'] and digest(raw) == card.get('plan_sha256'):
                        plan = raw
            proof = read_evidence_header(root, model) or {}
            facts = proof.get('verified_facts', {})
            row.update(mode=_registered_mode(card, plan), epochs=card.get('epochs', facts.get('epochs')),
                       updates=card.get('updates', facts.get('updates')), current_TRAIN=list(card.get('source_TRAIN', facts.get('source_TRAIN', []))),
                       recipe_sha256=card.get('recipe_sha256', card.get('protocol_sha256')),
                       source_bindings=facts.get('current_TRAIN', []),
                       CHECK_algorithm_selection=card.get('CHECK_used_for_selection', card.get('CHECK_used')),
                       CHECK_human_use=facts.get('CHECK_human_use', 'UNKNOWN'))
            receipt = managed.get((model['run_id'], model['target']))
            if receipt and receipt['model_id']==mid and receipt['weights_sha256']==row['weights_sha256'] and receipt['epochs']==row['epochs'] and receipt['updates']==row['updates']:
                row.update(observed_search_updates=receipt['observed_search_updates'],
                           current_TRAIN=receipt['current_TRAIN'],replay_TRAIN=receipt['replay_TRAIN'],
                           gradient_n=receipt['gradient_n'],plan_sha256=receipt['plan_sha256'])
            weight = Path(root)/relative(model['weights']['file'])
            if not weight.is_file() or weight.is_symlink() or weight.stat().st_size != model['weights']['bytes']:
                row.update(state='WEIGHTS_MISSING', reasons=['MODEL_NOT_RETURNED'])
            for saved in observations:
                if saved.get('model_id') == mid:
                    row.update(mode=saved['mode'], optimizer=saved['optimizer'],
                               source_bindings=saved.get('source_bindings', row['source_bindings']))
                    if row.get('observed_search_updates') is None and saved.get('observed_search_updates') is not None:
                        row['observed_search_updates']=saved['observed_search_updates']
        except ERRORS as error:
            row.update(state='EVIDENCE_UNAVAILABLE', reasons=[getattr(error, 'code', 'MODEL_INPUT_MISSING')])
        row['initial_eligible'] = False  # explicit byte verification is a separate action
        rows.append(row)
    # Preserve no-gain and other terminal observations independently of cards.
    for saved in observations:
        if not saved.get('model_id'):
            row = deepcopy(saved)
            row['model_id'] = None
            row['initial_eligible'] = False
            row['state'] = 'SAVED_'+row['state']
            # A saved weight locator is a receipt of a previous verification,
            # not current availability. The original bytes may be offline.
            locator = row.get('weight_locator')
            if locator:
                path = Path(locator['path'])
                if not path.is_file() or path.stat().st_size != locator['bytes']:
                    row['reasons'] = sorted(set(row['reasons']+['MODEL_NOT_RETURNED']))
            rows.append(row)
    # A sealed managed route can finish without a catalogue model (no gain
    # or own-engine historical formats). Preserve it without making weights
    # eligible; deduplicate an explicitly saved historical observation.
    for (op,t), receipt in managed.items():
        if not receipt['model_id'] and not any(r.get('plan_sha256')==receipt['plan_sha256']
                and r.get('target')==t and r.get('terminal')==receipt['terminal'] for r in rows):
            rows.append(receipt)
    # Complete no-gain runs produced by the existing D04 engine have no
    # registered model. Include the actual report if it is still available.
    for run_id, run in sorted(value['runs'].items()):
        if run_id in route_index(value)['entries']:continue
        folder = Path(run['path'])
        plan_path = folder/'plan.json'
        if not plan_path.is_file():
            continue
        try:
            plan, _ = _plan(plan_path)
            if plan.get('schema') not in MODERN or plan.get('run_id') != run_id or plan.get('experiment_id') != value['experiment_id']:
                continue
            for target in plan['targets']:
                report_path = folder/'targets'/target/'training-report.json'
                if not report_path.is_file():
                    continue
                report = read_json(report_path)
                if report.get('state') != 'NO_INNER_GAIN' or any(r.get('plan_sha256') == digest(plan) and r['target'] == target for r in rows):
                    continue
                from .learning_models import no_gain
                no_gain(report_path.parent, plan, target)
                history = audit(report.get('epoch_history', []))
                rows.append(dict(kind='EXPERIMENT_SEARCH', model_id=None, target=target, route=plan['route'],
                    mode=plan['mode'], environment=plan['data_environment'], terminal='NO_INNER_GAIN',
                    state='VERIFIED_NO_INNER_GAIN', current_TRAIN=sorted(s['id'] for s in plan['sources'] if s['target']==target),
                    gradient_n=sorted({s['biological_unit_id'] for s in plan['sources'] if s['target']==target}),
                    trained_n=None, ancestry_known=False, epochs=None, updates=None, weights_sha256=None,
                    plan_sha256=digest(plan), observed_search_updates=sum(r['updates_observed'] for r in history) if history else None,
                    optimizer=dict(state='NOT_CHECKED'), initial_eligible=False, reasons=[]))
        except ERRORS:
            # A broken original run is listed by the run manager. The
            # history view never fabricates a terminal from a damaged report.
            continue
    return rows


def published_research(root):
    """Read the existing sealed article F07 result (never re-run the study)."""
    from . import article_cumulative as F, article_technical as T
    from . import experiment_comparison as C
    _, comparison = C.inspection_context(root)
    rows = []
    for key in sorted(comparison.get(F.SLOT, {})):
        try:
            release = F.open_result(root, comparison[F.SLOT][key], comparison=comparison)
            tables = T.read_tables(root, release)
            specs = {(s['branch'], s['target']): s for s in tables['train_plan']}
            for point in tables['points']:
                spec = specs[point['branch'], point['target']]
                rows.append(dict(kind='F07_MATCHED_DOSE', model_id=None, target=point['target'], route='XY',
                    mode='MATCHED_DOSE_'+point['branch'], environment='REAL', terminal=point['terminal'],
                    state='RESEARCH_HISTORY', weights_sha256=point['weights'], epochs=point['update']/spec['updates_per_epoch'],
                    updates=point['update'], dose=dict(updates_per_epoch=spec['updates_per_epoch'],
                        schedule_epoch=point['schedule_epoch']), current_TRAIN=spec['sources'], gradient_n=spec['animals'],
                    trained_n=None, selected_parent=point.get('parent_card'), ancestry_known=False,
                    optimizer=dict(state='HISTORY_ONLY', events=len(point['history']), exact_resume_qualified=False),
                    historical_weight_state=point['weight_state'], report_id=release['id'],
                    initial_eligible=False, reasons=['RESEARCH_ONLY'], CHECK_algorithm_selection=False,
                    CHECK_human_use='UNKNOWN'))
        except ERRORS as error:
            # Report the unavailable release by its address separately in
            # the UI; never replace it with zero-dose pseudo-models.
            rows.append(dict(kind='F07_MATCHED_DOSE', model_id=None, target=None, route='XY', mode='MATCHED_DOSE',
                terminal='UNKNOWN', state='EVIDENCE_UNAVAILABLE', report_id=key, reasons=[getattr(error,'code','MODEL_INPUT_MISSING')],
                initial_eligible=False))
    return rows


def f07_archive(directory):
    """Historical F07 archive: exact metadata and retained byte receipts.

    The original reader checks dose/milestone contracts. This detached view
    makes no separate paired CHECK/F06 binding or live weight-file claim.
    """
    from .article_check_sources import Evidence
    from . import article_cumulative_sources as S
    folder=Path(directory).resolve()
    ev=Evidence(folder)
    intake=verify_sealed(ev.json('inputs.json'))
    a=ev.json('A/plan.json',intake['parent_plan'])
    intake,a,specs,complete,_,_,scans,_=S.source_catalog(ev,intake['id'],a['experiment_id'])
    points=[];spec_by={}
    for spec in specs:
        target,branch=spec['target'],spec['branch']
        spec_by[(branch,target)]=spec
        if branch=='A':
            card_hash=complete['models'][target]['card_sha256']
            points.append(S.archive_point(ev,a,spec,complete,scans,dict(evidence_sha256=card_hash)))
        else:
            parent=next(p for p in points if p['branch']=='A' and p['target']==target)
            anchors={}
            for step in spec['milestones']:
                name='training/'+branch+'/'+target+f'/model-{step}.json'
                ev.path(name)
                label=branch+str(step) if branch=='B' else branch
                # Read the internal archive contract. These observed metadata
                # addresses are not independent F06 exposure evidence.
                anchors[label,target]=dict(evidence_sha256=ev.files[name])
            points.extend(S.subsequent(ev,spec,intake,a,parent,scans,anchors))
    refs=[]
    for name,sha in sorted(ev.files.items()):
        ref=pointer(folder/relative(name))
        require(ref['sha256']==sha,'CATALOG_INPUT_CHANGED','Вход изменился после предпросмотра.')
        refs.append(ref)
    rows=[]
    for point in points:
        spec=spec_by[point['branch'],point['target']]
        name=('A/'+point['target']+'/model.pt' if point['branch']=='A' else
              'training/'+point['branch']+'/'+point['target']+'/model-'+str(point['update'])+'.pt')
        weight=folder/relative(name)
        ref=pointer(weight) if weight.is_file() else None
        require(ref is None or ref['sha256']==point['weights'],'LEARNING_MODEL_CHANGED','Изменились финальные веса.')
        rows.append(sealed(dict(schema=SCHEMA,kind='F07_MATCHED_DOSE',experiment_id=a['experiment_id'],
            target=point['target'],route='XY',mode='MATCHED_DOSE_'+point['branch'],environment='REAL',
            terminal=point['terminal'],state='RESEARCH_WEIGHT_VERIFIED' if ref else 'RESEARCH_ARCHIVE_READBACK',
            plan_sha256=point['job'],recipe_sha256=a['recipe_sha256'],current_TRAIN=spec['sources'],
            gradient_n=spec['animals'],trained_n=None,selected_parent=point.get('parent_card'),
            epochs=point['update']/spec['updates_per_epoch'],updates=point['update'],
            dose=dict(updates_per_epoch=spec['updates_per_epoch'],schedule_epoch=point['schedule_epoch']),
            weights_sha256=point['weights'],weight_ref=ref,refs=refs,
            optimizer=dict(state='HISTORY_ONLY',events=len(point['history']),exact_resume_qualified=False),
            historical_weight_state=point['weight_state'],ancestry_known=False,model_ready=False,
            initial_eligible=False,reasons=['RESEARCH_ONLY','F06_EXPOSURE_LINK_NOT_RECHECKED'],
            CHECK_algorithm_selection=False,CHECK_human_use='UNKNOWN',scientific_qualification=False,
            archive_directory=str(folder))))
    return rows
