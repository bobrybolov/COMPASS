"""Versioned CHECK matching and declared-roster equal-biological-n summaries."""
from collections import defaultdict
import math
from copy import deepcopy
from .remote_contracts import require, digest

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


def paired_summary(rows, evaluation):
    """L05 full and available-only numbers over the *same* physical fields.

    AP is TP/(TP+FP+FN), not PR-AUC. Density uses P10 counts and a sum
    of physical volumes within n; there is no object/field pseudoreplication.
    """
    from itertools import combinations
    from .learning_density_check import density_error, count_ready
    mean=lambda values:math.fsum(values)/len(values) if values else None
    metric_names=('AP50','AP75','count_error','absolute_count_error','split_candidates','merge_candidates',
                  'mask_volume_error_um3','dice')
    def value(row,key):
        if not row or row['state']!='MEASURED':return None
        if key=='absolute_count_error':
            v=number(row['metrics'],'count_error');return abs(v) if v is not None else None
        if key in ('mask_volume_error_um3','dice'):
            v=(row['endpoints'].get('mask_volume') or {}).get(key)
            return float(v) if type(v) in (int,float) and math.isfinite(v) else None
        return number(row['metrics'],key)
    def p10(row):
        d=(row or {}).get('endpoints',{}).get('P10') or {}
        return d if row and row['state']=='MEASURED' and d.get('state')=='READY' and count_ready(d) else None
    def count(values):
        if not values:return None
        out=density_error(values);n=sum(x['N_pred'] for x in values);gt=sum(x['N_GT'] for x in values)
        return dict(out,N_pred=n,N_GT=gt,rho_pred_mm3=1e9*n/out['V_um3'],rho_GT_mm3=1e9*gt/out['V_um3'],
                    MAE_N=mean([abs(x['N_pred']-x['N_GT']) for x in values]),
                    delta_N=n-gt,delta_rho_mm3=out['bias_mm3'])
    def scoped(group,unknown_n):
        out={}
        for k in metric_names:
            valid=[(r,value(r,k)) for r in group if value(r,k) is not None]
            complete=bool(group) and len(valid)==len(group) and not unknown_n
            out[k]=dict(full_mean=mean([x for _,x in valid]) if complete else None,
                available_mean=mean([x for _,x in valid]),expected_fields=None if unknown_n else len(group),
                numeric_fields=len(valid),available_fields=[r['seat'] for r,_ in valid],
                reason=None if complete else 'UNKNOWN_CHECK_ROSTER' if unknown_n else 'INCOMPLETE_OR_UNDEFINED')
        values=[(r,p10(r)) for r in group if p10(r)]
        full=bool(group) and len(values)==len(group) and not unknown_n
        return out,dict(full=count([x for _,x in values]) if full else None,available=count([x for _,x in values]),
                         expected_fields=None if unknown_n else len(group),numeric_fields=len(values),
                         available_fields=[r['seat'] for r,_ in values],
                         reason=None if full else 'UNKNOWN_CHECK_ROSTER' if unknown_n else 'INCOMPLETE_P10')
    def macro(animal_rows, key, *, pair=False):
        complete=[a for a in animal_rows if a['metrics'][key]['full_mean'] is not None]
        avail=[a for a in animal_rows if a['metrics'][key]['available_mean'] is not None]
        return dict(full_mean=mean([a['metrics'][key]['full_mean'] for a in complete]) if len(complete)==len(animal_rows) else None,
                    available_mean=mean([a['metrics'][key]['available_mean'] for a in avail]),
                    expected_n=len(animal_rows),numeric_n=len(complete),available_n=[a['n'] for a in avail],
                    reason=None if animal_rows and len(complete)==len(animal_rows) else 'INCOMPLETE_DECLARED_PAIRS' if pair else 'INCOMPLETE_DECLARED_ROSTER')
    unknown={r['biological_unit_id'] for r in evaluation['unknown_rosters']}
    groups=defaultdict(list)
    for row in rows:groups[row['target'],row['level'],row['variant']].append(row)
    levels=['3D'] if evaluation.get('route')=='ORTHOGONAL' else ['XY'] if evaluation.get('assembly_mode')=='XY_ONLY' else ['XY','3D']
    if 'slots' in evaluation:
        # Even a held field occupies its original seat. Dropping every arm
        # for one n must never improve an apparent full-roster mean.
        expected=[(digest(s),a['variant'],level) for s in evaluation['slots']
                  for a in evaluation['arms'][s['target']] for level in levels]
        actual={(r['seat'],r['variant'],r['level']) for r in rows}
        require(len(expected)==len(rows)==len(actual) and set(expected)==actual
                and all(r['seat']==digest({k:r[k] for k in ('project_id','scene_id','target',
                                                           'source_id','biological_unit_id')}) for r in rows),
                'LEARNING_EVALUATION_CHANGED','Потеряны объявленные позиции CHECK.')
    scopes=sorted({(r['target'],r['level']) for r in rows} or {(t,level) for t in evaluation['targets'] for level in levels})
    absolute=[];pairs=[]
    for t,level in scopes:
        arms=[a['variant'] for a in evaluation['arms'][t]]
        roster_n=sorted({r['biological_unit_id'] for r in rows if r['target']==t}|unknown)
        for variant in arms:
            by_n=defaultdict(list)
            for row in groups[t,level,variant]:by_n[row['biological_unit_id']].append(row)
            animals=[]
            for n in roster_n:
                metrics,density=scoped(by_n[n],n in unknown)
                animals.append(dict(n=n,relation='PREVIOUS' if n in evaluation['previous_n'][t] else
                    'NEW' if n in evaluation['current_n'][t] else 'OTHER',metrics=metrics,P10=density))
            p10_macro={}
            for coverage in ('full','available'):
                good=[a for a in animals if a['P10'][coverage]]
                p10_macro[coverage]=dict({k:mean([a['P10'][coverage][k] for a in good]) for k in
                  ('rho_pred_mm3','rho_GT_mm3','delta_rho_mm3','MAE_N','absolute_error_mm3')},n=[a['n'] for a in good]) if good and (
                   coverage=='available' or len(good)==len(animals)) else None
            absolute.append(dict(target=t,level=level,variant=variant,animals=animals,
                macro={k:macro(animals,k) for k in metric_names},macro_P10=p10_macro))
        for before,after in combinations(arms,2):
            indexes=[{r['seat']:r for r in groups[t,level,a]} for a in (before,after)]
            require(len(indexes[0])==len(groups[t,level,before]) and len(indexes[1])==len(groups[t,level,after])
                    and set(indexes[0])==set(indexes[1]),'LEARNING_CHECK_ROSTER','Не совпадают объявленные позиции arms.')
            fields=[];by_n=defaultdict(list)
            for seat in sorted(indexes[0]):
                a,b=[x[seat] for x in indexes]
                why=None
                if a['state']!='MEASURED' or b['state']!='MEASURED':why='CHECK_CELL_UNAVAILABLE'
                elif not a.get('conditions') or a['conditions']!=b.get('conditions'):why='DIFFERENT_CHECK_OPERATOR_OR_SUPPORT'
                values={}
                for key in metric_names:
                    x,y=value(a,key),value(b,key)
                    values[key]=dict(before=x,after=y,delta=y-x if why is None and x is not None and y is not None else None,
                        reason=why or ('UNDEFINED_OR_MISSING' if x is None or y is None else None))
                x,y=p10(a),p10(b)
                count_pair=dict(before=x,after=y) if why is None and x and y and (
                    x['N_GT'],x['V_um3'],x['frame'],x['reference_id'])==(y['N_GT'],y['V_um3'],y['frame'],y['reference_id']) else None
                raw_a,raw_b=[r.get('endpoints',{}).get('RAW_MASK_J',{}) for r in (a,b)]
                raw=None
                if not why and raw_a.get('state')==raw_b.get('state')=='READY' and raw_a['basis']==raw_b['basis'] and raw_a['J_GT']==raw_b['J_GT'] and raw_a['unit']==raw_b['unit']:
                    raw=dict(before=raw_a['J_pred'],after=raw_b['J_pred'],GT=raw_a['J_GT'],
                        delta=raw_b['J_pred']-raw_a['J_pred'],unit=raw_a['unit'])
                row=dict(seat=seat,project_id=a['project_id'],scene_id=a['scene_id'],n=a['biological_unit_id'],
                    metrics=values,counts=count_pair,RAW_MASK_J=raw,reason=why)
                fields.append(row);by_n[row['n']].append(row)
            animals=[]
            for n in roster_n:
                units=by_n[n];metrics={}
                for k in metric_names:
                    included=[r for r in units if r['metrics'][k]['delta'] is not None]
                    complete=bool(units) and len(included)==len(units) and n not in unknown
                    available=mean([r['metrics'][k]['delta'] for r in included])
                    metrics[k]=dict(full_mean=available if complete else None,available_mean=available,
                        expected_fields=None if n in unknown else len(units),numeric_fields=len(included),
                        available_fields=[r['seat'] for r in included],
                        reason=None if complete else 'INCOMPLETE_DECLARED_PAIRS')
                good=[r for r in units if r['counts']]
                available={k:count([r['counts'][k] for r in good]) for k in ('before','after')} if good else None
                density=dict(full=available if good and len(good)==len(units) and n not in unknown else None,
                    available=available,expected_fields=None if n in unknown else len(units),
                    numeric_fields=len(good),available_fields=[r['seat'] for r in good])
                for k in ('full','available'):
                    x=density[k]
                    if x:
                        x['delta_bias_mm3']=x['after']['delta_rho_mm3']-x['before']['delta_rho_mm3']
                        x['delta_MAE_N']=x['after']['MAE_N']-x['before']['MAE_N']
                animals.append(dict(n=n,relation='PREVIOUS' if n in evaluation['previous_n'][t] else
                    'NEW' if n in evaluation['current_n'][t] else 'OTHER',metrics=metrics,P10=density))
            subsets={name:[a for a in animals if name=='ALL' or a['relation']==name] for name in ('ALL','PREVIOUS','NEW','OTHER')}
            macro_values={}
            for name,group in subsets.items():
                density={}
                for key in ('full','available'):
                    valid=[a for a in group if a['P10'][key]]
                    density[key]=dict(delta_bias_mm3=mean([a['P10'][key]['delta_bias_mm3'] for a in valid]),
                        delta_MAE_N=mean([a['P10'][key]['delta_MAE_N'] for a in valid]),
                        n=[a['n'] for a in valid]) if valid and (key=='available' or len(valid)==len(group)) else None
                macro_values[name]=dict(metrics={k:macro(group,k,pair=True) for k in metric_names},P10=density)
            pairs.append(dict(target=t,level=level,before=before,after=after,fields=fields,animals=animals,macro=macro_values))
    return dict(absolute=absolute,pairs=pairs,averaging='PAIRED_FIELDS_WITHIN_N_THEN_EQUAL_N',
                AP_definition='TP/(TP+FP+FN)',density_unit='objects/mm3',raw_macro_reason='WAIT_COMMON_PHOTOMETRY',
                biological_qualification=False)
