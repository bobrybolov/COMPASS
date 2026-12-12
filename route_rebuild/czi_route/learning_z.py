"""Versioned common Z selection for the declared TRAIN of an experiment.

/2 binds the full L01 source closure, support, BASE inference and declared
channel set. Historical two-TRAIN and experimental /1 reports are not rewritten.
"""
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
import math

import numpy as np

from . import experiment_manager as E, learning_roster as L, learning_observed as O
from . import xy_volume_check as C, xy_volume_input as I, xy_volume_profiles as P
from . import xy_volume_runtime as R, xy_volume_selection as S
from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS, MODEL_SHA256, atomic_json, file_hash, RouteError
from .remote_contracts import RemoteError, digest, read_json, require, sha256
from .xy_protocol import PROFILE as XY_PROFILE

ROSTER='compass.experiment-z-train-roster/2'
REPORT='compass.experiment-z-method-selection/2'
PROFILE='compass.experiment-z-profile/2'
SET='compass.experiment-z-selected-set/2'
POLICY=dict(schema='compass.experiment-z-selection-policy/2',
    reference='BASE_W_ORIGINAL_VOLUME_GT', calibration_extent=O.CORE,
    objective='EQUAL_BIOLOGICAL_N_MEAN_TRAIN_3D_AP50', guard='FIXED_G0_EVERY_TRAIN',
    recipe_sha256=P.RECIPE_SHA, auto_policy_sha256=S.POLICY_SHA,
    methods=list(S.METHODS), tie_tolerance=S.POLICY['tie_tolerance'], CHECK_used=False)
POLICY_SHA=digest(POLICY)
INAPPLICABLE=('NO_CONFIRMED_TRAIN_LINKS','USEG_UNSUPPORTED_FOREGROUND','UNDEFINED_3D_METRIC')
ERRORS=(RemoteError,RouteError,OSError,ValueError,KeyError,TypeError)


def implementation():
    return {n:file_hash(Path(__file__).with_name(n+'.py')) for n in
        ('learning_z','learning_observed','xy_volume_check','xy_volume_selection',
         'xy_volume_profiles','xy_volume_runtime','xy_volume_graph','transfer_metrics')}


def active_projects(value, environment):
    return sorted(pid for pid,p in value['projects'].items()
                  if E.canonical(value,pid)==pid and not p['archived'] and p['environment']==environment)


def preview(root, *, targets=TARGETS, project_ids=None, environment='REAL',
            extent=O.CONTEXT, value=None, verify=True):
    """Resolve the complete declared TRAIN seats; no CHECK payload is opened.

    Manager revision/global sample SHA is deliberately excluded from the Z
    identity. A CHECK-only edit cannot invalidate an otherwise identical TRAIN.
    """
    value=E.read(root) if value is None else value
    root=Path(root);targets=list(targets)
    require(targets and len(targets)==len(set(targets)) and set(targets)<=set(TARGETS)
            and extent in O.EXTENTS and environment in ('REAL','SYNTHETIC'),
            'XZ_SCOPE','Выберите каналы, тип данных и область XY-сборки.')
    targets=[t for t in TARGETS if t in targets]
    active=active_projects(value,environment)
    projects=active if project_ids is None else sorted(set(project_ids))
    require(projects and set(projects)<=set(active),'XZ_SCOPE','Выберите действующие проекты одного типа данных.')
    members={pid:value['projects'][pid]['biological_unit_id'] for pid in projects}
    resolved=L.resolve(root,value,'TRAIN',project_ids=projects,targets=targets,verify=verify)
    declared=[r for r in resolved['rows'] if r['declared']]
    blockers=[];rows=[];fields=defaultdict(list)
    if not resolved['declaration_complete']:
        blockers.extend(dict(code='WAIT_TRAIN_ROSTER',project_id=d['project_id'],target=None,
            reason='Нет подтверждённого состава TRAIN.') for d in resolved['declarations'] if not d['declaration_complete'])
    from .learning_data import arrays,require_volume_reference
    from .learning_route import source_binding
    for row in declared:
        reasons=list(row['reasons']);sid=row['source_id'];state=row['reference_state']
        if sid and not reasons:
            src=value['sources'][sid]
            try:
                require_volume_reference(src)
                require(src['role']=='TRAIN' and src['environment']==environment,
                        'CHECK_CALIBRATION_FORBIDDEN','Выбор Z использует только TRAIN.')
                require(src['positive_reference'],'XZ_POSITIVE_GT_REQUIRED','Для действующего рецепта нужна положительная объёмная GT каждого TRAIN.')
                if verify:
                    image,gt,support=arrays(root,src)
                    require(gt is not None and gt.any(),'XZ_POSITIVE_GT_REQUIRED','Нет положительной объёмной GT.')
                    w,sup,grid=O.neutral(root,src,O.CORE)
                    require(np.array_equal(w,image) and np.array_equal(sup,support),'XZ_GRID','Не совпадает W/GT опора.')
                    O.normalization(src)
                    if extent==O.CONTEXT:O.neutral(root,src,extent)
                    fields[row['target']].append(dict(project_id=row['project_id'],observation_id=row['observation_id'],
                        scene_id=row['scene_id'],biological_unit_id=row['biological_unit_id'],target=row['target'],
                        role='TRAIN',source_id=sid,native_identity=src['native_identity'],source=source_binding(src),
                        core_grid=grid,core_W_sha256=I.image_hash(w),GT_array_sha256=I.image_hash(gt),
                        support_sha256=I.image_hash(sup),normalization=O.normalization(src),
                        GT_sha256=src['provenance'].get('GT_sha256') or I.image_hash(gt),
                        preparation_sha256=O.preparation_id(src)))
                else:O.grid_for(src,extent)
            except ERRORS as e:reasons.append(getattr(e,'code','XZ_INPUT_UNAVAILABLE'))
        elif not reasons:reasons.append('WAIT_GT')
        reasons=list(dict.fromkeys(reasons))
        rows.append(dict(row,state='READY' if not reasons else 'BLOCKED',reasons=reasons))
        if reasons:blockers.append(dict(code=reasons[0],project_id=row['project_id'],target=row['target'],
            scene_id=row['scene_id'],reason=' · '.join(reasons)))
    rosters={}
    if verify and not blockers:
        for t in targets:
            f=sorted(fields[t],key=lambda r:(r['observation_id'],r['scene_id'],r['source_id']))
            try:
                require(len(f)>=2 and {r['project_id'] for r in f}==set(projects),
                        'XZ_INCOMPLETE','Нужны все выбранные n и не менее двух TRAIN.')
                spacing=f[0]['core_grid']['spacing_zyx_um']
                require(all(x['core_grid']['spacing_zyx_um']==spacing for x in f),
                        'XZ_GRID','Действующий рецепт общего Z требует согласованный физический шаг.')
                roster=sealed(dict(schema=ROSTER,experiment_id=value['experiment_id'],target=t,members=members,
                    fields=f,environment=environment,application_extent=extent,spacing_zyx_um=spacing,
                    policy_sha256=POLICY_SHA,CHECK_used=False))
                rosters[t]=validate_roster(roster)
            except ERRORS as e:blockers.append(dict(code=getattr(e,'code','XZ_INPUT_UNAVAILABLE'),project_id=None,target=t,reason=str(e)))
    return dict(experiment_id=value['experiment_id'],environment=environment,targets=targets,
        scope='ALL_ACTIVE' if project_ids is None else 'SELECTED',projects=projects,members=members,
        extent=extent,rows=rows,blockers=blockers,ready=bool(verify and not blockers and set(rosters)==set(targets)),
        rosters=rosters,expected_units=resolved['expected_units'],CHECK_arrays_read=0)


def validate_roster(v):
    verify_sealed(v,ROSTER)
    require(v['target'] in TARGETS and v['experiment_id'] and v['members']
            and len(set(v['members'].values()))==len(v['members'])
            and v['environment'] in ('SYNTHETIC','REAL') and v['application_extent'] in O.EXTENTS
            and v['policy_sha256']==POLICY_SHA and v['CHECK_used'] is False,
            'XZ_ROSTER','Неверная редакция общего TRAIN.')
    fields=v['fields']
    require(len(fields)>=2 and set(v['members'])=={f['project_id'] for f in fields}
            and fields==sorted(fields,key=lambda r:(r['observation_id'],r['scene_id'],r['source_id'])),
            'XZ_INCOMPLETE','Нужны все выбранные n и не менее двух TRAIN.')
    seen=set();native=set();sources=set()
    for f in fields:
        src=f['source']
        require(f['role']==src['role']=='TRAIN' and f['target']==src['target']==v['target']
                and f['source_id']==src['id'] and f['native_identity']==src['native_identity']
                and f['biological_unit_id']==src['biological_unit_id']==v['members'][f['project_id']]
                and src['environment']==v['environment'] and src['reference_ready'] and src['positive_reference']
                and src['provenance']['volume_IDs_confirmed'] is True,
                'CHECK_CALIBRATION_FORBIDDEN','Чужой TRAIN, канал или непроверенные объёмные ID.')
        key=(f['observation_id'],f['scene_id'])
        require(key not in seen and f['native_identity'] not in native and f['source_id'] not in sources,
                'XZ_DUPLICATE','Повторная сцена, нативная область или TRAIN.')
        seen.add(key);native.add(f['native_identity']);sources.add(f['source_id'])
        require(f['core_grid']==O.grid_for(src,O.CORE)
                and f['core_grid']['spacing_zyx_um']==v['spacing_zyx_um']
                and f['normalization']==O.normalization(src)
                and f['preparation_sha256']==O.preparation_id(src),
                'XZ_GRID','Неверная W/физическая сетка или нормирование.')
        O.grid_for(src,v['application_extent'])
        for k in ('source_id','core_W_sha256','GT_array_sha256','support_sha256','GT_sha256','preparation_sha256'):sha256(f[k])
    return v


def fresh_rosters(root, rosters):
    r=next(iter(rosters.values()))
    current=preview(root,targets=list(rosters),project_ids=list(r['members']),
                    environment=r['environment'],extent=r['application_extent'])
    require(current['ready'] and current['rosters']==rosters,
            'LEARNING_ASSEMBLY_STALE','Изменился TRAIN, W, GT или объявленный состав. Нужен новый общий Z.',
            blockers=current['blockers'])
    return True


def inspect(roster,pairs):
    """Exact expected seats; the same BASE/W and reference for every method."""
    validate_roster(roster)
    wanted={f['source_id']:f for f in roster['fields']}
    require(set(pairs)==set(wanted),'XZ_INCOMPLETE','Нужны все объявленные TRAIN.')
    ordered=[];base_runtime=None;base_sha=None
    from .learning_route import ANALYTICAL_BASE
    for f in roster['fields']:
        xy,gt=map(Path,pairs[f['source_id']]);v,a=I.read(xy);pv=v['provenance'];src=f['source']
        required=MODEL_SHA256 if roster['environment']=='REAL' else ANALYTICAL_BASE
        require(v['role']=='TRAIN' and v['target']==roster['target'] and v['environment_kind']==roster['environment']
                and (v['project_id'],v['scene_id'])==(src['project_id'],src['scene_id'])
                and v['grid']==f['core_grid'] and pv['mode']=='BASE'
                and pv['weights_sha256']==required and pv['inference_profile_sha256']==digest(XY_PROFILE)
                and pv['preparation_sha256']==f['preparation_sha256']
                and pv['model_input_sha256']==f['core_W_sha256']
                and I.image_hash(a['observation_support'])==f['support_sha256']
                and pv['model_runtime'].get('state')==('KNOWN' if roster['environment']=='REAL' else 'SYNTHETIC_ANALYTICAL'),
                'XZ_BASE','Неверный BASE prediction, W, физическая сетка или inference профиль.')
        ref,truth,support=C.reference(gt,v)
        require(ref['authority']['source_sha256']==f['GT_sha256'] and I.image_hash(truth)==f['GT_array_sha256']
                and I.image_hash(support)==f['support_sha256'] and np.array_equal(support,a['observation_support']),
                'XZ_GT_CHANGED','Не совпала исходная объёмная GT и опора TRAIN.')
        if base_runtime is None:base_runtime=pv['model_runtime'];base_sha=pv['weights_sha256']
        require(base_runtime==pv['model_runtime'] and base_sha==pv['weights_sha256'],'XZ_BASE_RUNTIME','Нужна одна совместимая среда BASE inference.')
        ordered.append((xy,gt,dict(source_id=f['source_id'],input_sha256=file_hash(xy),
            reference_sha256=file_hash(gt),GT_identity=C.reference_identity(ref),
            label_sha256=I.image_hash(a['labels']),grid=v['grid'],provenance=pv)))
    return ordered,base_runtime,base_sha


def equal_n(scores,fields):
    require(len(scores)==len(fields) and scores,'XZ_SCORE','Нужна оценка каждого TRAIN.')
    totals=defaultdict(list)
    for score,row in zip(scores,fields):totals[row['biological_unit_id']].append(score['AP50'])
    return float(sum(sum(x)/len(x) for _,x in sorted(totals.items()))/len(totals))


def result(index, observations, guards, fields):
    require(len(observations)==len(guards)==len(fields) and len(fields)>=2,
            'XZ_SCORE','Нужна оценка каждого TRAIN.')
    scores=[];failed=[];cfg=P.RECIPE['calibration']
    for field,obs,g in zip(fields,observations,guards):
        S.finite_score(g)
        require(obs['source_id']==field['source_id'],'XZ_ORDER','Оценка другого TRAIN.')
        if 'error' in obs:
            require(set(obs)=={'source_id','error'} and obs['error'] in INAPPLICABLE,
                    'XZ_INCOMPLETE','Незавершённый расчёт не считается неприменимостью.')
            failed.append(dict(source_id=field['source_id'],reasons=[obs['error']]));continue
        require(set(obs)=={'source_id','score'},'XZ_SCORE','Неверная оценка.')
        s=obs['score'];S.finite_score(s);scores.append(s)
        reasons=['AP75'] if s['AP75']<g['AP75']-cfg['AP75_max_regression_to_G0'] else []
        reasons.extend(k for k in ('split','merge','count')
            if abs(s[k])>cfg['topology_count_max_multiplier_to_G0']*abs(g[k])+cfg['topology_count_max_additive_to_G0'])
        if reasons:failed.append(dict(source_id=field['source_id'],reasons=reasons))
    return dict(candidate=index,observations=observations,failed=failed,admitted=not failed,
        mean_AP50=equal_n(scores,fields) if len(scores)==len(fields) else None)


def decision(methods):
    v=S.decision(methods)
    if v['reason']=='MAX_EQUAL_TRAIN_MEAN_AP50':v['reason']='MAX_EQUAL_BIOLOGICAL_N_MEAN_TRAIN_AP50'
    return v


def compare(roster,pairs,cache,*,python,boundary=lambda:None,progress=lambda **kw:None):
    """Freeze candidates first; preserve every finished field score on pause."""
    from .xy_volume_useg import verify_environment
    from .learning_channel_worker import writer
    boundary();ordered,base_runtime,base_sha=inspect(roster,pairs)
    verify_environment(python);runtimes={m:R.runtime(m,python) for m in S.METHODS}
    b=sealed(dict(roster=roster,inputs=[x[2] for x in ordered],base_runtime=base_runtime,base_sha256=base_sha,
        runtimes=runtimes,implementation=implementation(),policy_sha256=POLICY_SHA,recipe_sha256=P.RECIPE_SHA))
    folder=Path(cache)/b['id'];folder.mkdir(parents=True,exist_ok=True)
    with writer(folder):
        final=folder/'method-report.json';fields=roster['fields'];spacing=roster['spacing_zyx_um']
        if final.exists():
            old=validate_report(read_json(final))
            require(old['binding']==b,'XZ_STALE','Чужая сохранённая калибровка.')
            progress(stage='Z_CACHED_REPORT',target=roster['target'],completed=1,total=1)
            return old
        pointer=folder/'candidates.json'
        if pointer.exists():
            p=verify_sealed(read_json(pointer))
            require(p['binding']==b,'XZ_STALE','Изменены TRAIN/BASE/runtime.')
        else:
            distances=[];distributions=[]
            for xy,gt,f in ordered:
                boundary();v,a=I.read(xy);_,truth,_=C.reference(gt,v)
                values,stats=C.training_links(v,a['labels'],truth)
                distances.extend(values);distributions.append(dict(stats,source_id=f['source_id'],positive_link_distances_um=values))
            scales=[float(np.quantile(distances,q,method='linear')) for q in (.9,.95,1.)] if distances else None
            p=sealed(dict(binding=b,scales=scales,distributions=distributions,
                parameters={m:P.candidates(m,spacing,scales) for m in S.METHODS}))
            atomic_json(pointer,p)
        require(p['parameters']=={m:P.candidates(m,spacing,p['scales']) for m in S.METHODS},
                'XZ_TABLE','Изменена materialized таблица кандидатов.')
        total=len(fields)*(1+sum(len(p['parameters'][m]) for m in S.METHODS));done=0
        def score(i,method,parameters,guard=False):
            boundary();xy,gt,f=ordered[i]
            key=digest([p['id'],f['source_id'],method,parameters]);dest=folder/'scores'/(key+'.json')
            if dest.exists():
                receipt=verify_sealed(read_json(dest));require(receipt['key']==key,'XZ_STALE','Чужая сохранённая оценка.')
                obs=receipt['observation']
                if guard:require('score' in obs,'XZ_GUARD','Нет исходной G0 оценки.')
                return obs
            proof=None
            with TemporaryDirectory(dir=folder,prefix='unit-') as d:
                try:
                    path=Path(d)/'volume'
                    profile=P.profile(method,spacing,environment=roster['environment'],parameters=parameters)
                    unit=R.assemble(xy,profile,path,python=python,calibrating=True,boundary=boundary,progress=lambda **_:None)
                    require(unit['state']=='COMPLETE','XZ_PARTIAL','Частичная или прерванная сборка удерживает заморозку.')
                    evaluated=C.evaluate(path/'unit.json',gt,Path(d)/'evaluation')
                    metric=C._summary(evaluated['metrics'])
                    proof=dict(unit_sha256=file_hash(path/'unit.json'),evaluation_sha256=file_hash(Path(d)/'evaluation/evaluation.json'),
                        runtime_sha256=digest(runtimes[method]),method=method)
                    if method=='U0':
                        proof['sidecar_execution']=read_json(path/'diagnostics.json')['execution']
                    if any(metric[k] is None for k in ('AP50','AP75')):
                        require(not guard,'XZ_GUARD','У исходного G0 нет конечной 3D оценки.')
                        obs=dict(source_id=f['source_id'],error='UNDEFINED_3D_METRIC')
                    else:S.finite_score(metric);obs=dict(source_id=f['source_id'],score=metric)
                except ERRORS as e:
                    # Timeout, partial solver, resource, I/O, unexpected
                    # failure are operational holds, NOT candidate exclusions.
                    if guard or getattr(e,'code',None)!='USEG_UNSUPPORTED_FOREGROUND':raise
                    obs=dict(source_id=f['source_id'],error=e.code)
            atomic_json(dest,sealed(dict(key=key,observation=obs,proof=proof)));return obs
        def tick(method,candidate,i):
            nonlocal done
            done+=1;progress(stage='Z_COMPARE_TRAIN',target=roster['target'],method=method,
                candidate=candidate,source_id=fields[i]['source_id'],completed=done,total=total)
        guards=[]
        for i in range(len(fields)):
            guards.append(score(i,'G0',P.profile('G0',spacing)['parameters'],True)['score']);tick('G0_GUARD',0,i)
        methods={}
        for m in S.METHODS:
            results=[]
            for j,par in enumerate(p['parameters'][m]):
                obs=[]
                for i,f in enumerate(fields):
                    boundary()
                    obs.append(dict(source_id=f['source_id'],error='NO_CONFIRMED_TRAIN_LINKS')
                               if p['scales'] is None and m!='U0' else score(i,m,par))
                    tick(m,j,i)
                results.append(result(j,obs,guards,fields))
            methods[m]=dict(results=results,chosen=S.best_candidate(results))
        win=S.winner(methods)
        v=sealed(dict(schema=REPORT,binding=b,scales=p['scales'],distributions=p['distributions'],
            parameters=p['parameters'],guards=guards,methods=methods,winner=win,decision=decision(methods),
            state='SELECTED' if win else 'NO_ADMISSIBLE_METHOD',CHECK_used=False,
            qualification='BEST_ADMISSIBLE_ON_TRAIN_NOT_INDEPENDENT',scientific_qualification=False))
        validate_report(v);atomic_json(final,v);return v


def validate_report(v):
    verify_sealed(v,REPORT);b=verify_sealed(v['binding']);r=validate_roster(b['roster'])
    fields=r['fields'];scales=v['scales']
    require(v['CHECK_used'] is False and v['scientific_qualification'] is False
            and v['qualification']=='BEST_ADMISSIBLE_ON_TRAIN_NOT_INDEPENDENT'
            and b['policy_sha256']==POLICY_SHA and b['recipe_sha256']==P.RECIPE_SHA
            and len(b['inputs'])==len(v['guards'])==len(v['distributions'])==len(fields)
            and set(v['methods'])==set(v['parameters'])==set(b['runtimes'])==set(S.METHODS)
            and set(b['implementation'])==set(implementation()),
            'XZ_REPORT','Неполный отчёт выбора.')
    for h in b['implementation'].values():sha256(h)
    require(scales is None or (len(scales)==3 and all(type(x) in (int,float) and math.isfinite(x) and x>=0 for x in scales)
                and scales==sorted(scales)),'XZ_SCALES','Неверные физические квантили.')
    from .learning_route import ANALYTICAL_BASE
    require(b['base_sha256']==(MODEL_SHA256 if r['environment']=='REAL' else ANALYTICAL_BASE)
            and b['base_runtime'].get('state')==('KNOWN' if r['environment']=='REAL' else 'SYNTHETIC_ANALYTICAL'),
            'XZ_BASE','Неверная BASE identity.')
    for f,src,d,g in zip(fields,b['inputs'],v['distributions'],v['guards']):
        S.finite_score(g);pv=src['provenance']
        require(src['source_id']==d['source_id']==f['source_id'] and src['grid']==f['core_grid']
                and d['scene_id']==f['source']['scene_id'] and pv['mode']=='BASE'
                and pv['preparation_sha256']==f['preparation_sha256'] and pv['model_input_sha256']==f['core_W_sha256']
                and pv['weights_sha256']==b['base_sha256'] and pv['model_runtime']==b['base_runtime']
                and pv['inference_profile_sha256']==digest(XY_PROFILE),
                'XZ_BINDING','Чужая привязка TRAIN/BASE.')
        for k in ('input_sha256','reference_sha256','GT_identity','label_sha256'):sha256(src[k])
    if all('positive_link_distances_um' in d for d in v['distributions']):
        distances=[]
        for d in v['distributions']:
            x=d['positive_link_distances_um']
            require(len(x)==d['links']['correct']['distance_um']['count']
                    and all(type(a) in (float,int) and math.isfinite(a) and a>=0 for a in x),
                    'XZ_SCALES','Неверная физическая выборка положительных TRAIN-связей.')
            distances.extend(x)
        actual=[float(np.quantile(distances,q,method='linear')) for q in (.9,.95,1.)] if distances else None
        require(actual==scales,'XZ_SCALES','Не совпали квантили объединённых TRAIN-связей.')
    for m in S.METHODS:
        table=v['parameters'][m];out=v['methods'][m]
        require(table==P.candidates(m,r['spacing_zyx_um'],scales) and 0<len(table)<=12
                and len(table)==len(out['results']),'XZ_TABLE','Неполная таблица кандидатов.')
        for j,row in enumerate(out['results']):
            if scales is None and m!='U0':require(all(x.get('error')=='NO_CONFIRMED_TRAIN_LINKS' for x in row['observations']),
                    'XZ_SCALES','Нет подтверждённых связей TRAIN.')
            require(row==result(j,row['observations'],v['guards'],fields),'XZ_SCORES','Не воспроизводится сравнение.')
        require(out['chosen']==S.best_candidate(out['results']),'XZ_WINNER','Неверный кандидат.')
    win=S.winner(v['methods'])
    require(win==v['winner'] and decision(v['methods'])==v['decision']
            and v['state']==('SELECTED' if win else 'NO_ADMISSIBLE_METHOD'),'XZ_WINNER','Не воспроизводится выбор метода.')
    return v


def materialize(report):
    v=validate_report(report);m=v['winner']
    require(m,'XZ_NO_WINNER','Нет допустимого победителя на всех TRAIN.')
    b=v['binding'];r=b['roster'];j=v['methods'][m]['chosen']
    return dict(schema=PROFILE,method=m,parameters=v['parameters'][m][j],environment_kind=r['environment'],
        recipe_sha256=P.RECIPE_SHA,application_extent=r['application_extent'],
        calibration=dict(role='TRAIN',CHECK_used=False,target=r['target'],spacing_zyx_um=r['spacing_zyx_um'],
            binding=dict(runtime=b['runtimes'][m]),report=v),scientific_qualification=False)


def validate_profile(profile):
    require(profile==materialize(profile['calibration']['report']),
            'XZ_PROFILE','Общий профиль не соответствует закреплённому решению.')
    # Same kernel parameters, without pretending it is a legacy two-TRAIN receipt.
    P.profile(profile['method'],profile['calibration']['spacing_zyx_um'],
              environment=profile['environment_kind'],parameters=profile['parameters'])
    return profile


def freeze(reports,folder,*,targets,scope,expected_rosters=None):
    targets=list(targets)
    require(targets and targets==[t for t in TARGETS if t in targets] and set(reports)==set(targets)
            and scope in ('ALL_ACTIVE','SELECTED'),'XZ_SET','Нужны победители всех заявленных каналов.')
    profiles={};common=None
    for t in targets:
        p=materialize(reports[t]);r=p['calibration']['report']['binding']['roster']
        require(t==r['target'] and (expected_rosters is None or expected_rosters[t]==r),'XZ_SET','Чужой канал или TRAIN.')
        k=dict(experiment_id=r['experiment_id'],members=r['members'],environment=r['environment'],
               extent=r['application_extent'],seats=[(f['observation_id'],f['scene_id']) for f in r['fields']])
        if common is None:common=k
        require(common==k,'XZ_SET','Разный объявленный состав TRAIN, среда или область.')
        profiles[t]=p
    value=sealed(dict(schema=SET,state='FROZEN',experiment_id=common['experiment_id'],members=common['members'],
        targets=targets,profiles=profiles,scope=scope,application_extent=common['extent'],CHECK_used=False,
        scientific_qualification=False))
    path=Path(folder)/'selected-set.json'
    if path.exists():require(read_set(path)==value,'XZ_FROZEN','Замороженный комплект не перезаписывается.')
    else:atomic_json(path,value)
    return path


def read_set(path):
    v=verify_sealed(read_json(path),SET)
    require(v['state']=='FROZEN' and v['targets'] and v['targets']==[t for t in TARGETS if t in v['profiles']]
            and set(v['targets'])==set(v['profiles']) and v['scope'] in ('ALL_ACTIVE','SELECTED')
            and v['CHECK_used'] is False and v['scientific_qualification'] is False,
            'XZ_SET','Чужой замороженный комплект.')
    common=None
    for t,p in v['profiles'].items():
        validate_profile(p);r=p['calibration']['report']['binding']['roster']
        require(r['target']==t and r['experiment_id']==v['experiment_id'] and r['members']==v['members']
                and r['application_extent']==v['application_extent'],'XZ_SET','Чужой канал, n или область.')
        k=[r['environment'],[(x['observation_id'],x['scene_id']) for x in r['fields']]]
        if common is None:common=k
        require(k==common,'XZ_SET','Разный объявленный состав TRAIN.')
    return v
