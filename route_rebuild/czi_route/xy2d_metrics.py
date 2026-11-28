"""Per-acquired-XY profiles; never present slice identities as whole 3D cells."""
import numpy as np
from .remote_contracts import require
from .sections import component_labels
from .transfer_metrics import volume_metrics

def evaluate(truth,prediction,support,source_z,spacing_yx):
    require(truth.shape==prediction.shape==support.shape and truth.ndim==3 and len(source_z)==len(truth),
            'XY2D_METRIC_GRID','Нужны совпадающие acquired XY плоскости и source Z.')
    planes=[]
    for i,z in enumerate(source_z):
        gt,gt_mapping=component_labels(truth[i]);pd,pd_mapping=component_labels(prediction[i])
        m=volume_metrics(gt[None],pd[None],support[i:i+1],(1.,*spacing_yx))
        scores={}
        for key,row in m['metrics'].items():
            row=dict(row);row['FP_per_area_um2']=row.pop('FP_per_core_um3');scores[key]=row
        planes.append(dict(source_z=z,N_GT=m['N_GT'],N_pred=m['N_pred'],state=m['state'],
            metrics=scores,topology=m['topology'],GT_mapping=gt_mapping,prediction_mapping=pd_mapping,
            count_error=m['count_error'],support_area_um2=float(support[i].sum()*np.prod(spacing_yx))))
    result=dict(schema='compass.xy2d-metrics/1',space='ACQUIRED_XY_2D',planes=planes,
        acquired_planes=len(planes),positive_instances=sum(r['N_GT'] for r in planes),
        predicted_instances=sum(r['N_pred'] for r in planes),instance_unit='XY_OBJECT_PROFILES_NOT_3D_CELLS',
        count_error=sum(r['count_error'] for r in planes),counts={},scientific_qualification=False)
    for key in ('AP50','AP75'):
        counts={k:sum(r['metrics'][key][k] for r in planes) for k in ('TP','FP','FN')};den=sum(counts.values())
        value=counts['TP']/den if result['positive_instances'] and den else None
        result[key]=value;result['counts'][key]=dict(counts,value=value,
            precision=counts['TP']/(counts['TP']+counts['FP']) if counts['TP']+counts['FP'] else None,
            recall=counts['TP']/(counts['TP']+counts['FN']) if counts['TP']+counts['FN'] else None,
            reason=None if value is not None else 'NO_POSITIVE_GT_PROFILES')
    return result

def aggregate(rows,expected):
    require(len({r['scene_id'] for r in rows})==len(rows) and {r['scene_id'] for r in rows}<=set(expected),
            'XY2D_COVERAGE','Повторная или чужая CHECK-сцена.')
    valid=[r['metrics'] for r in rows if r['state']=='COMPLETE'];complete=len(valid)==len(expected) and bool(expected)
    output=dict(expected_stacks=len(expected),completed_stacks=len(valid),full_coverage=complete,space='ACQUIRED_XY_2D',metrics={})
    for key in ('AP50','AP75'):
        values=[v[key] for v in valid if v[key] is not None]
        counts={k:sum(v['counts'][key][k] for v in valid) for k in ('TP','FP','FN')};den=sum(counts.values())
        output['metrics'][key]=dict(equal_stack_mean=sum(values)/len(expected) if complete and len(values)==len(expected) else None,
            available_stack_mean=sum(values)/len(values) if values else None,numeric_stacks=len(values),
            micro=counts['TP']/den if complete and den else None,available_counts=counts,
            reason=None if complete and len(values)==len(expected) else 'INCOMPLETE_OR_UNDEFINED_CHECK_COVERAGE')
    return output
