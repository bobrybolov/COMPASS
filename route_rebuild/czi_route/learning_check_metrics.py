"""Versioned CHECK matching and declared-roster equal-biological-n summaries."""
from collections import defaultdict
import math
from copy import deepcopy
from .remote_contracts import require

POLICY='COMPASS_OBJECT_MATCHING_V2'


def evaluate(truth,prediction,support,spacing,route):
    if route=='XY':
        from .xy_metrics import evaluate as metric
        value=metric(truth,prediction,support,spacing[1:]);value['schema']='compass.xy-metrics/2'
    else:
        from .transfer_metrics import volume_metrics
        value=volume_metrics(truth,prediction,support,spacing);value['schema']='compass.learning-volume-metrics/2'
    value['metric_policy']=POLICY;value['matching']='MAX_CARDINALITY_THEN_SUM_IOU_ONE_TO_ONE'
    for key in ('AP50','AP75'):
        row=value['metrics'][key];den=sum(row[k] for k in ('TP','FP','FN'))
        row.update(value=row['TP']/den if den else None,denominator=den,reason=None if den else 'UNDEFINED_EMPTY_MATCHING')
        value[key]=row['value']
    if route!='XY':
        value.update(positive_instances=value['N_GT'],predicted_instances=value['N_pred'],count_error=value['N_pred']-value['N_GT'],
            split_candidates=value['topology']['N_split_GT'],merge_candidates=value['topology']['N_merge_pred'])
    return value


def number(metrics,key):
    x=metrics.get(key)
    if x is None:x=metrics.get('metrics',{}).get(key,{}).get('value')
    return float(x) if type(x) in (int,float) and math.isfinite(x) else None


def summarize(rows,roster,*,unknown=()):
    """Missing/undefined values never acquire a numerical zero or a new weight."""
    fields=('project_id','scene_id','target','variant')
    key=lambda r:tuple(r.get(k) for k in fields)
    require(len({key(r) for r in roster})==len(roster) and len({key(r) for r in rows})==len(rows)
            and {key(r) for r in rows}<={key(r) for r in roster},'LEARNING_CHECK_ROSTER','Повторная/чужая логическая CHECK единица.')
    roster=sorted(roster,key=lambda r:tuple(str(x) for x in key(r)))
    by_key={key(r):r for r in rows};groups=defaultdict(list)
    for r in roster:groups[(r['target'],r['variant'])].append(r)
    result=[]
    for (target,arm),required in sorted(groups.items()):
        by_n=defaultdict(list)
        for r in required:by_n[r['biological_unit_id']].append(r)
        # Include known biological units with an unknown stack roster. Their
        # absence cannot silently shrink the primary or available denominator.
        for u in unknown:by_n.setdefault(u['biological_unit_id'],[])
        projects=[]
        for n,units in sorted(by_n.items()):
            ready=[by_key[key(r)] for r in units if key(r) in by_key];metrics={}
            unknown_n=any(u['biological_unit_id']==n for u in unknown)
            for metric in ('AP50','AP75'):
                values=[number(r['metrics'],metric) for r in ready];numeric=[x for x in values if x is not None]
                complete=bool(units) and not unknown_n and len(numeric)==len(units)
                metrics[metric]=dict(full_mean=math.fsum(numeric)/len(units) if complete else None,
                    available_mean=math.fsum(numeric)/len(numeric) if numeric else None,numeric_stacks=len(numeric),
                    expected_stacks=len(units) if not unknown_n else None,
                    reason=None if complete else 'UNKNOWN_CHECK_ROSTER' if unknown_n else 'UNDEFINED_OR_MISSING_CHECK')
            projects.append(dict(biological_unit_id=n,project_ids=sorted({r['project_id'] for r in units}),
                expected_stacks=len(units) if not unknown_n else None,completed_stacks=len(ready),metrics=metrics,
                available_source_ids=sorted({r['source_id'] for r in ready}),
                diagnostics=[{k:r.get(k) for k in ('project_id','scene_id','source_id')}|dict(
                    count_error=r['metrics'].get('count_error'),split_candidates=r['metrics'].get('split_candidates'),
                    merge_candidates=r['metrics'].get('merge_candidates')) for r in ready]))
        macro={}
        for metric in ('AP50','AP75'):
            values=[p['metrics'][metric]['full_mean'] for p in projects]
            available=[p for p in projects if p['metrics'][metric]['available_mean'] is not None]
            complete=bool(values) and all(x is not None for x in values)
            macro[metric]=dict(full_mean=math.fsum(values)/len(values) if complete else None,
                available_mean=math.fsum(p['metrics'][metric]['available_mean'] for p in available)/len(available) if available else None,
                expected_n=len(projects),numeric_n=sum(x is not None for x in values),available_n=len(available),
                available_roster={p['biological_unit_id']:p['available_source_ids'] for p in available},
                reason=None if complete else 'INCOMPLETE_DECLARED_ROSTER',averaging='STACK_WITHIN_BIOLOGICAL_N_THEN_EQUAL_N')
        result.append(dict(target=target,variant=arm,projects=projects,metrics=macro))
    regressions=[]
    for child in (g for g in result if g['variant']=='CHILD'):
        for comparator in (g for g in result if g['target']==child['target'] and g['variant'] in ('BASE','PARENT')):
            old={p['biological_unit_id']:p for p in comparator['projects']}
            for p in child['projects']:
                if p['biological_unit_id'] not in old:continue
                metrics={}
                for k in ('AP50','AP75'):
                    a=p['metrics'][k]['full_mean'];b=old[p['biological_unit_id']]['metrics'][k]['full_mean']
                    metrics[k]=dict(delta=a-b if a is not None and b is not None else None,
                                    reason=None if a is not None and b is not None else 'INCOMPLETE_DECLARED_ROSTER')
                regressions.append(dict(target=child['target'],biological_unit_id=p['biological_unit_id'],reference=comparator['variant'],metrics=metrics))
    return dict(schema='compass.experiment-check-summary/2',groups=result,regressions=regressions,
        logical_units=len(rows),unique_inference_units=len({r['unit_file'] for r in rows}),
        primary_requires_complete_declared_roster=True,available_only_separate=True,
        technical_uncertainty=dict(state='NOT_ESTIMATED',reason='NO_REPEATED_TECHNICAL_MEASUREMENTS'),biological_qualification=False)
