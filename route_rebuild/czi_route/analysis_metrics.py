"""Explicit N/V denominators, same-domain ratios and field-instance hierarchy."""
from collections import defaultdict
import numpy as np
from .analysis_contracts import *

def unit_metrics(unit,result,rows):
    g=result['geometry'];base=dict(target=unit['target'],scene_id=unit['scene_id'],source_file_id=unit['source_file_id'],variant=unit['variant'],analysis_group=unit['analysis_group'],source_unit_key=unit['key']);out=[]
    def add(name,value,units,**kw):out.append(metric(name,value,units,**base,**kw))
    add('N_intersect',g['N_intersect'],'objects',domain_id='CORE');add('V_full',g['V_full_um3'],'um3',domain_id='CORE');add('rho_intersect',1e9*g['N_intersect']/g['V_full_um3'],'objects/mm3',numerator=g['N_intersect'],denominator=g['V_full_um3'],domain_id='CORE');add('N_censored',g['N_censored'],'objects',domain_id='CORE')
    for name,d in result['domains'].items():
        s=d['summary'];V=s['volume_um3'];N=s['count'];vm=s['mask_volume_um3'];valid_count=d.get('count_supported',True);reason=d.get('reason')
        for mid,value,units,num,den in [('N',N if valid_count else None,'objects',None,None),('V',V,'um3',None,None),('rho',1e9*N/V if V and valid_count else None,'objects/mm3',N if valid_count else None,V),('phi',vm/V if V else None,'1',vm,V),('V_mask',vm,'um3',None,None),('rho_outside',1e9*N/(V-vm) if V>vm and valid_count else None,'objects/mm3',N if valid_count else None,V-vm)]:
            add(name+':'+mid,value,units,reason=reason or ('ZERO_COMPLEMENT_VOLUME' if mid=='rho_outside' and V==vm else 'EMPTY_DOMAIN' if not V else 'GUARD_REFERENCE_UNAVAILABLE') if value is None else None,numerator=num,denominator=den,domain_id=d['id'])
        signal=result.get('domain_signals',{}).get(name,{})
        for part in ('whole','mask','complement'):
            v=(signal.get('statistics') or {}).get(part);add(name+':J_raw_'+part,v['J_raw'] if v else None,(signal.get('unit') or 'ADU')+'*um3',reason=signal.get('reason') or 'NATIVE_DOMAIN_SIGNAL_UNAVAILABLE' if not v else None,domain_id=d['id'])
        C=signal.get('C',{});add(name+':cohort_net_J_over_domain',C.get('net_contribution_J_over_domain'),signal.get('unit') or 'ADU',reason='BACKGROUND_OR_SUPPORT_INCOMPLETE' if C.get('net_contribution_J_over_domain') is None else None,numerator=C.get('J_net'),denominator=V,domain_id=d['id'],numeric=C.get('net_numeric',0),expected=len(s['object_ids']))
        shared=s.get('V_shared_complement_um3');add(name+':rho_outside_shared',1e9*N/shared if shared is not None and shared>0 and valid_count else None,'objects/mm3',reason='SHARED_COMPLEMENT_OR_GUARDED_COUNT_UNAVAILABLE' if shared is None or shared<=0 or not valid_count else None,numerator=N if valid_count else None,denominator=shared,domain_id=d['id'])
    eligible=[r for r in rows if r['guard']['eligible'] is True];vol=[r['context']['volume_um3'] for r in eligible];q=[r['fluorescence']['net']['context']['q_net'] for r in eligible if (r.get('fluorescence',{}).get('net') or {}).get('context')]
    add('guarded:median_full_volume',float(np.median(vol)) if vol else None,'um3',reason=None if vol else 'NO_ELIGIBLE_COMPLETE_OBJECTS',expected=len(rows),eligible=len(eligible),numeric=len(vol),domain_id='FULL_OBJECT');add('guarded:median_q_net',float(np.median(q)) if q else None,'ADU',reason=None if q else 'BACKGROUND_OR_RAW_UNAVAILABLE',expected=len(eligible),eligible=len(q),numeric=len(q),domain_id='FULL_OBJECT')
    net=[r for r in eligible if (r.get('fluorescence',{}).get('net') or {}).get('context')];J=sum(r['fluorescence']['net']['context']['J_net'] for r in net);V=sum(r['context']['volume_um3'] for r in net)
    add('guarded:volume_weighted_q_net',J/V if V else None,'ADU',reason=None if V else 'BACKGROUND_OR_RAW_UNAVAILABLE',numerator=J if net else None,denominator=V if net else None,expected=len(eligible),eligible=len(net),numeric=len(net),domain_id='FULL_OBJECT')
    return out

def summarize(plan,unit_results,cohort,*,include_sources=True,include_anatomy=True,root=None,boundary=lambda:None):
    """Pool compatible scene numerators and volumes first. Never average ratios."""
    scene_set=set(cohort['included_scenes'])&{u['scene_id'] for u in plan['units']};units=[u for u in plan['units'] if u['scene_id'] in scene_set];groups=defaultdict(list)
    for u in units:groups[(u['analysis_group'],u['target'])].append(u)
    for u in plan['units']:groups.setdefault((u['analysis_group'],u['target']),[])
    summaries=[]
    for (generation,target),us in sorted(groups.items()):
        done=[(u,unit_results[u['key']]) for u in us if u['key'] in unit_results];domains=sorted({'ROI','GUARD','COMMON_ROI','T_COMMON'}|set(n for _,r in done for n in r['domains']));metrics=[]
        for name in domains:
            pairs=[(u,r['domains'][name],r.get('domain_signals',{}).get(name,{})) for u,r in done if name in r['domains']]
            if not pairs:
                if not us:
                    for mid,unit_ in [('N','objects'),('V','um3'),('V_mask','um3'),('rho','objects/mm3'),('phi','1')]:metrics.append(metric(mid+':'+name,0 if mid in ('N','V','V_mask') else None,unit_,reason='EMPTY_SELECTED_COHORT' if mid in ('rho','phi') else None,target=target,analysis_group=generation,cohort_id=cohort['id'],domain_id=name,expected=0,eligible=0,numeric=0,scene_ids=[],observed_volume_um3=0.,complete=True,scope='EMPTY_SELECTION_NOT_A_ZERO_BIOLOGICAL_SAMPLE',biological_n=1))
                    continue
                reason='UPSTREAM_MASK_NOT_AVAILABLE' if not done else 'TISSUE_SUPPORT_UNKNOWN' if name=='T_COMMON' and not plan['profiles'].get('tissue') else 'COMMON_GUARD_OR_REQUIRED_CHANNEL_UNAVAILABLE'
                for mid,unit_ in [('N','objects'),('V','um3'),('V_mask','um3'),('rho','objects/mm3'),('phi','1')]:metrics.append(metric(mid+':'+name,None,unit_,reason=reason,target=target,analysis_group=generation,cohort_id=cohort['id'],domain_id=name,expected=len(us),eligible=0,numeric=0,scene_ids=[],observed_volume_um3=None,complete=False,scope='AVAILABLE_FIELD_INSTANCES_UNKNOWN_OVERLAP',biological_n=1))
                continue
            numeric=[(u,d,s) for u,d,s in pairs if d.get('count_supported',True) and not (cohort.get('guarded') and name in ('ROI','T_ROI'))];V=sum(d['summary']['volume_um3'] for _,d,_ in pairs);vm=sum(d['summary']['mask_volume_um3'] for _,d,_ in pairs);N=sum(d['summary']['count'] for _,d,_ in numeric);count_known=len(numeric)==len(pairs) and len(pairs)>0;dens=[1e9*d['summary']['count']/d['summary']['volume_um3'] for _,d,_ in numeric if d['summary']['volume_um3']>0]
            base=dict(target=target,analysis_group=generation,cohort_id=cohort['id'],domain_id=name,expected=len(us),eligible=len(pairs),numeric=len(numeric),scene_ids=[u['scene_id'] for u,_,_ in pairs],source_file_ids=sorted({u['source_file_id'] for u,_,_ in pairs}),variant_label=us[0].get('mode','')+' · '+us[0].get('method','')+' · '+generation[:8],scope='AVAILABLE_FIELD_INSTANCES_UNKNOWN_OVERLAP',biological_n=1,complete=len(pairs)==len(us),observed_volume_um3=V,excluded_expected_scenes=sorted({u['scene_id'] for u in plan['units'] if u['scene_id'] not in scene_set}),count_scope='GUARDED_ANCHORS' if name!='ROI' else 'OBSERVED_ANCHORS_CENSORING_RETAINED')
            reason=None if count_known else 'GUARD_OR_REQUIRED_INPUT_UNAVAILABLE'
            metrics.append(metric('N:'+name,N if count_known else None,'objects',reason=reason,**base));metrics.append(metric('rho:'+name,1e9*N/V if V>0 and count_known else None,'objects/mm3',reason=reason or 'EMPTY_DOMAIN' if not V or not count_known else None,numerator=N if count_known else None,denominator=V,scene_median=float(np.median(dens)) if dens else None,scene_IQR=np.percentile(dens,[25,75]).tolist() if dens else None,**base));metrics.append(metric('phi:'+name,vm/V if V else None,'1',reason='EMPTY_DOMAIN' if not V else None,numerator=vm,denominator=V,**{**base,'numeric':len(pairs)}));metrics.append(metric('V:'+name,V,'um3',**{**base,'numeric':len(pairs)}));metrics.append(metric('V_mask:'+name,vm,'um3',**{**base,'numeric':len(pairs)}))
            raw=[s for _,_,s in pairs if s.get('state')=='OBSERVED'];rawJ=sum(s['statistics']['mask']['J_raw'] for s in raw);rawV=sum(s['physical_domain_volume_um3'] for s in raw);families=[(u.get('native') or {}).get('acquisition_family') or plan['profiles'].get('acquisition_family') for u,d,sg in pairs if sg.get('state')=='OBSERVED'];signal_compatible=len(raw)<=1 or bool(families) and all(f and f==families[0] for f in families)
            metrics.append(metric('mask_J_over_domain:'+name,rawJ/rawV if rawV and signal_compatible else None,'ADU',reason='NATIVE_RAW_UNAVAILABLE' if not rawV else 'ACQUISITION_COMPARABILITY_UNKNOWN' if not signal_compatible else None,numerator=rawJ if raw else None,denominator=rawV if raw else None,**{**base,'numeric':len(raw)}))
            for suffix,den in [('outside',V-vm),('outside_shared',sum(d['summary'].get('V_shared_complement_um3') or 0 for _,d,_ in pairs) if all(d['summary'].get('V_shared_complement_um3') is not None for _,d,_ in pairs) else None)]:
                value=1e9*N/den if count_known and den is not None and den>0 else None;metrics.append(metric('rho_'+suffix+':'+name,value,'objects/mm3',reason=reason or 'COMPLEMENT_VOLUME_OR_UNION_UNAVAILABLE' if value is None else None,numerator=N if count_known else None,denominator=den,**{**base,'numeric':len(numeric) if value is not None else 0}))
            for part in ('whole','complement'):
                J=sum(s['statistics'][part]['J_raw'] for s in raw);value=J/rawV if rawV and signal_compatible else None
                metrics.append(metric(part+'_J_over_domain:'+name,value,'ADU',reason='ACQUISITION_COMPARABILITY_UNKNOWN' if rawV and not signal_compatible else 'NATIVE_RAW_UNAVAILABLE' if value is None else None,numerator=J if raw else None,denominator=rawV if raw else None,**{**base,'numeric':len(raw) if value is not None else 0,'complete':len(raw)==len(us) and value is not None}))
            net=[s for s in raw if s.get('C',{}).get('net_contribution_J_over_domain') is not None];netJ=sum(s['C']['J_net'] for s in net);netV=sum(s['physical_domain_volume_um3'] for s in net);value=netJ/netV if netV and signal_compatible else None
            metrics.append(metric('cohort_net_J_over_domain:'+name,value,'ADU',reason='ACQUISITION_COMPARABILITY_UNKNOWN' if netV and not signal_compatible else 'BACKGROUND_OR_SUPPORT_INCOMPLETE' if value is None else None,numerator=netJ if net else None,denominator=netV if net else None,object_scope='SAME_COUNTED_COHORT_IN_NAMED_DOMAIN',**{**base,'numeric':len(net) if value is not None else 0,'complete':len(net)==len(us) and value is not None}))
        summaries.append(dict(analysis_group=generation,target=target,expected_units=len(us),measured_units=len(done),metrics=metrics,unique_cell_total=None,unique_total_reason='FIELD_OVERLAP_OR_SAMPLING_NOT_QUALIFIED'))
    ratios=[]
    for generation in sorted({g for g,_ in groups}):
        bytarget={s['target']:s for s in summaries if s['analysis_group']==generation}
        for name in ('COMMON_ROI','T_COMMON',*(['PARTITION_COMMON','T_PARTITION_COMMON'] if plan['profiles'].get('counting_partition') else [])):
            for first,second,label in [('488_soma','647_soma','TH_NeuN'),('647_soma','DAPI_nucleus','NeuN_DAPI')]:
                A=bytarget.get(first);B=bytarget.get(second)
                for kind,mid in [('count','N'),('volume','V_mask')]:
                    a=next((m for m in A['metrics'] if m['metric_id']==mid+':'+name),None) if A else None;b=next((m for m in B['metrics'] if m['metric_id']==mid+':'+name),None) if B else None
                    compatible=a and b and a['value'] is not None and b['value'] is not None and a['scene_ids']==b['scene_ids'] and a['observed_volume_um3']==b['observed_volume_um3'];value=a['value']/b['value'] if compatible and b['value']!=0 else None
                    reason=None if value is not None else 'ZERO_DENOMINATOR' if compatible and b['value']==0 else 'COMMON_SCENES_DOMAIN_OR_CHANNEL_MISSING'
                    paired=len(a['scene_ids']) if compatible else 0;ratios.append(metric('R_'+kind+'_'+label+':'+name,value,'1',reason=reason,numerator=a['value'] if a else None,denominator=b['value'] if b else None,cohort_id=cohort['id'],domain_id=name,expected=len({u['scene_id'] for u in units}),eligible=paired,numeric=paired if value is not None else 0,analysis_group=generation,components=[a,b],aggregation='RATIO_OF_POOLED_TERMS_NOT_MEAN_SCENE_RATIO',coverage_unit='PAIRED_SCENE'))
    if root is not None:
        from .analysis_population import summarize_objects
        populations=summarize_objects(root,plan,unit_results,cohort,boundary)
        for channel in summaries:
            extra=populations.get((channel['analysis_group'],channel['target']),{});channel['metrics'].extend(extra.get('metrics',[]));channel['scene_population']=extra.get('scene_rows',[])
    from .analysis_normalization import normalized_metric
    for channel in summaries:
        for m in channel['metrics']:
            target=channel['target'];instrument=plan['profiles'].get('instruments',{}).get(target) or (plan['profiles'].get('instrument') if (plan['profiles'].get('instrument') or {}).get('target')==target else None);controls=plan['profiles'].get('controls_by_metric',{}).get('|'.join((target,m['metric_id'],m['domain_id']))) or plan['profiles'].get('controls_by_target',{}).get(target) or (plan['profiles'].get('controls') if (plan['profiles'].get('controls') or {}).get('target')==target else None)
            m['scales']=normalized_metric(m['value'],unit=m['unit'],target=target,acquisition_family=plan['profiles'].get('acquisition_family'),instrument=instrument if 'ADU' in m['unit'] else None,controls=controls,metric_id=m['metric_id'],domain_id=m['domain_id'])
            if 'ADU' not in m['unit']:m['scales']['instrument_reason']='NOT_APPLICABLE_PHYSICAL_METRIC'
    for channel in summaries:
        partition=next((m for name in ('T_PARTITION_COMMON','PARTITION_COMMON','PARTITION_GUARD') for m in channel['metrics'] if m['metric_id']=='N:'+name and m['value'] is not None),None)
        channel['disjoint_detection_anchors']=partition['value'] if partition and partition['complete'] and plan.get('partition_validation',{}).get('state')=='OBSERVED' else None
        channel['disjoint_scope']='REGISTERED_DISJOINT_DETECTION_ANCHORS_NOT_ESTABLISHED_CELL_IDENTITIES' if channel['disjoint_detection_anchors'] is not None else 'REGISTERED_PARTITION_AND_COMPLETE_SUPPORT_REQUIRED'
    source_groups=[]
    if include_sources:
        for source_id in sorted({u['source_file_id'] for u in units}):
            sub=summarize({**plan,'units':[u for u in plan['units'] if u['source_file_id']==source_id]},unit_results,cohort,include_sources=False,include_anatomy=False,root=root,boundary=boundary);source_groups.append(dict(source_file_id=source_id,scene_ids=sorted({u['scene_id'] for u in units if u['source_file_id']==source_id}),channels=sub['channels'],ratios=sub['ratios'],biological_n=1,level='SOURCE_FIELD_GROUP_NOT_INDEPENDENT_ANIMAL'))
    anatomical=[];registration=plan['profiles'].get('anatomical_registration')
    if include_anatomy and registration:
        from .analysis_registration import map_point
        registered=defaultdict(set)
        for u in units:
            if not u.get('grid'):continue
            try:point=map_point(u['grid']['origin_xyz_um'],u,registration)
            except RouteError:continue
            if point['reason'] is None and point.get('anatomy'):
                entry=registration['scenes'][u['scene_id']];registered[(point['anatomy'],point.get('side'),entry.get('section_level_um'))].add(u['scene_id'])
        for (region,side,level),scenes in sorted(registered.items(),key=lambda x:str(x[0])):
            sub=summarize({**plan,'units':[u for u in plan['units'] if u['scene_id'] in scenes]},unit_results,cohort,include_sources=False,include_anatomy=False,root=root,boundary=boundary);anatomical.append(dict(project_id=plan['project_id'],anatomical_ROI=region,side=side,section_level_um=level,scene_ids=sorted(scenes),channels=sub['channels'],ratios=sub['ratios'],biological_n=1,scope='REGISTERED_SCENE_ROI_FIELD_INSTANCES_NOT_ORGAN_TOTAL'))
    selection=[]
    for group,target in sorted(groups):
        allunits=[u for u in plan['units'] if (u['analysis_group'],u['target'])==(group,target)];allpairs=[(u,unit_results[u['key']]['domains']['ROI']['summary']) for u in allunits if u['key'] in unit_results];kept=[(u,s) for u,s in allpairs if u['scene_id'] in scene_set]
        def sums(items):
            N=sum(s['count'] for _,s in items);V=sum(s['volume_um3'] for _,s in items);return dict(N=N,V_um3=V,rho_per_mm3=1e9*N/V if V else None,numeric_scenes=len(items))
        selection.append(dict(analysis_group=group,target=target,all_received=sums(allpairs),selected_received=sums(kept),expected_scenes=len(allunits),unknown_scenes=len(allunits)-len(allpairs),excluded_scenes=sorted({u['scene_id'] for u in allunits}-scene_set),cohort_id=cohort['id'],object_selection='SCENE_ONLY_BEFORE_GUARD',scope='AVAILABLE_ROSTER_COMPOSITION_NOT_CAUSAL_OR_ANIMAL_EFFECT'))
    return dict(schema='compass.analysis-summaries/1',cohort_id=cohort['id'],channels=summaries,ratios=ratios,source_groups=source_groups,anatomical_groups=anatomical,selection_accounting=selection,scene_count=len(scene_set),expected_scene_count=len({u['scene_id'] for u in plan['units']}),biological_n=1)
