"""Declared full-dataset questions, local input inventory and portable provenance."""
from collections import defaultdict
from itertools import combinations
from pathlib import Path
import sqlite3

from . import experiment_comparison as C, experiment_measurement_registry as R
from .analysis_contracts import RouteError, identity, require, sealed, verify_sealed
from .analysis_input_passport import is_sha
from .core import TARGETS
from .remote_contracts import RemoteError

SCHEMA = 'compass.full-dataset-comparison/1'
INVENTORY = 'compass.full-dataset-preview/1'
NEEDS = 'compass.full-dataset-pending-inputs/1'
INPUT_ERRORS = (RouteError, RemoteError, OSError, sqlite3.Error, KeyError, ValueError)
VARIANTS = (
    ('TWO_ANIMALS','Два животных'),
    ('RELATIVE_EFFECT','Относительное различие'),
    ('MULTIPLE_ANIMALS','Несколько животных'),
    ('FACTOR_BY_TIME','Группа и срок'),
    ('LINEAR_CONTRAST','Контраст ячеек'),
    ('WEIGHTED_MEAN','Взвешенное среднее'),
    ('MATCHED_PAIRS','Парное сравнение'),
    ('SENSITIVITY','Чувствительность к QC, ID и глубине'),
    ('OPERATOR','Сопоставимость операторов'),
    ('COVERAGE','Охват и страты'),
    ('TRANSFER','Перенос сегментации'),
    ('PARENT_CHILD','Родитель и дополнительный TRAIN'),
    ('POOLED_TRAIN','Объединённый TRAIN'),
    ('METHOD_SELECTION','Выбор сшивки и обучения'),
    ('REPLICATION','Надёжность и biological n'),
    ('SETS','Закреплённые наборы TRAIN/CHECK'),
    ('MODEL_HISTORY','Происхождение версий модели'),
)


def selection(value, query, targets):
    require(isinstance(value,dict) and set(value)<={'projects','metrics','model_report_id','af488_check'},
            'FULL_SCOPE','Неизвестные параметры полного датасета.')
    projects=value.get('projects')
    metrics=value.get('metrics',list(R.METRICS))
    report=value.get('model_report_id')
    require(isinstance(projects,list) and projects and all(isinstance(p,str) for p in projects)
            and len(set(projects))==len(projects)
            and isinstance(metrics,list) and all(isinstance(m,str) for m in metrics)
            and metrics and len(set(metrics))==len(metrics) and set(metrics)<=set(R.METRICS)
            and set(query['target'].split('/'))<=set(targets)
            and (report is None or is_sha(report)),
            'FULL_SCOPE','Выберите животных, меры и все зависимые каналы основного показателя.')
    selected=dict(projects=sorted(projects),metrics=[m for m in R.METRICS if m in metrics or m==query['metric']],
                  model_report_id=report)
    if 'af488_check' in value:
        require(TARGETS[0] in targets,'FULL_AF488_CHECK','Для архива допуска выберите AF488.')
        history=value['af488_check']
        require(isinstance(history,dict) and set(history)=={'candidate','report'},
                'FULL_AF488_CHECK','Нужны закреплённый кандидат и его отчёт CHECK.')
        selected['af488_check']=history
    return selected


def endpoints(question):
    from .experiment_question_panels import FAMILIES

    full=question['full']
    available=[t for t in TARGETS if t in question['targets']]
    for metric in full['metrics']:
        if metric in R.PAIR:
            for a,b in combinations(available,2):
                if metric.endswith('_RESIDUAL') and (a,b) not in tuple(zip(TARGETS,TARGETS[1:])):
                    continue
                yield 'RESIDUAL',metric,a+'/'+b,dict(domain=question['pair_domain'],count_rule=question['pair_count'])
            continue
        family={
            'GEOMETRY':'COUNT_SUPPORT','SIGNAL':'FLUORESCENCE','Z':'Z','P16':'P16',
            'MORPHOLOGY':'MORPHOLOGY','CLUSTERS':'CLUSTERS','SPATIAL':'SPATIAL',
        }[R.endpoint(metric)['family']]
        if metric.startswith(('RAW_','NET_')):
            family='FLUORESCENCE'
        if metric=='OBJECT_RAW_MEDIAN':
            family='OBJECT_RAW'
        assert family in FAMILIES
        for target in available:
            extra={}
            if metric in ('MORPH_MEDIAN','OBJECT_RAW_MEDIAN'):
                extra['feature']=question['feature']
            if metric.startswith('SPATIAL_'):
                extra['radius_um']=question['radius_um']
            if metric=='CLUSTER_SHARE':
                for mode in question['cluster_modes']:
                    yield family,metric,target,dict(component=question['component'],cluster_mode=mode)
            else:
                yield family,metric,target,extra


def channels_for(question):
    return {t for _,metric,target,_ in endpoints(question)
            if R.endpoint(metric)['requires_common_model'] for t in target.split('/')}


def _project_panel_rows(binding,presentation):
    from .analysis_dataset_panels import PANELS

    rows=[]
    for p in PANELS:
        n=(binding or {}).get('evidence_tables',{}).get(p.table)
        rows.append(dict(panel=p.id,title=p.title,unit=p.unit,table=p.table,rows=n,x=p.x,y=list(p.ys),
            state='EXACT_TABLE_AVAILABLE' if n else 'WAIT_PROJECT_EVIDENCE',
            reason=None if n else 'EMPTY_SOURCE_TABLE' if n==0 else 'MISSING_SOURCE_TABLE',
            source=(binding or {}).get('sources',{}).get('dataset'),
            publication=presentation))
    return rows


def _publication(ref):
    """Keep original publication pins. Presentation is independent of numerical identity."""
    items=(ref or {}).get('presentations',())
    if not items:
        return None
    published=items[-1]
    from .experiment_analysis_binding import numeric_refs
    return numeric_refs({'publication':published})['publication']


def _field_rows(ev, binding, targets, channels, qcs, *, operator, project):
    provenance=ev.provenance()
    supports=defaultdict(list)
    from .experiment_analysis_binding import rows as bound_rows

    for item in bound_rows(ev.path,binding,'SUPPORTS'):
        if item.get('depth')!='OBSERVED_CORE' or item.get('filter')!='ALL_IDS':
            continue
        supports[item['scene_id'],item['target']].append(item)
    rows=[]
    for sid,scene in sorted(binding['scenes'].items()):
        for target in targets:
            unit=provenance.get((sid,target)) or {}
            domains=supports[sid,target]
            requested={r['domain']:r for r in domains}
            base=requested.get('CORE') or {}
            kept_scene=scene['included']
            release,check,reason=channels.get(target,(None,None,None))
            check_code=(check or {}).get('state')
            why=reason or (check_code if check_code!='LOCAL_CHECK_PASSED' else None)
            if release and target in channels and not why:
                why=operator.unit_reason(project,target,release,unit)
            state=base.get('state') or ('NO_NUMERIC_SUPPORT' if unit else 'WAIT_PROJECT_RESULT')
            native=(unit.get('native') or {}).get('file') or {}
            rows.append(dict(scene_id=sid,target=target,state=state,
                reason=base.get('reason') or (None if base else state),
                acquisition=unit.get('grid'),release_id=unit.get('channel_release_id'),
                weights_sha256=unit.get('model_sha256'),assembly_sha256=unit.get('profile_sha256'),
                generation=unit.get('generation_id') or binding['generation'],
                frame=base.get('domain_id'),core_um3=base.get('V'),raw_um3=base.get('V_RAW'),
                native_sha256=native.get('sha256'),
                raw_reason=base.get('raw_reason'),raw_families=scene['families'].get(target,[]),
                confirmed_qc=qcs,in_qc=kept_scene,qc_reason=scene['decision'],
                common_check=check_code,operator_reason=why))
    return rows


def _needs(root,base,state,member,fields,targets,channels,boundary, *, releases):
    """Derive only missing cells from the existing D05 roster. Readiness never sends them."""
    from .experiment_onboarding import project_plan

    required=set(targets)&set(channels)
    if not required:
        return []
    current={(r['scene_id'],r['target']):r for r in fields}
    gaps=[r for r in current.values() if r['target'] in required and (
        r['operator_reason'] or not r['release_id'])]
    boundary()
    plan=project_plan(root,base,state,member)
    data={(r['scene_id'],r['target']):r for r in plan['roster'] if r['target'] in required}
    # A historical roster remains visible when the live catalogue cannot be opened.
    addresses={key for key in data if key not in current}|{(r['scene_id'],r['target']) for r in gaps}
    demand=[dict(project_id=member['project_id'],scene_id=r['scene_id'],target=r['target'],
                 stage='ANALYSIS',reason=r['reason'],execution='REMEASURE_FROM_EXISTING_MASKS',
                 bytes_hint=None,auto_submit=False)
            for r in fields if r['target'] in required and r['reason'] and r['release_id'] and not r['operator_reason']]
    for sid,target in sorted(addresses,key=lambda k:(k[0] or '',k[1])):
        boundary()
        r=data.get((sid,target)) or {}
        old=current.get((sid,target)) or {}
        # An absent/failed independent CHECK precedes all full inference.
        check=r.get('check') if r.get('release_id') else old.get('common_check')
        receipt=r.get('check_receipt')
        conflicting=target in releases and r.get('release_id') not in (None,releases[target])
        eligible=bool(not conflicting and r.get('unit_key') and r.get('prediction_key')
                      and check=='LOCAL_CHECK_PASSED' and is_sha(receipt))
        reason=('WAIT_SELECTED_CHANNEL_RELEASE_NOT_ACTIVE' if conflicting else None if eligible else
                r.get('reason') or ('WAIT_CHECK_EVIDENCE' if check=='LOCAL_CHECK_PASSED' else check)
                or old.get('operator_reason') or 'WAIT_CHANNEL_INPUT')
        input_=r.get('input') or {}
        source=base['sources'].get(input_.get('source_id'),{})
        byte_size=(source.get('data') or {}).get('bytes')
        demand.append(dict(project_id=member['project_id'],target=target,scene_id=sid,
            release_id=releases.get(target) or r.get('release_id'),source_sha256=input_.get('source_sha256'),
            prediction_key=None if conflicting else r.get('prediction_key'),unit_key=None if conflicting else r.get('unit_key'),
            check=None if conflicting else check,check_receipt=None if conflicting else receipt,reason=reason,
            stage='M10d' if eligible else 'M10c' if r.get('release_id') and not conflicting else None,
            execution='LOCAL_APPLICATION_AVAILABLE' if eligible else 'WAIT_INPUTS',bytes_hint=byte_size or None,
            bytes_kind='REGISTERED_INPUT_FILE_ONLY' if byte_size else 'UNKNOWN_UNTIL_D05_PREFLIGHT',
            auto_submit=False))
    return demand


def catalogue(root,base,state,question,pinned,session,boundary):
    from . import experiment_p10 as P10
    people=C.members(base,state)
    targets=question['targets']
    required=channels_for(question)
    guard=P10.active(root,base,state,question['environment'])
    projects=[]
    demand=[]
    for pid in sorted(pinned):
        boundary()
        m=people[pid]
        ref=next((r for r in state['bindings'].get(pid,()) if r['id']==pinned[pid]),None)
        binding=None
        fields=[]
        hold=None
        try:
            if not ref:
                raise RouteError('WAIT_ANALYSIS','Для этого животного нужна подтверждённая сводка Analysis.')
            ev=session.evidence_for(root,pid,ref)
            binding=ev.binding
            check={t:session.operators._check(pid,t) for t in required}
            fields=_field_rows(ev,binding,targets,check,bool(binding['owner_acceptance']),
                               operator=session.operators,project=pid)
        except INPUT_ERRORS as error:
            hold=getattr(error,'code','WAIT_PROJECT_ANALYSIS_INPUT')
            if hold in ('D08_CANCELLED','CANCELLED'):
                raise
        try:
            demand.extend(_needs(root,base,state,base['projects'][pid],fields,targets,required,boundary,
                                 releases=question['evidence']['releases']))
        except INPUT_ERRORS as error:
            reason=getattr(error,'code','WAIT_PROJECT_ONBOARDING')
            if reason in ('D08_CANCELLED','CANCELLED'):
                raise
            demand.append(dict(project_id=pid,scene_id=None,target=None,reason=reason,
                               stage=None,execution='LOCAL_INPUT_REQUIRED',bytes_hint=None,auto_submit=False))
        for f in fields:
            boundary()
            if (f['raw_um3'] is None or f['raw_reason']) and any(
                    m.startswith(('RAW_','NET_','OBJECT_RAW')) for m in question['full']['metrics']):
                demand.append(dict(project_id=pid,scene_id=f['scene_id'],target=f['target'],stage='M10b',
                    source_sha256=f['native_sha256'],reason=f['raw_reason'] or 'WAIT_BOUND_NATIVE_RAW',
                    execution='VERIFY_LOCAL_SOURCE_BEFORE_REMOTE_EXTRACTION',bytes_hint=None,auto_submit=False))
        present=_publication(ref)
        projects.append(dict(project_id=pid,label=m['label'],biological_unit_id=m['biological_unit_id'],
            factors=m['values'],binding_id=(binding or {}).get('id'),requested_binding=pinned[pid],
            generation=(binding or {}).get('generation'),cohort_id=(binding or {}).get('cohort_id'),
            common_guard_id=(guard or {}).get('id'),guard_id=((binding or {}).get('summary',{}).get('guard_profile') or {}).get('id'),
            qc_confirmed=(binding or {}).get('owner_acceptance'),reason=hold,
            expected_fields=len(binding['scenes']) if binding else None,fields=fields,
            sources=(binding or {}).get('sources',{}),publication=present,
            panels=_project_panel_rows(binding,present)))
    return projects,demand


def historical_check(experiment_id,question,pinned):
    """Reproduce the archived technical gate independently of current release eligibility."""
    from . import learning_af488 as AF, learning_af488_check as Check

    source=question['full'].get('af488_check')
    if source is None:
        return None
    candidate=AF.read_candidate(source['candidate'])
    operator=candidate['operator']
    require(operator['experiment_id']==experiment_id and operator['environment']==question['environment']
            and set(candidate['check_projects'])<=set(pinned),
            'FULL_AF488_CHECK','Архив допуска относится к другому эксперименту, составу или среде.')
    report=verify_sealed(source['report'],AF.REPORT)
    rows=[verify_sealed(row,Check.UNIT) for row in report['rows']]
    require(AF.check_report(candidate,rows)==report,'FULL_AF488_CHECK',
            'Отчёт CHECK не воспроизводится из закреплённого кандидата и показателей стеков.')
    reason_list=sorted({f['reason'] for f in report['failures']})
    sources={r['id']:r for r in candidate['check_sources']}
    return dict(operator_id=operator['id'],candidate_id=candidate['id'],report_id=report['id'],
        state='HISTORICAL_PASS' if report['passed'] else 'HISTORICAL_HOLD',
        reasons=reason_list,checked=report['checked'],expected=report['expected'],
        weights_sha256=operator['weights'],check_used_for_selection=False,
        rows=[dict(scene_id=sources[r['source_id']]['scene_id'],project_id=r['canonical_project_id'],
            target=AF.TARGET,**{k:r[k] for k in ('ap50','ap75','N_GT','N_pred','V_um3','data_sha256','labels_sha256')})
            for r in rows])


def inspect(root, value, *, boundary=lambda:None):
    from .experiment_question import Session, question_inputs
    from .experiment_question_evidence import Operators

    root=Path(root).resolve()
    base,state,question,pinned=question_inputs(root,value)
    require('full' in question,'FULL_SCOPE','Нужен вопрос по полным данным.')
    session=Session(Operators(root,base,question),full=True)
    try:
        projects,demand=catalogue(root,base,state,question,pinned,session,boundary)
        history=historical_check(base['experiment_id'],question,pinned)
        now=C.inspection_context(root)
        require(C.revisions(*now)==C.revisions(base,state),'D08_STALE','Состав изменился во время предпросмотра.')
    finally:
        session.close()
    return sealed(dict(schema=INVENTORY,experiment_id=base['experiment_id'],question_id=question['id'],
        revisions=list(C.revisions(base,state)),projects=projects,pending=demand,
        fields=[k for k in ('cohort','filter','depth','domain','count_rule')],
        query=question['query'],chosen_metrics=question['full']['metrics'],targets=question['targets'],historical_check=history,
        deferred='M10b–d; REQUIRED_SEPARATE_COMMAND'))


def model_reports(root,environment,boundary):
    from . import experiment_transfer as T, experiment_transfer_results as Results

    items={}
    for planfile in T.jobs(root):
        boundary()
        job=planfile.parent
        try:
            plan=T.read_plan(job)
            if plan['selection']['environment']!=environment or not (job/'HEAD.json').is_file():
                continue
            val=Results.read_snapshot(job)
            items[val['id']]=(plan['selection']['title']+' · '+val['id'][:12],val['id'])
        except INPUT_ERRORS:
            continue
    return list(items.values())


def _model_result(root,base,question,pinned,boundary):
    from . import experiment_transfer as T, experiment_transfer_results as Results

    report_id=question['full']['model_report_id']
    if report_id is None:
        return None
    result=None
    for planfile in T.jobs(root):
        boundary()
        job=planfile.parent
        if not (job/'snapshots'/(report_id+'.json')).is_file():
            continue
        value=Results.read_snapshot(job,report_id)
        require(value['plan']['experiment_id']==base['experiment_id']
                and value['plan']['selection']['environment']==question['environment'],
                'FULL_MODEL_EVIDENCE','Проверка моделей принадлежит другому эксперименту или среде.')
        require(result is None,'FULL_MODEL_EVIDENCE','Адрес отчёта продублирован.')
        rows=[r for r in value['rows'] if r['project_id'] in pinned and r['target'] in question['targets']]
        require(rows,'FULL_MODEL_EVIDENCE','В сохранённой матрице нет выбранных животных и каналов.')
        result=dict(report_id=value['id'],plan=value['plan'],rows=rows,statistics=Results.summarize(value['plan'],rows),
                    purpose='TECHNICAL_CHECK_ONLY')
    require(result,'FULL_MODEL_EVIDENCE','Нет сохранённой матрицы выбранной редакции.')
    return result


def variants(cases, model, subjects):
    by_n=any(c['source']['observations'] for c in cases.values())
    ready_n=any(c['result']['estimate'] is not None for c in cases.values())
    factor=any(f['kind'] in ('continuous','ordered_categorical')
               for c in cases.values() for f in c['source']['plan']['factor_definitions'])
    operations={c['source']['plan']['operation'] for c in cases.values()}
    model_rows=bool(model and any(r['cell'] for r in model['rows']))
    transfer=model['statistics']['comparisons'] if model else []
    models=model['plan']['models'] if model else {}
    for key,label in VARIANTS:
        state,reason='AVAILABLE',None
        if key in ('TRANSFER','PARENT_CHILD','POOLED_TRAIN','MODEL_HISTORY','SETS','METHOD_SELECTION'):
            available={
                'TRANSFER':model_rows, 'PARENT_CHILD':any(r['direct_parent'] for r in transfer),
                'POOLED_TRAIN':any(len(m['biological_units'])>1 for m in models.values()),
                'MODEL_HISTORY':bool(models), 'SETS':bool(model and model['plan']['slots']),
                'METHOD_SELECTION':model_rows or any(r['state']=='EXACT_TABLE_AVAILABLE'
                    and r['table'] in ('MODEL_FACTORIAL','CHECK_SCORES','CHECK_BASE_FT')
                    for p in subjects for r in p['panels']),
            }[key]
            if not available:
                state,reason='UNAVAILABLE','WAIT_SAVED_TECHNICAL_EVIDENCE'
        elif key=='TWO_ANIMALS':
            if len(subjects)!=2 or not by_n:state,reason='UNAVAILABLE','REQUIRES_TWO_ANIMALS'
        elif key=='RELATIVE_EFFECT':
            if not any(c['result']['fold'] is not None for c in cases.values()):
                state,reason='UNAVAILABLE','WAIT_POSITIVE_COMPATIBLE_REFERENCE'
        elif key=='FACTOR_BY_TIME':
            if not factor:state,reason='UNAVAILABLE','FACTOR_NOT_DECLARED'
        elif key=='MATCHED_PAIRS':
            if not any(c['result']['paired_differences'] for c in cases.values()):
                state,reason='UNAVAILABLE','NO_CONFIRMED_PAIRS'
        elif key=='LINEAR_CONTRAST':
            if not (operations & {'DIFFERENCE','CONTRAST'} and ready_n):
                state,reason='UNAVAILABLE','NO_ADMITTED_CONTRAST'
        elif key=='WEIGHTED_MEAN':
            if 'WEIGHTED_MEAN' not in operations:
                state,reason='UNAVAILABLE','NO_WEIGHTED_MEAN_SELECTED'
        elif key=='MULTIPLE_ANIMALS' and len(subjects)<2:
            state,reason='UNAVAILABLE','WAIT_MEMBERS'
        yield dict(variant=key,title=label,state=state,reason=reason)


def report_projection(root,base,state,question,pinned,session,cases,has_fluoro,*,boundary):
    subjects,demand=catalogue(root,base,state,question,pinned,session,boundary)
    models=_model_result(root,base,question,pinned,boundary)
    return sealed(dict(schema=SCHEMA,experiment_id=base['experiment_id'],question_id=question['id'],
        subjects=subjects,pending=demand,technical_models=models,fluorometry_attached=has_fluoro,
        historical_check=historical_check(base['experiment_id'],question,pinned),
        variants=list(variants(cases,models,subjects)),
        depth='OBSERVED_AND_CONDITIONAL_40_UM',authority='REGISTERED_FULL_FIELDS',
        deferred='M10b–d; REQUIRED_SEPARATE_COMMAND',server_dispatch=0))


def validate_projection(snapshot,cases=None):
    question=snapshot['plan']['question']
    d=verify_sealed(snapshot['full_dataset'],SCHEMA)
    people={p['project_id']:p for p in d['subjects']}
    pinned=snapshot['plan']['bindings']
    require(question.get('full') and selection(question['full'],question['query'],question['targets'])==question['full']
            and d['experiment_id']==snapshot['plan']['experiment_id'] and d['question_id']==question['id']
            and set(people)==set(pinned) and len(people)==len(d['subjects'])
            and d['server_dispatch']==0 and d['fluorometry_attached']==('fluorometry' in snapshot)
            and all(p['requested_binding']==pinned[k] and p['binding_id'] in (None,pinned[k])
                    and p['biological_unit_id']==snapshot['plan']['inputs'][k]['biological_unit_id']
                    for k,p in people.items())
            and all(r['project_id'] in people and not r['auto_submit'] for r in d['pending']),
            'FULL_PROJECTION','Опись полного сравнения относится к другой редакции.')
    for pid, person in people.items():
        proof=snapshot['plan']['source_proofs'].get(pid)
        require(not proof or all(person[k]==proof[k] for k in ('generation','cohort_id','sources')),
                'FULL_PROJECTION','Сводка проекта и точная опора не совпадают.')
        fields={(r['scene_id'],r['target']) for r in person['fields']}
        require(len(fields)==len(person['fields']) and all(t in question['targets'] for _,t in fields)
                and (not fields or len(fields)==person['expected_fields']*len(question['targets'])),
                'FULL_PROJECTION','Потеряны ожидаемые поля или поканальные позиции.')
    model=d['technical_models']
    if model:
        from .experiment_transfer_results import summarize

        require(model['report_id']==question['full']['model_report_id'] and model['plan']['experiment_id']==d['experiment_id']
                and model['purpose']=='TECHNICAL_CHECK_ONLY'
                and all(r['project_id'] in people and r['target'] in question['targets'] for r in model['rows'])
                and summarize(model['plan'],model['rows'])==model['statistics'],
                'FULL_MODEL_EVIDENCE','Привязка технических результатов изменилась.')
    if cases is not None:
        require(d['variants']==list(variants(cases,model,d['subjects'])),
                'FULL_PROJECTION','Обзор вариантов расходится с точными числами.')
    require(d.get('historical_check')==historical_check(d['experiment_id'],question,pinned),
            'FULL_AF488_CHECK','Показатели допуска AF488 расходятся с техническим архивом.')
    return d


def pending_manifest(preview):
    value=verify_sealed(preview,INVENTORY)
    return sealed(dict(schema=NEEDS,experiment_id=value['experiment_id'],
        question_id=value['question_id'],preview_id=value['id'],revisions=value['revisions'],
        pending=value['pending'],server_dispatch=0))


def d05_slots(document):
    """Address-only handoff. The independent local CHECK is rechecked by D05."""
    value=verify_sealed(document,NEEDS)
    require(value['server_dispatch']==0 and all(r['auto_submit'] is False for r in value['pending']),
            'FULL_PENDING_SCOPE','Опись используется только после отдельной команды запуска.')
    rows=[r for r in value['pending'] if r['stage']=='M10d']
    require(all(r['scene_id'] and r['target'] in TARGETS and r['check']=='LOCAL_CHECK_PASSED'
                and r['reason'] is None and all(is_sha(r[k]) for k in ('release_id','prediction_key','unit_key'))
                for r in rows),'FULL_PENDING_SCOPE','Нет подтверждённого допуска нужной поканальной единицы.')
    slots=frozenset((r['project_id'],r['scene_id'],r['target'],r['prediction_key'],r['unit_key']) for r in rows)
    require(len(slots)==len(rows),'FULL_PENDING_SCOPE','Повторяются адреса полей.')
    return slots


def local_application_preview(root,request,preview_id,*,boundary=lambda:None):
    """Turn the current full comparison's confirmed missing slots into an isolated local scope."""
    from . import experiment_local_application as Local

    current=inspect(root,request,boundary=boundary)
    require(current['id']==preview_id,'FULL_PREVIEW_STALE','Изменились входы. Снова проверьте состав полного сравнения.')
    manifest=pending_manifest(current)
    slots=d05_slots(manifest)
    require(slots,'FULL_PENDING_SCOPE','В описи пока нет полей с действующим допуском CHECK.')
    receipts={r['unit_key']:r['check_receipt'] for r in manifest['pending'] if r['stage']=='M10d'}
    value=Local.preview(root,sorted({s[0] for s in slots}),addressed=slots,boundary=boundary)
    require(all(receipts[r['unit_key']]==r['check_receipt'] for r in value['report']['rows']),
            'FULL_PREVIEW_STALE','Допуск CHECK изменился при подготовке запуска. Снова проверьте входы.')
    return value


def reconcile_d05(root,document,*,start):
    """Use the durable D05 queue only when an explicit execution caller supplies a transport."""
    from . import experiment_onboarding as Onboarding

    base,_=C.inspection_context(root)
    slots=d05_slots(document)
    require(base['experiment_id']==document['experiment_id'] and slots,
            'FULL_PENDING_SCOPE','Нужны допустимые адреса этого эксперимента.')
    return Onboarding.tick(root,start=start,analysis=False,checks=False,addressed=slots)
