"""TRAIN-only cross-method selection. CHECK and application weights are not inputs."""
import math,shutil,hashlib
from pathlib import Path
from .core import atomic_json,file_hash,TARGETS,canonical
from .remote_contracts import read_json,require,digest,relative
from . import xy_volume_check as C,xy_volume_profiles as P,xy_volume_runtime as R,xy_volume_input as I

POLICY_PATH=Path(__file__).parent/'spec/revisions/2026-11-05/XY_VOLUME_AUTO_v0_1.json'
POLICY_SHA='fbdc55b49aceee3f032a3cc256c34bc92e0d7057a59dde0f6339bc5f2e0a3cbe'
require(file_hash(POLICY_PATH)==POLICY_SHA,'XV_AUTO_POLICY_CHANGED','Изменён закреплённый TRAIN-only рецепт автовыбора.')
POLICY=read_json(POLICY_PATH);METHODS=tuple(POLICY['methods'])
require(POLICY['calibration_recipe_sha256']==P.RECIPE_SHA,'XV_AUTO_POLICY_CHANGED','Автовыбор требует исходный рецепт калибровки.')

def finite_score(score):
    require(set(score)=={'AP50','AP75','split','merge','count'},'XV_AUTO_SCORE','Неполная TRAIN оценка.')
    require(all(type(v) in (int,float) and math.isfinite(v) for v in score.values()) and all(0<=score[k]<=1 for k in ('AP50','AP75')) and all(score[k]>=0 for k in ('split','merge','count')),'XV_AUTO_SCORE','Нужны конечные TRAIN метрики; unknown не заменяется нулём.')

def candidate_result(index,scores,guards,errors):
    require(len(guards)==2 and len(scores)<=2,'XV_AUTO_SCORE','Оцениваются ровно два TRAIN.')
    for s in [*scores,*guards]:finite_score(s)
    cfg=P.RECIPE['calibration'];admitted=len(scores)==2 and not errors and all(s['AP75']>=g['AP75']-cfg['AP75_max_regression_to_G0'] and all(s[k]<=g[k]*cfg['topology_count_max_multiplier_to_G0']+cfg['topology_count_max_additive_to_G0'] for k in ('split','merge','count')) for s,g in zip(scores,guards))
    return dict(candidate=index,scores=scores,errors=errors,admitted=admitted,mean_AP50=sum(s['AP50'] for s in scores)/2 if len(scores)==2 else None)

def best_candidate(results):
    eligible=[r for r in results if r['admitted']]
    if not eligible:return None
    best=max(r['mean_AP50'] for r in eligible)
    return min(r['candidate'] for r in eligible if r['mean_AP50']>=best-POLICY['tie_tolerance'])

def winner(methods):
    eligible=[m for m in METHODS if methods[m]['chosen'] is not None]
    if not eligible:return None
    best=max(methods[m]['results'][methods[m]['chosen']]['mean_AP50'] for m in eligible)
    return next(m for m in METHODS if m in eligible and methods[m]['results'][methods[m]['chosen']]['mean_AP50']>=best-POLICY['tie_tolerance'])

def decision(methods):
    selected=winner(methods);scores={m:r['results'][r['chosen']]['mean_AP50'] for m,r in methods.items() if r['chosen'] is not None}
    tied=[m for m in METHODS if m in scores and scores[m]>=max(scores.values())-POLICY['tie_tolerance']] if scores else []
    return dict(winner=selected,mean_AP50=scores.get(selected),eligible_method_scores=scores,tied_methods=tied,tie_tolerance=POLICY['tie_tolerance'],priority=list(METHODS),reason='NO_ADMISSIBLE_METHOD' if not selected else 'FIXED_METHOD_PRIORITY' if len(tied)>1 else 'MAX_EQUAL_TRAIN_MEAN_AP50')

def request_binding(inputs,GT):
    sources=[I.read(p,False) for p in inputs]
    require(len(sources)==len(GT)==2 and all(s['role']=='TRAIN' and s['provenance']['mode']=='BASE' for s in sources),'CHECK_CALIBRATION_FORBIDDEN','Автовыбор читает только BASE двух TRAIN.')
    return dict(inputs=[file_hash(p) for p in inputs],GT=[C.reference_identity(read_json(p)) for p in GT],sources=[s['scene_id'] for s in sources],project_id=sources[0]['project_id'],target=sources[0]['target'],environment_kind=sources[0]['environment_kind'])

def compare(inputs,GT,folder,*,python,boundary=lambda:None,progress=lambda **kw:None):
    pairs=sorted(zip(inputs,GT),key=lambda pair:I.read(pair[0],False)['scene_id']);inputs,GT=map(list,zip(*pairs));folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    expected=request_binding(inputs,GT);output=folder/'method-report.json'
    boundary();from .xy_volume_useg import verify_environment
    verify_environment(python)
    if output.exists():
        value=read_report(output,expected=expected);require(all(value['methods'][m]['candidate_plan']['binding']['runtime']==R.runtime(m,python) for m in METHODS),'XV_AUTO_STALE','Изменилась среда сравнения методов.');return value
    boundary();info=C.calibration_inputs(inputs,GT)
    plans={m:C.calibration_plan(info,m,python) for m in METHODS}
    materialized=dict(schema='compass.xy-volume-auto-candidates/1',policy_sha256=POLICY_SHA,binding=expected,methods=plans)
    pointer=folder/'candidate-plan.json'
    if pointer.exists():require(read_json(pointer)==materialized,'XV_AUTO_CHANGED','Изменён полный набор кандидатов/исходных TRAIN/runtime.')
    else:atomic_json(pointer,materialized)
    # All method tables exist before any candidate is evaluated.
    guards=[]
    for i,(p,gt) in enumerate(zip(inputs,GT)):
        boundary();dest=folder/'guard-G0'/str(i);R.assemble(p,P.profile('G0',info['spacing'],environment=expected['environment_kind']),dest,calibrating=True,boundary=boundary)
        guards.append(C._summary(C.evaluate(dest/'unit.json',gt,dest/'evaluation')['metrics']))
    outcomes={}
    for m in METHODS:
        boundary();work=folder/'methods'/m
        def update(**v):progress(**dict(v,target=expected['target'],method=m,selection_phase='COMPARE_TRAIN'))
        profile=None;reason=None
        try:profile=C.calibrate(inputs,GT,m,work,python=python,boundary=boundary,progress=update,prepared=info,guard_folder=folder/'guard-G0')
        except Exception as e:
            if getattr(e,'code',None)!='BLOCKED_ASSEMBLY_PROFILE':raise
            reason=str(e)
            if (work/'scores.json').exists():require(len(read_json(work/'scores.json'))==len(plans[m]['parameters']),'XV_AUTO_INCOMPLETE','Поиск метода не закончен.')
            else:require(not info['distances'] and m!='U0','XV_AUTO_INCOMPLETE','Не завершён поиск кандидатов.')
        scores=read_json(work/'scores.json') if (work/'scores.json').exists() else [candidate_result(j,[],guards,[dict(source=i,reason='NO_CONFIRMED_TRAIN_LINKS') for i in range(2)]) for j in range(len(plans[m]['parameters']))]
        for j,row in enumerate(scores):require(row==candidate_result(j,row['scores'],guards,row['errors']),'XV_AUTO_SCORE','TRAIN ranking не воспроизводится.')
        chosen=best_candidate(scores)
        require((chosen is None)==(profile is None),'XV_AUTO_SELECTION','Профиль и допуск расходятся.')
        outcomes[m]=dict(candidate_plan=plans[m],guards=guards,results=scores,chosen=chosen,profile=profile,reason=reason,state='ELIGIBLE' if profile else 'INELIGIBLE')
        atomic_json(folder/'methods-progress.json',outcomes);progress(stage='SELECT_XY_3D_METHOD',target=expected['target'],method=m,completed=len(outcomes),total=len(METHODS))
    selected=winner(outcomes)
    scales=next((r['profile']['calibration']['candidate_distance_quantiles'] for r in outcomes.values() if r['profile']),None)
    if scales is None and info['distances']:
        import numpy as np
        scales=[float(np.quantile(info['distances'],q,method='linear')) for q in (.9,.95,1.)]
    value=dict(schema='compass.xy-volume-method-selection/1',policy_sha256=POLICY_SHA,binding=expected,spacing_zyx_um=info['spacing'],candidate_distance_quantiles=scales,TRAIN_distributions=info['distributions'],methods=outcomes,winner=selected,state='SELECTED' if selected else 'NO_ADMISSIBLE_METHOD',CHECK_used=False,qualification=POLICY['qualification'],scientific_qualification=False)
    value['decision']=decision(outcomes);atomic_json(output,value);atomic_json(folder/'method-report-commit.json',dict(sha256=file_hash(output)));return read_report(output,expected=expected)

def read_report(path,*,expected=None):
    path=Path(path)
    require(read_json(path.parent/'method-report-commit.json')==dict(sha256=file_hash(path)),'XV_AUTO_REPORT_CHANGED','Изменён отчёт выбора метода.')
    return validate_report(read_json(path),expected=expected)


def validate_report(v,*,expected=None):
    require(v.get('schema')=='compass.xy-volume-method-selection/1' and v['policy_sha256']==POLICY_SHA and v['CHECK_used'] is False and v['qualification']==POLICY['qualification'] and v['scientific_qualification'] is False,'XV_AUTO_REPORT_CHANGED','Изменён отчёт выбора метода.')
    binding=v['binding'];require(set(v['methods'])==set(METHODS) and len(set(binding['sources']))==2 and len(binding['inputs'])==len(binding['GT'])==2,'XV_AUTO_SCOPE','Нужны все три метода и оба TRAIN.')
    if expected is not None:require(binding==expected,'XV_AUTO_RETURN_BINDING','Отчёт относится к другим TRAIN/BASE/GT/каналу.')
    scales=v.get('candidate_distance_quantiles',next((r['profile']['calibration']['candidate_distance_quantiles'] for r in v['methods'].values() if r.get('profile')),None))
    all_guards=None
    for m in METHODS:
        row=v['methods'][m];plan=row['candidate_plan'];b=plan['binding'];require(b['inputs']==binding['inputs'] and b['GT']==binding['GT'] and b['method']==m and 0<len(plan['parameters'])<=12 and len(row['results'])==len(plan['parameters']) and plan['TRAIN_distributions']==v['TRAIN_distributions'],'XV_AUTO_CANDIDATES','Изменён материализованный TRAIN поиск.')
        require(plan['parameters']==P.candidates(m,v['spacing_zyx_um'],scales),'XV_AUTO_CANDIDATES','Неполная таблица кандидатов метода, включая недопустимые варианты.')
        guards=row['guards']
        if all_guards is None:all_guards=guards
        require(guards==all_guards,'XV_AUTO_GUARD','Методы должны иметь один guard G0.')
        for j,r in enumerate(row['results']):require(r==candidate_result(j,r['scores'],guards,r['errors']),'XV_AUTO_SCORE','Подменены TRAIN оценки/guards.')
        chosen=best_candidate(row['results']);require(chosen==row['chosen'] and row['state']==('ELIGIBLE' if chosen is not None else 'INELIGIBLE'),'XV_AUTO_SELECTION','Выбран неверный кандидат метода.')
        profile=row['profile']
        if chosen is None:require(profile is None,'XV_AUTO_SELECTION','Недопустимый метод получил профиль.');continue
        P.validate(profile);c=profile['calibration'];C.validate_selection(c,profile['parameters'],m)
        require(c['candidate_distance_quantiles']==scales,'XV_AUTO_CANDIDATES','Методы используют разные TRAIN physical gates.')
        require(profile['method']==m and profile['environment_kind']==binding['environment_kind'] and c['project_id']==binding['project_id'] and c['target']==binding['target'] and c['sources']==binding['sources'] and c['binding']==b and c['candidate_table']==plan['parameters'] and c['results']==row['results'] and c['guards']==guards and c['chosen']==chosen and c['spacing_zyx_um']==v['spacing_zyx_um'],'XV_AUTO_PROFILE','Профиль другого TRAIN поиска.')
    selected=winner(v['methods']);require(v['winner']==selected and v['state']==('SELECTED' if selected else 'NO_ADMISSIBLE_METHOD') and v.get('decision',decision(v['methods']))==decision(v['methods']),'XV_AUTO_SELECTION','Межметодный выбор не воспроизводится.');return v

def freeze(folder,reports,*,project_id,targets):
    folder=Path(folder);selected={};evidence={};sources=None;environment=None
    require(targets and targets==[t for t in TARGETS if t in targets] and set(reports)==set(targets),'XV_AUTO_SCOPE','Нужны победители всех выбранных каналов.')
    for target in targets:
        path=Path(reports[target]);v=read_report(path);b=v['binding'];m=v['winner'];require(m and b['project_id']==project_id and b['target']==target,'XV_AUTO_NO_WINNER','Нет допустимого победителя для канала.')
        if sources is None:sources=b['sources'];environment=b['environment_kind']
        require(b['sources']==sources and b['environment_kind']==environment,'XV_AUTO_SCOPE','Каналы относятся к разным TRAIN/средам.')
        evidence[target]=(path,v);selected[target]=dict(method=m,selection_file='selections/'+target+'/method-report.json',selection_sha256=file_hash(path),profile_file='profiles/'+target+'.json',profile_sha256=hashlib.sha256(canonical(v['methods'][m]['profile'])+b'\n').hexdigest(),mean_AP50=v['methods'][m]['results'][v['methods'][m]['chosen']]['mean_AP50'])
    value=dict(schema='compass.xy-volume-selected-set/1',state='FROZEN',project_id=project_id,environment_kind=environment,targets=targets,sources=sources,policy_sha256=POLICY_SHA,selected=selected,CHECK_used=False,qualification=POLICY['qualification'],scientific_qualification=False)
    if (folder/'selected-set.json').exists():old=read_set(folder/'selected-set.json');require(old==value,'XV_AUTO_FROZEN_CHANGED','Замороженный комплект не перезаписывается.');return folder/'selected-set.json'
    folder.mkdir(parents=True,exist_ok=True)
    for target,(path,v) in evidence.items():
        row=selected[target];dest=folder/row['selection_file'];dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,dest);shutil.copy2(path.parent/'method-report-commit.json',dest.parent/'method-report-commit.json');atomic_json(folder/row['profile_file'],v['methods'][row['method']]['profile'])
    atomic_json(folder/'selected-set.json',value);atomic_json(folder/'selected-set-commit.json',dict(sha256=file_hash(folder/'selected-set.json')));read_set(folder/'selected-set.json');return folder/'selected-set.json'

def read_set(path):
    path=Path(path);v=read_json(path);require(read_json(path.parent/'selected-set-commit.json')==dict(sha256=file_hash(path)) and v.get('schema')=='compass.xy-volume-selected-set/1' and v['state']=='FROZEN' and v['policy_sha256']==POLICY_SHA and v['CHECK_used'] is False and v['qualification']==POLICY['qualification'] and v['scientific_qualification'] is False,'XV_AUTO_SET_CHANGED','Изменён замороженный комплект сборки.')
    require(v['targets'] and v['targets']==[t for t in TARGETS if t in v['targets']] and set(v['selected'])==set(v['targets']),'XV_AUTO_SCOPE','Комплект должен содержать все выбранные каналы.')
    for target,row in v['selected'].items():
        report=read_report(R.checked(path.parent,row['selection_file'],row['selection_sha256']));b=report['binding'];m=report['winner'];profile=read_json(R.checked(path.parent,row['profile_file'],row['profile_sha256']))
        require(m==row['method'] and m is not None and all(b[k]==v[k] for k in ('project_id','environment_kind','sources')) and b['target']==target and profile==report['methods'][m]['profile'] and row['mean_AP50']==report['methods'][m]['results'][report['methods'][m]['chosen']]['mean_AP50'],'XV_AUTO_SET_CHANGED','Чужой победитель/профиль в комплекте.')
    return v

def profiles(path,*,authority_bundle=None,python=None,current=False):
    path=Path(path);v=read_set(path);out={}
    if current:
        from .xy_volume_useg import verify_environment
        verify_environment(python)
    for target,row in v['selected'].items():
        p=read_json(path.parent/relative(row['profile_file']))
        if current:
            C.profile_current(p,authority_bundle);report=read_report(path.parent/row['selection_file'])
            require(all(report['methods'][m]['candidate_plan']['binding']['runtime']==R.runtime(m,python) for m in METHODS),'XV_AUTO_STALE','Изменилось вычислительное окружение сравнения методов.')
        out[(target,row['method'])]=p
    return out

def typed_accept(root,receipt):
    from .remote_receive import safe_path
    root=Path(root);selections=[]
    for row in receipt['units']:
        if not row['received']:continue
        names=[a for a in row['requested'] if Path(a['export_path']).name=='method-report.json'];require(len(names)==1,'XV_AUTO_RETURN_BINDING','Нет однозначного отчёта выбора метода.')
        item=names[0];path=safe_path(root,item['export_path']);require(file_hash(path)==item['sha256'],'XV_AUTO_REPORT_CHANGED','Изменён принятый отчёт.');v=read_report(path);b=v['binding'];require(b['project_id']==receipt['binding']['project_id'] and b['target']==row['target'] and b['environment_kind']==receipt['environment_kind'],'XV_AUTO_RETURN_BINDING','Чужой проект/канал/среда результата.')
        selections.append(dict(target=row['target'],file=item['export_path'],sha256=item['sha256'],winner=v['winner'],state=v['state']))
    value=dict(schema='compass.xy-volume-method-acceptance/1',binding=receipt['binding'],expected=receipt['expected_units'],accepted=len(selections),selections=selections,state='RECEIVED_VERIFIED',scientific_qualification=False,project_DB_changed=False);atomic_json(root/'xy-method-acceptance.json',value);return value
