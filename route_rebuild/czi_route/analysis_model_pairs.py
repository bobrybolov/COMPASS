"""Existing BASE/FT CHECK pairs at one exact frozen assembly, without selection.

These are weight effects, not a fabricated Gref/Gstar factorial experiment.
Missing arms and incompatible bindings remain explicit rows with null effects.
"""
import math
from .analysis_contracts import identity
from .analysis_contrasts import xy_mode


def weight_effects(checks):
    rows=[]
    for scene,target in sorted({(r['scene_id'],r['target']) for r in checks}):
        group=[r for r in checks if (r['scene_id'],r['target'])==(scene,target)]
        modes=sorted({xy_mode(r['mode']) for r in group if xy_mode(r['mode'])!='BASE'})
        for mode in modes:
            base=[r for r in group if xy_mode(r['mode'])=='BASE']
            ft=[r for r in group if xy_mode(r['mode'])==mode]
            for method in sorted({r['method'] for r in ft}):
                a=[r for r in base if r['method']==method];b=[r for r in ft if r['method']==method]
                reason=None
                if len(a)!=1 or len(b)!=1:reason='MISSING_OR_AMBIGUOUS_BASE_FT_ARM'
                first=a[0] if len(a)==1 else {};second=b[0] if len(b)==1 else {}
                if not reason:
                    for key in ('profile_sha256','grid','prepared_input_sha256','GT_identity','runtime'):
                        if not first.get(key) or first.get(key)!=second.get(key):reason='PAIRED_'+key.upper()+'_MISSING_OR_DIFFERENT';break
                    runtime=first.get('runtime') or {}
                    if not reason and runtime.get('state')!='KNOWN':reason='PAIRED_RUNTIME_NOT_KNOWN'
                weights=[r.get('model_sha256') for r in (first,second)]
                exact_weights=all(isinstance(v,str) and len(v)==64 for v in weights)
                exposed=any(r.get('prior_CHECK_exposure') for r in (first,second))
                scope=('ARCHIVED_CHECK_PREDICTION_DIFFERENCE_AT_SAME_FROZEN_ASSEMBLY' if not exact_weights else
                    'EXPOSED_CHECK_WEIGHT_EFFECT_AT_SAME_FROZEN_ASSEMBLY' if exposed else
                    'INDEPENDENT_CHECK_WEIGHT_EFFECT_AT_SAME_FROZEN_ASSEMBLY')
                for metric in ('AP50','AP75'):
                    values=[r.get('metrics',{}).get('metrics',{}).get(metric,{}).get('value') for r in (first,second)]
                    why=reason or (None if all(type(v) in (int,float) and math.isfinite(v) for v in values) else 'METRIC_NOT_NUMERIC')
                    rows.append(dict(scene_id=scene,target=target,method=method,mode=mode,
                        metric_id=metric,unit='1',BASE=values[0],FT=values[1],delta=None if why else values[1]-values[0],
                        state='MISSING' if why else 'OBSERVED',reason=why,
                        profile_sha256=first.get('profile_sha256'),binding_sha256=None if why else identity({k:first[k] for k in ('grid','prepared_input_sha256','GT_identity','runtime')}),
                        scope=scope,BASE_weights_sha256=weights[0],FT_weights_sha256=weights[1],
                        model_binding_state='EXACT_REPORTED_WEIGHTS' if exact_weights else 'WEIGHTS_LINK_NOT_RETURNED; CURRENT_MODEL_QUALIFICATION_NOT_ESTABLISHED',
                        prior_CHECK_exposure=[r.get('prior_CHECK_exposure') for r in (first,second)],GT_bias=[r.get('GT_bias') for r in (first,second)],
                        selection_used=False,biological_n_added=0,scientific_qualification=False))
    return rows


def chart(checks, specification):
    rows=weight_effects(checks);traces=[];selectors=[]
    for target,mode,method,metric in sorted({(r['target'],r['mode'],r['method'],r['metric_id']) for r in rows}):
        valid=[(i,r) for i,r in enumerate(rows) if (r['target'],r['mode'],r['method'],r['metric_id'])==(target,mode,method,metric) and r['delta'] is not None]
        if not valid:continue
        start=len(traces)
        for name in ('BASE','FT','delta'):
            traces.append(dict(type='scatter',mode='lines+markers',name={'BASE':'BASE','FT':'Дообученная','delta':'Дообученная − BASE'}[name],
                x=[r['scene_id'] for i,r in valid],y=[r[name] for i,r in valid],customdata=[dict(row=i) for i,r in valid]))
        selectors.append(dict(label=target+' · '+mode+' · '+method+' · '+metric,trace_indices=list(range(start,len(traces))),
            xaxis_title='Те же сохранённые CHECK · ограничения происхождения в точных строках',yaxis_title=metric+' и парная разность, 1'))
    return dict(id='ANA18',specification=specification,table=rows,traces=traces,selectors=selectors,
        state='OBSERVED' if traces else 'MISSING',reason=None if traces else 'NO_EXACT_BASE_FT_CHECK_PAIRS',
        expected_rows=len(rows),display_rows=sum(len(t['x']) for t in traces),numeric_scope='EXACT_PAIRED_EXISTING_CHECK_RESULTS',
        cohort_id='FROZEN_CHECK_ROSTER',domain_scope='IDENTICAL_GT_W_GRID_RUNTIME_ASSEMBLY',source_hash=identity(rows))
