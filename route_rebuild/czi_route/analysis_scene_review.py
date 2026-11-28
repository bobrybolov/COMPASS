"""AF488 evidence and an operator-owned scene selection, separate from Analysis."""
import copy
import fcntl
from pathlib import Path
from .analysis_contracts import atomic_json, check_binding, file_binding, identity, read, require, sealed, verify_commit, verify_sealed, SCHEMAS, RouteError
from .analysis_xy_qc_contracts import profile_for
from .analysis_scene_triage import DIRECT, PROFILE, classify, priority_key, queue_snapshot, rank_scenes, scene_features
from .project import now


PRIORITY = '488_soma'
STATE_FILE = 'scene-review.json'
STATE_SCHEMA = 'compass.analysis-scene-review/1'


def flags_for_count(count):
    if count is None:
        return ['PRIORITY_COUNT_UNKNOWN']
    if count == 0:
        return ['ZERO_CORE_ANCHORS']
    return ['LOW_OBJECT_SUPPORT'] if count < 5 else []


def _mask_bindings(unit):
    return [binding for binding in (unit.get('labels'), unit.get('support'), unit.get('upstream'),
                                    *unit.get('source_files', [])) if binding]


def _prepare_af488(plan, unit, boundary):
    from .analysis import _foreground_union, _siblings
    from .analysis_geometry import measure
    from .analysis_native import measure_stream
    from .analysis_qc import evaluate
    from .analysis_sources import load_unit

    labels, support = load_unit(unit)
    objects, geometry = measure(labels, support, unit['grid'], max_mesh_voxels=0)
    bindings = _mask_bindings(unit)
    native = unit.get('native')
    siblings = _siblings(plan, unit)
    union = _foreground_union(siblings, unit, labels, support) if native and native.get('file') else None
    complete = [row for row in objects if row['anchor_in_core'] and row['observed_complete']]
    try:
        raw = measure_stream(labels, support, unit['grid'], complete, native, all_masks=union, boundary=boundary)
    except (OSError, ValueError, KeyError, RouteError) as error:
        raw = measure_stream(labels, support, unit['grid'], complete, None)
        raw['reason'] = getattr(error, 'code', type(error).__name__)
    if raw.get('source_identity'):
        bindings.append(native['file'])
        if union is not None:
            bindings.extend(binding for sibling in siblings if sibling['key'] != unit['key']
                            for binding in _mask_bindings(sibling))
    profiles = plan['profiles']
    diagnostic = profiles.get('xy_qc_diagnostics', {}).get(unit['key'])
    if diagnostic:
        unit = {**unit, 'qc_diagnostics': diagnostic}
    qc = evaluate(objects, labels, unit, profile_for(profiles,unit))
    whole = raw.get('whole_core') if raw.get('state') == 'OBSERVED' else None
    return qc, geometry, objects, whole, raw.get('reason'), bindings


def _fresh_features(plan, unit, boundary, prepared):
    key = plan['id'], unit['key']
    cached = prepared.get(key) if prepared is not None else None
    if cached:
        try:
            for binding in cached[-1]:
                check_binding(binding)
        except (OSError, RouteError):
            prepared.pop(key)
        else:
            return copy.deepcopy(cached)
    qc, geometry, objects, whole, raw_reason, bindings = _prepare_af488(plan, unit, boundary)
    profiles = plan['profiles']
    triage = scene_features(unit, geometry, qc, objects, whole, profiles=profiles, raw_reason=raw_reason)
    value = qc, geometry, triage, bindings
    # Only retain inputs whose optional RAW and P16 dependencies are closed.
    # Unavailable files and externally qualified P16 are checked again.
    native_file = (unit.get('native') or {}).get('file')
    if (prepared is not None and len(prepared)<1024 and not profile_for(profiles,unit)
            and not profiles.get('xy_qc_diagnostics') and not unit.get('qc_diagnostics')
            and not unit.get('diagnostic_fields')
            and (not native_file or whole is not None and all(
                row['QC'].get('raw_reason')!='REQUIRED_CHANNEL_MASKS_MISSING' for row in objects))):
        prepared[key] = copy.deepcopy(value)
    return value


def scene_evidence(root, cohort, *, boundary=lambda: None, plan=None, ledger=None,
                   prepared=None, progress=lambda completed,total: None):
    from .analysis import read_unit
    root = Path(root)
    if plan is None:
        plan = verify_sealed(read(root / 'plan.json'), SCHEMAS['plan'])
    if ledger is None:
        ledger = read(root / 'ledger.json')
    rows = {r['scene_id']: dict(scene_id=r['scene_id'], priority_units=[], flags=[],
                              evidence=[]) for r in cohort['scene_rows']}
    triage_inputs, legacy_inputs = {}, {}
    priority_units = [unit for unit in plan['units'] if unit['target'] == PRIORITY]
    for index,unit in enumerate(priority_units):
        boundary()
        progress(index,len(priority_units))
        entry = ledger['units'][unit['key']]
        row = rows[unit['scene_id']]
        native=unit.get('native') or {};name=(native.get('file') or {}).get('path')
        if name:
            number=(native.get('scene') or {}).get('selectors',{}).get('S')
            row['label']=Path(name).name+(' / S'+str(number) if number is not None else ' / '+unit['scene_id'])
        geometry = {}
        objects, whole, raw_reason = [], None, None
        qc = dict(state='NOT_EVALUATED', reason=entry.get('reason') or 'PRIORITY_PREDICTION_NOT_AVAILABLE')
        inspectable, triage = False, None
        try:
            if entry['state'] == 'DONE' and not plan.get('profiles',{}).get('project_scope'):
                result, objects = read_unit(root, unit, objects=True)
                qc, geometry = result['QC'], result.get('geometry', {})
                roi = result.get('domain_signals', {}).get('ROI') or {}
                raw = result.get('raw') or {}
                if roi.get('state') == 'OBSERVED':
                    whole = (roi.get('statistics') or {}).get('whole')
                elif raw.get('state') == 'OBSERVED':
                    whole = raw.get('whole_core')
                raw_reason = roi.get('reason') or raw.get('reason')
                folder = root / 'units' / unit['key']
                for file in ('result.json', 'commit.json'):
                    if (folder / file).is_file():
                        row['evidence'].append(dict(role='AF488_QC_SAVED_RESULT', unit_key=unit['key'],
                                                    binding=file_binding(folder / file)))
                legacy_inputs[unit['key']] = [item for item in row['evidence'] if item['unit_key']==unit['key']]
                if not result.get('view_cache'):
                    for binding in _mask_bindings(unit):
                        check_binding(binding)
                        row['evidence'].append(dict(role='AF488_REVIEW_INPUT',unit_key=unit['key'],binding=binding))
                inspectable = True
            elif plan.get('scene_review_required') and unit.get('state') == 'READY':
                qc, geometry, triage, bindings = _fresh_features(plan, unit, boundary, prepared)
                row['evidence'].extend(dict(role='AF488_REVIEW_INPUT', unit_key=unit['key'], binding=binding)
                                       for binding in bindings)
                legacy_inputs[unit['key']] = [
                    dict(role='AF488_SEGMENTATION_INPUT', unit_key=unit['key'], binding=binding)
                    for binding in _mask_bindings(unit)]
                inspectable = True
            if triage is None:
                triage = scene_features(unit, geometry, qc, objects, whole, profiles=plan.get('profiles'),
                                        raw_reason=raw_reason)
        except (OSError, ValueError, KeyError, TypeError, IndexError, RouteError) as error:
            qc = dict(state='NOT_EVALUATED', reason=getattr(error, 'code', type(error).__name__))
            geometry, inspectable = {}, False
            row['flags'].append('PRIORITY_INPUT_ERROR')
        count = qc.get('N_anchor')
        if count is None:
            count = geometry.get('N_anchor')
        row['flags'].extend(flags_for_count(count))
        row['flags'].extend(f for f in qc.get('additional_flags', []) if f != 'EMPTY_PREDICTION')
        if geometry.get('valid_empty') is True:
            row['flags'].append('VALID_EMPTY_MASK')
        if qc['state'] == 'FAIL':
            row['flags'].append('QC_FAIL')
        view = dict(unit_key=unit['key'], analysis_group=unit['analysis_group'],
            N_anchor=count, N_intersect=geometry.get('N_intersect'), valid_empty=geometry.get('valid_empty'),
            QC=qc, state=entry['state'], inspectable=inspectable, route=unit.get('route'), mode=unit.get('mode'))
        row['priority_units'].append(view)
        triage_inputs[unit['key']] = triage
    progress(len(priority_units),len(priority_units))
    for row in rows.values():
        if not row['priority_units']:
            row['flags'].append('PRIORITY_CHANNEL_MISSING')
        row['flags'] = sorted(set(row['flags']))
        row['candidate'] = bool((set(DIRECT) | {'PRIORITY_INPUT_ERROR'}) & set(row['flags']))
        row['unknown'] = not row['priority_units'] or any(
            u['QC']['state'] in ('INDETERMINATE', 'NOT_EVALUATED') for u in row['priority_units'])
        legacy = [item for unit in row['priority_units'] for item in legacy_inputs.get(unit['unit_key'],[])]
        row['legacy_evidence_id'] = identity({**row,'evidence':legacy})
        for unit in row['priority_units']:
            unit['triage'] = triage_inputs[unit['unit_key']]
    # Changes in peer counts or ranks alone do not make a decision stale.
    # The exact ranks are separately bound to the saved queue snapshot.
    local = {row['scene_id']: identity(dict(plan_id=plan['id'], scene_id=row['scene_id'], flags=row['flags'],
        units=[{key:value for key,value in unit.items() if key not in ('state','inspectable')}
               for unit in row['priority_units']])) for row in rows.values()}
    evidence = rank_scenes(list(rows.values()))
    for row in evidence:
        row['evidence_id'] = identity(dict(profile=PROFILE['id'], scene=local[row['scene_id']],
                                           relative_flags=row['relative_flags']))
    return evidence


def read_review_state(root, plan_id):
    path = Path(root) / STATE_FILE
    if not path.is_file():
        return None
    state = verify_sealed(read(path), STATE_SCHEMA)
    require(state['plan_id'] == plan_id and state['state'] in ('WAIT_QC_REVIEW', 'QC_REVIEW_CONFIRMED'),
            'QC_REVIEW_CHANGED', 'Редакция QC относится к другому плану.')
    if state.get('queue'):
        queue = verify_sealed(state['queue'], 'compass.analysis-af488-review-queue/1')
        require(queue['plan_id'] == plan_id and queue['baseline_cohort_id'] == state['baseline_cohort_id'],
                'QC_REVIEW_CHANGED', 'Очередь относится к другой исходной выборке.')
    return state


def review_packet(root, cohort_ref, *, prepared=None, progress=lambda completed,total: None):
    """Restore a draft or confirmed review against freshly checked AF488 evidence."""
    from .analysis import read_run
    from .analysis_cohorts import read_cohort
    plan, ledger, _ = read_run(root)
    state = read_review_state(root, plan['id'])
    cohort = read_cohort(root, state['baseline_cohort_id'] if state else cohort_ref)
    if cohort.get('baseline_cohort_id'):
        cohort = read_cohort(root, cohort['baseline_cohort_id'])
    confirmed = state and state.get('confirmed_cohort_id')
    previous = state.get('draft') if state else None
    if previous is None and confirmed:
        previous = {r['scene_id']: r for r in read_cohort(root, confirmed)['scene_rows']}
    evidence = scene_evidence(root, cohort, plan=plan, ledger=ledger, prepared=prepared, progress=progress)
    decisions = {}
    for fact in evidence:
        scene = fact['scene_id']
        saved = (previous or {}).get(scene)
        legacy = bool(saved and saved.get('evidence_id') == fact['legacy_evidence_id'] and not fact['relative_flags'])
        stale = bool(saved and saved.get('evidence_id') != fact['evidence_id'] and not legacy)
        manual = bool(saved and (saved.get('manual') or saved['decision']=='REVIEW' and not fact['candidate']))
        if manual:
            fact['flags'].append('MANUAL_REVIEW')
        if stale or (saved and 'EVIDENCE_CHANGED' in saved.get('flags', [])):
            fact['flags'].append('EVIDENCE_CHANGED')
            if stale or not saved.get('reviewed'):
                fact['stale'] = True
        classify(fact)
        if saved and not stale:
            decisions[scene] = {**saved, 'evidence_id':fact['evidence_id'], 'manual':manual}
            continue
        decisions[scene] = dict(scene_id=scene, decision='REVIEW' if fact['candidate'] else 'INCLUDE',
                                reason='' if fact['candidate'] else 'QC_NOT_REVIEWED_RETAINED',
                                comment=(saved or {}).get('comment', ''), reviewed=False,
                                manual=manual, evidence_id=fact['evidence_id'])
    ordered = [decisions[row['scene_id']] for row in sorted(evidence, key=priority_key)]
    return dict(cohort={**cohort, 'scene_rows': ordered}, evidence=evidence, queue=queue_snapshot(cohort, evidence),
                revision=state['id'] if state else None, confirmed_cohort_id=confirmed,
                actor=state.get('actor') if state else None)


def save_review(root, packet, decisions, *, actor, confirm, empty_confirmed=False, load_review=review_packet):
    """One writer checks provenance and publishes an immutable confirmed cohort."""
    from .analysis_cohorts import create_cohort, read_cohort
    from .analysis_dataset_math import decision_origin
    root = Path(root)
    actor = actor.strip()
    require(actor, 'QC_REVIEW_AUTHOR', 'Укажите автора решений.')
    with (root / 'owner.lock').open('a+b') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RouteError('ANALYSIS_RUNNING', 'Дождитесь завершения работы с этой версией.') from error
        fresh = load_review(root, packet['cohort']['id'])
        require(fresh['revision'] == packet['revision'] and fresh['queue']['id'] == packet['queue']['id'],
                'QC_REVIEW_CHANGED', 'Состав или доказательства изменились. Откройте проверку повторно.')
        roster = sorted(r['scene_id'] for r in fresh['evidence'])
        require(set(decisions) == set(roster), 'QC_ROSTER_CHANGED', 'Решения должны относиться ко всем ожидаемым сценам.')
        recorded = {}
        for fact in fresh['evidence']:
            scene = fact['scene_id']
            choice = decisions[scene]
            require(choice.get('evidence_id') == fact['evidence_id'],
                    'QC_REVIEW_CHANGED', 'Решение относится к другим доказательствам.', scene=scene)
            decision, reason = choice['decision'], choice.get('reason', '').strip()
            if decision=='EXCLUDE' and reason in ('QC_VISUALLY_RETAINED','QC_NOT_REVIEWED_RETAINED'):
                reason=''
            reviewed = bool(choice.get('reviewed') and choice.get('reviewed_at'))
            manual = bool(choice.get('manual') or 'MANUAL_REVIEW' in fact['flags'] or
                          decision in ('REVIEW', 'EXCLUDE') and not fact['candidate'])
            if manual and 'MANUAL_REVIEW' not in fact['flags']:
                fact['flags'].append('MANUAL_REVIEW')
                classify(fact)
            require(decision in ('INCLUDE', 'EXCLUDE', 'REVIEW'), 'QC_REVIEW_DECISION', 'Неизвестное решение по сцене.')
            if confirm:
                require('PRIORITY_INPUT_ERROR' not in fact['flags'], 'QC_REVIEW_INPUT',
                        'Восстановите читаемые данные AF488 перед подтверждением.', scene=scene)
                require(decision != 'REVIEW' and
                        (not fact['candidate'] or reviewed) and
                        (decision != 'EXCLUDE' or (reviewed and reason)),
                        'WAIT_QC_REVIEW', 'Решите все строки очереди и укажите причину каждого исключения.', scene=scene)
            if not reason and decision == 'INCLUDE':
                reason = 'QC_VISUALLY_RETAINED' if reviewed else 'QC_NOT_REVIEWED_RETAINED'
            origin=decision_origin({**choice,'decision':decision,'reviewed':reviewed,'reason':reason})
            recorded[scene] = dict(scene_id=scene, decision=decision,
                                   reason=reason,
                                   flags=sorted(set(fact['flags']+fact['relative_flags'])),
                                   evidence=fact['evidence'], evidence_id=fact['evidence_id'],
                                   reviewed=reviewed, reviewed_at=choice.get('reviewed_at') if reviewed else None,
                                   author=(choice.get('author') or actor).strip() if reviewed else actor,
                                   comment=choice.get('comment', '').strip(), manual=manual,
                                   decision_origin=origin, viewed_at=choice.get('viewed_at'),
                                   triage={**fact['queue'], 'units':{u['unit_key']:u['triage'] for u in fact['priority_units']}})
        baseline = fresh['cohort']
        confirmed = fresh['confirmed_cohort_id']
        queue = queue_snapshot(baseline, fresh['evidence'])
        review = dict(schema=STATE_SCHEMA, plan_id=baseline['plan_id'], baseline_cohort_id=baseline['id'], queue=queue,
                      actor=actor, state='WAIT_QC_REVIEW', draft=recorded, confirmed_cohort_id=confirmed)
        if confirm:
            require(empty_confirmed or any(r['decision'] == 'INCLUDE' for r in recorded.values()),
                    'QC_EMPTY_CONFIRMATION', 'Подтвердите полностью пустой состав отдельно.')
            previous = read_review_state(root, baseline['plan_id'])
            if confirmed and previous['state']=='QC_REVIEW_CONFIRMED' and previous['actor']==actor:
                old = read_cohort(root, confirmed)
                if previous.get('queue', {}).get('id') == queue['id'] and all(
                        all(row.get(k)==v for k,v in recorded[row['scene_id']].items()) for row in old['scene_rows']):
                    return previous
            basis = dict(plan_id=baseline['plan_id'], roster_sha256=identity(roster),
                         evidence_sha256=identity([recorded[scene]['evidence_id'] for scene in roster]),
                         queue_id=queue['id'], queue_profile_id=PROFILE['id'],
                         actor=actor, confirmed_at=now(), valid_empty=all(r['decision']=='EXCLUDE' for r in recorded.values()))
            chosen = create_cohort(root, recorded, supersedes=confirmed or baseline['id'], scene_review=basis)
            review.update(state='QC_REVIEW_CONFIRMED', draft=None, confirmed_cohort_id=chosen['id'])
        value = sealed(review)
        atomic_json(root / STATE_FILE, value)
        return value


def require_review(root, plan, *, cohort_id=None, allow_baseline=False):
    """Enforce the current selection at execution/publication, never on archive read."""
    from .analysis_cohorts import read_cohort
    state = read_review_state(root, plan['id'])
    if not state and not plan.get('scene_review_required'):
        if cohort_id is None or not read_cohort(root,cohort_id).get('scene_review'):
            return None
    require(state and state['state'] == 'QC_REVIEW_CONFIRMED' and state.get('confirmed_cohort_id'),
            'WAIT_QC_REVIEW', 'Подтвердите состав сцен в QC AF488.')
    chosen = read_cohort(root, state['confirmed_cohort_id'])
    basis = chosen.get('scene_review') or {}
    require(chosen['kind'] == 'QC_SELECTED' and not chosen['review_scenes'] and basis.get('plan_id') == plan['id']
            and basis.get('roster_sha256') == identity([r['scene_id'] for r in chosen['scene_rows']])
            and basis.get('evidence_sha256') == identity([r.get('evidence_id') for r in chosen['scene_rows']]),
            'QC_REVIEW_CHANGED', 'Подтверждённый состав не совпал с проверенным планом.')
    queue = state.get('queue')
    require(queue and queue['profile'] == PROFILE and basis.get('queue_profile_id') == PROFILE['id']
            and basis.get('queue_id') == queue['id'],
            'WAIT_QC_REVIEW', 'Откройте и подтвердите состав по действующим правилам очереди AF488.')
    records = {row['scene_id']:row for row in chosen['scene_rows']}
    require(queue['roster'] == sorted(records) and not queue['blocked'] and
            queue['evidence_ids'] == {scene:row['evidence_id'] for scene,row in records.items()} and
            all(records.get(scene, {}).get('reviewed') for scene in queue['required']),
            'QC_REVIEW_CHANGED', 'Решения по очереди AF488 не совпали с подтверждённым составом.')
    allowed = {chosen['id']}
    if allow_baseline:
        allowed.add(state['baseline_cohort_id'])
    require(cohort_id is None or cohort_id in allowed, 'QC_REVIEW_CHANGED', 'Выберите подтверждённый состав QC.')
    for row in chosen['scene_rows']:
        for evidence in row['evidence']:
            path=check_binding(evidence['binding'])
            if evidence.get('role')=='AF488_QC_SAVED_RESULT' and path.name=='commit.json':
                verify_commit(path.parent,binding=dict(plan_id=plan['id'],unit_key=evidence['unit_key']),kind='UNIT')
    if plan.get('profiles',{}).get('project_scope'):
        # D06 main-summary boundary. Re-evaluate optional evidence too; a late
        # diagnostic must not silently reuse an earlier confirmation. Archive
        # readers retain the old cohort and legacy uncertain KEEP provenance.
        fresh=review_packet(root,state['baseline_cohort_id'])
        require(fresh['queue']['id']==queue['id'],'QC_REVIEW_CHANGED',
                'Доказательства AF488 изменились. Проверьте обновлённую очередь; прежний отчёт сохранён.')
    return chosen
