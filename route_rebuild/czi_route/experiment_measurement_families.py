"""Per-ID D07 reducers and spatial recovery using the existing physical kernels."""
from collections import defaultdict
import math
import numpy as np

from .analysis_contracts import identity,RouteError
from .analysis_dataset_math import number,ratio,qc_statistics,z_summary,sample
from . import experiment_measurement_math as N


def _result(value,num,den,unit,objects,expected,**extra):
    return dict(value=value,numerator=num,denominator=den,unit=unit,
        state='MISSING' if value is None else 'VALID_ZERO' if value==0 else 'OBSERVED',
        reason='ZERO_DENOMINATOR_OR_MISSING_EVIDENCE' if value is None else None,
        coverage=dict(expected=expected,numeric=len(objects),eligible=len(objects)),
        source_ids=[o['object_key'] for o in objects],value_kind='OBSERVED',**extra)


def _selected(objects,q):
    key={'N_anchor':'anchor','N_P10':'P10'}.get(q['count_rule'])
    return [o for o in objects if not key or o['domains'][q['domain']].get(key) is True]


def _weights(rows,q):
    if q['depth']=='OBSERVED_CORE':return {r['unit_key']:1. for r in rows}
    weights={}
    for r in rows:
        s=r.get('scale') or {};k=N.parent_scale(s.get('A_um2'),s.get('V_parent_um3'))['k']
        weights[r['unit_key']]=k if k is not None and (s.get('k') is None or N.close(k,s['k'])) else None
    return weights


def _z(ev,objects,q,expected):
    from .analysis_dataset_units import DOMAIN_FAMILY
    selected={o['object_key'] for o in objects if o['domains'][q['domain']].get('anchor') is True}
    records=[r for r in ev.table('Z_WINDOW_REPRESENTATION') if r['scene_id'] in expected
             and r['target']==q['target'] and r['domain']==DOMAIN_FAMILY[q['domain']] and r['filter']=='ALL_IDS']
    per=[o for r in records for o in r['objects'] if o['object_key'] in selected]
    if (not records or not per and selected or any(not number(o.get('O')) or o['O'] not in (0,1) or not number(o.get('E')) or not 0<=o['E']<=1 for o in per)
            or any(r.get('margin_um') is None or r.get('state')=='UNSUPPORTED' for r in records)):
        return N.missing('Z_INTERVALS_OR_MARGIN_UNAVAILABLE',len(expected)),[]
    z=z_summary(per);metric=q['metric']
    num,den={'Z_N':(z['N'],None),'Z_O':(z['O'],None),'Z_E':(z['E'],None),
             'Z_ER':(z['O'],z['E']),'Z_DELTA_PP':(100*(z['O']-z['E']),z['N'])}[metric]
    value=num if den is None else ratio(num,den)
    definition=identity(dict(operator='CONDITIONAL_UNIFORM_ANCHOR_IN_ACQUIRED_SOURCE_Z_INTERVALS',
        anchor='FROZEN_ORIGINAL_ANCHOR',margins=sorted({r.get('margin_um') for r in records},key=str)))
    result=_result(value,num,den,'п.п.' if metric=='Z_DELTA_PP' else 'объекты' if metric in ('Z_N','Z_O','Z_E') else '1',per,len(selected),
        O=z['O'],E=z['E'],N=z['N'],definition_sha256s=[definition],intervals=per,
        qualification='CONDITIONAL_REPRESENTATION_NOT_UNOBSERVED_OBJECT_COUNT')
    if len(per)<len(selected):result.update(state='PARTIAL',reason='Z_OBJECT_EVIDENCE_INCOMPLETE')
    return result,[]


def object_raw_calibrated(ev,q,expected,calibration):
    objects=ev.objects(q,expected)
    if objects is None:return N.missing('RETAINED_OBJECT_IDS_UNAVAILABLE',len(expected))
    scales={(r['target'],r['family']):r for r in calibration['families']};values=[];sources=[]
    selected=_selected(objects,q)
    for o in selected:
        d=o['domains'][q['domain']];v=d.get('V_RAW_um3');j=d.get('J_raw_covered')
        scale=scales.get((o['target'],o['acquisition_family']))
        if scale and number(v) and v>0 and number(j):values.append(scale['a']*j/v+scale['b']);sources.append(o)
    stats=sample(values)
    return _result(stats['median'],None,None,calibration['scale_unit'],sources,len(selected),distribution=stats)


def _spatial(ev,rows,objects,q,expected):
    from .analysis_spatial_kernels import pair_statistics,empty_space,neighbours
    if q['depth']!='OBSERVED_CORE':
        # These descriptors keep acquired coordinates and radii under the 40 model.
        q={**q,'depth':'OBSERVED_CORE'}
    by=defaultdict(list)
    for o in _selected(objects,{**q,'count_rule':'N_anchor'}):by[o['scene_id'],o['target']].append(o)
    per=[];distances=[];source=[];reasons=[]
    for row in rows:
        if row['target']!=q['target']:continue
        os=by[row['scene_id'],row['target']];points=np.asarray([o['context']['anchor_xyz_um'] for o in os],float).reshape(-1,3)
        ids=[o['object_key'] for o in os]
        try:
            window,_,_=ev.window(row)
            if not window.contains(points).all():raise RouteError('SPATIAL_POINT_OUTSIDE','Якорь вне точной опоры.')
            r=q.get('radius_um',1.);rs=[r/2,r]
            if q['metric']=='NN_MEDIAN':
                result=neighbours(points,points,ids,ids,window,[],same=True)
                # Edge-limited search balls remain visible, never qualified as complete NN.
                keep=np.isfinite(result['distance']) & (result['distance']<=result['clearance'])
                distances.extend(result['distance'][keep].tolist());source.extend([o for o,k in zip(os,keep) if k])
                per.append(dict(scene_id=row['scene_id'],numeric=int(keep.sum()),total=len(os),edge_limited=int((~keep).sum())))
            elif q['metric']=='SPATIAL_F':
                seed=int(identity(dict(unit=row['unit_key'],ids=sorted(ids),radii=rs))[:8],16)
                result=empty_space(points,window,rs,seed,minimum_power=14,maximum_power=16)
                if result['state']!='OBSERVED':reasons.append('INSUFFICIENT_ACCURACY');continue
                per.append(dict(scene_id=row['scene_id'],numerator=float(result['numerator'][-1])*window.volume/result['probes'],
                    denominator=float(result['denominator'][-1])*window.volume/result['probes'],V=window.volume,
                    probes=result['probes'],state=result['state']))
                source.extend(os)
            else:
                result=pair_statistics(points,ids,window,rs);key='K' if q['metric']=='SPATIAL_K' else 'g'
                value=float(result[key][-1])
                if not math.isfinite(value):reasons.append(result.get('reason') or 'INSUFFICIENT_SPATIAL_POPULATION');continue
                per.append(dict(scene_id=row['scene_id'],value=value,V=window.volume));source.extend(os)
        except (OSError,RouteError,KeyError) as error:reasons.append(getattr(error,'code','EXACT_SPATIAL_WINDOW_UNAVAILABLE'))
    if q['metric']=='NN_MEDIAN':
        stats=sample(distances);value=stats['median'];num=den=None;unit='мкм'
    elif q['metric']=='SPATIAL_F':
        num=math.fsum(p['numerator'] for p in per);den=math.fsum(p['denominator'] for p in per);value=ratio(num,den);unit='1'
    else:
        num=math.fsum(p['value']*p['V'] for p in per);den=math.fsum(p['V'] for p in per);value=ratio(num,den);unit='мкм³' if q['metric']=='SPATIAL_K' else '1'
    definition=identity(dict(operator='ACQUIRED_EXACT_SUPPORT;TRANSLATION_K_G;BORDER_F_NN',
        metric=q['metric'],radii=[q.get('radius_um',1.)/2,q.get('radius_um',1.)],
        population='RETAINED_CORE_ANCHORS',aggregation='POOLED_BORDER_NN;VOLUME_WEIGHTED_K_G_F'))
    result=_result(value,num,den,unit,source,len(objects),per_scene=per,definition_sha256s=[definition],
        coordinates_scaled=False,refit=False)
    result['coverage']=dict(expected=len(expected),numeric=len(per),eligible=len(per),objects=len(objects),numeric_objects=len(source))
    if len(per)<len(expected) or reasons:result.update(state='PARTIAL' if value is not None else 'NOT_RECOMPUTED',reason=';'.join(sorted(set(reasons))) or 'SPATIAL_COVERAGE_PARTIAL')
    return result,reasons


def family_metric(ev,rows,q,expected):
    objects=ev.objects(q,expected)
    if objects is None:return N.missing('RETAINED_OBJECT_IDS_UNAVAILABLE',len(expected)),[]
    if not objects and any((r.get('eligible_IDs') or 0)>0 for r in rows):return N.missing('PER_ID_EVIDENCE_UNAVAILABLE',len(expected)),[]
    metric=q['metric'];selected=_selected(objects,q)
    if metric.startswith('P16'):
        anchors=[o for o in objects if o['domains'][q['domain']].get('anchor') is True]
        stats=qc_statistics(o['P16'] for o in anchors);bad,known,total,unknown=stats['BAD'],stats['K'],stats['T'],stats['UNKNOWN']
        observed_counts=dict(stats)
        if q['depth']!='OBSERVED_CORE':
            weights=_weights(rows,q)
            if any(weights.get(o['source_unit_key']) is None for o in anchors):return N.missing('PARENT_SCALE_UNAVAILABLE_OR_CHANGED',len(anchors)),[]
            states={s:math.fsum(weights[o['source_unit_key']] for o in anchors if o['P16']==s) for s in ('BAD','GOOD','WARN','UNKNOWN')}
            bad,unknown=states['BAD'],states['UNKNOWN'];total=math.fsum(states.values());known=total-unknown
            stats=dict(states,T=total,K=known,coverage=ratio(known,total),BAD_among_known=ratio(bad,known),BAD_bounds=[ratio(bad,total),ratio(bad+unknown,total)] if total else None)
        num,den={'P16_COVERAGE':(known,total),'P16_BAD_K':(bad,known),'P16_BAD_LOWER':(bad,total),'P16_BAD_UPPER':(bad+unknown,total)}[metric]
        definitions=sorted({identity(dict(profile=(o.get('P16_evidence') or {}).get('profile_id'),
            origin=(o.get('P16_evidence') or {}).get('diagnostics_origin'),rule='FROZEN_P16_CHANNEL_DESCRIPTOR')) for o in anchors
            if (o.get('P16_evidence') or {}).get('profile_id') and (o.get('P16_evidence') or {}).get('diagnostics_origin')})
        result=_result(ratio(num,den),num,den,'1',anchors,len(anchors),P16=stats,observed_P16=observed_counts,definition_sha256s=definitions)
        if q['depth']!='OBSERVED_CORE':result['value_kind']='SCENARIO_ESTIMATE'
        if not known:result['diagnostic_state']='UNKNOWN'
        return result,[]
    if metric.startswith('Z_'):return _z(ev,objects,q,expected)
    if metric in ('NN_MEDIAN','SPATIAL_K','SPATIAL_g','SPATIAL_F'):return _spatial(ev,rows,objects,q,expected)
    if metric in ('MORPH_MEDIAN','OBJECT_RAW_MEDIAN'):
        values=[];numeric=[]
        for o in selected:
            if metric=='MORPH_MEDIAN':value=o['context'].get(q.get('feature','volume_um3'))
            else:
                d=o['domains'][q['domain']];value=ratio(d.get('J_raw_covered'),d.get('V_RAW_um3'))
            if number(value):values.append(value);numeric.append(o)
        stats=sample(values)
        return _result(stats['median'],None,None,'ADU' if metric=='OBJECT_RAW_MEDIAN' else '1' if q.get('feature','').startswith('axis_ratio') else 'мкм³' if q.get('feature','volume_um3')=='volume_um3' else 'мкм',numeric,len(selected),
                       distribution=stats,coordinates_scaled=False),[]
    assignments=ev.table('CLUSTER_ASSIGNMENTS');by_id={o['object_key']:o for o in selected}
    mode=q.get('cluster_mode','MORPHOLOGY_FLUORESCENCE')
    assigned=[r for r in assignments if r['object_key'] in by_id and r.get('mode')==mode]
    models={r['model_id']:r for r in ev.table('CLUSTER_MODELS')}
    references={r.get('reference_model_id') for r in assigned};definitions=[]
    for ref in references:
        model=models.get(ref)
        if model:definitions.append(identity({k:model.get(k) for k in ('model_sha256','selected_features','mode','family')}))
    if any(models.get(ref) and number(models[ref].get('K')) and q['component']>=models[ref]['K'] for ref in references):return N.missing('COMPONENT_NOT_IN_FROZEN_REFERENCE',len(selected)),[]
    weights=_weights(rows,q)
    if any(weights.get(by_id[r['object_key']]['source_unit_key']) is None for r in assigned):return N.missing('PARENT_SCALE_UNAVAILABLE_OR_CHANGED',len(selected)),[]
    total=math.fsum(weights[by_id[r['object_key']]['source_unit_key']] for r in assigned)
    counts=math.fsum(weights[by_id[r['object_key']]['source_unit_key']] for r in assigned if r.get('component')==q['component'])
    result=_result(ratio(counts,total),counts,total,'1',assigned,len(selected),cluster_mode=mode,
        frozen_reference_ids=sorted(references,key=str),definition_sha256s=sorted(definitions),classifier_refit=False)
    if q['depth']!='OBSERVED_CORE':result['value_kind']='SCENARIO_ESTIMATE'
    if not assigned:
        result['reason']=';'.join(sorted({m.get('reason') or m['state'] for m in models.values() if m['target']==q['target']})) or 'FROZEN_CLUSTER_ASSIGNMENTS_UNAVAILABLE'
    return result,([] if len(references)==1 and len(definitions)==1 else ['LOCAL_LABELS_NOT_ALIGNED'])
