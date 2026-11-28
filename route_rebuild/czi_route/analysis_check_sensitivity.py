"""CHECK diagnostics and explicitly separate scenarios for count sensitivity."""
from __future__ import annotations

from collections import defaultdict
import math
from pathlib import Path

from .analysis_contracts import (TARGETS, RouteError, check_binding, file_binding, file_hash, identity,
                                 read, require, sealed, verify_sealed)
from .analysis_dataset_math import DEPTHS, TOL, number, ratio
from .analysis_scenario_metrics import paired_supports, total

OFF = 'OFF'
CHECK = 'CHECK_RATIO_SENSITIVITY'
USER = 'USER_COEFFICIENT_HYPOTHESIS'
MANUAL = 'MANUAL_COUNT_ERROR_RANGE'
MODES = (OFF,CHECK,USER,MANUAL)
DONOR = 'compass.dataset-check-donor/1'
MAX_INT = 2**53-1
ARCHIVED = 'UNSUPPORTED_ARCHIVED_BINDING_OR_COUNT_DOMAIN'
IMMUTABLE_ENDPOINTS = ['MASK_VOLUME','NATIVE_RAW','NET','MORPHOMETRY','CLUSTERS','COORDINATES','PHENOTYPES']


def _finite(value):
    return type(value) in (int,float) and (type(value) is not int or abs(value)<=MAX_INT) and math.isfinite(value)


def _result_ratio(a,b,scale=1.):
    result=(a/b)*scale if a is not None and b is not None and b>0 else None
    if result is not None:
        _safe(result)
    return result


def _integer(x):
    return type(x) is int and 0<=x<=MAX_INT


def _interval(value,predicate):
    require(isinstance(value,(list,tuple)) and len(value)==2 and all(predicate(x) for x in value)
            and value[0]<=value[1],'SCENARIO_COEFFICIENT','Нужны упорядоченные конечные границы.')
    return list(value)


def correction(value=None):
    value=value or {'mode':OFF}
    mode=value['mode'];require(mode in MODES,'SCENARIO_COEFFICIENT','Неизвестный режим поправки.')
    if mode==OFF:
        require(set(value)=={'mode'},'SCENARIO_COEFFICIENT','Поправки задаются раздельными режимами.')
        return dict(mode=OFF)
    if mode==CHECK:
        require(set(value)=={'mode','donors'},'SCENARIO_COEFFICIENT','CHECK использует только закреплённых доноров.')
        pins=[file_binding(x) if isinstance(x,str) else x for x in value['donors']]
        donors=[validate_donor(read(check_binding(pin)))['id'] for pin in pins]
        require(len(donors)==len(set(donors)),'SCENARIO_CHECK_DONOR','Повтор набора CHECK.')
        return dict(mode=CHECK,donors=pins)
    require(set(value)<=({'mode','reason','channels','archive_id'} if mode==USER else {'mode','reason','channels'})
            and isinstance(value.get('reason'),str) and value['reason'].strip(),
            'SCENARIO_COEFFICIENT','Укажите источник гипотезы.')
    channels=value.get('channels')
    if mode==MANUAL and channels and 'u_TH' in channels:
        require(set(channels)=={'u_TH','m_TH','u_NeuN','m_NeuN'},'SCENARIO_COEFFICIENT','Неизвестный формат исторических диапазонов.')
        channels={target:{axis:channels[f'{axis}_{name}'] for axis in ('u','m')}
                  for target,name in zip(TARGETS,('TH','NeuN'))}
    require(channels and set(channels)<=set(TARGETS),'SCENARIO_COEFFICIENT','Укажите хотя бы один канал.')
    clean={}
    for target,x in channels.items():
        if mode==USER:
            require(set(x)=={'k','bounds'} and _finite(x['k']) and x['k']>=0,
                    'SCENARIO_COEFFICIENT','k должен быть конечным и неотрицательным.')
            bounds=_interval(x['bounds'],lambda v:_finite(v) and v>=0)
            require(bounds[0]<=x['k']<=bounds[1],'SCENARIO_COEFFICIENT','Точка k выходит за диапазон.')
            clean[target]=dict(k=x['k'],bounds=bounds)
        else:
            require(set(x)=={'u','m'},'SCENARIO_COEFFICIENT','Задайте лишние u и пропущенные m обнаружения.')
            clean[target]={k:_interval(x[k],_integer) for k in ('u','m')}
    return dict(value,channels=clean,reason=value['reason'].strip())


def counts(row):
    np,ng,tp,fp,fn=(row.get(k) for k in ('N_pred','N_GT','TP','FP','FN'))
    if not all(_integer(x) for x in (np,ng,tp,fp,fn)):
        return False
    require(np==tp+fp and ng==tp+fn,'SCENARIO_CHECK_COUNTS','CHECK counts расходятся с TP, FP и FN.')
    return True


def archive_rows(scores,predictions,provenance):
    lookup={(r['scene_id'],r['target'],r['mode'],r['method']):r for r in predictions}
    sources={}
    for r in provenance:
        sha=((r.get('native') or {}).get('file') or {}).get('sha256')
        if sha:sources[r['scene_id'],r['target']]=sha
    seen=set()
    for score in scores:
        if score['metric_id']!='AP50' or score['mode']!='ADAPTIVE':continue
        key=tuple(score[k] for k in ('scene_id','target','mode','method'))
        require(key not in seen,'SCENARIO_CHECK_COUNTS','Повтор архивного CHECK.')
        seen.add(key);pred=lookup.get(key,{})
        numeric=counts(score)
        source=sources.get((score['scene_id'],score['target']))
        yield dict(score,donor_group='ARCHIVAL_CORE_ONLY',source=source or score['scene_id'],
            independent_source_bound=source is not None,GT_identity=pred.get('GT_identity'),
            model_sha256=pred.get('model_sha256'),prepared_input_sha256=pred.get('prepared_input_sha256'),
            runtime=pred.get('runtime'),profile_sha256=pred.get('profile_sha256'),
            GT_policy=pred.get('GT_bias'),grid=pred.get('grid'),history=pred.get('prior_CHECK_exposure',[]),
            scope='CORE/N_intersect',state='OBSERVED' if numeric else 'MISSING',
            transfer_status='UNSUPPORTED',transfer_reason=ARCHIVED,
            count_bias=score['N_pred']-score['N_GT'] if numeric else None,
            CHECK_used_to_select=False, value_kind='OBSERVED')


def influence(rows):
    groups=defaultdict(list)
    for r in rows:
        if counts(r):groups[r['donor_group'],r['target']].append(r)
    for (group,target),items in sorted(groups.items()):
        np=sum(r['N_pred'] for r in items);ng=sum(r['N_GT'] for r in items)
        k=ratio(ng,np);scope=items[0]['transfer_status']
        by_source=defaultdict(list)
        for row in items:by_source[row['source']].append(row)
        folds=[]
        for source,held in sorted(by_source.items()):
            p=sum(r['N_pred'] for r in held);g=sum(r['N_GT'] for r in held)
            lo=ratio(ng-g,np-p) if len(by_source)>1 else None
            folds.append(dict(source=source,Np=p,Ng=g,k_without=lo,
                error=p-g,corrected_error=lo*p-g if lo is not None else None,
                reason=None if lo is not None else 'SINGLE_SOURCE' if len(by_source)==1 else 'UNDEFINED_DONOR_RATIO',
                scenes=sorted(r['scene_id'] for r in held)))
        errors=[f['corrected_error'] for f in folds if f['corrected_error'] is not None]
        yield dict(donor_group=group,target=target,Np=np,Ng=ng,k=k,folds=folds,
            expected_sources=len(by_source),state='OBSERVED' if k is not None else 'UNSUPPORTED',
            reason='UNDEFINED_DONOR_RATIO' if not np else 'NO_POSITIVE_GT_SUPPORT' if not ng else None,
            transfer_status=scope,influence_kind='LEAVE_ONE_PHYSICAL_SOURCE_OUT',
            signed_error=sum(f['error'] for f in folds)/len(folds),
            MAE=sum(abs(f['error']) for f in folds)/len(folds),
            corrected_signed_error=math.fsum(errors)/len(errors) if errors else None,
            corrected_MAE=math.fsum(map(abs,errors))/len(errors) if errors else None,
            value_kind='OBSERVED')


def paired_influence(rows):
    groups=defaultdict(list)
    for r in rows:
        groups[r['target']].append(r)
    for left,right in zip(TARGETS,TARGETS[1:]):
        for a in groups[left]:
            for b in groups[right]:
                x={r['source']:r for r in a['folds']};y={r['source']:r for r in b['folds']}
                if not x or x.keys()!=y.keys() or any(x[key]['scenes']!=y[key]['scenes'] for key in x):
                    continue
                both_matched=a['transfer_status']==b['transfer_status']=='MATCHED'
                yield dict(target=f'{left}/{right}',groups=[a['donor_group'],b['donor_group']],
                    k_ratio=ratio(a['k'],b['k']),folds=[dict(source=key,k_A=x[key]['k_without'],k_B=y[key]['k_without'],
                        k_ratio=ratio(x[key]['k_without'],y[key]['k_without']),
                        reason=x[key]['reason'] or y[key]['reason'] or ('ZERO_RIGHT_COEFFICIENT' if y[key]['k_without']==0 else None))
                        for key in sorted(x)],transfer_status='MATCHED' if both_matched else 'UNSUPPORTED',
                    state='OBSERVED',scope='SAME_SOURCE_EXCLUDED_FROM_BOTH_CHANNELS')


def _condition(unit,family):
    from .analysis_xy_qc_contracts import variant
    from .analysis_xy_qc_contracts import execution_identity, hex_digest
    if not all(hex_digest(v) for v in execution_identity(unit).values()):return None
    required=variant(unit)
    if not all(isinstance(v,str) and len(v)==64 for v in required.values()) or not family:return None
    grid=unit.get('grid') or {}
    core=grid.get('core_source_z');shape=grid.get('shape_yx');spacing=grid.get('spacing_zyx_um')
    if not all((core,shape,spacing)):return None
    return dict(target=unit['target'],family=family,**required,spacing=spacing,
                shape_yx=shape,acquired_planes=len(core),support='FULL_ACQUIRED_RECTANGLE',
                domain='CORE',count_rule='N_intersect',p16='ALL_IDS',risk=None,censor='KEEP',
                GT_support_policy='PERSISTENT_3D_IDS_ON_FULL_ACQUIRED_CORE')


def _full_core_volume(grid):
    return math.prod(grid['spacing_zyx_um'])*math.prod(grid['shape_yx'])*len(grid['core_source_z'])


def condition_for_recipient(unit,row,recipe):
    if (recipe['domain'],recipe['count_rule'],recipe['p16'],recipe.get('risk'),recipe['censor'])!=(
        'CORE','N_intersect','ALL_IDS',None,'KEEP'):
        return None
    if unit.get('observed_support_authority') not in ('UPSTREAM_RECTANGULAR_ACQUIRED','EXACT_SHA_RECOVERED_NATIVE_RECTANGLE'):
        return None
    geometry=(row.get('scale') or {}).get('V_parent_um3') if recipe['depth']==DEPTHS[1] else row.get('V')
    if not number(geometry) or not math.isclose(geometry,_full_core_volume(unit['grid']),
                                               rel_tol=TOL['rtol'],abs_tol=TOL['atol']):
        return None
    return _condition(unit,row.get('family'))


def applicability(recipe,rows,provenance,coefficients):
    for row in rows:
        unit=provenance.get(row['unit_key'])
        reason='DONOR_REGISTRY_UNAVAILABLE' if not coefficients else 'RECIPIENT_CONDITIONS_UNSUPPORTED'
        g=None
        if unit and coefficients:
            try:g=condition_for_recipient(unit,row,recipe)
            except (OSError,RouteError):reason='RECIPIENT_PREPARATION_EVIDENCE_UNAVAILABLE'
        key=identity(g) if g else None
        k=coefficients.get(key)
        yield dict(scene_id=row['scene_id'],target=row['target'],unit_key=row['unit_key'],
            support_key=row['support_key'],domain=recipe['domain'],count_rule=recipe['count_rule'],
            donor_group=key,condition=g,k=k,transfer_status='MATCHED' if k is not None else 'UNSUPPORTED',
            state='OBSERVED' if k is not None else 'UNSUPPORTED',
            reason=None if k is not None else 'NO_MATCHED_CHECK_GROUP' if key else reason)


def freeze_donor(project_id,rows,*,roster,authority):
    """Admit exact evaluation files against original 3D GT on acquired CORE.

    The donor uses intersection counting before object filtering. Recipes with
    other supports stay explicitly incompatible until a matched evaluation is registered.
    """
    return validate_donor(sealed(dict(schema=DONOR,project_id=project_id,rows=list(rows),
        roster=sorted(roster),authority=authority,role='CHECK',method='RATIO_OF_SUMS',
        use='CALIBRATION_SENSITIVITY_ONLY',CHECK_used_to_select=False)))


def donor_from_evaluations(project_id, roster, entries, *, authority):
    """Register a donor from existing committed evaluations and P05 manifests."""
    from .analysis_native_registry import match_preparation
    from .analysis_sources import _xy_unit
    from .xy_volume_check import read_evaluation, reference_identity
    from .xy_volume_runtime import read as read_unit
    rows=[]
    for e in entries:
        unit=Path(e['unit']);evaluation=Path(e['evaluation'])
        manifest=file_binding(e['preparation']);prep=read(check_binding(manifest))
        u=read_unit(unit);source=prep['source_file_sha256']
        require(u['project_id']==project_id and u['role']=='CHECK','SCENARIO_CHECK_DONOR',
                'Допустимы только CHECK текущего проекта.')
        result=read_evaluation(evaluation,unit);m=result['metrics'];ap=m['metrics']['AP50']
        gt=read(evaluation.parent/'reference/reference.json')
        facts=dict(_xy_unit(unit,u),scene_id=u['scene_id'],target=u['target'],source_file_id=source,
                   project_id=project_id)
        item=match_preparation(facts,prep,manifest_sha256=manifest['sha256'])
        channel=next(c for c in item['channels'] if c['semantic_target']==u['target'])
        family=channel.get('acquisition_stratum')
        native=dict(preparation_manifest=manifest,target=u['target'],acquisition_family=family)
        facts['native']=native
        condition=_condition(facts,family)
        require(condition,'SCENARIO_CHECK_DONOR','У CHECK нет полного набора условий совместимости.')
        history=e.get('prior_CHECK_exposure')
        require(isinstance(history,list) and all(isinstance(x,str) for x in history),
                'SCENARIO_CHECK_DONOR','Укажите историю предыдущего использования CHECK.')
        rows.append(dict(scene_id=u['scene_id'],target=u['target'],source=source,independent_source_bound=True,
            unit=file_binding(unit),evaluation=file_binding(evaluation),native=native,condition=condition,
            family=family,GT_identity=reference_identity(gt),GT_policy=result['original_GT_authority'],
            history=history,model_sha256=facts['model_sha256'],prepared_input_sha256=facts['prepared_input_sha256'],
            runtime=facts['runtime'],profile_sha256=facts['profile_sha256'],grid=facts['grid'],
            N_pred=m['N_pred'],N_GT=m['N_GT'],TP=ap['TP'],FP=ap['FP'],FN=ap['FN']))
    return freeze_donor(project_id,rows,roster=roster,authority=authority)


def validate_donor(value):
    verify_sealed(value,DONOR)
    require(value.get('role')=='CHECK' and value.get('authority') and value.get('project_id')
        and value.get('method')=='RATIO_OF_SUMS' and value.get('CHECK_used_to_select') is False
        and value.get('use')=='CALIBRATION_SENSITIVITY_ONLY','SCENARIO_CHECK_DONOR','Нужен замороженный CHECK-набор.')
    roster=value['roster'];rows=value['rows']
    require(len(roster)==len(set(roster))==4 and set(roster)=={r['scene_id'] for r in rows}
        and len(rows)==len({(r['scene_id'],r['target']) for r in rows}),
        'SCENARIO_CHECK_DONOR','Ожидаются четыре закреплённых CHECK с единственной оценкой на канал.')
    from .analysis_sources import _xy_grid, _xy_unit
    from .xy_volume_check import read_evaluation
    from .xy_volume_runtime import read as read_unit
    for r in rows:
        path=check_binding(r['unit']);evaluation=check_binding(r['evaluation'])
        actual=read_unit(path)
        require(actual['project_id']==value['project_id'] and actual['role']=='CHECK'
                and actual['scene_id']==r['scene_id'] and actual['target']==r['target'],
                'SCENARIO_CHECK_DONOR','CHECK-оценка принадлежит другой сцене или каналу.')
        outcome=read_evaluation(evaluation,path);m=outcome['metrics'];ap=m['metrics']['AP50']
        require(all(r[k]==v for k,v in dict(N_pred=m['N_pred'],N_GT=m['N_GT'],
            TP=ap['TP'],FP=ap['FP'],FN=ap['FN']).items()) and counts(r),
            'SCENARIO_CHECK_DONOR','CHECK-числа расходятся с закреплёнными масками и GT.')
        gt=read(evaluation.parent/'reference/reference.json')
        from .xy_volume_check import reference_identity
        require(r['GT_identity']==reference_identity(gt) and r['GT_policy']==outcome['original_GT_authority'],
                'SCENARIO_CHECK_DONOR','GT или политика опоры не совпадает с проверенной оценкой.')
        require(r['history'] is not None and r.get('GT_policy') and r.get('GT_identity')
            and r.get('source') and r.get('independent_source_bound') is True,
            'SCENARIO_CHECK_DONOR','Нужны исходная GT, журнал CHECK и физический источник.')
        u=_xy_unit(path,actual);u.update(target=r['target'],scene_id=r['scene_id'],project_id=value['project_id'],
            source_file_id=r['source'],native=r.get('native'))
        if r.get('native'):
            from .analysis_native_registry import match_preparation
            n=r['native'];ref=n['preparation_manifest'];prep=read(check_binding(ref))
            item=match_preparation(u,prep,manifest_sha256=ref['sha256'])
            channel=next((c for c in item['channels'] if c['semantic_target']==r['target']),{})
            require(channel.get('acquisition_stratum')==n['acquisition_family'] and n.get('target')==r['target'],
                    'SCENARIO_CHECK_DONOR','Семейство съёмки расходится с исходной подготовкой.')
            require(prep['source_file_sha256']==r['source'],'SCENARIO_CHECK_DONOR','Другой физический CHECK-источник.')
        else:
            require(False,'SCENARIO_CHECK_DONOR','Нужен проверенный физический источник CHECK.')
        require(math.isclose(m['core_volume_um3'],_full_core_volume(u['grid']),
                    rel_tol=TOL['rtol'],abs_tol=TOL['atol']),
                'SCENARIO_CHECK_DONOR','Донор должен покрывать полный приобретённый CORE.')
        condition=_condition(u,(r.get('native') or {}).get('acquisition_family'))
        require(condition and r['family']==condition['family'] and condition==r['condition'],'SCENARIO_CHECK_DONOR','Изменились условия совместимости CHECK.')
    return value


def donor_registry(pins,project_id):
    result=[];groups=defaultdict(list)
    for ref in pins:
        package=validate_donor(read(check_binding(ref)))
        require(package['project_id']==project_id,'SCENARIO_CHECK_DONOR','CHECK-набор другого проекта.')
        for row in package['rows']:
            key=identity(row['condition'])
            result.append(dict(row,donor_group=key,transfer_status='MATCHED',transfer_reason=None,
                               state='OBSERVED',value_kind='OBSERVED',donor_sha256=ref['sha256']))
            groups[key].append(result[-1])
    for key,items in groups.items():
        require(len(items)==len({r['scene_id'] for r in items}),'SCENARIO_CHECK_DONOR','Повтор одной сцены CHECK в группе.')
    coefficients={}
    for row in influence(result):
        if row['k'] is not None and row['Ng']>0:coefficients[row['donor_group']]=row['k']
    return result,coefficients


def ratio_interval(lo_a,hi_a,lo_b,hi_b):
    if hi_b==0:return None,None,'UNDEFINED_DENOMINATOR'
    if hi_a==0:return 0.,0.,'ZERO_DENOMINATOR_CASE' if lo_b==0 else None
    if lo_b==0:return _result_ratio(lo_a,hi_b),None,'UNBOUNDED_UPPER'
    return _result_ratio(lo_a,hi_b),_result_ratio(hi_a,lo_b),None


def _safe(*values):
    require(all(_finite(v) for v in values),
            'SCENARIO_COEFFICIENT_OVERFLOW','Гипотеза вышла за численный диапазон.')


def sensitivity(recipe,rows,provenance,coefficients,*,included,admission=None):
    """Calculate count-only endpoints on exact compatible rosters."""
    spec=recipe['correction'];mode=spec['mode'];axis=recipe['count_rule'];depth=recipe['depth']
    expected=len(included);groups=defaultdict(list);factor={};channels=spec.get('channels',{})
    if mode==CHECK and admission is None:
        admission=list(applicability(recipe,rows,provenance,coefficients))
    matched={r['support_key']:r['k'] for r in admission or [] if r['k'] is not None}
    for row in rows:
        if not number(row[axis]) or not number(row['V']):continue
        target=row['target'];key=row['support_key'];groups[target].append(row)
        n=row[axis]
        if mode==USER and target in channels:
            x=channels[target];factor[key]=[n*x['k'],*(n*k for k in x['bounds'])]
        elif mode==CHECK and key in matched:
            factor[key]=[n*matched[key]]*3
        if key in factor:_safe(*factor[key])
    meta=dict(mode=mode,scenario_id=recipe['scenario_id'],depth=depth,count_rule=axis,domain=recipe['domain'],
        value_kind='SCENARIO_ESTIMATE',hypothesis_source=spec.get('reason'),expected_scenes=expected,
        coefficient_origin='USER_DECLARED_WITH_ARCHIVAL_CHECK_CONTEXT' if spec.get('archive_id') else
            'USER_DECLARED' if mode in (USER,MANUAL) else 'FROZEN_CHECK' if mode==CHECK else None,
        transfer_status='UNVALIDATED_HYPOTHESIS' if mode in (USER,MANUAL) else
            'MATCHED' if mode==CHECK and factor else 'UNSUPPORTED',
        excluded_endpoints=IMMUTABLE_ENDPOINTS, scientific_qualification=False)

    def summarize(target,group):
        eligible=[r for r in group if r['support_key'] in factor]
        obs=total(group,axis) if group else 0 if not expected else None
        V=total(group,'V') if group else 0 if not expected else None
        origin=channels.get(target)
        corrected=lo=hi=None
        reason='COUNT_CORRECTION_OFF' if mode==OFF else 'NO_MATCHED_CHECK_GROUP' if mode==CHECK else 'CHANNEL_HYPOTHESIS_UNAVAILABLE'
        if mode==MANUAL:
            if depth!=DEPTHS[0]:reason='UNSUPPORTED_AGGREGATE_ERROR_RANGE_40'
            elif origin and obs is not None:
                if obs<origin['u'][1]:
                    reason='COUNT_ERROR_RANGE_OUTSIDE_OBSERVED_ROSTER'
                else:
                    lo=obs-origin['u'][1]+origin['m'][0];hi=obs-origin['u'][0]+origin['m'][1]
                    corrected=(lo+hi)/2.;eligible=group;reason=None
        elif eligible:
            try:
                corrected,lo,hi=(math.fsum(factor[r['support_key']][j] for r in eligible) for j in range(3))
            except OverflowError as e:
                raise RouteError('SCENARIO_COEFFICIENT_OVERFLOW','Сумма вышла за численный диапазон.') from e
            reason=None if len(eligible)==len(group)==expected else 'PARTIAL_MATCHED_SUPPORT'
        if corrected is not None:_safe(corrected,lo,hi)
        Vstar=total(eligible,'V')
        Nstar=total(eligible,axis)
        return dict(target=target,N_observed=obs,V_observed=V,N_matched_observed=Nstar,V_matched=Vstar,
            density_observed=ratio(obs,V,1e9),density_matched_observed=ratio(Nstar,Vstar,1e9),
            N_scenario=corrected,N_interval=[lo,hi] if lo is not None else None,
            density_scenario=_result_ratio(corrected,Vstar,1e9),matched_scenes=[r['scene_id'] for r in eligible],
            numeric_scenes=len(eligible),volume_coverage=ratio(Vstar,V),k=ratio(corrected,Nstar),
            formula='Σ(a_s·k_s·N_s)' if mode in (USER,CHECK) and depth==DEPTHS[1] else
                'Σ(k_s·N_s)' if mode in (USER,CHECK) else 'N−u+m' if mode==MANUAL else None,
            point_origin='MIDPOINT_OF_DECLARED_COUNT_RANGE' if mode==MANUAL and corrected is not None else None,
            state='PARTIAL' if corrected is not None and len(eligible)<expected else
                'ESTIMATED' if corrected is not None else 'OFF' if mode==OFF else 'UNSUPPORTED',
            reason=reason)

    singles={}
    for target in TARGETS:
        result=summarize(target,groups[target]);singles[target]=result
        yield dict(meta,kind='CHANNEL',**result) | ({'transfer_status':'UNSUPPORTED'} if mode==CHECK and result['N_scenario'] is None else {})
    for pair,pairs in paired_supports(rows,axis):
        left,right=pair
        all_a,all_b=([p[i] for p in pairs] for i in range(2))
        matching=[(a,b) for a,b in pairs if a['support_key'] in factor and b['support_key'] in factor]
        if mode==MANUAL and all_a and len(pairs)==len(groups[left])==len(groups[right]):
            matching=pairs
        if mode==MANUAL and matching:
            a,b=singles[left],singles[right]
        else:
            a,b=(summarize(t,[p[i] for p in matching]) for i,t in enumerate(pair))
        v=total([p[0] for p in matching],'V')
        u=math.fsum(q['V']-q['Vm'] for _,q in matching) if matching else None
        na,nb=a['N_scenario'],b['N_scenario'];delta=na-nb if number(na) and number(nb) else None
        obs_a,obs_b=total(all_a,axis),total(all_b,axis)
        interval=ratio_bounds=None;interval_reason=None
        if a['N_interval'] and b['N_interval']:
            lo,hi=a['N_interval'];lb,hb=b['N_interval']
            interval=[lo-hb,hi-lb];_safe(*interval)
            l,h,interval_reason=ratio_interval(lo,hi,lb,hb)
            ratio_bounds=[l,h]
        yield dict(dict(meta,transfer_status='UNSUPPORTED') if mode==CHECK and delta is None else meta,kind='PAIR',target=left+'/'+right,N_A_observed=obs_a,N_B_observed=obs_b,
            ratio_observed=ratio(obs_a,obs_b),ratio_matched_observed=ratio(
                total([p[0] for p in matching],axis),total([p[1] for p in matching],axis)),
            N_A_scenario=na,N_B_scenario=nb,delta_scenario=delta,delta_interval=interval,
            N_A_matched_observed=total([p[0] for p in matching],axis),
            N_B_matched_observed=total([p[1] for p in matching],axis),
            ratio_scenario=_result_ratio(na,nb),ratio_interval=ratio_bounds,interval_reason=interval_reason,
            residual_ratio=_result_ratio(_result_ratio(na,u),_result_ratio(nb,v)),V_matched=v,U_measured=u,
            matched_scenes=[p[0]['scene_id'] for p in matching],numeric_scenes=len(matching),
            state='PARTIAL' if delta is not None and len(matching)<expected else
                'ESTIMATED' if delta is not None else 'OFF' if mode==OFF else 'UNSUPPORTED',
            reason=a['reason'] or b['reason'] or ('ZERO_COUNT_DENOMINATOR' if nb==0 else None))


def main():
    import argparse
    from .analysis_contracts import atomic_json
    parser=argparse.ArgumentParser(description='Закрепить донор из сохранённых CHECK-оценок')
    parser.add_argument('--inputs',required=True)
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    value=read(args.inputs);target=Path(args.output)
    require(not target.exists(),'SCENARIO_CHECK_DONOR','Выберите новый файл регистрации.')
    donor=donor_from_evaluations(value['project_id'],value['roster'],value['evaluations'],authority=value['authority'])
    atomic_json(target,donor)
    print(donor['id'])


if __name__=='__main__':main()
