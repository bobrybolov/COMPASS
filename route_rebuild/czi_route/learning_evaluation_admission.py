"""Connect a chosen L05 arm to existing prospective endpoint qualification.

No CHECK-derived thresholds or automatic winner selection are introduced.
A descriptive report can exist without admission; a qualified set is a
separate immutable object, rechecked against current references at application.
"""
from pathlib import Path
from . import experiment_manager as E, learning_assembly as A
from .analysis_contracts import verify_sealed
from .core import TARGETS, file_hash
from .remote_contracts import digest, read_json, relative, require
from . import learning_evaluation as V, learning_evaluation_report as R

SCHEMA='compass.experiment-common-model-set/3'


def _release_match(release,model,authority,projects,target):
    row=model['row']
    if not (release['model_id']==row['id'] and release['target']==target and release['weights']==row['weights']
            and release['card']==row['card'] and release['inference']==model['profile']):return False
    if row['route']=='ORTHOGONAL':return release['assembly'] is None and authority is None
    fixed=release['assembly']
    if not fixed or not authority or fixed['schema']!=authority['schema']:return False
    try:
        if authority['schema']==A.COMMON_SCHEMA:
            return A.restrict(fixed,projects,[target])==A.restrict(authority,projects,[target])
        # Legacy calibration is usable only with exactly the same profile
        # and source revisions. It cannot stand for observed CONTEXT.
        return (fixed['profiles'][target]==authority['profiles'][target]
                and fixed['calibration_sources']==[r for r in authority['calibration_sources'] if r['target']==target])
    except V.ERRORS:return False


def status(experiment,models,projects,assembly,*,guard_id=None,required_sources=None):
    """Resolve only exact, currently valid M06/FULL P10 channel receipts."""
    from .learning_application_models import resolve
    from .learning_channel_catalog import index, _admit, _local_check
    from .learning_channel_domain import project_input
    from . import learning_channel_validation as CV,experiment_comparison as C,experiment_p10 as P10
    value=E.read(experiment);state=C.read_registry(experiment,value)
    out={}
    for t,mid in models.items():
        resolved=resolve(experiment,mid);model=resolved['row']
        guard=P10.active(experiment,value,state,model['data_environment'])
        rows={}
        for pid in projects:
            rows[pid]=dict(state='WAIT_ADMISSION',reason='WAIT_PROSPECTIVE_CHANNEL_CHECK',release_id=None,receipt_id=None)
        if not guard or guard_id and guard['id']!=guard_id:
            for row in rows.values():row['reason']='WAIT_COMMON_P10'
            out[t]=rows;continue
        matches=[r for r in index(value)['releases'].values() if _release_match(r,resolved,assembly,projects,t)]
        # Choose no arbitrary release on AP or date. An ambiguous qualifying
        # release is an explicit hold rather than a hidden fallback.
        for pid in projects:
            admitted=[];failures=[]
            for release in matches:
                try:
                    data=project_input(experiment,value,pid,t)
                    _admit(experiment,value,release,data)
                    current=_local_check(experiment,value,release,data)
                    if current['state']!='LOCAL_CHECK_PASSED' or not current.get('receipt_id'):
                        failures.append(current['state']);continue
                    ref=state.get(CV.SLOT,{}).get(current['receipt_id'])
                    require(ref,'WAIT_ADMISSION','Не найдена независимая квитанция в реестре.')
                    receipt=CV.load_receipt(experiment,ref)
                    check=receipt['report'];ids=receipt['check_source_ids'][pid]
                    if required_sources is not None:
                        require(sorted(ids)==sorted(required_sources.get(t,{}).get(pid,[])),
                                'WAIT_CURRENT_CHECK','Допуск относится к другим CHECK.')
                    require(not any(V.assisted_reference(experiment,value['sources'][sid]) for sid in ids)
                            and check['history']=='PROSPECTIVE' and check['p10_reference']==guard['id']
                            and CV.admission_state(check,pid)=='LOCAL_CHECK_PASSED'
                            and (len(projects)==1 or (set(projects)<=set(receipt['check_source_ids'])
                                 and check['contrast']['state']=='ENGINEERING_PASS'
                                 and all(CV.admission_state(check,n)=='LOCAL_CHECK_PASSED' for n in projects))),
                            'WAIT_ADMISSION','Нужна действующая перспективная проверка и межпроектный контроль ошибки.')
                    admitted.append(dict(state='ADMITTED',reason=None,release_id=release['id'],receipt_id=receipt['id'],
                        threshold_id=check['threshold']['id'],guard_id=guard['id'],check_source_ids=ids,
                        receipt_ref=ref,qualification='ENGINEERING_ONLY'))
                except V.ERRORS as error:failures.append(getattr(error,'code','WAIT_ADMISSION'))
            if len(admitted)==1:rows[pid]=admitted[0]
            elif len(admitted)>1:rows[pid]['reason']='AMBIGUOUS_ADMISSION_RELEASE'
            elif failures:rows[pid]['reason']=' · '.join(sorted(set(failures)))
        if len(projects)>1 and all(r['state']=='ADMITTED' for r in rows.values()) and len({r['receipt_id'] for r in rows.values()})!=1:
            rows={pid:dict(state='WAIT_ADMISSION',reason='WAIT_COMMON_CONTRAST_RECEIPT') for pid in projects}
        out[t]=rows
    return out


def selected(run,experiment,report,arms,projects):
    # A previous success in an open dialog is not a current input.
    current=R.read(run)
    require(current and current==report,'LEARNING_EVALUATION_CHANGED','Чужая редакция CHECK.')
    return _selected(run,experiment,current,arms,projects)


def _selected(run,experiment,report,arms,projects):
    from .learning_run import plan
    from .learning_workflow import read_check
    p=plan(run);sel=read_check(run);ev=V.validate(p,sel,full=True)
    require(report['selection_sha256']==digest(sel) and report['evaluation']==ev and choices_valid(ev,arms,projects),
            'LEARNING_EVALUATION_ADMISSION','Выберите модели и область действующей оценки.')
    V.freshness(experiment,p,sel,verify=True)
    models={};required={};reasons={}
    value=E.read(experiment)
    for t,variant in arms.items():
        entry=V.arm(sel,t,variant)
        require(entry['model_id'] and entry['state']=='READY','WAIT_ADMISSION','Выберите закреплённую поканальную модель.')
        models[t]=entry['model_id'];required[t]={};reasons[t]={}
        for pid in projects:
            n=value['projects'][pid]['biological_unit_id']
            rows=[r for r in report['rows'] if r['target']==t and r['variant']==variant
                  and r['biological_unit_id']==n and r['level']=='3D']
            required[t][pid]=sorted(r['source_id'] for r in rows if r['source_id'])
            # Empty metrics remain undefined, but the channel qualification
            # has its established explicit empty/informative GT rule.
            enough=(len(rows)>0 and not any(u['biological_unit_id']==n for u in ev['unknown_rosters'])
                    and all(r['state']=='MEASURED' and r.get('independence')=='ELIGIBLE'
                            and r.get('check_look')!='MODEL_ASSISTED'
                            and r['endpoints'].get('P10',{}).get('state')=='READY' for r in rows))
            if not enough:reasons[t][pid]='WAIT_COMPLETE_P10_CHECK'
    guard=ev['guard'];authority=sel.get('assembly')
    if ev['assembly_mode'] in ('XY_ONLY','OWN_Z'):
        # Historical per-project Z remains descriptive, not a common release.
        for t in arms:
            for pid in projects:reasons[t][pid]='WAIT_COMMON_Z'
    states=status(experiment,models,projects,authority,guard_id=guard['id'] if guard else None,required_sources=required)
    for t,group in reasons.items():
        for pid,reason in group.items():states[t][pid]=dict(state='WAIT_ADMISSION',reason=reason)
    return dict(models=models,project_ids=sorted(projects),required_sources=required,states=states,
        state='ADMITTED' if all(x['state']=='ADMITTED' for rows in states.values() for x in rows.values()) else 'WAIT_ADMISSION',
        scientific_qualification=False)


def choices_valid(ev,arms,projects):
    return bool(arms and projects and set(arms)<=set(ev['targets']) and set(projects)<=set(ev['projects'])
                and len(projects)==len(set(projects)) and all(
                    variant in {r['variant'] for r in ev['arms'][t]} for t,variant in arms.items()))


def publish(run,experiment,arms,projects,*,title,expected_report_id=None):
    from .learning_workflow import read_check
    from .learning_common import conditions, capture_json
    report=R.read(run);require(report,'WAIT_ADMISSION','Сначала получите отчёт CHECK.')
    require(expected_report_id is None or expected_report_id==report['id'],
            'LEARNING_EVALUATION_CHANGED','Чужая редакция CHECK.')
    ready=_selected(run,experiment,report,arms,projects)
    require(ready['state']=='ADMITTED','WAIT_ADMISSION','Нет полного действующего поканального допуска.',
            states=ready['states'])
    sel=read_check(run);authority=sel.get('assembly')
    if authority:authority=A.restrict(authority,projects,list(arms))
    # Freeze the report and exact model choices, without moving large arrays.
    common=conditions(experiment,ready['models'],assembly=authority,project_ids=projects,require_all=False)
    evidence=capture_json(experiment,report)
    selection=capture_json(experiment,sel)
    v=E.read(experiment)
    row=dict(schema=SCHEMA,experiment_id=v['experiment_id'],title=title.strip() or 'Common CHECK-qualified set',
             models=ready['models'],weights={t:v['models'][mid]['weights']['sha256'] for t,mid in ready['models'].items()},
             conditions=common,admission=ready,selection_ref=selection,report_ref=evidence,
             chosen_arms=arms,CHECK_selection=False,scientific_qualification=False)
    key=digest(row)
    E.update(experiment,lambda x:x['common_sets'].setdefault(key,row),expected_revision=v['revision'])
    return key


def validate(experiment,value,projects):
    from .learning_common import validate as common_validate
    v=E.read(experiment)
    require(value.get('schema')==SCHEMA and value['experiment_id']==v['experiment_id']
            and value['CHECK_selection'] is False and value['scientific_qualification'] is False
            and set(projects)<=set(value['conditions']['project_ids']) and value['admission']['state']=='ADMITTED',
            'WAIT_ADMISSION','Комплект не имеет допуска для выбранных n.')
    parts=common_validate(experiment,value['conditions'],value['models'])
    selected=read_json(E.checked(experiment,value['selection_ref']))
    report=verify_sealed(read_json(E.checked(experiment,value['report_ref'])),R.SCHEMA)
    require(report['selection_sha256']==digest(selected) and report['evaluation']==selected['evaluation'],
            'LEARNING_EVALUATION_ADMISSION','Чужой отчёт допуска.')
    ev=selected['evaluation'];assembly=parts['assembly'] if ev['route']=='XY' else None
    current=status(experiment,value['models'],projects,assembly,
        guard_id=ev['guard']['id'] if ev['guard'] else None,required_sources=value['admission']['required_sources'])
    for t,rows in current.items():
        for pid,entry in rows.items():
            require(entry['state']=='ADMITTED' and entry==value['admission']['states'][t][pid],
                    'WAIT_ADMISSION','Допуск изменился: нужна новая редакция.',target=t,project_id=pid,state=entry)
    from . import learning_channel_validation as CV,learning_channel_catalog as Catalog
    receipts={};releases={}
    for t,rows in value['admission']['states'].items():
        for pid,entry in rows.items():
            ref=entry['receipt_ref'];receipts[entry['receipt_id']]=CV.load_receipt(experiment,ref)
            releases[entry['release_id']]=Catalog.index(v)['releases'][entry['release_id']]
    parts['qualification_evidence']=dict(selection=selected,report=report,receipts=receipts,releases=releases)
    return parts


def verify_application(p):
    # Offline/server validation of the exact already accepted qualification.
    from .core import canonical
    from .learning_channel_validation import RECEIPT, REPORT, admission_state
    import hashlib
    common=p['common_receipt'];parts=p['common_parts'];proof=parts['qualification_evidence']
    require(common['schema']==SCHEMA and common['admission']['state']=='ADMITTED'
            and set(p['models'])==set(common['models'])
            and set(p['project_ids'])<=set(common['admission']['project_ids'])
            and (p['assembly']==parts['assembly'] if p['route']=='XY' else p['assembly'] is None),
            'WAIT_ADMISSION','Не закреплён допуск текущего применения.')
    hash_json=lambda obj:hashlib.sha256(canonical(obj)+b'\n').hexdigest()
    for key,where in (('selection','selection_ref'),('report','report_ref')):
        require(hash_json(proof[key])==common[where]['sha256'],'WAIT_ADMISSION','Изменены доказательства CHECK.')
    report=verify_sealed(proof['report'],R.SCHEMA);sel=proof['selection']
    require(report['selection_sha256']==digest(sel) and report['evaluation']==sel['evaluation'],
            'WAIT_ADMISSION','Чужая редакция CHECK.')
    from .learning_channel_catalog import RELEASE
    ev=verify_sealed(sel['evaluation'],V.SCHEMA)
    require(ev['experiment_id']==p['experiment_id'] and ev['guard'] and ev['assembly_mode'] in ('COMMON_Z','NATIVE_3D'),
            'WAIT_ADMISSION','Нет общего закреплённого оператора оценки.')
    if p['route']=='XY':
        expected=A.restrict(sel['assembly'],common['conditions']['project_ids'],p['targets'])
        require(p['assembly']==expected,'WAIT_ADMISSION','Другой профиль или область Z.')
    for t in p['targets']:
        variant=common['chosen_arms'][t]
        arm=next(a for a in sel['evaluation']['arms'][t] if a['variant']==variant)
        require(arm['model_id']==p['model_ids'][t] and arm['weights']['sha256']==p['models'][t]['row']['weights']['sha256'],
                'WAIT_ADMISSION','Допуск относится к другой модели.')
        for pid in p['project_ids']:
            entry=common['admission']['states'][t][pid]
            release=verify_sealed(proof['releases'][entry['release_id']],RELEASE)
            model=p['models'][t]
            require(release['id']==entry['release_id'] and _release_match(release,model,sel['assembly'],
                    common['conditions']['project_ids'],t),
                    'WAIT_ADMISSION','Поканальный выпуск относится к другому оператору.')
            receipt=verify_sealed(proof['receipts'][entry['receipt_id']],RECEIPT)
            result=verify_sealed(receipt['report'],REPORT)
            require(entry['state']=='ADMITTED' and hash_json(receipt)==entry['receipt_ref']['sha256']
                    and receipt['release_id']==entry['release_id'] and receipt['target']==t
                    and receipt['check_source_ids'][pid]==entry['check_source_ids']==common['admission']['required_sources'][t][pid]
                    and result['history']=='PROSPECTIVE' and entry['guard_id']==ev['guard']['id']
                    and admission_state(result,pid)=='LOCAL_CHECK_PASSED'
                    and (len(p['project_ids'])==1 or result['contrast']['state']=='ENGINEERING_PASS'
                         and set(p['project_ids'])<=set(receipt['check_source_ids']))
                    and result['threshold']['id']==entry['threshold_id'] and result['p10_reference']==entry['guard_id'],
                    'WAIT_ADMISSION','Изменён закреплённый поканальный допуск.')
    return True
