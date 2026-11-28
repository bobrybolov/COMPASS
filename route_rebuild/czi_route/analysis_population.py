"""Exact received-object summaries, cached by frozen manifests and cohort."""
import copy
from collections import defaultdict
from pathlib import Path
import numpy as np
from .analysis_contracts import *
_CACHE={}


def _bucket():return dict(N=0,volume=[],q_net=[],q_raw=[],J_net=[],V_net=[],families=set(),scene_values=defaultdict(list))


def summarize_objects(root,plan,results,cohort,boundary=lambda:None):
    selected=[u for u in plan['units'] if u['scene_id'] in cohort['included_scenes'] and u['key'] in results]
    key=identity(dict(cohort=cohort['id'],units={u['key']:results[u['key']]['objects'] for u in selected}))
    if key in _CACHE:return copy.deepcopy(_CACHE[key])
    bags=defaultdict(lambda:dict(observed=0,sources=set(),complete=_bucket(),guarded=_bucket()))
    for u in selected:
        boundary();bag=bags[(u['analysis_group'],u['target'])];bag['sources'].add(u['source_file_id'])
        for i,row in enumerate(iter_rows(Path(root)/'units'/u['key'],results[u['key']]['objects'])):
            if i%500==0:boundary()
            bag['observed']+=1
            if not row['observed_complete'] or not row['anchor_in_core']:continue
            for scope in ('complete','guarded'):
                if scope=='guarded' and row['guard']['eligible'] is not True:continue
                b=bag[scope];b['N']+=1;v=row['context']['volume_um3'];b['volume'].append(v);b['scene_values'][row['scene_id']].append(v)
                f=row.get('fluorescence',{});raw=f.get('context');net=(f.get('net') or {}).get('context')
                if raw:b['q_raw'].append(raw['mean']);b['families'].add(row.get('acquisition_family'))
                if net:b['q_net'].append(net['q_net']);b['J_net'].append(net['J_net']);b['V_net'].append(net['V_um3']);b['families'].add(row.get('acquisition_family'))
    out={}
    for (group,target),bag in bags.items():
        units=[u for u in plan['units'] if u['analysis_group']==group and u['target']==target and u['scene_id'] in cohort['included_scenes']];measured=sum(u['key'] in results for u in units);unknown=len(units)-measured;metrics=[];scenes=[]
        for scope in ('complete','guarded'):
            b=bag[scope];base=dict(target=target,analysis_group=group,cohort_id=cohort['id'],domain_id=scope.upper()+'_FULL_OBSERVED_OBJECTS',expected=b['N'],eligible=b['N'],coverage_unit='OBJECTS_IN_RECEIVED_MASKS',expected_units=len(units),measured_units=measured,unknown_object_count_units=unknown,biological_n=1,complete=unknown==0,source_file_ids=sorted(bag['sources']))
            signal_ok=len(bag['sources'])<=1 or len(b['families'])==1 and None not in b['families']
            def add(name,value,unit,n,reason=None,**kw):
                metrics.append(metric(scope+':'+name,value,unit,reason=reason or 'NO_ELIGIBLE_COMPLETE_OBJECTS' if value is None else None,numeric=n,**base,**kw))
            add('N_complete',b['N'],'objects',b['N'])
            for name,values,unit,raw in [('full_volume',b['volume'],'um3',False),('q_net',b['q_net'],'ADU',True),('q_raw',b['q_raw'],'ADU',True)]:
                good=bool(values) and (not raw or signal_ok);why='ACQUISITION_COMPARABILITY_UNKNOWN' if values and raw and not signal_ok else 'BACKGROUND_OR_NATIVE_UNAVAILABLE' if raw else None
                for reducer in ('median','P25','P75'):
                    value=float(np.median(values)) if reducer=='median' and good else float(np.percentile(values,25 if reducer=='P25' else 75)) if good else None
                    add(reducer+'_'+name,value,unit,len(values) if good else 0,why)
            V=sum(b['V_net']);J=sum(b['J_net']);add('volume_weighted_q_net',J/V if V and signal_ok else None,'ADU',len(b['q_net']) if signal_ok else 0,'ACQUISITION_COMPARABILITY_UNKNOWN' if not signal_ok else 'BACKGROUND_OR_NATIVE_UNAVAILABLE',numerator=J if b['q_net'] else None,denominator=V if b['q_net'] else None)
            scenes.extend(dict(scene_id=s,target=target,analysis_group=group,object_scope=scope,N=len(v),median_full_volume_um3=float(np.median(v)),IQR_full_volume_um3=np.percentile(v,[25,75]).tolist(),cohort_id=cohort['id']) for s,v in sorted(b['scene_values'].items()))
        out[(group,target)]=dict(metrics=metrics,scene_rows=scenes)
    if len(_CACHE)>=8:_CACHE.clear()
    _CACHE[key]=copy.deepcopy(out);return out
