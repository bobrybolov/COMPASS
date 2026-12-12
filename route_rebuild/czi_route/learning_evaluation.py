"""L05: one frozen CHECK generation for an explicitly chosen set of model arms.

The run's training plan and cards remain untouched. Preview resolves CHECK
metadata; only the evaluation executor opens CHECK arrays.
"""
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
import fcntl

from . import experiment_manager as E, learning_roster as R, learning_assembly as A
from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS, MODEL_SHA256, RouteError, atomic_json, file_hash
from .remote_contracts import RemoteError, digest, read_json, require

SCHEMA = 'compass.learning-evaluation/1'
EXECUTOR = 'compass.learning-check-executor/2'
SCOPES = ('CONTRIBUTING', 'PREVIOUS', 'NEW', 'ALL_ACTIVE', 'EXPLICIT')
ASSEMBLIES = ('COMMON_Z', 'OWN_Z', 'XY_ONLY', 'NATIVE_3D')
ERRORS = (RouteError, RemoteError, OSError, ValueError, KeyError, TypeError)


def active_projects(value, environment):
    return [p for p, row in sorted(value['projects'].items()) if E.canonical(value, p) == p
            and not row['archived'] and row['environment'] == environment]


def _base_hash(card):
    return next((card[k] for k in ('base_root_sha256', 'base_sha256', 'base_model_sha256', 'base_checkpoint_sha256')
                 if card.get(k)), None)


def _model_arm(experiment, value, mid, key, kind, target, p, profile_sha):
    from .learning_application_models import resolve
    from .learning_catalog_history import describe
    require(mid in value['models'] and value['models'][mid]['target'] == target,
            'LEARNING_EVALUATION_ARM', 'Модель отсутствует или относится к другому каналу.')
    row = value['models'][mid]
    require((row['route'], row['data_environment'], row['model_engine']) ==
            (p['route'], p['data_environment'], p['model_engine']),
            'LEARNING_EVALUATION_ARM', 'Несовместимый маршрут, движок или тип данных модели.')
    arm = dict(variant=key, kind=kind, target=target, model_id=mid, weights=row['weights'],
               card=row['card'], profile_sha256=row['profile_sha256'],
               history=dict(TRAIN=[], history_state='ANCESTRY_UNKNOWN'),
               biological_units=E.exposures(value, mid)['biological_units'],
               parent=row.get('parent_model_id'), dose=None, state='READY', reason=None)
    try:
        model = resolve(experiment, mid)
        card = model['card']
        require(_base_hash(card) == MODEL_SHA256 or p['data_environment'] == 'SYNTHETIC',
                'LEARNING_EVALUATION_BASE', 'Не подтверждены исходные веса модели.')
        require(profile_sha and digest(model['profile']) == profile_sha,
                'LEARNING_EVALUATION_PROFILE', 'Профиль inference отличается от общего профиля CHECK.')
        arm['history'] = describe(experiment, value, mid)
        arm['dose'] = {k: card.get(k) for k in ('mode', 'epochs', 'updates', 'recipe_sha256',
                                                'initialization_sha256', 'dose')}
    except ERRORS as exc:
        arm.update(state='BLOCKED', reason=getattr(exc, 'code', 'WAIT_MODEL_ARTIFACT'))
    return arm


def _arms(root, experiment, value, p, targets, extra):
    from .learning_check import cards
    model_cards = cards(root, p, strict=True)
    registered = read_json(root/'registered-models.json') if (root/'registered-models.json').is_file() else {}
    output, profiles, earlier, current = {}, {}, {}, {}
    for t in targets:
        card = model_cards.get(t)
        profile = card['inference_profile_sha256'] if card else None
        profiles[t] = profile
        current[t] = sorted({s['biological_unit_id'] for s in p['sources'] if s['target'] == t})
        initial = p['initializations'][t][card['selected_candidate']] if card else None
        earlier[t] = initial['ancestry']['biological_units'] if initial else sorted({
            n for i in p['initializations'][t] for n in i['ancestry']['biological_units']})
        base = dict(variant='BASE', kind='BASE', target=t, model_id=None, weights=p['base_weights'],
                    card=None, profile_sha256=profile, history=dict(TRAIN=[], history_state='KNOWN'),
                    biological_units=[], parent=None, dose=None, state='READY' if card else 'WAIT_MODEL',
                    reason=None if card else 'WAIT_MODEL_PROFILE')
        rows = [base]
        if initial and initial['model_id']:
            parent = _model_arm(experiment, value, initial['model_id'], 'PARENT', 'PARENT', t, p, profile)
            require(parent['weights'] == initial['weights'], 'LEARNING_EVALUATION_ARM', 'Изменилась родительская модель.')
            rows.append(parent)
        elif not card and any(i['model_id'] for i in p['initializations'][t]):
            rows.append(dict(base, kind='PARENT', variant='PARENT', weights=None, state='WAIT_MODEL',
                             reason='WAIT_SELECTED_PARENT'))
        mid = registered.get(t)
        if card and mid in value['models']:
            child = _model_arm(experiment, value, mid, 'CHILD', 'CHILD', t, p, profile)
            require(child['weights']['sha256'] == card['sha256'] and child['card']['sha256'] ==
                    file_hash(root/'targets'/t/'model-card.json'), 'LEARNING_EVALUATION_ARM', 'Карта CHILD не совпала с запуском.')
        else:
            child = dict(base, variant='CHILD', kind='CHILD', model_id=None, weights=None,
                         state='WAIT_MODEL', reason='WAIT_REGISTERED_CHILD')
        rows.append(child)
        for mid in extra.get(t, []):
            # A logical selected arm is retained even if it has the same bytes
            # as CHILD/PARENT. Inference is keyed by weights and actual input.
            rows.append(_model_arm(experiment, value, mid, 'MODEL:'+mid, 'CATALOG', t, p, profile))
        output[t] = rows
    return output, profiles, earlier, current


def _prior_looks(experiment, value, target):
    from .experiment_transfer import _previous_looks
    known = set(_previous_looks(experiment, target=target))
    from . import experiment_comparison as C, learning_channel_validation as CV, learning_channel_catalog as Catalog
    releases=Catalog.index(value)['releases']
    state=C.read_registry(experiment,value)
    for row in state.get(CV.SLOT,{}).values():
        if releases.get(row.get('release_id'),{}).get('target')==target:
            known.update(row['native_identities'])
    # A committed historical result is evidence of a look, not the mere
    # declaration of a CHECK roster. Physical region remains exposed when
    # GT or W is subsequently edited.
    for run in value['runs'].values():
        folder = Path(run['path'])
        for path in folder.glob('checks/*/units/*/result.json'):
            try:
                commit = read_json(path.parent/'commit.json')
                if commit.get('result_sha256') != file_hash(path):
                    continue
                item = read_json(path)
                s = item['source']
                if s['target'] == target and s['role'] == 'CHECK' and value['sources'].get(s['id']) == s:
                    known.add(s['native_identity'])
            except ERRORS:
                continue
    return known


def assisted_reference(experiment,source):
    provenance=source.get('provenance',{})
    keys=('model_assisted','model_assisted_annotation','CHECK_used_for_selection')
    if any(provenance.get(k) is True for k in keys) or 'MODEL_ASSISTED' in str(provenance.get('reference_class','')):
        return True
    # A bounded read of the release metadata, never of CHECK arrays.
    if source.get('catalog_evidence'):
        try:
            from .learning_catalog_contracts import read_evidence_header
            proof=read_evidence_header(experiment,source) or {}
            facts=proof.get('verified_facts',{})
            if 'MODEL_ASSISTED' in str(facts.get('reference_class','')):return True
            hashes=set(facts.get('release_sha256',[]))
            for ref in proof.get('files',[]):
                if ref['sha256'] not in hashes or ref['bytes']>4*1024**2:continue
                release=read_json(E.checked(experiment,ref))
                if 'MODEL_ASSISTED' in str(release.get('reference_class','')) or any(release.get(k) is True for k in keys):
                    return True
        except ERRORS:
            pass  # No invented blind evidence when metadata are absent.
    return False


def _claim(value, arm, source, assembly, guard, old, archive, previous, current, *, assisted=False):
    from .learning_catalog_history import independent
    from .learning_collections import _linked_sources, _same_region
    calibration = [value['sources'][r['id']] for r in (assembly or {}).get('calibration_sources', [])
                   if r['target'] == source['target'] and r['id'] in value['sources']]
    result = independent(value, arm['history'], [source], training=calibration)[0]
    # Physical overlap of the fixed common count reference must not provide
    # endpoint admission; do not confuse it with numerical AP quality.
    p10_addresses = {E.scene_key(value, r['source_project_id'], s['scene_id'])
                     for r in (guard or {}).get('training_projects', {}).values()
                     for s in r['training_sources'] if s['target'] == source['target']}
    p10_train = [s for s in value['sources'].values() if s['role'] == 'TRAIN'
                 and E.scene_key(value, s['project_id'], s['scene_id']) in p10_addresses]
    p10_overlap = bool(independent(value, dict(TRAIN=[], history_state='KNOWN'),
                                   [source], training=p10_train)[0]['TRAIN_overlap'])
    family = _linked_sources(value, [source])
    exposed = [s for s in value['sources'].values() if s['target'] == source['target']
               and s['native_identity'] in old]
    # A documented algorithmic CHECK selection on this physical region is
    # exposure even if the underlying job directory is no longer available.
    selection_ids={sid for ancestor in arm['history'].get('ancestry',[])
                   if ancestor.get('CHECK_algorithm_selection') is True
                   for g in ancestor.get('check_generations',[]) for sid in g['source_ids']}
    exposed.extend(value['sources'][sid] for sid in selection_ids if sid in value['sources'])
    looked = source['native_identity'] in old or any(_same_region(value, a, b) for a in family for b in exposed)
    look = 'MODEL_ASSISTED' if assisted else 'HISTORICAL' if looked or archive else 'NO_RECORDED_LOOK'
    n = source['biological_unit_id']
    return dict(independence=result['state'], TRAIN_overlap=result['TRAIN_overlap'], p10_TRAIN_overlap=p10_overlap,
                relation='PREVIOUS' if n in previous else 'NEW' if n in current else 'OTHER',
                model_relation='TRAIN_ANIMAL' if n in arm['biological_units'] else 'EXTERNAL_ANIMAL'
                if arm['history']['history_state']=='KNOWN' else 'TRAIN_HISTORY_UNKNOWN',
                check_look=look, human_use='KNOWN_ASSISTED' if assisted else 'UNKNOWN', blind_evidence=False)


def _stable_roster(resolved):
    # The global sample hash can include TRAIN rows; only the CHECK seats,
    # current source identity and address determine freshness here.
    return dict(declarations=[{k:r[k] for k in ('project_id','observation_id','biological_unit_id','basis',
                 'declaration_complete','expected_stacks','declared_scenes','metadata_error','declaration_error')}
                 for r in resolved['declarations']],
                rows=[{k:r[k] for k in ('project_id','observation_id','biological_unit_id','scene_id','target',
                      'declared','source_id','native_identity','data_sha256','reasons','reference_state')}
                      for r in resolved['rows'] if r['declared'] or not resolved['declaration_complete']])


def preview(run, experiment, *, targets=None, extras=None, scope='CONTRIBUTING', project_ids=(),
            assembly=None, assembly_mode=None, useg_python=None,allow_transfer=False):
    from .learning_run import plan
    from . import experiment_comparison as C, experiment_p10 as P10
    from .learning_channel_validation import _archive_overlap
    from .learning_workflow import check_authority
    from .learning_z_jobs import SIDECAR
    from .learning_observed import CORE
    root = Path(run); p = plan(root); value = E.read(experiment)
    require(p['schema'].endswith('/2') and p['experiment_id'] == value['experiment_id'],
            'LEARNING_EVALUATION_RUN', 'Нужен современный запуск этого эксперимента.')
    require(scope in SCOPES, 'LEARNING_CHECK_SCOPE', 'Неизвестная область CHECK.')
    requested = list(p['targets'] if targets is None else targets)
    targets = [t for t in TARGETS if t in requested]
    require(targets and len(requested)==len(targets) and set(targets)<=set(p['targets']),
            'LEARNING_EVALUATION_ARM', 'Выберите каналы исходного запуска.')
    extra = extras or {}
    require(set(extra)<=set(targets) and all(len(set(ids))==len(ids)<=12 for ids in extra.values()),
            'LEARNING_EVALUATION_ARM', 'Повторные или чужие варианты CHECK.')
    arms, profiles, previous, current = _arms(root, experiment, value, p, targets, extra)
    active = active_projects(value,p['data_environment'])
    history_n = {n for t in targets for n in previous[t]+current[t]}
    history_n.update(n for rows in arms.values() for a in rows for n in a['biological_units'])
    history_n.update(value['projects'][pid]['biological_unit_id'] for pid in
                     p.get('scopes',{}).get('application_project_ids',[]) if pid in value['projects'])
    prev_n = {n for t in targets for n in previous[t]}
    new_n = {n for t in targets for n in current[t] if n not in previous[t]}
    ns = {'CONTRIBUTING':history_n, 'PREVIOUS':prev_n, 'NEW':new_n}
    if scope == 'EXPLICIT':
        require(project_ids and len(set(project_ids))==len(project_ids) and set(project_ids)<=set(active),
                'LEARNING_CHECK_SCOPE','Выберите действующие проекты одной среды.')
        projects = sorted(project_ids)
    elif scope == 'ALL_ACTIVE':
        projects = active
    else:
        projects = [pid for pid in active if value['projects'][pid]['biological_unit_id'] in ns[scope]]
    require(projects,'LEARNING_CHECK_SCOPE','В выбранной области нет действующих животных.')
    resolved = R.resolve(experiment,value,'CHECK',project_ids=projects,targets=targets,verify=False)
    stable = _stable_roster(resolved)
    # The earlier one-project operator remains an explicit descriptive route.
    assembly_mode = assembly_mode or ('NATIVE_3D' if p['route']=='ORTHOGONAL' else
                    'COMMON_Z' if (assembly or check_authority(root,p) or {}).get('schema')==A.COMMON_SCHEMA else
                    'OWN_Z' if assembly or check_authority(root,p) else 'XY_ONLY')
    require(assembly_mode in ASSEMBLIES and (assembly_mode=='NATIVE_3D')==(p['route']=='ORTHOGONAL'),
            'LEARNING_EVALUATION_ASSEMBLY','Маршрут и тип объёмной оценки не совпадают.')
    if assembly_mode in ('COMMON_Z','OWN_Z'):
        assembly = assembly or check_authority(root,p)
        if isinstance(assembly,(str,Path)):
            selected=read_json(assembly)
            assembly=A.validate_authority(selected) if A.is_authority(selected) else A.from_selected_set(
                experiment,assembly,projects,targets=targets,allow_transfer=allow_transfer)
        require(assembly and (assembly['schema']==A.COMMON_SCHEMA)==(assembly_mode=='COMMON_Z'),
                'WAIT_ASSEMBLY','Выберите соответствующий замороженный комплект Z.')
        A.freshness(experiment,assembly)
        require(set(projects)<=set(assembly['allowed_project_ids']) and set(targets)<=set(assembly['profiles']),
                'LEARNING_ASSEMBLY_SCOPE','Замороженный Z не охватывает выбранную область.')
    else:
        require(assembly is None or p['route']=='XY','XZ_XY_PROFILE','Ортогональная модель не принимает XY сборку.')
        assembly=None
    comparison_state=C.read_registry(experiment,value)
    guard=P10.active(experiment,value,comparison_state,p['data_environment'])
    roster=[];sources={};issues={};unknown=[];claims={};native={}
    for d in stable['declarations']:
        if not d['declaration_complete']:
            unknown.append(dict(project_id=d['observation_id'], biological_unit_id=d['biological_unit_id'],
                                state='WAIT_CHECK_ROSTER',reason='Не закреплён полный состав CHECK.'))
    records=R.capture_project_metadata(value,projects)
    old={t:_prior_looks(experiment,value,t) for t in targets}
    train_native={s['native_identity'] for s in p['sources']}
    from .learning_collections import _same_region,_linked_sources
    from itertools import combinations
    repeated=set()
    for t in targets:
        candidates=[value['sources'][r['source_id']] for r in stable['rows']
                    if r['declared'] and r['target']==t and r['source_id'] and not r['reasons']]
        links={a['id']:_linked_sources(value,[a]) for a in candidates}
        for a,b in combinations(candidates,2):
            if any(_same_region(value,x,y) for x in links[a['id']] for y in links[b['id']]):
                repeated.update((a['id'],b['id']))
    for row in stable['rows']:
        if not row['declared']:
            continue
        t=row['target'];src=value['sources'].get(row['source_id']);reasons=list(row['reasons'])
        # Keep the position even if its data are missing or not current.
        address=dict(project_id=src['project_id'] if src else row['observation_id'],
                     biological_unit_id=row['biological_unit_id'],scene_id=src['scene_id'] if src else row['scene_id'],
                     target=t,source_id=src['id'] if src else None)
        seat=digest(address);roster.append(address)
        if src:
            require(src['role']=='CHECK' and src['target']==t and src['environment']==p['data_environment'],
                    'CHECK_TRAINING_FORBIDDEN','Неверная роль CHECK.')
            if src['native_identity'] in train_native:reasons.append('TRAIN_OVERLAP')
            if src['id'] in repeated:reasons.append('REPEAT_CHECK_REGION')
            if assembly and src['project_id'] not in assembly['allowed_project_ids']:
                reasons.append('LEARNING_ASSEMBLY_SCOPE')
            if not reasons:
                sources[src['id']]=src
                native[src['id']]=dict(state='WAIT_COMMON_P10',reason='Нет общего эталона P10.')
                if guard:
                    try:
                        from .experiment_check_density import _field_grid
                        rr=records[row['observation_id']][0]
                        geometry=_field_grid(src,rr,row['scene_id'],volume=True)
                        scoped=P10.scope_for(guard,experiment,value,comparison_state,src['project_id'],src['environment'])
                        require(scoped,'COMMON_P10_SCOPE','P10 не адресован этому n.')
                        native[src['id']]=dict(state='READY',geometry=geometry,scope=scoped)
                    except ERRORS as exc:
                        native[src['id']]=dict(state='BLOCKED',reason=getattr(exc,'code','WAIT_P10_GEOMETRY'))
        if reasons or not src:
            issues[seat]=dict(state=reasons[0] if reasons else 'WAIT_GT',reason=' · '.join(reasons) or 'Нет закреплённой GT.')
        if src and src['id'] in sources:
            archived=bool(_archive_overlap(value,comparison_state,[src],t))
            assisted=assisted_reference(experiment,src)
            for a in arms[t]:
                claims[digest(dict(seat=seat,variant=a['variant']))]=_claim(value,a,src,assembly,guard,old[t],archived,previous[t],current[t],assisted=assisted)
    require(len({digest(r) for r in roster})==len(roster),'LEARNING_CHECK_ROSTER','Повторная CHECK позиция.')
    expected={t:len(arms[t])*sum(r['target']==t for r in roster) for t in targets}
    require(sum(expected.values())<=12000,'LEARNING_EVALUATION_SIZE','Сузьте матрицу CHECK.')
    # Metadata-only upper bound: reserve original source and weights once, then
    # distinct inferred/assembled volumes and bounded staging. No pretend ETA.
    import math
    distinct=0;voxels=0
    refs={r['sha256']:r['bytes'] for s in sources.values() for r in [s['data']]}
    for t,target_arms in arms.items():
        for a in target_arms:
            for r in (a['weights'],a['card']):
                if r and a['state']=='READY':refs[r['sha256']]=r['bytes']
    extent=assembly.get('application_extent',CORE) if assembly else CORE if p['route']=='XY' else None
    for address in roster:
        if not (src:=sources.get(address['source_id'])):continue
        n=len({a['weights']['sha256'] for a in arms[address['target']] if a['state']=='READY'
            and claims[digest(dict(seat=digest(address),variant=a['variant']))]['independence'] not in ('TRAIN_OVERLAP','REPEAT_CHECK_REGION')})
        g=src['geometry'];planes=len(g.get('context_source_z',g['source_z'])) if extent!=CORE else len(g['source_z'])
        distinct+=n;voxels+=n*planes*math.prod(g['shape_zyx'][1:])
    resources=dict(unique_inference_upper=distinct,conservative_bytes=sum(refs.values())+voxels*128+64*1024**2,
                   input_bytes=sum(refs.values()),eta_seconds=None)
    evaluation=sealed(dict(schema=SCHEMA,experiment_id=p['experiment_id'],training_plan_sha256=digest(p),
        run_id=p['run_id'],environment=p['data_environment'],route=p['route'],scope=scope,projects=projects,targets=targets,
        extras={t:list(extra.get(t,[])) for t in targets},arms=arms,profiles=profiles,previous_n=previous,current_n=current,
        assembly_mode=assembly_mode,assembly_sha256=digest(assembly),extent=extent,guard=guard,native=native,roster_binding=stable,resources=resources,
        issues=issues,claims=claims,slots=roster,logical_units=sum(expected.values()),expected_by_target=expected,unknown_rosters=unknown,
        CHECK_selection=False,scientific_qualification=False))
    return dict(evaluation=evaluation,roster=roster,sources=list(sorted(sources.values(),key=lambda s:s['id'])),
                assembly=assembly,useg_python=str(useg_python or SIDECAR),reference_root=str(Path(experiment).resolve()),
                manager_commit=value.get('_composite_commit'),manager_revision=value['revision'])


def validate(p, selection, *, full=False):
    ev=verify_sealed(selection['evaluation'],SCHEMA)
    require(ev['experiment_id']==p['experiment_id']==selection['experiment_id'] and ev['run_id']==p['run_id']==selection['run_id']
            and ev['training_plan_sha256']==digest(p) and ev['route']==p['route'] and ev['environment']==p['data_environment']
            and ev['targets']==selection['targets'] and ev['assembly_sha256']==digest(selection.get('assembly'))
            and ev['CHECK_selection'] is False and ev['scientific_qualification'] is False,
            'LEARNING_EVALUATION_BINDING','Чужой план оценки.')
    sources={s['id']:s for s in selection['sources']}
    require(len(sources)==len(selection['sources']) and all(s['role']=='CHECK' and s['environment']==ev['environment'] for s in sources.values()),
            'LEARNING_EVALUATION_BINDING','Чужие входы CHECK.')
    for t,arms in ev['arms'].items():
        require(t in ev['targets'] and len({a['variant'] for a in arms})==len(arms)
                and all(a['target']==t and (a['state']!='READY' or a['weights'] and a['profile_sha256']==ev['profiles'][t])
                        for a in arms),'LEARNING_EVALUATION_ARM','Изменена опись вариантов.')
        base=next(a for a in arms if a['variant']=='BASE')
        require(base['weights']==p['base_weights'],'LEARNING_EVALUATION_BASE','Другие исходные веса.')
    frozen={digest(r):r for r in ev['slots']}
    require(len(frozen)==len(ev['slots']) and len({digest(r) for r in selection['roster']})==len(selection['roster'])
            and all(digest(r) in frozen for r in selection['roster'])
            and set(ev['arms'])==set(ev['targets']) and all(r['target'] in ev['targets'] for r in selection['roster']),
            'LEARNING_EVALUATION_BINDING','Изменены каналы или контрольные позиции.')
    source_rows={r['source_id']:r for r in ev['roster_binding']['rows'] if r['declared'] and r['source_id']}
    require(set(sources)<=set(source_rows) and all(s['data']['sha256']==source_rows[i]['data_sha256']
            and s['target']==source_rows[i]['target'] and s['native_identity']==source_rows[i]['native_identity']
            for i,s in sources.items()),'LEARNING_EVALUATION_BINDING','Изменены W/GT CHECK.')
    slots={digest(r) for r in selection['roster']}
    if full:
        require(slots==set(frozen) and selection['expected_projects']==ev['projects']
                and selection['unknown_rosters']==ev['unknown_rosters'],
                'LEARNING_EVALUATION_BINDING','Неполная локальная редакция CHECK.')
    expected_sources={r['source_id'] for r in selection['roster'] if r['source_id'] and digest(r) not in ev['issues']}
    require(set(sources)==expected_sources and all(
        (s['project_id'],s['scene_id'],s['target'],s['biological_unit_id'])==
        (r['project_id'],r['scene_id'],r['target'],r['biological_unit_id'])
        for r in selection['roster'] if (s:=sources.get(r['source_id']))),
        'LEARNING_EVALUATION_BINDING','Потерян или подменён источник замороженной позиции.')
    return ev


def arm(selection,target,variant):
    return next(a for a in selection['evaluation']['arms'][target] if a['variant']==variant)


def claim(selection,slot):
    seat={k:slot[k] for k in ('project_id','biological_unit_id','scene_id','target','source_id')}
    return selection['evaluation']['claims'].get(digest(dict(seat=digest(seat),variant=slot['variant'])),{})


def issue(selection,slot):
    seat={k:slot[k] for k in ('project_id','biological_unit_id','scene_id','target','source_id')}
    ev=selection['evaluation'];a=arm(selection,slot['target'],slot['variant'])
    if reason:=ev['issues'].get(digest(seat)):return reason
    if a['state']!='READY':return dict(state=a['state'],reason=a['reason'])
    c=claim(selection,slot)
    if c.get('independence') in ('TRAIN_OVERLAP','REPEAT_CHECK_REGION'):
        return dict(state=c['independence'],reason='CHECK пересекает TRAIN или повторную область.')
    return None


def weight_refs(root,selection,target):
    return {a['variant']:(E.checked(Path(root)/'pool',a['weights']),a['weights']['sha256'])
            for a in selection['evaluation']['arms'][target] if a['state']=='READY'}


def freeze(run,experiment,shown):
    from .learning_run import plan,alive
    from .learning_workflow import read_check,CHECK
    from .learning_check import collect
    from .learning_check3d_v2 import collect as collect3d
    from .server.qualification import code_identity
    from . import experiment_state as State
    root=Path(run);p=plan(root);ev=shown['evaluation']
    require(not alive(root),'LEARNING_ALREADY_RUNNING','Дождитесь сохранения текущей работы.')
    State.writable(State.read(experiment),experiment)
    # Re-read all addressed metadata, including any changed declaration,
    # model, assembly or look. No CHECK array is read by this resolver.
    actual=preview(root,experiment,targets=ev['targets'],extras=ev['extras'],scope=ev['scope'],
                   project_ids=ev['projects'],assembly=shown['assembly'],assembly_mode=ev['assembly_mode'],
                   useg_python=shown['useg_python'])
    require(actual==shown,'LEARNING_EVALUATION_STALE','Изменились входы CHECK после предпросмотра.')
    with (root/'owner.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        v=E.read(experiment)
        require(v['revision']==shown['manager_revision'] and v.get('_composite_commit')==shown['manager_commit'],
                'LEARNING_EVALUATION_STALE','Реестр изменился после предпросмотра.')
        old=read_check(root)
        if old.get('evaluation')==ev and old.get('executor',{}).get('source_hash')==code_identity():
            return old
        import shutil
        require(shutil.disk_usage(root).free>=ev['resources']['conservative_bytes'],
                'LEARNING_CHECK_DISK','Недостаточно места для полного возврата CHECK.')
        for t,arms in ev['arms'].items():
            for a in arms:
                if a['state']!='READY' or a['variant']=='BASE':continue
                for ref in (a['weights'],a['card']):
                    E.capture(root/'pool',E.checked(experiment,ref),expected_sha256=ref['sha256'])
        new=sealed(dict(schema=CHECK,experiment_id=p['experiment_id'],run_id=p['run_id'],sources=shown['sources'],
            roster=shown['roster'],unknown_rosters=ev['unknown_rosters'],targets=ev['targets'],scope=ev['scope'],
            expected_projects=ev['projects'],reference_root=shown['reference_root'],arm_policy='EXPLICIT_FROZEN_ARMS',
            generation_id=__import__('uuid').uuid4().hex,CHECK_selection=False,assembly=shown['assembly'],evaluation=ev,
            executor=dict(schema=EXECUTOR,source_hash=code_identity(),training_plan_sha256=digest(p),useg_python=shown['useg_python'])))
        validate(p,new,full=True)
        atomic_json(root/'check-plan-history'/(digest(old)+'.json'),old)
        atomic_json(root/'check-experiment-snapshot.json',v)
        atomic_json(root/'check-plan.json',new)
        xy=collect(root)
        if p['route']=='XY':collect3d(root,xy,new.get('assembly'))
        # Do not leave the previous generation looking current in the GUI.
        from .learning_evaluation_report import publish
        publish(root)
        return new


def freshness(experiment,p,selection,*,verify=False):
    """Admission checks live CHECK identities and does not fit on them."""
    ev=validate(p,selection,full=True);value=E.read(experiment)
    require(value['experiment_id']==ev['experiment_id'],'LEARNING_EVALUATION_BINDING','Чужой эксперимент.')
    if ev['scope']=='ALL_ACTIVE':
        require(active_projects(value,ev['environment'])==ev['projects'],'LEARNING_EVALUATION_STALE','Изменился полный состав n.')
    current=R.resolve(experiment,value,'CHECK',project_ids=ev['projects'],targets=ev['targets'],verify=verify)
    require(_stable_roster(current)==ev['roster_binding'],'LEARNING_EVALUATION_STALE','Изменились CHECK, W, GT или состав.')
    if selection.get('assembly'):A.freshness(experiment,selection['assembly'])
    from . import experiment_comparison as C,experiment_p10 as P10
    require(P10.active(experiment,value,C.read_registry(experiment,value),ev['environment'])==ev['guard'],
            'LEARNING_EVALUATION_STALE','Изменился общий P10.')
    return True
