"""XY instance scores; never interpret independent plane IDs as 3D objects."""
import math
import numpy as np
from .remote_contracts import require
from .transfer_metrics import volume_metrics

def evaluate(truth,prediction,support,spacing=(1.,1.)):
    require(truth.ndim==3 and prediction.shape==truth.shape and support.shape==truth.shape,'XY_METRIC_GRID','Нужны одинаковые acquired ZYX arrays.')
    rows=[volume_metrics(t[None],p[None],s[None],(1.,*spacing)) for t,p,s in zip(truth,prediction,support)]
    for row in rows:
        row['schema']='compass.xy-plane-metrics/1';row['shape_yx']=row.pop('shape_zyx')[1:];row['spacing_yx_um']=row.pop('spacing_zyx_um')[1:]
        row['support_area_um2']=row.pop('core_volume_um3')
        for value in row['metrics'].values():value['FP_per_core_um2']=value.pop('FP_per_core_um3')
    result=dict(schema='compass.xy-metrics/1',space='ACQUIRED_CORE_XY_2D',positive_instances=sum(r['N_GT'] for r in rows),
        predicted_instances=sum(r['N_pred'] for r in rows),planes=rows,metrics={})
    for key in ('AP50','AP75'):
        counts={k:sum(r['metrics'][key][k] for r in rows) for k in ('TP','FP','FN')};den=sum(counts.values())
        value=counts['TP']/den if result['positive_instances'] and den else None
        result[key]=value;result['metrics'][key]=dict(value=value,**counts,denominator=den,
            precision=counts['TP']/(counts['TP']+counts['FP']) if counts['TP']+counts['FP'] else None,
            recall=counts['TP']/(counts['TP']+counts['FN']) if counts['TP']+counts['FN'] else None,
            reason=None if value is not None else 'EMPTY_POSITIVE_REFERENCE')
    result['count_error']=result['predicted_instances']-result['positive_instances']
    result['split_candidates']=sum(r['topology']['N_split_GT'] for r in rows)
    result['merge_candidates']=sum(r['topology']['N_merge_pred'] for r in rows)
    return result

def aggregate(rows,expected):
    require(len(expected)==len(set(expected)) and len({r['scene_id'] for r in rows})==len(rows) and {r['scene_id'] for r in rows}<=set(expected),
        'XY_METRIC_ROSTER','Повторная/чужая сцена.')
    out=dict(expected_stacks=len(expected),completed_stacks=len(rows),metrics={})
    for key in ('AP50','AP75'):
        values=[r['metrics'][key] for r in rows if r['metrics'][key] is not None]
        counts={k:sum(r['metrics']['metrics'][key][k] for r in rows) for k in ('TP','FP','FN')};den=sum(counts.values())
        out['metrics'][key]=dict(full_mean=math.fsum(values)/len(expected) if len(values)==len(expected) and expected else None,
            available_mean=math.fsum(values)/len(values) if values else None,minimum=min(values) if values else None,
            median=float(np.median(values)) if values else None,numeric_stacks=len(values),available_counts=counts,
            micro=counts['TP']/den if len(rows)==len(expected) and den else None,
            reason=None if len(rows)==len(expected) else 'INCOMPLETE_CHECK_COVERAGE')
    return out
