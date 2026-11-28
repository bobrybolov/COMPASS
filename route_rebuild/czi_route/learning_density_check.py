"""Engineering limits and independent animal-level P10 count errors."""
from collections import defaultdict
from itertools import combinations
from math import floor, fsum, isfinite

from .learning_af488 import validate_limits
from .remote_contracts import require


def finite(value):
    return type(value) in (int,float) and isfinite(value)


def count_ready(row):
    v=row.get('V_um3')
    return finite(v) and v>0 and all(type(row.get(k)) is int and row[k]>=0 for k in ('N_GT','N_pred'))


def density_error(rows):
    require(bool(rows) and all(count_ready(r) for r in rows),'CHANNEL_P10_SUPPORT',
            'Для ошибки счёта требуются обе оценки и один положительный физический объём.')
    volume=fsum(r['V_um3'] for r in rows)
    errors=[r['N_pred']-r['N_GT'] for r in rows]
    return dict(bias_mm3=1e9*sum(errors)/volume, absolute_error_mm3=1e9*sum(map(abs,errors))/volume,
                resolution_mm3=1e9*len(rows)/volume,V_um3=volume,fields=len(rows))


def limits_from_train(rows, projects):
    ordered=sorted(rows,key=lambda r:r['source_id'])
    by_project=defaultdict(list)
    for r in ordered:
        require(r['role']=='TRAIN' and r['arm']=='BASE' and count_ready(r)
                and all(type(r[k]) is int and r[k]>=0 for k in ('splits','merges')),
                'CHANNEL_TRAIN_LIMITS','Пороги требуют BASE и численный P10 только на TRAIN.')
        by_project[r['project_id']].append(r)
    require(len(set(projects))==len(projects)>=2 and len({r['source_id'] for r in ordered})==len(ordered)
            and set(by_project)==set(projects) and all(len(v)==2 for v in by_project.values()),
            'CHANNEL_TRAIN_LIMITS','Нужны два разных TRAIN на каждом объявленном животном.')
    limits={}
    for m in ('ap50','ap75'):
        values=[r[m] for r in ordered if r[m] is not None]
        require(values and all(finite(x) and 0<=x<=1 for x in values)
                and all(r[m] is not None or r['both_empty'] is True for r in ordered),
                'CHANNEL_TRAIN_LIMITS','Нужны численные AP на TRAIN и адреса пустых стеков.')
        limits['min_'+m]=max(0.,min(values)-.02)
    limits.update({'max_'+m:floor(1.1*max(r[m] for r in ordered)+1) for m in ('splits','merges')})
    animals={pid:density_error(by_project[pid]) for pid in sorted(projects)}
    limits.update(max_abs_bias=max(abs(b['bias_mm3'])+b['resolution_mm3'] for b in animals.values()),
                  max_mean_abs_error=max(b['absolute_error_mm3']+b['resolution_mm3'] for b in animals.values()),
                  max_between_project_bias=max(abs(a['bias_mm3']-b['bias_mm3'])+a['resolution_mm3']+b['resolution_mm3']
                      for a,b in combinations(animals.values(),2)))
    return validate_limits(limits),animals


def check_ensemble(roster, received, limits):
    rows=[]
    groups=defaultdict(list)
    for entry in roster:
        row=received.get(entry['slot'])
        reasons=[]
        if row is None:
            reasons.append(entry['reason'] or 'WAIT_CHECK_RESULT')
        elif not count_ready(row):
            reasons.append(row['count_support']['reason'] or 'CHECK_P10_UNAVAILABLE')
        if row:
            for name in ('ap50','ap75'):
                x=row[name]
                if x is None and row['both_empty'] is True:
                    continue
                if not finite(x) or not limits['min_'+name]<=x<=1:
                    reasons.append('CHECK_'+name.upper())
            for name in ('splits','merges'):
                if type(row[name]) is not int or not 0<=row[name]<=limits['max_'+name]:
                    reasons.append('CHECK_'+name.upper())
        summary=dict(slot=entry['slot'], project_id=entry['project_id'], source_id=entry['source_id'],
                     scene_id=entry['scene_id'], reasons=reasons, result=row)
        rows.append(summary)
        groups[entry['project_id']].append(summary)
    animals={}
    for pid,stacks in sorted(groups.items()):
        numeric=[r['result'] for r in stacks if r['result'] and count_ready(r['result'])]
        bad_metric=any(r['result'] and r['reasons'] for r in stacks)
        enough=len(numeric)==len(stacks)==4
        measures=density_error(numeric) if enough else None
        reasons=[]
        if not enough:
            reasons.append('WAIT_FOUR_NUMERIC_CHECK')
        elif not any(r['volume_metrics']['metrics']['AP50']['TP']>0 for r in numeric):
            reasons.append('CHECK_NO_INFORMATIVE_GT')
        if measures and (abs(measures['bias_mm3'])>limits['max_abs_bias'] or
                         measures['absolute_error_mm3']>limits['max_mean_abs_error']):
            reasons.append('CHECK_P10_ERROR')
        ap={}
        for m in ('ap50','ap75'):
            valid=[r[m] for r in numeric if r[m] is not None]
            ap[m]=dict(value=fsum(valid)/len(valid) if valid else None,stacks=len(valid))
        status='FAIL' if bad_metric or any(r.startswith('CHECK_') for r in reasons) else (
               'PASS' if enough else 'WAIT_CHECK')
        animals[pid]=dict(state=status,expected=len(stacks),received=sum(r['result'] is not None for r in stacks),
                          numeric=len(numeric),metrics=measures,reasons=reasons,ap=ap)
    return rows,animals


def contrast(scope, animals, limits):
    a,b=(scope['groups'][key] for key in ('left','right'))
    if not a or not b:
        return dict(state='LOCAL_ONLY',difference_mm3=None,scientific_state='NOT_APPLICABLE')
    groups={}
    for key,group in (('left',a),('right',b)):
        rows=[animals.get(pid,{}) for pid in group]
        counts=[r['metrics']['bias_mm3'] for r in rows if r.get('metrics')]
        groups[key]=dict(expected_n=len(rows),numeric_n=len(counts),
                         bias_mm3=fsum(counts)/len(counts) if len(counts)==len(rows) else None)
    x,y=(groups[key]['bias_mm3'] for key in ('left','right'))
    delta=y-x if x is not None and y is not None else None
    limit=limits['max_between_project_bias']
    local=[animals.get(pid,{}).get('state') for pid in a+b]
    strata=scope.get('strata',())
    observed=[{tuple(scope['factors'][p][k] for k in strata) for p in group} for group in (a,b)] if strata else []
    comparable_strata=not observed or observed[0]==observed[1]
    state=('FAIL_LOCAL_CHECK' if 'FAIL' in local else 'WAIT_LOCAL_CHECK' if any(v!='PASS' for v in local)
           else 'WAIT_COMPARABLE_STRATA' if not comparable_strata
           else 'WAIT_COMPARABLE_SAMPLING' if not scope['sampling_evidence']
           else 'FAIL_BETWEEN_BIAS' if abs(delta)>limit else 'ENGINEERING_PASS')
    budget=scope.get('biological_budget_mm3')
    scientific=('DESCRIPTIVE_ONLY_MARGIN_UNSET' if budget is None else
                'WAIT_ENGINEERING_EVIDENCE' if state!='ENGINEERING_PASS' else
                'WITHIN_DECLARED_BUDGET' if abs(delta)<=budget else 'OUTSIDE_DECLARED_BUDGET')
    return dict(state=state,difference_mm3=delta,limit_mm3=limit,groups=groups,
                biological_budget_mm3=budget,scientific_state=scientific)
