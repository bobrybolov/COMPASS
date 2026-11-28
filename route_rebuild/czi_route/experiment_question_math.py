"""D08 descriptive estimands. No scene-level replication or inferential CI/p."""
from collections import defaultdict
from copy import deepcopy
import math
import numpy as np
from . import experiment_comparison_metrics as L
from .analysis_contracts import identity


def moments(values):
    n=len(values);mean=math.fsum(values)/n if n else None
    variance=math.fsum((x-mean)**2 for x in values)/(n-1) if n>1 else None
    return dict(mean=mean,variance=variance,SD=math.sqrt(variance) if variance is not None else None,
                n=n,SEM=None,CI=None,p_value=None)


def design_audit(base,state,environment):
    members=[m for m in L.E.members(base,state).values() if not m['archived'] and m['environment']==environment]
    cells=[c['values'] for c in state['design']['cells'] if c['expected']>0]
    if not cells:
        cells=list({identity(m['values']):m['values'] for m in members if m['values']}.values())
    cells=sorted(cells,key=identity)
    matrix=[[float(all(m['values'].get(k)==v for k,v in cell.items())) for cell in cells] for m in members]
    rank=int(np.linalg.matrix_rank(np.asarray(matrix,float))) if matrix and cells else 0
    biological=[m['biological_unit_id'] for m in members]
    units=[m.get('experimental_unit_id') for m in members]
    repeated_bio=len(set(biological))!=len(biological)
    return dict(design='SATURATED_CELL_INDICATORS;DIAGNOSTIC_ONLY',rows=len(matrix),columns=len(cells),
        rank=rank,residual_df=max(0,len(matrix)-rank),biological_units=len(set(biological)),
        independent_units=len(set(units)) if units and all(units) else None,
        biological_repeats=repeated_bio,cell_values=cells,scientific_inference=False)


def derive(source,question):
    """One scalar per biological n, then equal-n means; source stays unchanged."""
    groups=deepcopy(source['groups']);observations=source['observations'];inputs=source['plan']['inputs']
    reasons=list(source['reasons']);environment=source['plan']['environment']
    for group in groups:
        ids=group['projects'];usable=group['eligible'];bios=[inputs[p]['biological_unit_id'] for p in ids]
        unique=len(bios)==len(set(bios));required=group['value'] is not None
        available=question['data_policy']=='AVAILABLE_ONLY' and bool(usable) and group['expected']!=0 and unique
        group['declared_projects']=list(ids);group['retained_projects']=list(usable)
        stats=moments([observations[p]['value'] for p in usable])
        group['value']=stats['mean'] if unique and (required or available) else None
        group['SD']=stats['SD'] if group['value'] is not None else None
        group['variance']=stats['variance'] if group['value'] is not None else None
        group['virtual_n']=len({inputs[p]['biological_unit_id'] for p in usable}) if environment=='SYNTHETIC' else 0
        group['eligible_biological_n']=len({inputs[p]['biological_unit_id'] for p in usable}) if environment=='REAL' else 0
        group['aggregation']='EQUAL_BIOLOGICAL_N_MEAN;NOT_POOLED_EXPOSURE'
        group['SEM']=None;group['CI']=None;group['p_value']=None
        group['data_policy']=question['data_policy']
        for cell in group['cells']:
            pids=[p for p in ids if all(inputs[p]['values'].get(k)==v for k,v in cell['values'].items())]
            cell['analysis_ready']=sum(source['plan']['bindings'].get(p) is not None for p in pids)
            cell['eligible']=sum(observations[p].get('eligible') is True for p in pids)
        if not unique:group['reason']='BIOLOGICAL_UNIT_REPEATS_REQUIRE_OBSERVATION_POLICY';reasons.append(group['reason'])
        elif available and not required:
            group['reason']='AVAILABLE_ONLY_DIFFERENT_ESTIMAND';reasons.append(group['reason'])
    status=source['comparability_status'];pairs=[];pair_reasons=[]
    units={r.get('unit') for r in observations.values() if r.get('eligible') and r.get('value') is not None}
    if len(units)>1:status='NOT_COMPARABLE';reasons.append('MEASUREMENT_UNIT_MISMATCH')
    operation=source['plan']['operation'];reference=source['plan']['reference']
    if question['operation']=='PAIRED_DIFFERENCE':
        if not question['paired_confirmed']:pair_reasons.append('PAIRING_NOT_CONFIRMED')
        elif question['data_policy']!='FULL_REQUIRED':pair_reasons.append('AVAILABLE_PAIRED_METHOD_NOT_SUPPORTED')
        else:
            by=defaultdict(dict)
            for g in groups:
                for pid in g['projects']:
                    key=inputs[pid].get('pair_id')
                    if not key:pair_reasons.append('PAIR_ID_MISSING');continue
                    if g['term_id'] in by[key]:pair_reasons.append('PAIR_ID_NOT_UNIQUE');continue
                    by[key][g['term_id']]=pid
            keys={g['term_id'] for g in groups}
            if any(set(v)!=keys for v in by.values()):pair_reasons.append('INCOMPLETE_DECLARED_PAIRS')
            if not pair_reasons:
                other=next(k for k in keys if k!=reference)
                for key,v in sorted(by.items()):
                    a,b=v[reference],v[other]
                    if not all(observations[p].get('eligible') for p in (a,b)):pair_reasons.append('INCOMPLETE_DECLARED_PAIRS');continue
                    pairs.append(dict(pair_id=key,reference_project=a,target_project=b,
                        difference=observations[b]['value']-observations[a]['value']))
    reasons.extend(pair_reasons)
    metric=source['plan']['query']['metric']
    # Affine intensity calibration establishes differences, not a ratio-scale
    # physical zero. Relative signal effects need a separate qualified contract.
    ratio_ok=not(L.is_raw(metric) or metric=='OBJECT_RAW_MEDIAN' or metric in ('DELTA_N','Z_DELTA_PP'))
    valid=status in ('COMPARABLE','DESCRIPTIVE_WITH_LIMITATIONS') and not pair_reasons
    effect=L.contrasts(groups,operation if ratio_ok else 'CONTRAST',reference) if valid else L.contrasts([dict(g,value=None) for g in groups],operation,reference)
    if effect['estimate'] is not None and operation=='DIFFERENCE' and not ratio_ok:reasons.append('RELATIVE_EFFECT_SCALE_NOT_QUALIFIED')
    if effect['estimate'] is not None and operation=='DIFFERENCE' and ratio_ok:
        a=next(g['value'] for g in groups if g['term_id']==reference)
        b=next(g['value'] for g in groups if g['term_id']!=reference)
        if a==0:reasons.append('ZERO_REFERENCE')
        elif a<0 or b<0:reasons.append('RELATIVE_EFFECT_DOMAIN_UNSUPPORTED')
        elif b==0:reasons.append('LOG2_ZERO_TARGET')
    ready=all(g['value'] is not None for g in groups)
    missing=[r for r in observations.values() if not r.get('eligible')]
    data='WAIT_ANALYSIS' if any(r.get('binding_id') is None for r in observations.values()) else 'AVAILABLE' if ready and not missing else 'PARTIAL' if ready else 'WAIT_METRIC'
    replicated=all(g['eligible_biological_n']>=2 and g['experimental_n'] is not None and g['experimental_n']>=2 for g in groups)
    method='ENGINEERING_ONLY' if environment=='SYNTHETIC' else 'INFERENCE_NOT_SUPPORTED' if replicated else 'INSUFFICIENT_REPLICATION'
    return dict(groups=groups,comparability_status=status,estimate_status='AVAILABLE' if effect['estimate'] is not None else 'UNAVAILABLE',
        reasons=sorted(set(reasons)),paired_differences=pairs,eligibility_axes=dict(data=data,compatibility=status,
        method=method,origin='ENGINEERING' if environment=='SYNTHETIC' else 'SCIENTIFIC_QUALIFICATION_NOT_ESTABLISHED'),
        inference_status=method,p_value=None,biological_CI=None,**effect)
