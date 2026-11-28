"""Separate source evidence for training, TRAIN selection and field application."""
from collections import defaultdict, Counter
from pathlib import Path
from pathlib import PurePosixPath

from .analysis_contracts import TARGETS, file_hash, identity, inside, read, require, sealed, verify_sealed
from .analysis_input_passport import is_sha, _project_binding
from .core import RouteError, check_cancel
from . import experiment_comparison as E
from .experiment_cluster_sources import Dataset
from .learning_epoch_history import audit as audit_epochs

SCHEMA='compass.experiment-method-provenance/1'
FOLDER='method-provenance'
SLOT='method_provenance'
M01=Path(__file__).parent/'spec/revisions/2026-11-22-summary/server-model-readback.json'
M01_ID='1b8e5a9f5ea9f4f357fa82d5d7042a532bfbad0fe2b23fda6817ad20201add54'


def descriptor(path):
    p=Path(path)
    require(p.is_file() and not p.is_symlink() and p.stat().st_size<=32*1024**2,
            'METHOD_ARCHIVE','Нужен доступный файл журнала.')
    return dict(file=p.name,bytes=p.stat().st_size,sha256=file_hash(p))


def metadata(path):
    ref=descriptor(path)
    value=read(path)
    require(descriptor(path)==ref,'METHOD_ARCHIVE_CHANGED','Файл журнала изменился во время чтения.')
    return value,ref


def training_trace(card,report,plan=None):
    """Render real validation points. Historical LR/loss remain gaps."""
    require(report.get('model')==card and report.get('plan_sha256')==card.get('plan_sha256')
            and report.get('state')=='FINAL_MODEL_READY' and type(card.get('epochs')) is int and card['epochs']>0,
            'METHOD_REPORT','Журнал указывает другой план, веса или эпоху.')
    events=[]
    baseline=[]
    candidates=[]
    checked=False
    if card['schema']=='compass.xy-model/1':
        require(report['selection']==card.get('selection')
                and card['epochs']==report['selection']['selected_epochs']
                and card['CHECK_used'] is False and report['selection']['CHECK_used'] is False,
                'METHOD_REPORT','История XY training и выбор эпохи не совпали.')
        from .xy_protocol import Controller, ADAPTIVE, FIXED, recipe_for
        recipe_for(card['recipe_sha256'])
        if plan is not None:
            require(identity(plan)==card['plan_sha256'] and plan['target']==card['target']
                    and plan['sources']==card['source_TRAIN'] and card['training_input_sha256']==plan['input_sha256'],
                    'METHOD_REPORT','Изменились два исходных TRAIN.')
        if card['mode']==ADAPTIVE and report.get('controller'):
            c=Controller.restore(report['controller'])
            require(c.selection()==card['selection'] and c.sources==card['source_TRAIN'],
                    'METHOD_TRAIN_SELECTION','Не воспроизводится выбор эпохи на двух TRAIN folds.')
            baseline=[dict(source=s,AP50=v['AP50'],AP75=v['AP75']) for s,v in c.baseline.items()]
            for event in c.events:
                for fold,value in event['folds'].items():
                    events.append(dict(candidate=0,epoch=event['epoch'],fold=fold,source=value['validation_source'],
                          AP50=value['AP50'],AP75=value['AP75'],score=event['score'],admitted=event['admissible']))
            checked=True
        elif card['mode']==FIXED:
            checked=card['epochs']==100 and report['selection']['state']=='FIXED_DOSE'
        candidates.append(dict(candidate=0,selected_epochs=card['epochs'],selection=card['selection']))
    elif plan:
        from .learning_models import selection_evidence
        require(card.get('CHECK_used_for_selection') is False and identity(plan)==card['plan_sha256']
                and selection_evidence(plan,card['target'],report['candidate_evidence'])==report['selection']
                and card['epochs']==report['selection']['selected_epochs'],
                'METHOD_TRAIN_SELECTION','Не воспроизводится выбор по внутренним TRAIN.')
        for i,result in sorted(report['candidate_evidence'].items(),key=lambda p:int(p[0])):
            candidates.append(dict(candidate=int(i),selection=result['selection'],
                                   selected_epochs=result['selection'].get('selected_epochs')))
            for source,value in (result.get('baseline_individual') or {}).items():
                baseline.append(dict(candidate=int(i),source=source,AP50=value.get('AP50'),AP75=value.get('AP75')))
            for event in (result.get('controller') or {}).get('events',[]):
                for fold in plan['folds'][card['target']]:
                    for source in fold['validation']:
                        v=event['individual'][source]
                        events.append(dict(candidate=int(i),epoch=event['epoch'],fold=fold['id'],source=source,
                              AP50=v.get('AP50'),AP75=v.get('AP75'),score=event['score'],
                              admitted=event['admissible']))
        checked=True
    epochs=audit_epochs(report.get('epoch_history',[]))
    gaps=[]
    if not epochs:
        gaps.append('EPOCH_LOSS_LR_UNAVAILABLE')
    if not checked:
        gaps.append('TRAIN_SELECTION_JOURNAL_INCOMPLETE')
    if not report.get('recorded_at_utc'):
        gaps.append('TRAINING_DATE_UNKNOWN')
    initial=(card.get('initialization_sha256') or
             (card.get('base_sha256') if card.get('fresh_final_from_base') is True else None))
    base=card.get('base_root_sha256',card.get('base_sha256'))
    if not is_sha(base):
        gaps.append('BASE_SHA_UNKNOWN')
        base=None
    if not is_sha(initial):
        initial=None
        gaps.append('INITIAL_WEIGHTS_SHA_UNKNOWN')
    return dict(model_sha256=card['sha256'],target=card['target'],epochs=card['epochs'],base_sha256=base,
                initial_sha256=initial,parent_model_id=card.get('parent_model_id'),TRAIN=card.get('source_TRAIN'),
                inference_sha256=card.get('inference_profile_sha256',card.get('profile_sha256')),
                recipe_sha256=card.get('recipe_sha256'),selected_candidate=card.get('selected_candidate',0),
                validation=events,baseline=baseline,candidates=candidates,optimizer_epochs=epochs,
                last_reported_lr=card.get('final_learning_rate'),
                selection=report['selection'],selection_state='REPRODUCED_TRAIN_ONLY' if checked else 'DECLARED',
                reported_at=report.get('recorded_at_utc'),
                stop_reason=report['selection'].get('stop_reason'),gaps=gaps)


def _remote_model(dataset):
    if not M01.is_file():
        return None
    payload=verify_sealed(read(M01),'compass.dataset-input-server-verification/1')
    entry=payload['model_history']
    if (payload['id']==M01_ID and entry['numeric_id']==dataset.pin['numeric_id']
            and entry['project_id']==dataset.pin['source_project_id']
            and payload['readback']['manifest_and_commit_sha256']==dict(commit=dataset.pin['commit_sha256'],
                                                                       snapshot=dataset.pin['manifest_sha256'])):
        return payload
    return None


def archive_training(collection_path,dataset,cancel):
    from .learning_model_evidence import models_from_path
    from . import xy_models
    f,col,resolve,_=models_from_path(collection_path)
    require(col['schema']=='compass.xy-model-collection/1' and col['project_id']==dataset.pin['source_project_id']
            and col['environment_kind']==dataset.snapshot['environment'],'METHOD_PROJECT','Коллекция другого проекта или среды.')
    proof=_remote_model(dataset)
    histories={}
    for target,entry in col['models'].items():
        check_cancel(cancel)
        prefix=PurePosixPath(entry['manifest_file']).parent
        missing=[]
        def evidence(logical):
            try:
                file=resolve(logical)
            except Exception as error:
                if getattr(error,'code',None)!='CATALOG_MODEL_FILE_MISSING':
                    raise
                file=None
            if file is None or not file.is_file():
                missing.append('MISSING_'+PurePosixPath(logical).name.upper().replace('.','_'))
                return None
            return file
        cardfile=evidence(entry['manifest_file'])
        journals={name:evidence((prefix/name).as_posix())
                  for name in ('training-report.json','plan.json','selection.json')}
        if cardfile is None:
            histories[target,entry['checkpoint_sha256']]=dict(target=target,model_sha256=entry['checkpoint_sha256'],
                    gaps=missing)
            continue
        card,cr=metadata(cardfile)
        require(cr['sha256']==entry['manifest_sha256'] and card['target']==target
                and card['sha256']==entry['checkpoint_sha256'] and card['epochs']==entry['epochs'],
                'METHOD_ARCHIVE_CHANGED','Вес или карточка расходятся с коллекцией.')
        readbacks={name:metadata(file) for name,file in journals.items() if file}
        pins=[cr,*[r for _,r in readbacks.values()]]
        require(card['file']=='last_model.pt' and PurePosixPath(entry['checkpoint_file'])==prefix/card['file'],
                'METHOD_ARCHIVE','Неверный адрес финального веса.')
        weights=evidence(entry['checkpoint_file'])
        matched=proof['model_history']['fields'].get(target) if proof else None
        if weights:
            require(not weights.is_symlink() and file_hash(weights)==card['sha256'],
                    'METHOD_ARCHIVE_CHANGED','Изменены сохранённые байты веса.')
            weight_state='VERIFIED_LOCAL_BYTES'
        elif (matched and matched['weight']['sha256']==card['sha256'] and matched['chosen_epochs']==card['epochs']
              and sorted(matched['journals'],key=lambda v:v['file'])==sorted(pins,key=lambda v:v['file'])
              and proof['model_history']['model_collection']==descriptor(f)):
            weight_state='VERIFIED_ON_SERVER_IN_M01'
            missing.remove('MISSING_LAST_MODEL_PT')
        else:
            weight_state='WEIGHTS_NOT_AVAILABLE_FOR_BYTE_CHECK'
        rp=readbacks.get('training-report.json',(None,None))[0]
        plan=readbacks.get('plan.json',(None,None))[0]
        sel=readbacks.get('selection.json',(None,None))[0]
        require((sel is None or sel==card['selection']) and (plan is None or identity(plan)==card['plan_sha256']),
                'METHOD_REPORT','План и выбор должны привязывать тот же журнал.')
        if rp is not None:
            value=training_trace(card,rp,plan)
        else:
            value=dict(model_sha256=card['sha256'],target=target,epochs=card['epochs'],
                       gaps=['TRAIN_SELECTION_JOURNAL_INCOMPLETE'])
        path=cardfile.parent
        if weights and len(readbacks)==3 and weights.parent==path and all(p.parent==path for p in journals.values()):
            require(xy_models.accept(path,target=target,mode=col['mode'],
                                     input_sha256=col['training_input_sha256'],environment=col['environment_kind'])==card,
                    'METHOD_REPORT','Нужен точный финальный вес.')
        value['gaps']=sorted(set(value['gaps']+missing))
        attested=weight_state=='VERIFIED_ON_SERVER_IN_M01'
        value.update(weight_state=weight_state,files=pins,run_id=col['run_id'],
                     M01_receipt=proof['id'] if attested else None,
                     archive_readback_date=proof['date'] if attested else None)
        histories[(target,card['sha256'])]=value
    return histories


def candidate_observations(case,sources,guards,calibration):
    """The archive stores successful scores densely, with errors addressed by TRAIN index."""
    errors={r['source']:r['reason'] for r in case['errors']}
    require(set(errors)<=set(range(len(sources))) and len(errors)==len(case['errors'])
            and len(case['scores'])+len(errors)==len(sources),
            'METHOD_SELECTION_ROSTER','Таблица кандидата потеряла один из TRAIN.')
    values=iter(case['scores'])
    observations=[]
    for i,(source,g) in enumerate(zip(sources,guards,strict=True)):
        threshold=dict(AP75_min=g['AP75']-calibration['AP75_max_regression_to_G0'],
                       **{k+'_max':g[k]*calibration['topology_count_max_multiplier_to_G0']
                          +calibration['topology_count_max_additive_to_G0'] for k in ('split','merge','count')})
        s=None if i in errors else next(values)
        ok=None if s is None else s['AP75']>=threshold['AP75_min'] and all(
            s[k]<=threshold[k+'_max'] for k in ('split','merge','count'))
        observations.append(dict(source=source,scores=s,limits=threshold,passes=ok,error=errors.get(i)))
    return observations


def archive_selection(path,dataset):
    from .xy_volume_selection import read_report, read_set, decision
    path=Path(path)
    value=read_set(path)
    require(value['environment_kind']==dataset.snapshot['environment'],
            'METHOD_ARCHIVE','Сшивка из другой среды.')
    results={}
    for t,selected in value['selected'].items():
        filename=inside(path.parent,selected['selection_file'])
        data=read_report(filename)
        require(file_hash(filename)==selected['selection_sha256'],'METHOD_ARCHIVE_CHANGED',
                'Отчёт выбора изменился после проверки комплекта.')
        actual=data['methods'][selected['method']]['profile']
        cases=[]
        verdict=decision(data['methods'])
        from .xy_volume_profiles import RECIPE
        limits=RECIPE['calibration']
        for method in verdict['priority']:
            row=data['methods'][method]
            for i,case in enumerate(row['results']):
                params=row['candidate_plan']['parameters'][i]
                observations=candidate_observations(case,data['binding']['sources'],row['guards'],limits)
                cases.append(dict(method=method,candidate=i,candidate_sha256=identity(params),
                    candidate_plan_sha256=identity(row['candidate_plan']),runtime=row['candidate_plan']['binding']['runtime'],
                    parameters=params,observations=observations,admitted=case['admitted'],
                    mean_AP50=case['mean_AP50'],errors=case['errors'],winner=method==selected['method'] and row['chosen']==i))
        results[t]=dict(calibration_project=value['project_id'],TRAIN=data['binding']['sources'],
                 TRAIN_inputs=data['binding']['inputs'],TRAIN_GT=data['binding']['GT'],
                 selected_profile_sha256=identity(actual),selected_profile_file_sha256=selected['profile_sha256'],
                 selected_method=selected['method'],report_sha256=selected['selection_sha256'],
                 selection_parameters=actual['parameters'],decision=verdict,candidates=cases,
                 frozen_set_sha256=file_hash(path),CHECK_used=False)
    return results


def historical_counts(dataset,cancel):
    counts=Counter()
    for row in dataset.rows('CLUSTER_ASSIGNMENTS',cancel):
        if row['mode']=='MORPHOLOGY':
            counts[row['target']]+=1
    return {t:dict(N=counts[t],state='SAVED_LOCAL_ASSIGNMENTS' if counts[t] else 'NO_SAVED_ASSIGNMENTS')
            for t in TARGETS}


def check_addresses(plan_path,dataset,cancel):
    """A declared GT digest and an accessible verified GT artifact are two facts."""
    if not plan_path:
        return {}
    from .xy_volume_check import reference_identity
    path=Path(plan_path)
    v,pin=metadata(path)
    _,commit=metadata(path.parent/'plan-commit.json')
    require(read(path.parent/'plan-commit.json')==dict(sha256=pin['sha256'])
            and v['project_id']==dataset.pin['source_project_id'] and v.get('scope')=='CHECK',
            'METHOD_CHECK_PLAN','План CHECK другого проекта или редакции.')
    answer=defaultdict(dict)
    for row in v['units']:
        check_cancel(cancel)
        ref=row.get('GT')
        digest1=row.get('GT_sha256')
        if isinstance(ref,dict):
            digest1=digest1 or ref.get('sha256')
        reference_ok=False
        location=ref.get('file') if isinstance(ref,dict) else ref
        if isinstance(location,str) and location and is_sha(digest1):
            p=inside(path.parent,location)
            if p.is_file():
                from .xy_volume_check import reference
                gt=read(p)
                require(gt['project_id']==v['project_id'] and gt['scene_id']==row['scene_id']
                        and gt['target']==row['target'] and gt['role']=='CHECK',
                        'METHOD_CHECK_PLAN','Манифест GT относится к другому стеку.')
                if file_hash(p)==digest1 or reference_identity(gt)==digest1:
                    reference(p,gt)
                    reference_ok=True
        value=dict(scene_id=row['scene_id'],gt_sha256=digest1 if is_sha(digest1) else None,
                   gt_state='VERIFIED_GT_BYTES' if reference_ok else 'GT_DIGEST_DECLARED_ONLY' if is_sha(digest1)
                   else 'GT_DIGEST_UNKNOWN')
        old=answer[row['target']].get(row['scene_id'])
        require(not old or old==value,'METHOD_CHECK_PLAN','Несогласованные варианты CHECK GT.')
        answer[row['target']][row['scene_id']]=value
    return {k:dict(plan=pin,commit=commit,fields=list(r.values()),CHECK_used_for_selection=False) for k,r in answer.items()}


def inspect(root,dataset_path,*,collection=None,selection=None,check_plan=None,cancel=None):
    dataset=Dataset(dataset_path)
    proof,_=_project_binding(dataset.snapshot,dataset.pin['manifest_sha256'],dataset.pin['commit_sha256'],root)
    manager=E.M.read(root);state=E.read_registry(root,manager)
    pid=proof['canonical_project_id']
    member=manager['projects'].get(pid)
    require(proof['state']=='REGISTERED' and member and member['biological_unit_id']==proof['biological_unit_id'],
            'METHOD_PROJECT','Снимок ещё не привязан к каноническому животному.')
    archive=archive_training(collection,dataset,cancel) if collection else {}
    choices=archive_selection(selection,dataset) if selection else {}
    checks=check_addresses(check_plan,dataset,cancel)
    local_clusters=historical_counts(dataset,cancel)
    units=dataset.units(cancel=cancel)
    channels={}
    for t in TARGETS:
        fields=[]
        used=set()
        found=choices.get(t)
        for (_,target),u in sorted(units.items()):
            if target!=t:
                continue
            check_cancel(cancel)
            used.add(u.get('model_sha256'))
            agree=bool(found and (u.get('method'),u.get('profile_sha256'))==
                       (found['selected_method'],found['selected_profile_sha256']))
            cols=('scene_id','unit_key','generation_id','profile_sha256','method','model_sha256','inference_profile_sha256',
                  'prepared_input_sha256','preparation_sha256','channel_release_id','common_operator_id','mode','role','route')
            fields.append(dict({k:u.get(k) for k in cols},native=(u.get('native') or {}).get('file'),
                    labels_sha256=(u.get('labels') or {}).get('sha256'),selection_matches_application=agree,
                    source='COMMITTED_MODEL_PROVENANCE'))
        history=[]
        for sha in sorted(used,key=str):
            info=archive.get((t,sha))
            if info:
                history.append(info)
            else:
                rows=[m for m in manager['models'].values() if m['target']==t and m['weights']['sha256']==sha]
                if len(rows)==1 and (trace:=catalog_trace(root,manager,rows[0])):
                    history.append(trace)
                else:
                    history.append(dict(target=t,model_sha256=sha,gaps=['WAIT_TRAINING_JOURNAL_FOR_APPLIED_WEIGHT']))
        channels[t]=dict(fields=fields,training=history,Z_selection=found,
                         Z_basis=('CALIBRATED_HERE' if found and E.M.canonical(manager,found['calibration_project'])==pid else
                                  'TRANSFERRED' if found else 'Z_SELECTION_UNKNOWN'),
                         selection_matches_all_fields=bool(fields and found and all(v['selection_matches_application'] for v in fields)),
                         historical_clusters=local_clusters[t],CHECK=checks.get(t))
    return sealed(dict(schema=SCHEMA,experiment_id=manager['experiment_id'],project_id=pid,
                biological_unit_id=member['biological_unit_id'],environment=member['environment'],
                source=dataset.pin,channels=channels,scientific_qualification=False))


def catalog_trace(root,manager,model):
    """New model reports can be traced by their registered weights or archived evidence."""
    from .learning_catalog_contracts import read_evidence
    card=read(E.M.checked(root,model['card']))
    if card['sha256']!=model['weights']['sha256'] or card['target']!=model['target']:
        return None
    run=manager['runs'].get(model['run_id'])
    report=None
    plan=None
    files=[]
    if run:
        directory=Path(run['path'])
        path=directory/'targets'/model['target']/'training-report.json'
        source=directory/'plan.json'
        if path.is_file() and source.is_file() and card['schema']!='compass.xy-model/1':
            from .learning_models import accept
            plan,pin=metadata(source)
            matched=accept(path.parent,plan)
            if matched==card:
                report,ref=metadata(path)
                files.extend([ref,pin])
    if report is None:
        evidence=read_evidence(root,model)
        for row in (evidence or {}).get('files',[]):
            if row['bytes']>16*1024**2:
                continue
            p=E.M.checked(root,row)
            try:
                data=read(p)
            except RouteError:
                continue
            if not isinstance(data,dict):
                continue
            if data.get('model')==card:
                report=data;files.append(row)
            if identity(data)==card.get('plan_sha256'):
                plan=data;files.append(row)
    if report is None:
        return None
    value=training_trace(card,report,plan)
    E.M.checked(root,model['weights'])
    return dict(value,files=files,run_id=model['run_id'],weight_state='VERIFIED_CATALOG_BYTES',
                model_id=model['id'])


def publish(root,value,expected):
    verify_sealed(value,SCHEMA)
    def action(manager,state):
        require(value['experiment_id']==manager['experiment_id']
                and value['project_id'] in manager['projects']
                and manager['projects'][value['project_id']]['biological_unit_id']==value['biological_unit_id'],
                'METHOD_PROJECT','Карточка другого животного.')
        refs=state.setdefault(SLOT,{})
        if value['id'] not in refs:
            refs[value['id']]=dict(E.store(root,FOLDER,value),project_id=value['project_id'],
                                   order=max((r['order'] for r in refs.values()),default=0)+1)
    return E.update(root,expected,action)


def validate_registry(root,state,*,parent=None,full=False):
    rows=state.get(SLOT,{})
    old=(parent or {}).get(SLOT,{})
    require(all(rows.get(i)==r for i,r in old.items()),'METHOD_HISTORY','Сохранённая история неизменяема.')
    for i,r in rows.items():
        require(i==r['id'] and r['file']==FOLDER+'/'+i+'.json','METHOD_HISTORY','Неверный адрес истории.')
        if full and i not in old:
            value=E.load(root,r,SCHEMA)
            require(value['project_id']==r['project_id'] and value['experiment_id']==state['experiment_id']
                    and set(value['channels'])==set(TARGETS),'METHOD_HISTORY','Подмена привязки поканальной истории.')
