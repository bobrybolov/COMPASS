"""Frozen AF488 operator, independent CHECK and reusable experiment assignment."""
from collections import Counter
from copy import deepcopy
from math import floor, fsum, isfinite

from . import experiment_comparison as C, experiment_manager as E, experiment_p10 as P10
from .analysis_contracts import sealed, verify_sealed
from .core import RouteError, TARGETS
from .remote_contracts import RemoteError, digest, require

TARGET = TARGETS[0]
CANDIDATE = 'compass.af488-frozen-candidate/1'
REPORT = 'compass.af488-check-report/1'
RELEASE = 'compass.experiment-common-model-set/2'
LIMITS = ('min_ap50', 'min_ap75', 'max_splits', 'max_merges', 'max_mean_abs_error',
          'max_abs_bias', 'max_between_project_bias')
OPERATOR = 'compass.af488-operator/1'


def validate_limits(limits):
    require(set(limits) == set(LIMITS)
            and all(type(v) in (int, float) and isfinite(v) and v >= 0 for v in limits.values())
            and all(limits[k] <= 1 for k in LIMITS[:2])
            and all(type(limits[k]) is int for k in LIMITS[2:4]),
            'AF488_CHECK_LIMITS', 'Закрепите полные границы CHECK до расчёта.')
    return limits


def train_limits(rows):
    """Engineering non-regression bounds from the untrained BASE on four TRAIN."""
    groups = {}
    for row in rows:
        require(row['role']=='TRAIN' and row['arm']=='BASE' and row['V_um3']>0
                and all(type(row[k]) is int and row[k]>=0 for k in ('N_GT','N_pred','splits','merges')),
                'AF488_TRAIN_LIMITS', 'Пороги требуют BASE и численный P10 только на TRAIN.')
        groups.setdefault(row['project_id'], []).append(row)
    require(sorted(map(len,groups.values()))==[2,2] and len({r['source_id'] for r in rows})==4,
            'AF488_TRAIN_LIMITS', 'Нужны два разных TRAIN на каждом из двух животных.')
    scores={}
    for metric in ('ap50','ap75'):
        values=[r[metric] for r in rows if r[metric] is not None]
        require(values and all(0<=x<=1 for x in values) and all(
            r[metric] is not None or r['both_empty'] is True for r in rows),
            'AF488_TRAIN_LIMITS', 'Нужен численный BASE и учёт пустых стеков.')
        scores['min_'+metric]=max(0., min(values)-.02)
    scores.update({'max_'+m:floor(1.1*max(r[m] for r in rows)+1) for m in ('splits','merges')})
    counts=[]
    for group in groups.values():
        scale=1e9/fsum(r['V_um3'] for r in group)
        errors=[r['N_pred']-r['N_GT'] for r in group]
        counts.append(dict(bias=scale*sum(errors), mae=scale*sum(map(abs,errors)),
                           resolution=scale*len(group)))
    # The allowance is one detection per field, expressed on each fixed
    # physical support. It is a non-regression rule, not a biological margin.
    a,b=counts
    scores.update(max_abs_bias=max(abs(r['bias'])+r['resolution'] for r in counts),
                  max_mean_abs_error=max(r['mae']+r['resolution'] for r in counts),
                  max_between_project_bias=abs(a['bias']-b['bias'])+a['resolution']+b['resolution'])
    return validate_limits(scores)


def reference_binding(records, scene_id, source, *, volume=True):
    """Use the project's current core even when an older GT is in the catalogue."""
    from .reference_windows import require_reference_core
    scene = records.get(('scene', scene_id))
    require(scene, 'AF488_CHECK_GEOMETRY', 'Исходная сцена разметки отсутствует.', scene=scene_id)
    window = records.get(('window', scene_id))
    require_reference_core(scene, window, source['geometry']['source_z'])
    acquisition = source.get('acquisition')
    if acquisition is not None:
        keys = ('source_sha256','source_z','channel_map','shape_yx','spacing_xyz_um')
        require(all(acquisition[key]==scene.get(key) for key in keys)
                and all(acquisition['selectors'].get(k)==v for k,v in scene.get('selectors',{}).items()),
                'AF488_REFERENCE_ACQUISITION', 'Изменилась исходная съёмка разметки сцены '+scene_id+'.', scene=scene_id)
    sample = records.get(('sample', 'current'))
    if sample is not None:
        members = [m for m in sample.get('selected', ()) if m['scene_key'] == scene_id]
        require(sample.get('frozen') and not sample.get('stale') and len(members)==1,
                'AF488_REFERENCE_SAMPLE', 'Нужна актуальная зафиксированная выборка TRAIN/CHECK.', scene=scene_id)
        member = members[0]
        role = member['role'].removeprefix('DEMO_').split('_',1)[0]
        require(role==source['role'] and member['source_sha256']==scene['source_sha256'],
                'AF488_REFERENCE_SAMPLE', 'Исходник или роль сцены в выборке изменились.', scene=scene_id)
        require_reference_core(scene, window, member['core_source_z'])
    evidence = source['provenance']
    task = records.get(('annotation_task',evidence.get('annotation_task_id')), {})
    locally_bound = task.get('owner_snapshot',{}).get('snapshot',{}).get('sha256')
    require(not task.get('stale') and (not locally_bound or locally_bound==evidence.get('GT_sha256')),
            'AF488_REFERENCE_GT_CHANGED', 'Изменилась редакция GT сцены '+scene_id+'.', scene=scene_id)
    prepared = records.get(('prepared', scene_id))
    require(prepared and not prepared.get('stale'), 'AF488_REFERENCE_W',
            'Нужны актуальные W сцены '+scene_id+'.', scene=scene_id)
    from .prepared import validate_binding
    _, core = validate_binding(prepared['manifest'], scene, strict=True)
    require_reference_core(scene, window, core)
    if volume:
        from .learning_data import require_volume_reference
        require_volume_reference(source)
    return scene, window, prepared


def freeze_geometry(experiment, base, sources, *, target=TARGET):
    from .learning_data import arrays, fresh, prepared_xy_input
    records={}
    result={}
    for source in sources:
        require(source['target']==target,'LEARNING_REFERENCE_TARGET','Ссылка на W/GT другого канала.')
        pid=E.canonical(base,source['project_id'])
        if source['environment']=='REAL':
            if pid not in records:
                snapshot,_=E.project_snapshot(base['projects'][pid]['directory'])
                records[pid]={(r['kind'],r['id']):r['value'] for r in snapshot['records']}
            _,scene_id=E.scene_key(base,source['project_id'],source['scene_id'])
            scene,window,current=reference_binding(records[pid],scene_id,source)
            native=scene.get('spacing_xyz_um')
            require(native and len(native)==3 and all(isfinite(v) and v>0 for v in native),
                    'AF488_CHECK_GEOMETRY','Нет проверенного нативного шага разметки.')
            native_zyx=list(reversed(native))
            fresh(source)
            _,context,geometry,_=prepared_xy_input(base['projects'][pid]['directory'],scene,window,current,target)
            import numpy as np
            image,_,_=arrays(experiment,source,reference=False)
            require(geometry['source_z']==source['geometry']['source_z']
                    and geometry['spacing_zyx_um']==source['geometry']['spacing_zyx_um']
                    and np.array_equal(context[geometry['core_indices']],image),'AF488_REFERENCE_W',
                    'W или Z разметки отличаются от закреплённого оператора. Нужна согласованная редакция TRAIN/CHECK.',
                    scene=scene_id)
        else:
            native_zyx=source['geometry']['spacing_zyx_um']
        result[source['id']]=dict(project_id=pid,native_spacing_zyx_um=native_zyx)
    return result


def reference_rows(base, records, sources):
    """Report binding errors without opening W or GT arrays."""
    from .learning_data import require_volume_reference
    rows = []
    for source in sources:
        _,sid = E.scene_key(base, source['project_id'], source['scene_id'])
        item = dict(source_id=source['id'], scene_id=sid)
        try:
            if source['environment']=='REAL':
                reference_binding(records,sid,source)
            else:
                require_volume_reference(source)
        except (RouteError, RemoteError) as error:
            item.update(reason=error.code,message=str(error),details=error.details)
        rows.append(item)
    return sorted(rows,key=lambda r:(r['scene_id'],r['source_id']))


def local_check_status(base, records, checks, frozen_sources=()):
    """Metadata status for a project's own CHECK, independent of deployment."""
    rows = reference_rows(base, records, checks)
    good = [r for r in rows if 'reason' not in r]
    if not rows:
        state = 'WAIT_GT'
    elif len(good)!=4 or len({s['scene_id'] for s in good})!=4:
        state = 'WAIT_REFERENCE_REVIEW'
    elif {s['id'] for s in checks}=={s['id'] for s in frozen_sources}:
        state = 'VERIFIED_RELEASE'
    else:
        state = 'LOCAL_CHECK_AVAILABLE'
    return dict(state=state, received=len(rows), current=len(good), rows=rows)


def freeze(experiment, model_id, assembly, sources, limits, *, protocol, baseline=None):
    """Resolve data addresses without using CHECK images or metrics for selection."""
    from .learning_application_models import resolve
    from .learning_assembly import freshness, validate_authority
    from .learning_common import preparation
    from .learning_data import require_volume_reference

    base = E.read(experiment)
    state = C.read_registry(experiment, base)
    model = resolve(experiment, model_id)
    row = model['row']
    environment = row['data_environment']
    require(row['target'] == TARGET and row['route'] == 'XY'
            and model['history']['history_known'],
            'AF488_MODEL_HISTORY', 'Нужны XY-веса AF488 с подтверждённой историей TRAIN и выбора.')
    require(isinstance(protocol, str) and protocol.strip(), 'AF488_CHECK_PROTOCOL',
            'Укажите утверждённый протокол и основание порогов CHECK.')
    validate_limits(limits)
    roster = sorted(sources)
    latest = {r['id']:r for r in E.latest_sources(base)}
    require(len(roster) == len(set(roster)) == 8 and set(roster) <= set(latest),
            'AF488_CHECK_ROSTER', 'Закрепите восемь актуальных CHECK AF488.')
    checks = [latest[key] for key in roster]
    require(all(r['role'] == 'CHECK' and r['reference_ready'] and r['target'] == TARGET
                and r['environment'] == environment for r in checks), 'AF488_CHECK_ROSTER',
            'Каждый CHECK требует AF488, совместимые W и полную объёмную GT.')
    require(len({r['native_identity'] for r in checks}) == 8
            and not {r['native_identity'] for r in checks} & set(model['history']['source_identities']),
            'CHECK_TRAINING_FORBIDDEN', 'CHECK повторяется или пересекается с историей выбора модели.')
    counts = Counter(E.canonical(base, r['project_id']) for r in checks)
    require(sorted(counts.values()) == [4, 4]
            and all(not base['projects'][p]['archived'] for p in counts)
            and len({base['projects'][p]['biological_unit_id'] for p in counts}) == 2,
            'AF488_CHECK_ROSTER', 'Нужно четыре CHECK на каждом из двух активных животных.')
    if baseline is not None or environment=='REAL':
        from .learning_af488_check import checked_baseline
        require(baseline and checked_baseline(experiment,assembly,baseline,sorted(counts))==limits,
                'AF488_TRAIN_LIMITS','Реальный допуск требует закреплённых пределов из четырёх TRAIN.')
    for source in checks:
        require_volume_reference(source)
    validate_authority(assembly)
    freshness(experiment, assembly)
    require(set(counts) <= set(assembly['allowed_project_ids']) and TARGET in assembly['profiles'],
            'AF488_ASSEMBLY_SCOPE', 'Сборка AF488 должна покрывать оба проекта.')
    calibration = [r for r in assembly['calibration_sources'] if r['target'] == TARGET]
    require(not {r['native_identity'] for r in checks} & {r['native_identity'] for r in calibration}
            and all(latest.get(r['id'], {}).get('role') == 'TRAIN' for r in calibration)
            and (environment != 'REAL' or len({r['native_identity'] for r in calibration}) == 2),
            'CHECK_TRAINING_FORBIDDEN', 'Сборка использует только закреплённые TRAIN.')
    from .xy_protocol import PROFILE
    require(model['profile']==PROFILE,'AF488_INFERENCE_PROFILE',
            'Профиль модели должен совпадать с настройками XY-исполнителя.')
    check_geometry = freeze_geometry(experiment,base,checks)
    prep = preparation(experiment, sorted(counts), af488=True)
    guard = P10.active(experiment, base, state, environment)
    require(guard is not None, 'COMMON_P10_UNAVAILABLE', 'В эксперименте нужен закреплённый общий P10.')
    # Only the numerical profile and its authority define the operator. Project
    # membership belongs to each application, not to its permanent identity.
    fixed_assembly = deepcopy(assembly)
    fixed_assembly.pop('allowed_project_ids')
    fixed_assembly['profiles'] = {TARGET:fixed_assembly['profiles'][TARGET]}
    fixed_assembly['calibration_sources'] = [r for r in fixed_assembly['calibration_sources'] if r['target'] == TARGET]
    operator = sealed(dict(schema=OPERATOR, experiment_id=base['experiment_id'],
        environment=environment, target=TARGET, model_id=model_id, weights=row['weights']['sha256'],
        card=row['card']['sha256'], inference=model['profile'], preparation_policy=prep['policy'],
        assembly=fixed_assembly, p10_reference=guard['id'],
        **({'window_method':prep['window_method']} if environment=='REAL' else {})))
    return read_candidate(sealed(dict(schema=CANDIDATE, operator=operator, check_sources=checks,
        check_geometry=check_geometry, check_projects=sorted(counts), limits=dict(limits),
        baseline=baseline, protocol=protocol.strip())))


def read_candidate(value):
    from .learning_assembly import validate_authority
    from .remote_contracts import sha256
    from .xy_protocol import RECIPES
    value = verify_sealed(value, CANDIDATE)
    operator = verify_sealed(value['operator'], OPERATOR)
    sources = value['check_sources']
    projects = value['check_projects']
    geometry = value['check_geometry']
    source_ids = [r['id'] for r in sources]
    count = 4 if value.get('audit_only') is True else 8
    for key in ('weights','card','p10_reference'):
        sha256(operator[key])
    for source_id in source_ids:
        sha256(source_id)
    require(operator['target']==TARGET and operator['environment'] in ('REAL','SYNTHETIC')
            and any(operator['inference']==recipe['profile'] for recipe in RECIPES.values())
            and set(operator['assembly']['profiles'])=={TARGET},
            'AF488_INFERENCE_PROFILE','Неизвестная редакция закреплённого профиля AF488 XY.')
    validate_authority(dict(operator['assembly'],allowed_project_ids=projects))
    require(operator['assembly']['experiment_id']==operator['experiment_id']
            and operator['assembly']['profiles'][TARGET]['environment_kind']==operator['environment']
            and len(source_ids)==len(set(source_ids))==len({r['native_identity'] for r in sources})==count
            and set(source_ids)==set(geometry) and sorted(Counter(g['project_id'] for g in geometry.values()).values())==[4]*(count//4)
            and set(projects)=={g['project_id'] for g in geometry.values()}
            and all(r['target']==TARGET and r['role']=='CHECK' and r['reference_ready'] is True
                    and r['environment']==operator['environment'] and r['provenance'].get('volume_IDs_confirmed') is True
                    for r in sources),
            'AF488_CHECK_ROSTER','Закреплённый состав CHECK не соответствует оператору.')
    validate_limits(value['limits'])
    baseline=value.get('baseline')
    if baseline is not None or operator['environment']=='REAL':
        from .learning_af488_check import BASELINE
        require(baseline and verify_sealed(baseline,BASELINE)['limits']==value['limits']
                and train_limits(baseline['rows'])==value['limits'],
                'AF488_TRAIN_LIMITS','Сохранённый отчёт TRAIN не определяет заявленные допуски.')
    return value


def project_audit(experiment, project_id):
    """Evaluate the existing operator on a later project's independent CHECK."""
    from .learning_application_models import resolve
    from .learning_data import require_volume_reference
    base=E.read(experiment)
    project=base['projects'][project_id]
    release=active(base,project['environment'])
    require(release,'AF488_WAIT_RELEASE','Нет действующего общего AF488.')
    original=release[1]['candidate']
    conditions=parts(experiment,base,release[1],[project_id])
    operator=original['operator']
    checks=sorted((r for r in E.latest_sources(base) if r['target']==TARGET and r['role']=='CHECK'
                   and E.canonical(base,r['project_id'])==project_id),key=lambda r:r['id'])
    require(len(checks)==4,'WAIT_GT','Для проверки проекта нужны четыре актуальных CHECK AF488.')
    for source in checks:require_volume_reference(source)
    read_history=resolve(experiment,operator['model_id'])['history']
    calibration={r['native_identity'] for r in conditions['assembly']['calibration_sources']}
    require(read_history['history_known'] and not {r['native_identity'] for r in checks}
            & (set(read_history['source_identities'])|calibration),'CHECK_TRAINING_FORBIDDEN',
            'CHECK пересекается с историей обучения или подбора сборки.')
    return read_candidate(sealed(dict(schema=CANDIDATE,operator=operator,check_sources=checks,
        check_geometry=freeze_geometry(experiment,base,checks),check_projects=[project_id],
        limits=original['limits'],protocol=original['protocol'],baseline=original.get('baseline'),audit_only=True)))


def check_report(candidate, rows):
    """Calculate the frozen gate from addressed per-stack results."""
    candidate = read_candidate(candidate)
    operator = candidate['operator']
    limits = validate_limits(candidate['limits'])
    sources = {r['id']:r for r in candidate['check_sources']}
    received = {r['source_id']:r for r in rows}
    require(len(received) == len(rows) and set(received) <= set(sources),
            'AF488_CHECK_REPORT', 'Повторный или чужой CHECK.')
    failures = []
    usable = []
    for key, source in sorted(sources.items()):
        result = received.get(key)
        if result is None:
            failures.append(dict(source_id=key, reason='WAIT_CHECK_RESULT'))
            continue
        require(result['candidate_id'] == candidate['id'] and result['operator_id'] == operator['id']
                and result['project_id'] == source['project_id'] and result['data_sha256'] == source['data']['sha256']
                and result['canonical_project_id'] == candidate['check_geometry'][key]['project_id'],
                'AF488_CHECK_REPORT', 'Результат CHECK относится к другому комплекту или входу.')
        v = result['V_um3']
        valid = type(v) in (int,float) and isfinite(v) and v > 0 and all(
            type(result[k]) is int and result[k] >= 0 for k in ('N_pred','N_GT','splits','merges'))
        if not valid:
            failures.append(dict(source_id=key, reason='CHECK_P10_UNAVAILABLE'))
            continue
        for metric in ('ap50','ap75'):
            score = result[metric]
            if score is None and result['both_empty'] is True:
                continue
            if type(score) not in (int,float) or not isfinite(score) or not limits['min_'+metric] <= score <= 1:
                failures.append(dict(source_id=key, reason='CHECK_'+metric.upper()))
        for metric in ('splits','merges'):
            if result[metric] > limits['max_'+metric]:
                failures.append(dict(source_id=key, reason='CHECK_'+metric.upper()))
        usable.append(result)
    groups = {}
    for project in candidate['check_projects']:
        group = [r for r in usable if r['canonical_project_id'] == project]
        expected = 4
        if len(group) != expected:
            failures.append(dict(project_id=project, reason='WAIT_CHECK_PROJECT_ROWS'))
            continue
        volume = fsum(r['V_um3'] for r in group)
        errors = [r['N_pred']-r['N_GT'] for r in group]
        bias = 1e9*sum(errors)/volume
        mean_abs = 1e9*sum(map(abs, errors))/volume
        quality = {}
        for key in ('ap50','ap75'):
            numeric = [r[key] for r in group if type(r[key]) in (int,float) and isfinite(r[key])]
            quality[key] = dict(mean=fsum(numeric)/len(numeric) if numeric else None, numeric_fields=len(numeric))
        groups[project] = dict(bias=bias, mean_abs_error=mean_abs, fields=expected, V_um3=volume, quality=quality)
        if not any(r['volume_metrics']['metrics']['AP50']['TP']>0 for r in group):
            failures.append(dict(project_id=project, reason='CHECK_NO_INFORMATIVE_GT'))
        if abs(bias) > limits['max_abs_bias'] or mean_abs > limits['max_mean_abs_error']:
            failures.append(dict(project_id=project, reason='CHECK_P10_ERROR'))
    biases = [g['bias'] for g in groups.values()]
    between = abs(biases[1]-biases[0]) if len(biases) == 2 else None
    if between is not None and between > limits['max_between_project_bias']:
        failures.append(dict(reason='CHECK_BETWEEN_PROJECT_BIAS'))
    quality = {}
    for key in ('ap50','ap75'):
        numeric = [g['quality'][key]['mean'] for g in groups.values() if g['quality'][key]['mean'] is not None]
        quality[key]=fsum(numeric)/len(numeric) if len(numeric)==len(candidate['check_projects']) else None
    return sealed(dict(schema=REPORT, candidate_id=candidate['id'], operator_id=operator['id'],
                       rows=[received[k] for k in sorted(received)], groups=groups,
                       between_project_bias=between, equal_n_quality=quality, expected=len(sources), checked=len(usable),
                       failures=failures, passed=not failures and len(usable) == len(sources),
                       scientific_qualification=False))


def publish(experiment, folder, *, title='Общий AF488'):
    from .learning_af488_check import read_result, work_plan
    candidate = work_plan(folder)['candidate']
    require(candidate.get('audit_only') is not True,'AF488_CHECK_HOLD',
            'Проверка одного проекта относится к существующему выпуску.')
    operator = candidate['operator']
    base = E.read(experiment)
    validate_candidate_inputs(experiment,base,candidate)
    report = read_result(folder, verify_metrics=True, experiment=experiment)
    require(report['passed'], 'AF488_CHECK_HOLD',
            'Для общего применения нужен полный допустимый CHECK обоих проектов.')
    row = dict(schema=RELEASE, title=title, experiment_id=base['experiment_id'],
               models={TARGET:operator['model_id']}, weights={TARGET:operator['weights']},
               candidate=candidate, CHECK=report, CHECK_selection=False, scientific_qualification=False)
    key = digest(row)

    def register(value):
        value['common_sets'][key] = row
        value.setdefault('active_af488', {})[operator['environment']] = key

    E.update(experiment, register, expected_revision=base['revision'])
    return key


def verify_model(base, operator):
    row = base['models'].get(operator['model_id'])
    require(row and base['experiment_id'] == operator['experiment_id'] and row['target'] == TARGET
            and row['route'] == 'XY' and row['data_environment'] == operator['environment']
            and row['weights']['sha256'] == operator['weights'] and row['card']['sha256'] == operator['card']
            and row['profile_sha256'] == digest(operator['inference']),
            'AF488_MODEL_CHANGED', 'Каталожная модель не соответствует закреплённому AF488.')


def require_current_executor(operator):
    from .xy_protocol import PROFILE
    require(operator['inference']==PROFILE,'AF488_EXECUTOR_CHANGED',
            'Этот выпуск открывается для просмотра. Для вычисления используйте совместимую сборку или закрепите новый выпуск AF488.')
    if operator['environment']=='REAL':
        method=operator.get('window_method')
        require(isinstance(method,str) and method.startswith('P03/'),'AF488_WINDOW_POLICY_CHANGED',
                'У архивной задачи нет закреплённой редакции P03. Подготовьте вычисление с актуальной привязкой.')


def require_preparation(operator, prepared):
    require(prepared['policy']==operator['preparation_policy'],'COMMON_PREPARATION_MISMATCH',
            'Подготовка проекта отличается от закреплённого рецепта AF488.')
    if operator['environment']=='REAL':
        require(operator.get('window_method') and prepared['window_method']==operator['window_method'],
                'AF488_WINDOW_POLICY_CHANGED','Для вычисления требуется выпуск AF488 с совпадающей закреплённой редакцией P03.')


def validate_candidate_inputs(experiment, base, candidate):
    from .learning_common import preparation
    from .learning_assembly import freshness
    from .learning_af488_check import checked_baseline
    operator = candidate['operator']
    require_current_executor(operator)
    verify_model(base, operator)
    latest = {s['id']:s for s in E.latest_sources(base)}
    sources = candidate['check_sources']
    history = E.exposures(base,operator['model_id'])
    exposed = set(history['source_identities']) | {r['native_identity'] for r in operator['assembly']['calibration_sources']}
    require(history['history_known'] and all(latest.get(s['id'])==s for s in sources)
            and not exposed & {s['native_identity'] for s in sources},
            'AF488_CHECK_STALE','Текущие CHECK или история модели отличаются от закреплённого задания.')
    projects=candidate['check_projects']
    guard=P10.active(experiment,base,C.read_registry(experiment,base),operator['environment'])
    require(guard and guard['id']==operator['p10_reference'],'COMMON_P10_UNAVAILABLE','CHECK требует закреплённый P10 выпуска.')
    require(freeze_geometry(experiment,base,sources)==candidate['check_geometry'],
            'AF488_CHECK_STALE','Нативная геометрия CHECK изменилась.')
    prepared=preparation(experiment,projects,af488=True)
    require_preparation(operator,prepared)
    assembly=dict(operator['assembly'],allowed_project_ids=projects)
    freshness(experiment,assembly)
    if not candidate.get('audit_only') and candidate.get('baseline'):
        checked_baseline(experiment,assembly,candidate['baseline'],projects,prepared=prepared)
    return guard


def read_release(row):
    require(row['schema'] == RELEASE and row['CHECK_selection'] is False,
            'AF488_RELEASE', 'Нужен выпуск общего AF488.')
    candidate = read_candidate(row['candidate'])
    require(candidate.get('audit_only') is not True,'AF488_RELEASE','Нужна квалификация двух проектов.')
    report = check_report(candidate, row['CHECK']['rows'])
    operator = candidate['operator']
    require(report == row['CHECK'] and report['passed'] and row['experiment_id'] == operator['experiment_id']
            and row['models'] == {TARGET:operator['model_id']} and row['weights'] == {TARGET:operator['weights']},
            'AF488_RELEASE', 'Выпуск не содержит полного принятого CHECK.')
    return operator


def active(base, environment):
    key = base.get('active_af488', {}).get(environment)
    if key is not None:
        row = base['common_sets'].get(key)
        require(row and digest(row) == key, 'AF488_RELEASE', 'Отсутствует закреплённый выпуск AF488.')
        operator = read_release(row)
        require(operator['environment'] == environment, 'AF488_RELEASE', 'Выпуск из другой среды.')
        verify_model(base, operator)
        return key, row


def parts(experiment, base, row, project_ids):
    """Verify admission for the current projects, including ones added later."""
    from .learning_common import preparation
    from .learning_assembly import freshness
    operator = read_release(row)
    require_current_executor(operator)
    verify_model(base, operator)
    require(project_ids and all(p in base['projects'] and not base['projects'][p]['archived']
                and base['projects'][p]['environment'] == operator['environment'] for p in project_ids),
            'AF488_PROJECT_SCOPE', 'Выберите совместимые проекты этого эксперимента.')
    guard = P10.active(experiment, base, C.read_registry(experiment, base), operator['environment'])
    require(guard and guard['id'] == operator['p10_reference'], 'COMMON_P10_UNAVAILABLE',
            'Для выпуска AF488 нужен исходный общий P10.')
    prep = preparation(experiment, project_ids, af488=True)
    require_preparation(operator,prep)
    assembly = dict(deepcopy(operator['assembly']), allowed_project_ids=sorted(project_ids))
    freshness(experiment, assembly)
    return dict(preparation=prep, assembly=assembly, guard=guard, operator_id=operator['id'])


def verify_application(plan):
    operator = read_release(plan['common_receipt'])
    parts = plan['common_parts']
    assembly = dict(operator['assembly'], allowed_project_ids=sorted(plan['project_ids']))
    require(plan['experiment_id'] == operator['experiment_id'] and plan['targets'] == [TARGET]
            and plan['route'] == 'XY' and not plan['xy_only']
            and parts['operator_id'] == operator['id']
            and parts['preparation']['policy'] == operator['preparation_policy']
            and parts['preparation'].get('window_method') == operator.get('window_method')
            and parts['assembly'] == plan['assembly'] == assembly
            and parts['guard']['id'] == operator['p10_reference']
            and plan['models'][TARGET]['profile'] == operator['inference'],
            'AF488_APPLICATION_CHANGED', 'План работы отличается от закреплённого выпуска AF488.')
