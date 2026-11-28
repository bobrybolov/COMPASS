"""Optional exact A/B/C result attachment. Archived XY comparisons stay separate."""
from itertools import product
import re

from .analysis_contracts import TARGETS, check_binding, identity, read, require
from .analysis_dataset_math import number, ratio
from .comparison_contracts import ARMS
from .comparison_report import CONTRASTS, checked
from .core import MODEL_SHA256
from . import xy_check_abc as XY


def _digest(value):
    return isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) is not None


def _binding(row,report,project_id):
    b=row.get('prediction_binding') or {}
    c=b.get('comparison') or {}
    ready=(row['state']=='COMPLETE' and report['environment_kind']=='REAL'
        and all(_digest(b.get(key)) for key in ('model_sha256','model_manifest_sha256','working_sha256',
            'preparation_sha256','profile_sha256','grid_sha256','normalization_sha256','route_plan_sha256','runtime_sha256'))
        and c.get('schema')=='compass.comparison-unit/1' and c.get('project_id')==project_id
        and c.get('plan_sha256')==report['plan_sha256'] and c.get('scope')==report['scope']
        and c.get('arm_id')==row['arm_id'] and b.get('scene_id')==row['scene_id'] and b.get('target')==row['target']
        and c.get('source_sha256')==row['source_sha256'] and _digest(row['source_sha256'])
        and c.get('profile_set_sha256')==row['profile_set_sha256'] and _digest(row['profile_set_sha256'])
        and (report['scope']!='CHECK' or _digest(row.get('GT_sha256'))
             and (c.get('GT') or {}).get('sha256')==row['GT_sha256'])
        and (c.get('model_role')=='FINETUNED' and b['model_sha256']!=MODEL_SHA256 if row['arm_id']==ARMS[2]
             else c.get('model_role')=='BASE_PRETRAINED' and b['model_sha256']==MODEL_SHA256))
    return b if ready else None


def _pair(left,right):
    if not left.get('binding') or not right.get('binding'):
        return 'EXACT_P17_PREDICTIONS_REQUIRED'
    a,b=left['binding'],right['binding']
    if left['report_sha256']!=right['report_sha256']:
        return 'DIFFERENT_P17_COMPARISON_PLANS'
    for name in ('grid_sha256','profile_sha256','route_plan_sha256','runtime_sha256'):
        if a[name]!=b[name]:
            return 'P17_DIFFERENT_'+name.upper()
    for name in ('source_sha256','profile_set_sha256','GT_sha256'):
        if left.get(name)!=right.get(name):
            return 'P17_DIFFERENT_'+name.upper()
    if (left['arm'],right['arm'])==(ARMS[1],ARMS[0]) and a['model_sha256']!=b['model_sha256']:
        return 'P17_BASE_WEIGHTS_CHANGED'
    if (left['arm'],right['arm'])==(ARMS[2],ARMS[1]) and any(
            a[name]!=b[name] for name in ('working_sha256','preparation_sha256','normalization_sha256')):
        return 'P17_W_OR_NORMALIZATION_BOUNDS_CHANGED'
    return None


def _endpoints(row):
    measure=row.get('measurement') or {};g=measure.get('geometry') or {}
    f=measure.get('fluorescence') or {};raw=f.get('object_core') or {};m=row.get('metrics') or {}
    counts=m.get('metrics') or {};top=m.get('topology') or {}
    out=dict(AP50=(counts.get('AP50') or {}).get('value'),AP75=(counts.get('AP75') or {}).get('value'),
        N_pred=g.get('N_intersect'),V_mask=g.get('V_mask_core_um3'),RAW_mask=raw.get('J_raw'),
        density=ratio(g.get('N_intersect'),g.get('V_full_um3'),1e9))
    out.update({k:m.get(k) for k in ('N_GT','count_error','absolute_count_error')})
    out.update({k:top.get(k) for k in ('N_split_GT','N_merge_pred','VI_split_bits','VI_merge_bits')})
    return out


def evaluate(plan,request,check_scenes,cohorts,cohort_ids,boundary):
    units={(u['scene_id'],u['target']):u for u in plan['units']}
    project=sorted({scene for scene,target in units});check_scenes=list(check_scenes);registry={}
    for pin in request.get('abc_reports',[]):
        boundary();path=check_binding(pin)
        if read(path).get('schema')==XY.SCHEMA:continue
        report=checked(path)
        scope=report['scope'];actual=report['scene_ids']
        if scope=='PROJECT':
            require(sorted(actual)==project,'DATASET_ABC_ROSTER','Сравнение A/B/C относится к другому PROJECT.')
        else:
            require(not check_scenes or sorted(actual)==check_scenes,'DATASET_ABC_ROSTER','Сравнение относится к другим CHECK.')
            check_scenes=sorted(actual)
        for row in report['rows']:
            key=(scope,row['scene_id'],row['target'],row['arm_id'])
            require(key not in registry,'DATASET_ABC_ROSTER','Несколько отчётов A/B/C на одну ячейку.')
            binding=_binding(row,report,plan['project_id'])
            unit=units.get((row['scene_id'],row['target'])) or {}
            native=(unit.get('native') or {}).get('file') or {}
            if scope=='PROJECT' and native.get('sha256')!=row['source_sha256']:
                binding=None
            registry[key]=dict(row,binding=binding,report_sha256=pin['sha256'])
    cells=[]
    for scope,roster in (('PROJECT',project),('CHECK',check_scenes)):
        for scene,target,arm in product(roster,TARGETS,ARMS):
            actual=registry.get((scope,scene,target,arm))
            binding=(actual or {}).get('binding')
            cells.append(dict(scope=scope,scene_id=scene,target=target,arm=arm,
                state='OBSERVED' if binding else 'MISSING',
                reason=None if binding else 'EXACT_P17_PREDICTION_AND_BINDINGS_REQUIRED',
                source_id=identity(dict(actual,arm=arm)) if actual else None,actual=actual))
    pairs=[]
    for scope,roster in (('PROJECT',project),('CHECK',check_scenes)):
        for scene,target,(label,left,right) in product(roster,TARGETS,CONTRASTS):
            a,b=(dict(registry.get((scope,scene,target,arm),{}),arm=arm) for arm in (left,right))
            why=_pair(a,b)
            f=[(r.get('measurement') or {}).get('fluorescence') or {} for r in (a,b)]
            whole=[v.get('whole_core') for v in f]
            same=all(v is not None for v in whole) and whole[0]==whole[1] and all(
                f[0].get(k)==f[1].get(k) and f[0].get(k) is not None for k in ('source_identity','unit'))
            left_values,right_values=_endpoints(a),_endpoints(b)
            for metric,x in left_values.items():
                y=right_values[metric]
                reason=why or ('P17_WHOLE_RAW_INVARIANCE_UNPROVEN' if metric=='RAW_mask' and not same else
                    'P17_ENDPOINT_UNAVAILABLE' if not number(x) or not number(y) else None)
                factor=100 if metric in ('AP50','AP75') else 1
                for cohort,chosen in (cohorts.items() if scope=='PROJECT' else [('FROZEN_CHECK_ROSTER',set(roster))]):
                    if scene not in chosen:continue
                    pairs.append(dict(scope=scope,cohort=cohort,cohort_id=cohort_ids.get(cohort),scene_id=scene,target=target,
                        contrast=label,metric_id=metric,left=x,right=y,delta=(x-y)*factor if reason is None else None,
                        state='OBSERVED' if reason is None else 'UNSUPPORTED',reason=reason,whole_raw_verified=same,
                        delta_unit='percentage_points' if factor==100 else None,
                        source_ids=[identity(r) for r in (a,b) if r.get('binding')],CHECK_used_to_select=False))
    return cells,pairs


def xy_evidence(plan,request,*,boundary=lambda:None):
    """Admit only comparisons for the same project, CHECK and applied weights."""
    project={(u['scene_id'],u['target']):u for u in plan['units']}
    check_reports=[r for up in plan['upstream'] for r in up.get('CHECK_reports',[])]
    registered={r['scene_id'] for report in check_reports for r in report['rows']}
    registered_GT={(r['scene_id'],r['target']):r['GT_identity']
                   for report in check_reports for r in report['rows'] if r.get('GT_identity')}
    attached={up['xy_check_abc']['sha256'] for up in plan['upstream'] if up.get('xy_check_abc')}
    evidence={}
    for pin in request.get('abc_reports',[]):
        boundary()
        value=read(check_binding(pin))
        if value.get('schema')!=XY.SCHEMA:continue
        XY.validate(value)
        require(value['project_id']==plan['project_id'] and value['environment']==request['environment']
            and (not registered or set(value['scene_ids'])==registered),
            'DATASET_XY_ABC_SCOPE','Сравнение XY другого проекта, среды или состава CHECK.')
        for row in value['rows']:
            key=row['scene_id'],row['target']
            unit=project.get(key)
            require(unit and unit['mode']==XY.ADAPTIVE and unit['model_sha256']==value['weights'][key[1]]
                and key not in evidence,'DATASET_XY_ABC_SCOPE','Сравнение другого поколения XY или повтор ячейки.')
            for cell in row['arms'].values():
                binding=cell.get('binding')
                if binding:
                    require(binding['profile_sha256']==unit['profile_sha256'] and cell['method']==unit['method'],
                        'DATASET_XY_ABC_PROFILE','Сравнение выполнено с другой замороженной сборкой.')
                    if unit.get('grid'):
                        from .analysis_sources import _xy_grid
                        g=_xy_grid(binding['grid']);u=unit['grid']
                        require(all(g[k]==u[k] for k in ('core_source_z','shape_yx','spacing_zyx_um','origin_xyz_um')),
                                'DATASET_XY_ABC_GRID','Сравнение выполнено в другом окне CHECK.')
                    if key in registered_GT and binding.get('GT_identity'):
                        require(binding['GT_identity']==registered_GT[key],'DATASET_XY_ABC_GT','Изменена закреплённая CHECK GT.')
            raw=row['arms'][XY.ARMS[0]].get('raw_preparation')
            if raw and pin['sha256'] not in attached:
                native=(unit.get('native') or {}).get('file') or {}
                require(raw['raw_source_sha256']==(native.get('sha256') or unit['source_file_id']),
                        'DATASET_XY_ABC_RAW','Сравнение по другому оригинальному CZI.')
            evidence[key]=dict(row,source_id=pin['sha256'])
    return evidence


def xy_tables(evidence, check_scenes):
    scenes=sorted({s for s,_ in evidence}) or list(check_scenes)
    cells=[];pairs=[]
    for scene,target in product(scenes,TARGETS):
        row=evidence.get((scene,target),{})
        arms=row.get('arms',{})
        endpoints={}
        for arm in XY.ARMS:
            cell=arms.get(arm,dict(state='MISSING',reason='XY_ABC_CHECK_NOT_ATTACHED'))
            values=_endpoints(cell)
            values['N_pred']=(cell.get('metrics') or {}).get('N_pred')
            endpoints[arm]=values
            cells.append(dict(scene_id=scene,target=target,arm=arm,source_id=row.get('source_id'),**cell))
        for label,i,j in XY.CONTRASTS:
            left,right=XY.ARMS[i],XY.ARMS[j]
            reason=XY.pair_reason(arms[left],arms[right]) if arms else 'XY_ABC_CHECK_NOT_ATTACHED'
            for metric in ('AP50','AP75','N_GT','N_pred','count_error','absolute_count_error',
                           'N_split_GT','N_merge_pred','VI_split_bits','VI_merge_bits'):
                a,b=endpoints[left][metric],endpoints[right][metric]
                why=reason or ('XY_ABC_ENDPOINT_UNAVAILABLE' if not number(a) or not number(b) else None)
                delta=(a-b)*(100 if metric in ('AP50','AP75') else 1) if why is None else None
                pairs.append(dict(scene_id=scene,target=target,contrast=label,metric_id=metric,delta=delta,
                    left=a,right=b,state='OBSERVED' if why is None else 'UNSUPPORTED',reason=why,
                    source_id=row.get('source_id'),CHECK_used_to_select=False))
    aggregate=[]
    for target,(contrast,_,_),metric in product(TARGETS,XY.CONTRASTS,('AP50','AP75')):
        values=[r['delta'] for r in pairs if (r['target'],r['contrast'],r['metric_id'])==(target,contrast,metric)
            and r['delta'] is not None]
        aggregate.append(dict(target=target,contrast=contrast,metric_id=metric,numeric=len(values),expected=4,
            mean_delta_pp=sum(values)/4 if len(values)==4 else None,
            available_mean_delta_pp=sum(values)/len(values) if values else None,
            state='OBSERVED' if len(values)==4 else 'PARTIAL' if values else 'MISSING',
            reason=None if len(values)==4 else 'XY_ABC_FOUR_COMPATIBLE_CHECK_REQUIRED'))
    return cells,pairs,aggregate
