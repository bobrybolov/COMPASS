"""Report-only annexes derived from frozen evidence, with no inference or CHECK selection."""
from collections import Counter, defaultdict
from itertools import product
import math
from pathlib import Path
import shutil

from .analysis_contracts import (TARGETS, RouteError, check_binding, file_binding, identity, inside,
                                 iter_rows, read, require, verify_commit, verify_sealed)
from .analysis_dataset_math import DEPTHS, FILTERS, kept, number, ratio, sample
from .analysis_contrasts import upstream_summary, xy_mode
from .analysis_model_pairs import weight_effects
from .comparison_contracts import ARMS


def _score_rows(checks):
    for item in checks:
        binding=identity(item)
        for name in ('AP50','AP75'):
            metrics=item['metrics'];score=metrics.get('metrics',{}).get(name) or {}
            tp,fp,fn=(score.get(key) for key in ('TP','FP','FN'))
            pred,gt=metrics.get('N_pred'),metrics.get('N_GT')
            if all(type(v) is int for v in (tp,fp,fn,pred,gt)):
                require((pred,gt)==(tp+fp,tp+fn),'DATASET_CHECK_COUNT','CHECK: TP/FP/FN не согласованы.')
            topology=metrics.get('topology') or {}
            yield dict(scene_id=item['scene_id'],target=item['target'],mode=xy_mode(item['mode']),
                method=item['method'],metric_id=name,value=score.get('value'),TP=tp,FP=fp,FN=fn,
                denominator=score.get('denominator'),precision=score.get('precision'),recall=score.get('recall'),
                N_pred=pred,N_GT=gt,count_error=metrics.get('count_error'),
                absolute_count_error=metrics.get('absolute_count_error'),source_id=binding,
                state='OBSERVED' if number(score.get('value')) else 'UNSUPPORTED',
                reason=score.get('reason') or (None if number(score.get('value')) else 'CHECK_SCORE_UNAVAILABLE'),
                **{k:topology.get(k) for k in ('N_split_GT','N_merge_pred','VI_split_bits','VI_merge_bits')})


def _check_groups(scores, expected_scenes):
    groups=defaultdict(list)
    for r in scores:
        groups[r['target'],r['mode'],r['method'],r['metric_id']].append(r)
    for (target,mode,method,metric),rows in sorted(groups.items()):
        require(len({r['scene_id'] for r in rows})==len(rows),'DATASET_CHECK_ROSTER','Неоднозначные CHECK-предсказания.')
        valid=[r for r in rows if all(type(r[x]) is int for x in ('TP','FP','FN'))]
        ap=[r for r in rows if number(r['value'])]
        total=lambda key:sum(r[key] for r in valid) if valid else None
        tp,fp,fn=(total(key) for key in ('TP','FP','FN'))
        pred,gt=(tp+fp,tp+fn) if valid else (None,None)
        numeric_denominator=sum(r['TP']+r['FP']+r['FN'] for r in valid)
        yield dict(target=target,mode=mode,method=method,metric_id=metric,
            state='OBSERVED' if ap else 'UNSUPPORTED',reason=None if ap else 'CHECK_AP_UNAVAILABLE',
            expected=expected_scenes,numeric=len(ap),count_numeric=len(valid),TP=tp,FP=fp,FN=fn,N_pred=pred,N_GT=gt,
            macro=sample(r['value'] for r in ap)['mean'],micro=ratio(tp,numeric_denominator) if gt else None,
            micro_denominator=numeric_denominator,
            precision=ratio(tp,pred),recall=ratio(tp,gt),
            count_error=fp-fn if valid else None,scene_ids=[r['scene_id'] for r in valid],
            source_ids=[r['source_id'] for r in rows],scope='FROZEN_CHECK_NO_SELECTION')


def _bias(checks):
    th=[r for r in checks if r['target']=='488_soma' and r['mode']=='ADAPTIVE' and r['metric_id']=='AP50']
    ne=[r for r in checks if r['target']=='647_soma' and r['mode']=='ADAPTIVE' and r['metric_id']=='AP50']
    if len(th)!=1 or len(ne)!=1 or th[0]['scene_ids']!=ne[0]['scene_ids'] or not th[0]['scene_ids']:
        return dict(state='MISSING',reason='EXACT_PAIRED_ADAPTIVE_CHECK_COUNTS_REQUIRED')
    a,b=th[0],ne[0]
    dgt=a['N_GT']-b['N_GT'];dp=a['N_pred']-b['N_pred'];err=a['count_error']-b['count_error']
    require(dp==dgt+err,'DATASET_CHECK_COUNT','Нарушено разложение разности CHECK.')
    return dict(state='OBSERVED',GT_difference=dgt,prediction_difference=dp,bias_difference=err,
                AF488=a,AF647=b,scope='CHECK_DIAGNOSTIC_NO_TRANSFER_TO_PROJECT')


def _window_rows(plan, upstream):
    units={(u['scene_id'],u['target']):u for u in plan['units']}
    current={}
    for profile in upstream['window_contrasts']:
        for source in profile.get('sources',[]):
            for row in source['rows']:
                key=(row['scene_id'],profile['target']);unit=units.get(key)
                native=(unit or {}).get('native') or {};binding=native.get('file') or {}
                compatible=bool(unit and binding.get('sha256')==source.get('source_sha256')
                    and native.get('source_z')==source['full_source_z']
                    and unit['grid']['core_source_z']==source['core_source_z']
                    and set(source['core_source_z'])<=set(source['full_source_z']) and not source.get('input_reason'))
                if not unit:continue
                require(key not in current,'DATASET_Z_ROSTER','Неоднозначный текущий рейтинг сцены.')
                current[key]=dict(row,target=key[1],Q_profile=source['Q_profile'],scope='P18_CURRENT',
                    source_id=identity(source),planes=source['planes'],full_source_z=source['full_source_z'],
                    core_source_z=source['core_source_z'],retained_depth_fraction=source['retained_depth_fraction'],
                    raw_signal_retained_fraction=source.get('raw_signal_retained_fraction'))
                if not compatible:
                    current[key].update(H_full=None,H_window=None,delta_H=None,state='STALE',reason='P18_SOURCE_OR_WINDOW_CHANGED')
    history={}
    for upstream_row in plan['upstream']:
        saved=upstream_row.get('published_history') or {}
        for row in saved.get('rows',[]):
            key=(row['scene_id'],row['target']);unit=units.get(key)
            if unit is None:continue
            require(key not in history,'DATASET_Z_ROSTER','Неоднозначный исторический рейтинг.')
            native=unit.get('native') or {};plane_ids=[p.get('source_z') for p in row.get('planes',[])]
            valid=(row['source_unit_key']==unit['key'] and row['core_source_z']==unit['grid']['core_source_z']
                   and row['full_source_z']==native.get('source_z') and plane_ids==row['full_source_z']
                   and row['source_sha256']==(native.get('file') or {}).get('sha256')
                   and set(row['core_source_z'])<=set(plane_ids)
                   and all(p.get('score_profile')==row['Q_profile'] for p in row['planes']))
            available=valid and number(row['Q_full']) and number(row['Q_window'])
            history[key]=dict(row,state='HISTORICAL_CONTEXT' if available else 'MISSING',
                scope='HISTORICAL_CONTEXT',reason='PRESERVED_ORIGINAL_SCREENING_PROFILE_AND_QUALIFICATION' if available
                else 'HISTORICAL_SOURCE_OR_PAIRED_SCORE_UNAVAILABLE',ranking=saved.get('ranking'),
                H_full=row['Q_full'] if available else None,H_window=row['Q_window'] if available else None,
                retained_depth_fraction=ratio(len(row['core_source_z']),len(row['full_source_z'])),
                source_id=identity(row))
    for key in sorted(units):
        yield current.get(key,dict(scene_id=key[0],target=key[1],scope='P18_CURRENT',state='MISSING',
            reason='QUALIFIED_TERMINAL_PAIRED_RATINGS_NOT_REGISTERED',Q_profile=None,H_full=None,H_window=None))
        if key in history:yield history[key]


def _curves(windows, scope, cohorts):
    groups=defaultdict(list)
    for r in windows:
        groups[r['scope'],r['target'],r.get('Q_profile')].append(r)
    # A common three-channel roster is a further restriction; the scoring
    # profiles and scores themselves remain separate by channel.
    joint=defaultdict(dict)
    for r in windows:
        if number(r['H_full']) and number(r['H_window']):joint[r['scope'],r['scene_id']][r['target']]=r
    for (origin,target,profile),rows in list(groups.items()):
        eligible={scene for (src,scene),channel_rows in joint.items()
                  if src==origin and set(channel_rows)==set(TARGETS)}
        for subset in ('CHANNEL','COMMON_THREE_CHANNELS'):
            base=[r for r in rows if subset=='CHANNEL' or r['scene_id'] in eligible]
            for cohort,roster in scope.items():
                admitted=[r for r in base if r['scene_id'] in roster and number(r['H_full']) and number(r['H_window'])]
                m=len(admitted)
                for t in range(101) if m else (None,):
                    f={r['scene_id'] for r in admitted if r['H_full']>=t}
                    w={r['scene_id'] for r in admitted if r['H_window']>=t};scenes={r['scene_id'] for r in admitted}
                    yield dict(scope=origin,target=target,Q_profile=profile,subset=subset,cohort=cohort,
                        cohort_id=cohorts[cohort],threshold=t,M=m,K_full=len(f),K_window=len(w),
                        full_fraction=ratio(len(f),m),window_fraction=ratio(len(w),m),ER=ratio(len(w),len(f)),
                        delta_pp=ratio(len(w)-len(f),m,100),gained=sorted(w-f),lost=sorted(f-w),
                        stable_high=sorted(f&w),stable_low=sorted(scenes-(f|w)),low_support=0<len(f)<5,
                        state=('HISTORICAL_CONTEXT' if origin=='HISTORICAL_CONTEXT' else 'OBSERVED') if m else 'MISSING',
                        reason='ZERO_REFERENCE' if m and not f else None if m else 'NO_QUALIFIED_PAIRED_Q',
                        source_ids=[r['source_id'] for r in admitted])


def _cross(plan, request, objects, save, boundary):
    root=Path(request['source'])
    object_index={(o['source_unit_key'],o['id']):o for o in objects}
    units=defaultdict(dict)
    for u in plan['units']:units[u['analysis_group'],u['scene_id']][u['target']]=u
    state=[];signal=[];links=[]
    for (group,scene),by in sorted(units.items()):
        boundary();folder=root/'cross-channel'/identity(dict(group=group,scene=scene))
        if not (folder/'commit.json').is_file():
            state.append(dict(scene_id=scene,state='MISSING',reason='CROSS_CHANNEL_COMMIT_UNAVAILABLE'));continue
        binding=dict(plan_id=plan['id'],unit_commits={u['key']:request['unit_commits'][u['key']] for u in by.values()})
        proof=verify_commit(folder,binding=binding,kind='CROSS')
        summary=verify_sealed(read(folder/'summary.json'))
        state.append(dict(scene_id=scene,source_id=proof['id'],
                          **{k:v for k,v in summary.items() if k not in ('scene_id','tables','folder')}))
        for table,sink in (('TH_in_NeuN',signal),('associations',links)):
            if table not in summary['tables']:continue
            for row in iter_rows(folder,summary['tables'][table]):
                label=row.get('neun_id',row.get('soma_id'))
                unit=by['647_soma'];obj=object_index.get((unit['key'],label))
                participants=[obj] if obj else []
                if table=='associations':
                    nu=by['DAPI_nucleus'];nucleus=object_index.get((nu['key'],row['nucleus_id']))
                    if nucleus:participants.append(nucleus)
                exact=[f for f in FILTERS if participants and all(kept(o,f) for o in participants)]
                focus=participants[0] if participants else {}
                sink.append(dict(row,scene_id=scene,source_id=proof['id'],
                    source_unit_key=focus.get('source_unit_key'),object_key=focus.get('object_key'),
                    supported_filters=exact,measurement_scope='SAVED_OBSERVED_CONTEXT'))
    save('CROSS_READINESS',state);save('TH_IN_NEUN',signal);save('NEUN_DAPI_LINKS',links)


def _spatial(plan, request, save, boundary):
    from .analysis_spatial_contracts import TABLES, validate_result
    status=[];available=[]
    units={u['key']:u for u in plan['units']}
    for pin in request.get('spatial',[]):
        boundary();manifest=Path(pin['path']);folder=manifest.parent.parent
        try:
            check_binding(pin);check_binding(pin['commit'])
            p,r=validate_result(folder)
            require(p['project_id']==plan['project_id'],'DATASET_SPATIAL_SOURCE','Чужой пространственный результат.')
            for key,expected in p['inputs'].items():
                boundary()
                v=verify_sealed(read(folder/'inputs'/key/'input.json'),'compass.analysis-spatial-input/1')
                require(v['id']==expected and key in units and v['source_unit_id']==identity(units[key])
                    and v.get('original_result_id')==request['inputs']['units'][key]['result_sha256'],
                    'DATASET_SPATIAL_SOURCE','Пространственные входы относятся к другим измерениям.')
            src=p.get('source_plan_id')
            if src is None:
                req=verify_sealed(read(folder/'request.json'),'compass.analysis-spatial-request/1')
                src=req['source_plan_id']
        except (OSError,RouteError) as error:
            status.append(dict(run_id=folder.name,state='STALE',reason=getattr(error,'code',type(error).__name__)));continue
        role='OBSERVED_FIELDS' if not p['configuration']['B'] else 'CONDITIONAL_MODEL_REFERENCE'
        available.append((folder,r,role))
        status.append(dict(run_id=folder.name,state='OBSERVED',source_plan=src,role=role,
            roster=p['scene_ids'],cohort_id=p['cohort']['id'],configuration=p['configuration'],
            result_id=r['id'],table_names=['SPATIAL_'+table for table in TABLES]))
    for table in TABLES if available else ():
        def inputs():
            for folder,r,role in available:
                # Prefer the complete observed roster for non-simulation
                # tables. A one-scene simulation contributes its own reference.
                if role=='CONDITIONAL_MODEL_REFERENCE' and table not in ('SIMULATION_SUMMARY','HYPOTHESES') and any(
                        v[2]=='OBSERVED_FIELDS' for v in available):
                    continue
                for i,row in enumerate(iter_rows(folder/'result',r['tables'][table])):
                    if i%256==0:boundary()
                    yield dict(row,spatial_run_id=folder.name,spatial_role=role)
        save('SPATIAL_'+table,inputs())
    if not status:
        status.append(dict(state='MISSING',reason='COMPATIBLE_SPATIAL_RESULT_NOT_REGISTERED'))
    save('SPATIAL_READINESS',status)

def annexes(plan,request,supports,objects,scope,cohorts,retention,save,boundary):
    up=upstream_summary(plan);checks=up['CHECK'];scenes=sorted({r['scene_id'] for r in checks})
    check_expected=4
    save('CHECK_PREDICTIONS',(dict(row,source_id=identity(row)) for row in checks))
    scores=list(_score_rows(checks));groups=list(_check_groups(scores,check_expected))
    save('CHECK_SCORES',scores);save('CHECK_AGGREGATES',groups);save('CHECK_BIAS',[_bias(groups)])
    save('CHECK_BASE_FT',weight_effects(checks))
    save('XY_ROLE_AVAILABILITY',(dict(scene_id=scene,target=t,mode=mode,
        count=len(known),state='OBSERVED' if known else 'MISSING',
        reason=None if known else 'COMPATIBLE_CHECK_PREDICTION_NOT_REGISTERED',
        source_ids=[identity(r) for r in known])
        for scene,t,mode in product(scenes,TARGETS,('BASE','ADAPTIVE','FIXED_100','INTERMEDIATE','BASE_RAW'))
        for known in [[r for r in checks if (r['scene_id'],r['target'],xy_mode(r['mode']))==(scene,t,mode)]]))
    save('CHECK_ROSTER',(dict(scene_id=scene,target=target,role='CHECK',expected=check_expected,
        prediction_count=sum((r['scene_id'],r['target'])==(scene,target) for r in checks),
        status='REPORTED_ARCHIVE') for scene,target in product(scenes,TARGETS)))
    from .analysis_dataset_abc import evaluate,xy_evidence,xy_tables
    cells,abc_pairs=evaluate(plan,request,scenes,scope,cohorts,boundary)
    save('ABC_CELLS',cells);save('ABC_PAIRS',abc_pairs)
    save('ABC_COVERAGE',(dict(scope=scope_name,target=t,arm=arm,
        ready=sum(r['state']=='OBSERVED' for r in subset),expected=4 if scope_name=='CHECK' else len(subset),
        state='OBSERVED' if any(r['state']=='OBSERVED' for r in subset) else 'MISSING',
        reason=None if any(r['state']=='OBSERVED' for r in subset) else 'EXACT_P17_PREDICTIONS_REQUIRED')
        for scope_name,t,arm in product(('CHECK','PROJECT'),TARGETS,ARMS)
        for subset in [[r for r in cells if (r['scope'],r['target'],r['arm'])==(scope_name,t,arm)]]))
    xy_cells,xy_pairs,xy_summary=xy_tables(xy_evidence(plan,request,boundary=boundary),scenes)
    save('XY_ABC_CELLS',xy_cells);save('XY_ABC_PAIRS',xy_pairs);save('XY_ABC_SUMMARY',xy_summary)
    from .analysis_dataset_supplements import status
    save('EVIDENCE_READINESS',status(plan,request))
    save('MODEL_FACTORIAL',up['factorial']['rows'])
    save('MODEL_PROVENANCE',(dict(unit_key=u['key'],**{k:u.get(k) for k in (
        'scene_id','target','project_id','source_file_id','generation_id','role','analysis_group','mode','route','method','grid',
        'variant','model_sha256','prepared_input_sha256','preparation_sha256','profile_sha256','runtime',
        'upstream','native','labels','support','inference_profile_sha256','model_input_contract_sha256',
        'observed_support_authority','assembly_diagnostics','assembly_graph_files')},
        **{k:u[k] for k in ('preparation_policy_sha256','common_set_id','common_operator_id','target_scope','channel_release_id','check_receipt_id','check_qualification','admission_p10_reference_id','qualified_target_scope') if u.get(k)},
        **({'p10_reference_id':plan['profiles']['guard']['id']} if plan['profiles'].get('guard') else {}),
        **({'environment_kind':u['environment_kind']} if u.get('target_scope') else {})) for u in plan['units']))
    windows=list(_window_rows(plan,up));save('P18_WINDOWS',windows)
    save('P18_CURVES',_curves(windows,scope,cohorts))
    _cross(plan,request,objects,save,boundary)
    _spatial(plan,request,save,boundary)


def frozen_clusters(plan,request,objects,supports,scope,cohorts,folder,save,boundary):
    from .analysis_clusters import DEFAULT_PYTHON, apply_clusters, fit_clusters, read_model
    from .analysis_features import feature_rows
    source=Path(request['source']);previous=source/'clusters.json'
    saved=verify_sealed(read(previous))['rows'] if previous.is_file() else []
    models=[];assignments=[];lost=[];summaries=[]
    groups={u['analysis_group'] for u in plan['units']}
    reference=plan['profiles'].get('cluster_reference_group') or (next(iter(groups)) if len(groups)==1 else None)
    source_rows=defaultdict(list)
    for o in objects:source_rows[o['target']].append(o)
    support_index=defaultdict(list)
    for r in supports:
        if r['depth']==DEPTHS[0]:
            support_index[r['target'],r['domain']].append(r)
    profiles=plan['profiles']
    for target in TARGETS:
        candidates=source_rows[target]
        for joint in (False,True):
            mode='MORPHOLOGY_FLUORESCENCE' if joint else 'MORPHOLOGY'
            families=sorted({o.get('acquisition_family') for o in candidates if o.get('acquisition_family')}) if joint else [None]
            for family in families or [None]:
                boundary();input_rows=[o for o in candidates if not joint or o.get('acquisition_family')==family]
                ref_rows=[o for o in input_rows if o['analysis_group']==reference]
                axis=dict(target=target,mode=mode,family=family,reference_group=reference)
                matching=[p for p in saved if p['target']==target and p['mode']==mode and p.get('model')]
                path=None;model=None;binding_method=None
                try:
                    explicit=(profiles.get('cluster_models') or {}).get(target+':'+mode)
                    candidates_paths=([check_binding(explicit)] if explicit else [])+[Path(p['model']) for p in matching]
                    for candidate in candidates_paths:
                        if not candidate.is_file():continue
                        current=read_model(candidate)
                        ref=current['binding']['reference']
                        if (current.get('target')==target and current.get('feature_mode')==mode and
                            (not joint or current.get('acquisition_families')==[family]) and
                            (explicit or (ref.get('cohort_id')==request['baseline_cohort_id'] and
                                          ref.get('analysis_group')==reference))):
                            path=candidate;model=current;binding_method='FROZEN_REFERENCE';break
                    target_dir=Path(folder)/'models'/identity(axis)
                    if model is None:
                        require(reference and (family or not joint) and profiles.get('cluster_fit_policy')!='FROZEN_ONLY',
                                'CLUSTER_REFERENCE_NOT_REGISTERED','Нет пригодного единственного reference.')
                        f=feature_rows(ref_rows,target,joint=joint,reference=True)
                        model=fit_clusters(f,dict(cohort_id=cohorts['ALL_EXPECTED'],analysis_group=reference,
                            role='PROJECT_DESCRIPTIVE_NOT_INDEPENDENT_CHECK'),destination=target_dir,
                            python=profiles.get('cluster_python',DEFAULT_PYTHON),boundary=boundary,
                            resource_budget=plan['resources'])
                        path=target_dir/'cluster-model.json';binding_method='FIT_ON_FROZEN_ALL_EXPECTED'
                    app=apply_clusters(feature_rows(input_rows,target,joint=joint,
                        definitions=model.get('selected_features')),path)
                    if path.parent!=target_dir:
                        commit=verify_commit(path.parent,kind='CLUSTER',binding=model['binding'])
                        for name in (*commit['files'],'commit.json'):
                            dest=inside(target_dir,name);dest.parent.mkdir(parents=True,exist_ok=True)
                            shutil.copyfile(inside(path.parent,name),dest)
                    rel=str((target_dir/'cluster-model.json').relative_to(folder))
                    models.append(dict(axis,state=model['state'],reason=model.get('reason'),model_id=model['id'],
                        model_path=rel,model_sha256=file_binding(target_dir/'cluster-model.json')['sha256'],
                        numeric=app['assigned'],expected=app['expected'],binding_method=binding_method,
                        K=model.get('K'),profiles=model.get('profiles'),PCA_explained_variance=model.get('PCA_explained_variance'),
                        BIC=model.get('BIC'),stability=model.get('stability'),selected_features=model.get('selected_features')))
                    by_object={r['object_key']:r for r in app['rows']}
                    assignments.extend(dict(axis,**r) for r in app['rows'])
                    lost.extend(dict(axis,**r) for r in app['lost'])
                    for cohort,roster in scope.items():
                        for domain in ('CORE','GUARD','EDGE','COMMON_ROI','T_COMMON'):
                            rr=[r for r in input_rows if r['scene_id'] in roster and (r['domains'].get(domain) or {}).get('P10')]
                            for filt in FILTERS:
                                chosen=[r for r in rr if kept(r,filt)]
                                counts=Counter(by_object[r['object_key']]['component'] for r in chosen if r['object_key'] in by_object)
                                ss=[r for r in support_index[target,domain] if r['scene_id'] in roster and r['filter']==filt
                                    and r['V'] is not None and (not joint or r['family']==family)]
                                v=math.fsum(r['V'] for r in ss) if ss else None
                                for component in range(model.get('K',0)):
                                    n=counts[component]
                                    summaries.append(dict(axis,cohort=cohort,cohort_id=cohorts[cohort],domain=domain,
                                        filter=filt,model_id=model['id'],component=component,N=n,V_um3=v,
                                        expected=len(chosen),assigned=counts.total(),fraction=ratio(n,counts.total()),
                                        density=ratio(n,v,1e9),source_ids=[r['support_key'] for r in ss]))
                except (OSError,RouteError) as error:
                    reason=getattr(error,'code',type(error).__name__)
                    if reason in ('ANALYSIS_CLUSTER_RAM','ANALYSIS_CLUSTER_SWAP','ANALYSIS_CLUSTER_LIMIT'):raise
                    models.append(dict(axis,state='UNSUPPORTED',reason=reason,expected=len(input_rows),numeric=0))
    save('CLUSTER_MODELS',models);save('CLUSTER_ASSIGNMENTS',assignments)
    save('CLUSTER_LOST',lost);save('CLUSTER_POPULATIONS',summaries)
