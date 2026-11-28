"""T55 typed research views from validated immutable P19/T53/T54 records.

No fitting, array access, significance testing or checkpoint selection occurs here.
"""
from __future__ import annotations
import math
from .core import RouteError,identity
from . import experiment as p12
from .transfer_metrics import paired_summary

SCHEMA='czi-route.research-report-data/1'
VIEW_PROFILE='T55_TYPED_VIEW_V3'
VIEW_PROFILES=('T55_TYPED_VIEW_V2',VIEW_PROFILE)
ALL_TARGETS='ALL_TARGETS'
TARGETS=('488_soma','647_soma','DAPI_nucleus')
PROCEDURE='PIPELINE_PROCEDURE_TRANSFER'
EXACT='EXACT_CHECKPOINT_TEST'
HANDLERS={f'E{i}':name for i,name in enumerate((
    'ModelFitMembershipRows','ExistingModelTransferRows','LOPOProjectPairRows',
    'LOPOProjectDeltaRows','LOTOProjectPairRows','LOEOProjectPairRows',
    'GeneralizationErrorRows','GeneralizationStratumRows','GeneralizationMeasurementBiasRows',
    'GeneralizationDomainCoverageRows','GeneralizationCoverageRows'),21)}
ERROR_MEASURES=('TP','FP','FN','precision','recall','N_GT','N_pred','split_fraction',
                'merge_per100_GT','VI_split_bits','VI_merge_bits')
BIAS_MEASURES=('count_error','guard_density_error','matched_log2V_bias','matched_q_difference')
DOMAIN_MEASURES=('weeks_after_exposure','treatment','grid_z_um','grid_y_um','grid_x_um',
                 'acquisition_batch','staining_batch','native_sampling','rating','size','contrast','depth')
LIMITS=[
 'Только инженерные SYN-результаты: полный Cellpose и научный T54 не квалифицированы.',
 'Готовность исследования отдельно от общего продуктового C. Outer-модели не подменяют его веса.',
 '42 внешних +84 внутренних =126 планируемых траекторий, а не126 выполненных обучений.',
 'Биологическая единица — проект. Folds, источники, объекты и повторные тесты не добавляют n.',
 'Повторное использование CHECK и неизвестное происхождение сохраняются; диагональ матрицы не определяет новизну.',
 'Полная сводка null при неполном составе; доступная подвыборка показана отдельно. Пропуск не равен0.',
 'FP отрицательных стеков участвуют в micro проекта; AP по стеку с пустой GT не определён.',
 'LOTO/LOEO отличаются и доменом, и числом обучающих проектов; причинный эффект домена не установлен.',
 'Нет p-values, биологических SEM/CI, вероятности OOD или выбора лучшей модели/маршрута по CHECK.',
 'E28 без frozen rating/cutpoint references недоступен; E29 count error на accuracy-домене не является guard density.',
 'Модельная SYN-сетка не подтверждает реальные параметры съёмки. Remote NOT_CONFIGURED; секреты не экспортируются.'
]


def describe_pairs(rows,expected_count):
    frozen=[r['frozen'] for r in rows if r.get('frozen') is not None]
    return dict(**paired_summary(rows,expected_count),minimum_frozen_AP=min(frozen) if frozen else None,
                unit='AP_difference',aggregation='EQUAL_PROJECT',scientific_qualified=False)


def specification():
    charts=[v for v in p12.read(p12.BASE/'chart_catalogue_v0_2.json') if v['id'] in HANDLERS]
    if [v['id'] for v in charts]!=list(HANDLERS):raise RouteError('RESEARCH_REPORT_CATALOGUE','Нужны все11 спецификаций E21–E31.')
    return charts


def inventory101():
    from .report_data import catalogue
    g,_=catalogue();e=p12.read(p12.BASE/'chart_catalogue_v0_2.json')
    ids=[v['chart_id'] for v in g]+[v['id'] for v in e]
    if len(ids)!=101 or set(ids)!={f'G{i:02}' for i in range(1,71)}|{f'E{i:02}' for i in range(1,32)}:
        raise RouteError('RESEARCH_REPORT_INVENTORY','Несогласованный реестр101представления.')
    return dict(view_ids=ids,bindings={'G':'report_data.chart_bindings','E01_E20':'experiment.build_payload','E21_E31':HANDLERS},
                qualification='INVENTORY_NOT_ALL_NUMERICAL_METHODS_QUALIFIED')


def _point(task,mode,metric=None,**extra):
    return dict(target=task['target'],scenario_id=task['scenario_id'],scenario_kind=task['scenario_kind'],
        project_id=task['test_project_id'],design_cell_id=task.get('test_design_cell'),biological_unit_id=task['biological_unit_id'],mode=mode,
        metric=metric,checkpoint_sha256=(task['model'] or {}).get('weights_sha256'),
        expected_sources=task['expected_sources'],**extra)


def _errors(commit,metric):
    """Project counts/precision/recall; topology remains explicitly source-level."""
    result=[]
    for arm in ('base','frozen'):
        counts=commit[arm]['metrics'][metric]['counts']
        ng=sum(s[arm]['N_GT'] for s in commit['source_rows']);np=sum(s[arm]['N_pred'] for s in commit['source_rows'])
        values=dict(counts or {},N_GT=ng,N_pred=np)
        values['precision']=counts['TP']/(counts['TP']+counts['FP']) if counts and counts['TP']+counts['FP'] else None
        values['recall']=counts['TP']/(counts['TP']+counts['FN']) if counts and counts['TP']+counts['FN'] else None
        for measure,value in values.items():
            result.append(dict(arm=arm,measure=measure,value=value,source_id=None,scope='PROJECT_MICRO',
                status='MEASURED_SYN_ONLY' if value is not None else 'UNDEFINED',
                reason=None if value is not None else 'GT_EMPTY' if measure=='recall' and not ng else 'EMPTY_DENOMINATOR',
                unit='ratio' if measure in ('precision','recall') else 'objects',N_GT=ng,N_pred=np))
        for source in commit['source_rows']:
            for measure in ERROR_MEASURES[7:]:
                value=source[arm]['topology'][measure]
                result.append(dict(arm=arm,measure=measure,value=value,source_id=source['source_id'],scope='SOURCE_DIAGNOSTIC_NOT_N',
                    status='MEASURED_SYN_ONLY' if value is not None else 'UNDEFINED',reason=None if value is not None else 'GT_EMPTY',
                    unit='bits' if measure.startswith('VI_') else 'per100_GT' if measure=='merge_per100_GT' else 'ratio',
                    N_GT=source[arm]['N_GT'],N_pred=source[arm]['N_pred']))
    return result


def derive(plan,inventory,evaluations,*,rid,title,created_at,bindings,registry,view_profile=VIEW_PROFILE):
    """evaluations[kind] contains a validated plan, summary and project commits."""
    if view_profile not in (None,*VIEW_PROFILES):raise RouteError('RESEARCH_REPORT_PROFILE','Неизвестная версия представлений отчёта.')
    metadata={p['design_cell_id']:p for p in registry}
    projects=[dict(p,treatment=metadata[p['design_cell_id']]['treatment'],weeks_after_exposure=metadata[p['design_cell_id']]['weeks_after_exposure']) for p in plan['catalog']['rows']]
    by_project={p['project_id']:p for p in projects if p['project_id'] is not None};by_design={p['design_cell_id']:p for p in projects}
    if len(projects)!=8 or len(by_design)!=8:raise RouteError('RESEARCH_REPORT_PROJECTS','Нужны8различных проектных ячеек.')
    tables={k:[] for k in HANDLERS};cases={};commits={};lineages={};models={};provenance_records={}
    model_rows=inventory['rows'] if inventory else []
    for row in model_rows:
        if row['model']:
            h=row['model']['weights_sha256'];item=dict(row)
            if h in models and (models[h]['target'],models[h]['train_cells'])!=(row['target'],row['train_cells']):
                raise RouteError('RESEARCH_REPORT_MODEL_ALIAS','Один checkpoint имеет противоречивое происхождение.')
            models.setdefault(h,item)
    for mode,evaluation in evaluations.items():
        if mode not in (PROCEDURE,EXACT) or evaluation['plan']['kind']!=mode:raise RouteError('RESEARCH_REPORT_KIND','Несовпадающий режим результата.')
        for task in evaluation['plan']['tasks']:
            key=(mode,task['scenario_id'],task['target'],task['test_project_id'])
            if key in cases:raise RouteError('RESEARCH_REPORT_DUPLICATE','Одна оценка проекта повторяется.')
            cases[key]=task
        for value in evaluation['commits']:
            t=value['task'];key=(mode,t['scenario_id'],t['target'],t['test_project_id']);commits[key]=value
            h=value['lineage']['checkpoint_sha256']
            if h in lineages and lineages[h]!=value['lineage']:raise RouteError('RESEARCH_REPORT_LINEAGE','Противоречивый fit lineage одного checkpoint.')
            lineages[h]=value['lineage']
        for task in evaluation['plan']['tasks']:
            key=(mode,task['scenario_id'],task['target'],task['test_project_id']);commit=commits.get(key)
            record=dict(evaluation_id=evaluation['plan']['id'],task_id=task['id'],mode=mode,scenario_id=task['scenario_id'],
                target=task['target'],project_id=task['test_project_id'],biological_unit_id=task['biological_unit_id'],
                checkpoint_sha256=(task['model'] or {}).get('weights_sha256'),
                evaluation_manifest_sha256=bindings['evaluations'][mode]['manifest_sha256'],
                route=evaluation['plan']['route'],route_profile_sha256=identity(evaluation['plan']['route']),
                status='MEASURED_SYN_ONLY' if commit else 'NOT_RUN',reason=None if commit else task.get('reason') or 'NOT_RUN',lineage=commit['lineage'] if commit else None,
                runtime=commit['runtime'] if commit else None,code_runtime_sha256=identity(commit['runtime']) if commit else None,
                test_use_history=commit['test_use_history'] if commit else task['source_test_use_history'],
                sources=[{k:s[k] for k in ('source_id','arrays','actual_GT_array_sha256','declared_metadata_GT_id','truth_class',
                    'normalized_input_sha256','route_plan_sha256','normalization')} for s in commit['source_rows']] if commit else [],
                declared_sources=task['sources'],CHECK_released=False,scientific_qualified=False)
            provenance_records[identity(record)]=record
    # Procedure design is always the original42cells /72project outcomes.
    procedure_tasks=[]
    for cell in plan['cells']:
        model=next((r for r in model_rows if r['scenario_id']==cell['scenario_id'] and r['target']==cell['target']),None)
        for design in cell['excluded_cells']:
            project=next(p for p in projects if p['design_cell_id']==design)
            sources=project['targets'][cell['target']]['CHECK']
            task=dict(target=cell['target'],scenario_id=cell['scenario_id'],scenario_kind=cell['scenario_kind'],
                test_project_id=project['project_id'],test_design_cell=design,biological_unit_id=project['biological_unit_id'],
                model=None if not model else model['model'],expected_sources=None if sources is None else len(sources),
                reason='NO_CHECK_GT' if sources==[] else 'CHECK_SUPPORT_UNKNOWN' if sources is None else
                    'OUTER_MODEL_UNAVAILABLE' if not model or not model['model'] else 'T54_NOT_ATTACHED')
            procedure_tasks.append(cases.get((PROCEDURE,task['scenario_id'],task['target'],task['test_project_id']),task))
    if len(procedure_tasks)!=72:raise RouteError('RESEARCH_REPORT_DESIGN','Нарушен полный procedure design72.')
    pair_rows=[]
    for task in procedure_tasks:
        commit=commits.get((PROCEDURE,task['scenario_id'],task['target'],task['test_project_id']))
        for metric in ('AP50','AP75'):
            base=commit['base']['metrics'][metric]['value'] if commit else None
            frozen=commit['frozen']['metrics'][metric]['value'] if commit else None
            row=_point(task,PROCEDURE,metric,base=base,frozen=frozen,delta=None if base is None or frozen is None else frozen-base,
                value=None if base is None or frozen is None else 100*(frozen-base),unit='percentage_points',
                status='MEASURED_SYN_ONLY' if commit else 'UNAVAILABLE' if task.get('state')=='UNAVAILABLE' or not task['model'] else 'NOT_RUN',
                reason=None if commit else task.get('reason') or 'NOT_RUN',numeric_sources=len(commit['source_rows']) if commit else 0,
                novelty_class=commit['novelty_class'] if commit else 'UNKNOWN_OR_CONTAMINATED',
                test_use_history=commit['test_use_history'] if commit else by_design[task['test_design_cell']]['test_use_history'])
            pair_rows.append(row)
            ids=('E23','E24') if task['scenario_kind']=='LOPO' else ('E25',) if task['scenario_kind']=='LOTO' else ('E26',)
            for id in ids:tables[id].append(dict(row))
    # Actual checkpoint identity is deduplicated; missing expected models remain explicit.
    for cell in plan['cells']:
        registered=next((r for r in model_rows if r['scenario_id']==cell['scenario_id'] and r['target']==cell['target']),None)
        h=registered['model']['weights_sha256'] if registered and registered['model'] else None
        lineage=lineages.get(h)
        if h and any(r['checkpoint_sha256']==h for r in tables['E21']):continue
        for project in projects:
            pid=project['project_id']
            uses=[dict(mode=key[0],evaluation_id=evaluations[key[0]]['plan']['id'],status=v['test_use_history']) for key,v in commits.items()
                if v['lineage']['checkpoint_sha256']==h and v['task']['test_project_id']==pid]
            observed_history='SYN_REUSED_TEST_DATA' if any(v['status']=='SYN_REUSED_TEST_DATA' for v in uses) else uses[0]['status'] if uses else 'UNKNOWN'
            if lineage:
                roles=[name for name,field in [('GRADIENT','gradient_project_ids'),('INNER','inner_validation_project_ids'),
                    ('POLICY','policy_development_project_ids'),('REFERENCE','preparation_reference_fitting_project_ids')] if pid in lineage[field]]
                role='+'.join(roles) if roles else 'EXCLUDED_FROM_LOCAL_FIT'
            else:role='PLANNED_TRAIN' if project['design_cell_id'] in cell['train_cells'] else 'PLANNED_EXCLUDED'
            support=project['targets'][cell['target']]
            tables['E21'].append(dict(target=cell['target'],scenario_id=cell['scenario_id'],checkpoint_sha256=h,
                project_id=pid,design_cell_id=project['design_cell_id'],biological_unit_id=project['biological_unit_id'],role=role,
                status='FROZEN_LINEAGE_SYN' if lineage else 'PLANNED_MEMBERSHIP_ONLY',value=None,metric=None,mode=None,
                TRAIN_sources=None if support['TRAIN'] is None else len(support['TRAIN']),
                CHECK_sources=None if support['CHECK'] is None else len(support['CHECK']),
                test_use_history=observed_history,registered_test_use_history=project['test_use_history'],test_use_history_observations=uses,lineage=lineage,
                reason=None if lineage else 'ACTUAL_FIT_LINEAGE_NOT_ATTACHED'))
    for h,model in models.items():
        for project in projects:
            task=cases.get((EXACT,model['scenario_id'],model['target'],project['project_id']))
            commit=commits.get((EXACT,model['scenario_id'],model['target'],project['project_id']))
            for metric in ('AP50','AP75'):
                for arm in ('base','frozen'):
                    value=commit[arm]['metrics'][metric]['value'] if commit else None
                    tables['E22'].append(dict(target=model['target'],scenario_id=model['scenario_id'],checkpoint_sha256=h,
                        project_id=project['project_id'],design_cell_id=project['design_cell_id'],biological_unit_id=project['biological_unit_id'],mode=EXACT,metric=metric,
                        arm=arm,model_role='PAIRED_BASE_FOR_RESEARCH_PROFILE' if arm=='base' else 'EXISTING_RESEARCH_OUTER_CHECKPOINT',
                        value=value,unit='AP',status='MEASURED_SYN_ONLY' if value is not None else 'NOT_RUN',reason=None if value is not None else 'EXACT_TEST_NOT_ATTACHED',
                        novelty_class=commit['novelty_class'] if commit else 'UNKNOWN_OR_CONTAMINATED',
                        test_use_history=commit['test_use_history'] if commit else 'UNKNOWN',registered_test_use_history=project['test_use_history']))
    registered_models=plan['catalog']['model_registrations']
    for model in registered_models:
        for project in projects:
            pid=project['project_id'];fields=('gradient_project_ids','inner_validation_project_ids','policy_development_project_ids','preparation_reference_fitting_project_ids')
            role='UNKNOWN' if any(model.get(k) is None for k in fields) else 'DECLARED_SEEN_FIT' if any(pid in model[k] for k in fields) else 'DECLARED_EXCLUDED'
            tables['E21'].append(dict(target=model['channel'],scenario_id=model['model_id'],membership_key='REGISTRATION:'+model['model_id'],
                checkpoint_sha256=model['checkpoint_hash'],project_id=pid,design_cell_id=project['design_cell_id'],biological_unit_id=project['biological_unit_id'],
                role=role,status='DECLARED_MODEL_METADATA_ONLY_NOT_LOADED',model_role=model['role'],value=None,metric=None,mode=None,
                test_use_history=(model['prior_test_use_history'] or {}).get(pid,'UNKNOWN'),lineage=model,reason='NO_VERIFIED_CHECK_PREDICTIONS'))
    for declared in plan['transfer_matrix']:
        model=next(m for m in registered_models if (m['model_id'],m['channel'],m['checkpoint_hash'])==(declared['model_id'],declared['target'],declared['checkpoint_hash']))
        for metric in ('AP50','AP75'):
            tables['E22'].append(dict(target=declared['target'],scenario_id=declared['model_id'],checkpoint_sha256=declared['checkpoint_hash'],
                project_id=declared['test_project_id'],design_cell_id=declared['test_cell_id'],biological_unit_id=by_design[declared['test_cell_id']]['biological_unit_id'],
                mode=EXACT,metric=metric,arm='declared_'+model['role'],model_role=model['role'],value=None,unit='AP',status='DECLARED_MODEL_METADATA_ONLY_NOT_LOADED',
                reason='NO_VERIFIED_CHECK_PREDICTIONS',novelty_class=declared['novelty_class'],test_use_history=(model['prior_test_use_history'] or {}).get(declared['test_project_id'],'UNKNOWN')))
    for target in TARGETS:
        if not any(m['target']==target for m in models.values()) and not any(m['channel']==target and m['role']=='BASE_PREPARED' for m in registered_models):
            for project in projects:
                for metric in ('AP50','AP75'):
                    tables['E22'].append(dict(target=target,scenario_id='BASE_PREPARED_NOT_EVALUATED',checkpoint_sha256=None,project_id=project['project_id'],
                        biological_unit_id=project['biological_unit_id'],design_cell_id=project['design_cell_id'],mode=EXACT,metric=metric,arm='base_unavailable',model_role='BASE_PREPARED',
                        value=None,unit='AP',status='UNAVAILABLE',reason='NO_PAIRED_BASE_PREDICTIONS',novelty_class='UNKNOWN_OR_CONTAMINATED',test_use_history='UNKNOWN'))
        if any(m['channel']==target and m['role']=='COMMON_C_PRODUCT' for m in registered_models):continue
        for project in projects:
            for metric in ('AP50','AP75'):
                tables['E22'].append(dict(target=target,scenario_id='COMMON_PRODUCT_C',checkpoint_sha256=None,project_id=project['project_id'],
                    biological_unit_id=project['biological_unit_id'],design_cell_id=project['design_cell_id'],mode=EXACT,metric=metric,arm='common_C',model_role='COMMON_PRODUCT_C',
                    value=None,unit='AP',status='UNAVAILABLE',reason='COMMON_C_NOT_REGISTERED',novelty_class='UNKNOWN_OR_CONTAMINATED',test_use_history='UNKNOWN',registered_test_use_history=project['test_use_history']))
    # Diagnostic projections keep mode, project and source denominators distinct.
    diagnostic_tasks=[(PROCEDURE,t) for t in procedure_tasks]+[(EXACT,t) for key,t in cases.items() if key[0]==EXACT]
    for mode,task in diagnostic_tasks:
        key=(mode,task['scenario_id'],task['target'],task['test_project_id']);commit=commits.get(key)
        provenance=None if not commit else dict(lineage=commit['lineage'],runtime=commit['runtime'],test_use_history=commit['test_use_history'],
            sources=[{k:s[k] for k in ('source_id','actual_GT_array_sha256','normalized_input_sha256','route_plan_sha256','normalization')} for s in commit['source_rows']])
        for metric in ('AP50','AP75'):
            error_rows=_errors(commit,metric) if commit else [dict(arm=arm,measure=m,value=None,source_id=None,scope='UNAVAILABLE',status='NOT_RUN',reason=task.get('reason') or 'NOT_RUN',unit='unknown',N_GT=None,N_pred=None) for arm in ('base','frozen') for m in ERROR_MEASURES]
            for row in error_rows:tables['E27'].append(_point(task,mode,metric,**row,provenance=provenance))
        for stratum,bins,reason in [('rating',['[0,25)','[25,50)','[50,75)','[75,100]'],'FROZEN_WINDOW_RATING_UNAVAILABLE'),
            ('size',['BELOW_TRAIN_P25','TRAIN_P25_P75','ABOVE_TRAIN_P75'],'TRAIN_SIZE_CUTPOINT_REFERENCE_UNAVAILABLE'),
            ('contrast',['WEAK_TRAIN_P25','OTHER_SUPPORTED'],'QUALIFIED_RAW_GT_CONTRAST_REFERENCE_UNAVAILABLE'),
            ('depth',['UNREGISTERED_BINS'],'FROZEN_DEPTH_ANCHOR_BINS_UNAVAILABLE')]:
            for bin in bins:tables['E28'].append(_point(task,mode,stratum,bin=bin,value=None,unit='not_computed',status='UNAVAILABLE',reason=reason,
                stratum_cutpoint_reference_hash=None,N_GT=None))
        for arm in ('base','frozen'):
            for measure in BIAS_MEASURES:
                value=sum(s[arm]['count_error'] for s in commit['source_rows']) if commit and measure=='count_error' else None
                tables['E29'].append(_point(task,mode,measure,arm=arm,value=value,unit='objects' if measure=='count_error' else 'NOT_QUALIFIED',
                    status='MEASURED_SYN_ONLY' if value is not None else 'UNAVAILABLE',
                    reason=None if value is not None else 'T54_NOT_RUN' if not commit else 'QUALIFIED_GUARD_OR_MATCHED_MEASUREMENT_SUPPORT_UNAVAILABLE',
                    scope='FULL_VALID_SYN_ACCURACY_CORE_NOT_GUARD_DENSITY',TP_pairs=commit[arm]['metrics']['AP50']['counts']['TP'] if commit else None,
                    FP=commit[arm]['metrics']['AP50']['counts']['FP'] if commit else None,FN=commit[arm]['metrics']['AP50']['counts']['FN'] if commit else None,provenance=provenance))
        project=by_design[task['test_design_cell']]
        lineage=commit['lineage'] if commit else None
        train=[by_project[k] for k in lineage['gradient_project_ids']] if lineage else []
        for measure in DOMAIN_MEASURES:
            values=[None]
            if measure=='weeks_after_exposure':values=[project['weeks_after_exposure']]
            elif measure=='treatment':values=[project['treatment']]
            elif measure.startswith('grid_') and commit:
                axis={'grid_z_um':0,'grid_y_um':1,'grid_x_um':2}[measure];values=[s['frozen']['spacing_zyx_um'][axis] for s in commit['source_rows']]
            training_values=[p[measure] for p in train] if measure in ('weeks_after_exposure','treatment') else []
            for i,value in enumerate(values):tables['E30'].append(_point(task,mode,measure,value=value,unit='weeks' if measure=='weeks_after_exposure' else 'um' if measure.startswith('grid_') else 'category',
                status='SYN_METADATA' if value is not None else 'UNKNOWN',reason=None if value is not None else 'DESCRIPTOR_OR_TRAIN_RANGE_UNREGISTERED',
                source_id=commit['source_rows'][i]['source_id'] if commit and measure.startswith('grid_') else None,
                training_values=sorted(set(training_values)),training_range=[min(training_values),max(training_values)] if training_values and measure=='weeks_after_exposure' else None,
                meaning='SYN_MODEL_GRID_NOT_NATIVE_ACQUISITION' if measure.startswith('grid_') else 'REGISTERED_METADATA_ONLY',provenance=provenance))
    for cell in plan['cells']:
        tasks=[t for t in procedure_tasks if (t['scenario_id'],t['target'])==(cell['scenario_id'],cell['target'])]
        n=sum((PROCEDURE,t['scenario_id'],t['target'],t['test_project_id']) in commits for t in tasks)
        registered=next((r for r in model_rows if (r['scenario_id'],r['target'])==(cell['scenario_id'],cell['target'])),None)
        tables['E31'].append(dict(target=cell['target'],scenario_id=cell['scenario_id'],scenario_kind=cell['scenario_kind'],mode=PROCEDURE,metric=None,
            expected_projects=len(tasks),numeric_projects=n,available_model=bool(registered and registered['model']),
            actual_training_trajectories=registered['completed_trajectories'] if registered else 0,planned_training_trajectories=3,
            training_state=registered['state'] if registered else 'NOT_REQUESTED',
            status='SYN_COMPLETE' if n==len(tasks) else 'PARTIAL' if n else 'NOT_RUN' if registered and registered['model'] else 'UNAVAILABLE',
            value=n,reason=None if n==len(tasks) else 'INCOMPLETE_EXPECTED_PROJECT_COVERAGE',
            expected_CHECK_sources=sum(t['expected_sources'] for t in tasks) if all(t['expected_sources'] is not None for t in tasks) else None,
            numeric_CHECK_sources=sum(len(commits[(PROCEDURE,t['scenario_id'],t['target'],t['test_project_id'])]['source_rows']) for t in tasks if (PROCEDURE,t['scenario_id'],t['target'],t['test_project_id']) in commits),
            train_projects=cell['train_project_ids'],excluded_projects=cell['excluded_project_ids'],metadata_status=cell['metadata_status'],limitations=cell['reasons']))
    summaries=[]
    for kind in ('LOPO','LOTO','LOEO'):
        for target in TARGETS:
            for metric in ('AP50','AP75'):
                rows=[r for r in pair_rows if r['scenario_kind']==kind and r['target']==target and r['metric']==metric]
                summaries.append(dict(mode=PROCEDURE,scenario_kind=kind,target=target,metric=metric,**describe_pairs(rows,len(rows))))
    for view,rows in tables.items():
        for i,row in enumerate(rows):
            row.pop('provenance',None)
            if view_profile in VIEW_PROFILES and view=='E22' and row['arm'] in ('base','frozen'):
                anchor=row['checkpoint_sha256'];row['profile_anchor_checkpoint_sha256']=anchor
                row['model_sha256']=lineages[anchor]['base_tensor_sha256'] if row['arm']=='base' and anchor in lineages else anchor if row['arm']=='frozen' else None
                row['checkpoint_sha256']=row['model_sha256']
                if row['arm']=='base':row['novelty_class']='PAIRED_BASE_PROFILE_NOT_UNSEEN_CLAIM'
            anchor=row.get('profile_anchor_checkpoint_sha256',row.get('checkpoint_sha256'))
            refs=[key for key,value in provenance_records.items() if value['target']==row['target']
                and (row.get('mode') is None or value['mode']==row['mode'])
                and (row.get('project_id') is None or value['project_id']==row['project_id'])
                and (anchor is None or value['checkpoint_sha256']==anchor)
                and (view=='E21' or value['scenario_id']==row['scenario_id'])]
            if view=='E21' and row.get('checkpoint_sha256') is None:refs=[]
            row.update(experiment_release_id=plan['experiment_release_id'],provenance_refs=refs,qualification_status='NOT_QUALIFIED')
            row['row_id']=view+'/'+str(i)+'/'+identity(row)
    charts=[]
    for spec in specification():
        rows=tables[spec['id']];numeric=sum(type(r.get('value')) in (int,float) and math.isfinite(r['value']) for r in rows)
        charts.append(dict(id=spec['id'],specification=spec,binding=HANDLERS[spec['id']],schema='czi-route.research-view/1',screen='S14',
            state='SYNTHETIC_PARTIAL' if numeric else 'DESCRIPTIVE' if spec['id']=='E21' else 'UNAVAILABLE',
            reason=None if numeric or spec['id']=='E21' else 'NO_SUPPORTED_NUMERIC_ROWS',numeric_rows=numeric,expected_rows=len(rows),
            domain='REGISTERED_FROZEN_RESEARCH_SOURCES',units='EXPLICIT_PER_ROW',aggregation='PROJECT_FIRST; SOURCE_DIAGNOSTICS_SEPARATE',
            missing_policy='NULL_WITH_REASON_NEVER_ZERO',generation=rid))
    result=dict(schema=SCHEMA,id=rid,title=title,created_at=created_at,plan_id=plan['id'],bindings=bindings,
        charts=charts,tables=tables,summaries=summaries,provenance=provenance_records,registered_model_metadata=registered_models,scenario_registry=plan['scenarios'],
        leakage_audit=[dict(scenario_id=c['scenario_id'],target=c['target'],**c['leakage_audit']) for c in plan['cells']],
        projects=[{k:p[k] for k in ('design_cell_id','project_id','biological_unit_id','treatment','weeks_after_exposure')} for p in projects],
        coverage=dict(expected_procedure_cells=42,expected_procedure_projects=72,
            numeric_procedure_projects=sum(k[0]==PROCEDURE for k in commits),
            exact_expected_projects=len(evaluations[EXACT]['plan']['tasks']) if EXACT in evaluations else None,
            exact_numeric_projects=sum(k[0]==EXACT for k in commits),
            existing_checkpoints_unique=len(models),planned_training_trajectories=126,
            declared_checkpoint_hashes_unique=len({m['checkpoint_hash'] for m in registered_models if m['checkpoint_hash'] is not None}),
            actual_training_trajectories=inventory['actual_completed_trajectories'] if inventory else 0,
            scientific_completed_cells=0,qualified_CHECK_projects=0),
        scientific_model_C=False,CHECK_released=False,scientific_qualified=False,human_GT_created=0,real_biological_n_added=0,
        limits=LIMITS,inventory101=inventory101(),execution=dict(target='LOCAL_UBUNTU_CPU_REPORT_ONLY',remote='NOT_CONFIGURED',new_ML=0,secrets_exported=False),
        freshness=dict(state='FROZEN_SOURCE_VERSION',live_registry_check='NOT_REQUESTED',historical_report_preserved=True),
        primary_experiment_relative_path='bound/plan/bound_experiment/experiment_report.html')
    if view_profile is not None:result['view_profile']=view_profile
    return result


def query_view(data,view_id,*,target='488_soma',metric='AP50',mode=PROCEDURE,measure=None,query=''):
    all_scope=data.get('view_profile')==VIEW_PROFILE and view_id=='E31'
    if data['schema']!=SCHEMA or view_id not in HANDLERS or not (target in TARGETS or all_scope and target==ALL_TARGETS) or metric not in ('AP50','AP75') or mode not in (PROCEDURE,EXACT):
        raise RouteError('RESEARCH_REPORT_QUERY','Недопустимые параметры представления.')
    if all_scope:target=ALL_TARGETS
    if data.get('view_profile') in VIEW_PROFILES and view_id not in ('E27','E28','E29','E30'):
        mode=EXACT if view_id=='E22' else PROCEDURE
    if data.get('view_profile') in VIEW_PROFILES and view_id not in ('E22','E23','E24','E25','E26','E27'):metric='AP50'
    rows=[r for r in data['tables'][view_id] if view_id=='E31' or r['target']==target]
    if view_id in ('E22','E23','E24','E25','E26','E27'):rows=[r for r in rows if r.get('metric')==metric]
    if view_id in ('E27','E28','E29','E30'):rows=[r for r in rows if r['mode']==mode]
    if measure is not None:
        field='measure' if view_id=='E27' else 'metric'
        if view_id in ('E27','E28','E29','E30'):rows=[r for r in rows if r.get(field)==measure]
    full=len(rows);rows=[r for r in rows if query.casefold() in str(r).casefold()]
    chart=next(c for c in data['charts'] if c['id']==view_id)
    return dict(schema='czi-route.research-view-query/1',report_id=data['id'],view_id=view_id,target=target,metric=metric,mode=mode,measure=measure,
        rows=rows,filtered_rows=len(rows),expected_rows=full,source_generation=data['bindings'],specification=chart['specification'],
        status='VALID_EMPTY_FILTER' if not rows and full else chart['state'],scientific_qualified=False)
