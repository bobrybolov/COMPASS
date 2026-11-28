"""Paired contrasts use existing results only. No inference or CHECK selection."""
import copy
import numpy as np
from .analysis_contracts import *

CELLS=('BASE_Gref','BASE_Gstar','FT_Gref','FT_Gstar')

def xy_mode(value):
    return {'FINETUNE_XY_ADAPTIVE':'ADAPTIVE','FINETUNE_XY_FIXED_100':'FIXED_100'}.get(value,value)

def factorial(cells,*,metric_id,unit):
    known={k:v for k,v in cells.items() if k in CELLS and v.get('value') is not None and v.get('state','OBSERVED') in ('OBSERVED','VALID_ZERO')}
    bindings=('scene_id','target','grid_sha256','prepared_input_sha256','GT_sha256','cohort_id','domain_id','runtime_family')
    values=list(known.values());compatible=all(all(x.get(k)==values[0].get(k) and x.get(k) is not None for k in bindings) for x in values) if values else False
    if not compatible:return dict(state='UNSUPPORTED',reason='PAIRED_BINDING_MISSING_OR_DIFFERENT',cells=cells,effects={},complete=False)
    effects={}
    def delta(name,first,second):
        if first in known and second in known:effects[name]=known[first]['value']-known[second]['value']
        else:effects[name]=None
    delta('weights_Gref','FT_Gref','BASE_Gref');delta('weights_Gstar','FT_Gstar','BASE_Gstar');delta('assembly_BASE','BASE_Gstar','BASE_Gref');delta('assembly_FT','FT_Gstar','FT_Gref');delta('total','FT_Gstar','BASE_Gref')
    effects['difference_of_differences']=effects['weights_Gstar']-effects['weights_Gref'] if effects['weights_Gstar'] is not None and effects['weights_Gref'] is not None else None
    return dict(state='OBSERVED' if len(known)==4 else 'MISSING',reason=None if len(known)==4 else 'MISSING_FACTORIAL_CELLS',metric_id=metric_id,unit=unit,cells=cells,effects=effects,complete=len(known)==4,available_cells=len(known),expected_cells=4,missing_cells=[k for k in CELLS if k not in known],CHECK_used_to_select=False)

def window_enrichment(full,window):
    rows=[];reasons=[]
    for name,other in [('full',full),('window',window)]:
        require(len({r['scene_id'] for r in other})==len(other),'ANALYSIS_PAIRED','Повтор сцены.')
    f={r['scene_id']:r for r in full};w={r['scene_id']:r for r in window}
    for scene in sorted(set(f)|set(w)):
        a=f.get(scene);b=w.get(scene);reason=None
        if a is None or b is None:reason='MISSING_PAIRED_STACK'
        elif any(a.get(k) is None or a.get(k)!=b.get(k) for k in ('target','Q_profile','acquisition_binding')):reason='INCOMPATIBLE_Q_OR_SOURCE'
        elif not a.get('terminal_evaluated_full_stack'):reason='FULL_STACK_NOT_TERMINAL'
        values=[]
        for r in (a,b):
            q=(r or {}).get('Q',[]);v=[x for x in q if x is not None and isinstance(x,(int,float)) and np.isfinite(x)]
            if not q or len(v)/len(q)<.8:reason=reason or 'Q_COVERAGE_BELOW_80_PERCENT';values.append(None)
            else:values.append(float((np.median(v)+np.percentile(v,20,method='linear'))/2))
        rows.append(dict(scene_id=scene,H_full=values[0] if not reason else None,H_window=values[1] if not reason else None,delta_H=values[1]-values[0] if not reason else None,reason=reason,state='MISSING' if reason else 'OBSERVED'))
    valid=[r for r in rows if r['reason'] is None];curves=[]
    for threshold in range(101):
        F={r['scene_id'] for r in valid if r['H_full']>=threshold};W={r['scene_id'] for r in valid if r['H_window']>=threshold};M=len(valid)
        curves.append(dict(threshold=threshold,M=M,K_full=len(F),K_window=len(W),full_fraction=len(F)/M if M else None,window_fraction=len(W)/M if M else None,delta_percentage_points=100*(len(W)-len(F))/M if M else None,ER=len(W)/len(F) if F else None,ER_reason=None if F else 'ZERO_REFERENCE',gained=sorted(W-F),lost=sorted(F-W),low_support=len(F)<5))
    return dict(rows=rows,curves=curves,expected=len(rows),paired=len(valid),state='OBSERVED' if valid else 'MISSING',reason=None if valid else 'NO_QUALIFIED_PAIRED_Q',CHECK_used_to_select=False)

def registered_windows(project):
    """Freeze complete per-plane scores from a read-only project snapshot."""
    output=[];records=project['records']
    for (kind,_),rating in records.items():
        if kind!='rating':continue
        for row in rating.get('rows',[]):
            scene=records.get(('scene',row['scene_key']));window=records.get(('window',row['scene_key']))
            if not scene or not window:continue
            z=row.get('expected_z',[]);planes=row.get('planes',[]);core=row.get('core_source_z',[])
            by={r['source_z']:r for r in planes};reason=None
            if row.get('stale') or window.get('stale'):reason='STALE_RATING_OR_WINDOW'
            elif z!=scene['source_z'] or sorted(by)!=z or len(by)!=len(planes) or core!=window.get('source_z'):reason='RATING_WINDOW_SOURCE_Z_MISMATCH'
            elif row.get('source_sha256')!=scene.get('source_sha256'):reason='RATING_SOURCE_MISMATCH'
            profile=identity({k:row.get(k) for k in ('method','profile_id','model_sha256','candidate_hash','probe_profile_hash')})
            binding=identity(dict(scene=scene,source=row.get('source_sha256')))
            base=dict(scene_id=scene['id'],target=row['target'],Q_profile=profile,acquisition_binding=binding,source_sha256=row.get('source_sha256'))
            full=dict(base,Q=[by.get(i,{}).get('strict') for i in z],terminal_evaluated_full_stack=not reason and bool(z) and all(by[i].get('roster_complete') is True for i in z))
            selected=dict(base,Q=[by.get(i,{}).get('strict') for i in core])
            result=window_enrichment([full],[selected]);result.update(target=row['target'],Q_profile=profile,source_sha256=row.get('source_sha256'),window_sha256=identity(window),rating_sha256=identity(rating),full_source_z=z,core_source_z=core,retained_depth_fraction=len(core)/len(z) if z else None,raw_signal_retained_fraction=None,raw_signal_reason='FULL_NATIVE_INTEGRAL_NOT_REGISTERED',input_reason=reason,planes=[dict(scene_id=scene['id'],source_z=i,Q=by.get(i,{}).get('strict'),in_core=i in core,terminal_evaluated_full_stack=full['terminal_evaluated_full_stack']) for i in z])
            output.append(result)
    # Pool only identical score profiles, retaining the same paired scene set.
    pooled=[]
    for target,profile in sorted({(r['target'],r['Q_profile']) for r in output}):
        items=[r for r in output if r['target']==target and r['Q_profile']==profile];rows=[r for i in items for r in i['rows']];valid=[r for r in rows if r['state']=='OBSERVED'];curves=[]
        for t in range(101):
            F={r['scene_id'] for r in valid if r['H_full']>=t};W={r['scene_id'] for r in valid if r['H_window']>=t};M=len(valid)
            curves.append(dict(threshold=t,M=M,K_full=len(F),K_window=len(W),ER=len(W)/len(F) if F else None,ER_reason=None if F else 'ZERO_REFERENCE',delta_percentage_points=100*(len(W)-len(F))/M if M else None,gained=sorted(W-F),lost=sorted(F-W),low_support=len(F)<5))
        pooled.append(dict(target=target,Q_profile=profile,state='OBSERVED' if valid else 'MISSING',rows=rows,curves=curves,expected=len(rows),paired=len(valid),sources=items,CHECK_used_to_select=False))
    return pooled

def contrast_profile(Gref,Gstar,*,source_hashes,FT_mode='ADAPTIVE',role='TRAIN'):
    require(role in ('TRAIN','CALIBRATION') and source_hashes,'CHECK_FIREWALL','Условия контраста фиксируются по TRAIN/calibration до CHECK.')
    require(FT_mode in ('ADAPTIVE','FIXED_100') and set(Gref)==set(Gstar) and set(Gref)<=set(TARGETS),'ANALYSIS_CONTRAST_PROFILE','Нужны поканальные Gref/Gstar и один режим FT.')
    require(all(isinstance(v,str) and len(v)==64 for v in [*Gref.values(),*Gstar.values()]),'ANALYSIS_CONTRAST_PROFILE','Нужна identity параметров сборки.')
    return sealed(dict(schema='compass.analysis-contrast-profile/1',Gref=Gref,Gstar=Gstar,FT_mode=FT_mode,reference_role=role,source_hashes=sorted(source_hashes),CHECK_used_to_select=False))

def paired_effects(plan,checks,unit_results=None,cohort=None):
    profile=plan.get('profiles',{}).get('contrast')
    if not profile:return dict(state='MISSING',reason='FROZEN_Gref_Gstar_PROFILE_REQUIRED',rows=[],CHECK_used_to_select=False)
    verify_sealed(profile,'compass.analysis-contrast-profile/1');require(profile.get('reference_role') in ('TRAIN','CALIBRATION') and profile.get('CHECK_used_to_select') is False,'CHECK_FIREWALL','CHECK не определяет Gref/Gstar.')
    values=[];cohort_id=(cohort or {}).get('id','FROZEN_CHECK_ROSTER')
    for row in checks:
        runtime=row.get('runtime');known=bool(runtime) and runtime.get('state')!='UNKNOWN'
        metrics=dict(row.get('metrics',{}))
        for name,score in row.get('metrics',{}).get('metrics',{}).items():
            metrics[name]=score.get('value')
            for key in ('TP','FP','FN'):metrics[name+':'+key]=score.get(key)
        for name,value in metrics.items():
            if isinstance(value,(int,float)) and not isinstance(value,bool) and np.isfinite(value):values.append(dict(scene_id=row['scene_id'],target=row['target'],mode=row['mode'],profile_sha256=row.get('profile_sha256'),metric_id=name,value=float(value),unit='1' if name in ('AP50','AP75') else 'objects',scope='CHECK_3D_GT',grid_sha256=identity(row['grid']) if row.get('grid') else None,prepared_input_sha256=row.get('prepared_input_sha256'),GT_sha256=identity(row['GT_identity']) if row.get('GT_identity') else None,cohort_id='FROZEN_CHECK_ROSTER',domain_id=identity(row['grid']) if row.get('grid') else None,runtime_family=identity(runtime) if known else None))
    for u in plan.get('units',[]):
        r=(unit_results or {}).get(u['key'])
        if not r or u.get('role')!='PROJECT' or cohort and u['scene_id'] not in cohort['included_scenes']:continue
        runtime=u.get('runtime');known=bool(runtime) and runtime.get('state')!='UNKNOWN'
        for m in r['metrics']:
            # Unit-local sealed domain IDs include the variant; use its shared
            # physical definition here, while retaining that ID as provenance.
            domain=next((d for d in r['domains'].values() if d['id']==m['domain_id']),None)
            if m['value'] is not None:values.append(dict(scene_id=u['scene_id'],target=u['target'],mode=u['mode'],profile_sha256=u.get('profile_sha256'),metric_id=m['metric_id'],value=m['value'],unit=m['unit'],scope='PROJECT_DESCRIPTIVE_NO_GT',grid_sha256=identity(u['grid']),prepared_input_sha256=u.get('prepared_input_sha256'),GT_sha256='NOT_APPLICABLE_PROJECT',cohort_id=cohort_id,domain_id=identity(dict(frame=domain['frame'],tissue=domain['tissue_profile_id'])) if domain else m['domain_id'],runtime_family=identity(runtime) if known else None))
    rows=[]
    for scope,scene,target,mid in sorted({(r['scope'],r['scene_id'],r['target'],r['metric_id']) for r in values}):
        if target not in profile['Gref']:continue
        candidates=[r for r in values if (r['scope'],r['scene_id'],r['target'],r['metric_id'])==(scope,scene,target,mid)];cells={}
        for cell in CELLS:
            mode='BASE' if cell.startswith('BASE') else profile['FT_mode'];assembly=profile['Gref' if cell.endswith('Gref') else 'Gstar'][target];matched=[r for r in candidates if xy_mode(r['mode'])==xy_mode(mode) and r['profile_sha256']==assembly]
            if len(matched)==1:cells[cell]=matched[0]
            elif matched:cells[cell]=dict(value=None,state='MISSING',reason='AMBIGUOUS_DUPLICATE_FACTORIAL_CELL')
        if not cells:continue
        value=factorial(cells,metric_id=mid,unit=candidates[0]['unit']);rows.append(dict(value,scope=scope,scene_id=scene,target=target,profile_id=profile['id']))
    complete=any(r['complete'] for r in rows);partial=any(any(v is not None for v in r.get('effects',{}).values()) for r in rows)
    return dict(state='OBSERVED' if complete else 'PARTIAL' if partial else 'MISSING',reason=None if complete else 'MISSING_OR_INCOMPATIBLE_FACTORIAL_CELLS',rows=rows,CHECK_used_to_select=False,profile_id=profile['id'])

def upstream_summary(plan,unit_results=None,cohort=None):
    snapshots=plan.get('upstream',[]);training=[];checks=[];assembly=[];windows=[];check_summaries=[]
    for value in snapshots:
        xy=value.get('xy_report')
        for xy in ([xy] if xy else [])+value.get('CHECK_reports',[]):
            # PROJECT summaries have the full project denominator, not the
            # independent CHECK roster. Legacy reports require actual GT rows.
            scope=xy.get('scope',xy.get('role'))
            if scope is not None and str(scope).upper()!='CHECK':continue
            if scope is None and not any(r.get('GT_identity') and r.get('metrics') is not None for r in xy.get('rows',[])):continue
            check_summaries.extend(xy.get('summaries',[]))
            origin=xy.get('model_origin') or {}
            model_shas=origin.get('model_sha256_by_target',{})
            checks.extend([dict(scene_id=r['scene_id'],target=r['target'],mode=r['mode'],method=r['method'],profile_sha256=r.get('profile_sha256'),metrics=r['metrics'],GT_identity=r.get('GT_identity'),grid=r.get('grid'),prepared_input_sha256=r.get('model_input_sha256'),runtime=r.get('model_runtime'),
                model_sha256=r.get('model_sha256') or (origin.get('BASE_weights_sha256') if xy_mode(r['mode'])=='BASE' else model_shas.get(r['target'])),
                prior_CHECK_exposure=copy.deepcopy(xy.get('prior_CHECK_exposure')),GT_bias=xy.get('GT_bias'),CHECK_used_to_select=xy.get('CHECK_used_to_select'),
                model_binding_state='EXACT_REPORTED_WEIGHTS' if r.get('model_sha256') or (origin.get('BASE_weights_sha256') if xy_mode(r['mode'])=='BASE' else model_shas.get(r['target'])) else 'ARCHIVED_PREDICTIONS_WEIGHTS_LINK_NOT_RETURNED') for r in xy['rows'] if r.get('metrics') is not None])
        assembly.extend(value.get('method_selection',[]))
        if value.get('automatic_selection') and not value.get('method_selection'):assembly.append(value['automatic_selection'])
        training.extend(value.get('training',[]));windows.extend(value.get('window_contrasts',[]))
    checks=list({identity(r):r for r in checks}.values());windows=copy.deepcopy(windows);effects=paired_effects(plan,checks,unit_results,cohort)
    retention=[dict(unit_key=u['key'],scene_id=u['scene_id'],target=u['target'],analysis_group=u['analysis_group'],**unit_results[u['key']]['raw_retention']) for u in plan.get('units',[]) if u['key'] in (unit_results or {}) and unit_results[u['key']].get('raw_retention')]
    for window in windows:
        for source in window.get('sources',[]):
            scenes={r['scene_id'] for r in source['rows']};matches=[r for r in retention if r['scene_id'] in scenes and r['target']==window['target'] and r.get('source_sha256')==source.get('source_sha256') and r.get('core_source_z')==source['core_source_z'] and r.get('full_source_z')==source['full_source_z'] and r.get('fraction') is not None];unique={identity({k:r[k] for k in ('source_sha256','physical_XY_grid_sha256','J_full','J_core')}):r for r in matches}
            if len(unique)==1:source['raw_signal_retained_fraction']=next(iter(unique.values()))['fraction'];source['raw_signal_reason']=None
    return dict(training=training,CHECK=checks,CHECK_summaries=check_summaries,method_selection=assembly,window_contrasts=windows,raw_retention=retention,factorial=effects,readiness=dict(training='OBSERVED' if training else 'MISSING_TRAIN_CURVES_OR_DOSE',CHECK='OBSERVED' if checks else 'MISSING_VERIFIED_CHECK_RESULTS',assembly='OBSERVED' if assembly else 'MISSING_METHOD_SELECTION_REPORT',factorial=effects['state'],window='OBSERVED' if any(r.get('paired') for r in windows) else 'MISSING_PAIRED_TERMINAL_FULL_WINDOW_Q'),CHECK_used_to_select=False)
