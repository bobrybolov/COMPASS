"""Accumulate a frozen dataset snapshot from committed scene contributions."""
from __future__ import annotations

from collections import Counter, defaultdict
import math
from pathlib import Path

import numpy as np

from .analysis_contracts import TARGETS, identity, require, write_rows
from .analysis_dataset_math import (COUNTS, DEPTHS, DOMAINS, FILTERS, close, cohort_sets,
                                    decision_origin, distribution, kept, number, qc_statistics, ratio, sample, sensitivity, z_summary)
from .analysis_dataset_units import HIST_BINS, PAIRS, pack_hist, unpack_hist


METRICS = {
    'V': ('мкм³','Сумма физических вкладов опоры'),
    'N': ('обнаружения','Число по закреплённому правилу подсчёта'),
    'DENSITY': ('обнаружения/мм³','10⁹ ΣN / ΣV'),
    'MASK_V': ('мкм³','Сумма пересечений оставшихся масок с опорой'),
    'MASK_FRACTION': ('1','ΣV масок / ΣV опоры'),
    'RAW_WHOLE': ('ADU·мкм³','ΣI·v всей наблюдаемой области'),
    'RAW_MASK': ('ADU·мкм³','ΣI·v оставшихся масок'),
    'RAW_COMPLEMENT': ('ADU·мкм³','ΣI·v вне оставшихся масок'),
    'RAW_WHOLE_MEAN': ('ADU','ΣJ всей опоры / ΣV измеренной опоры'),
    'RAW_MASK_MEAN': ('ADU','ΣJ масок / ΣV измеренных масок'),
    'RAW_MASK_ON_SUPPORT': ('ADU','ΣJ масок / ΣV соответствующей опоры'),
    'NET_MASK': ('ADU·мкм³','Σ(Jᵢ − bᵢVᵢ) на общем множестве пригодного фона'),
    'NET_MASK_MEAN': ('ADU','ΣJ net / ΣV по тому же множеству ID'),
    'NET_ON_SUPPORT': ('ADU','ΣJ net / ΣV при полном покрытии масочного объёма'),
}


def _total(rows,key):
    return math.fsum(r[key] for r in rows) if rows else None


def _record(identity_fields, metric_id, value, numerator, denominator, sources, expected,
            *, reason=None, state=None, eligible=None):
    unit,formula=METRICS[metric_id]
    if state is None:
        state=('MISSING' if value is None else 'VALID_EMPTY' if not expected else
               'EXTRAPOLATED' if identity_fields['depth']==DEPTHS[1] else 'VALID_ZERO' if value==0 else 'OBSERVED')
    return dict(**identity_fields,metric_id=metric_id,value=value,numerator=numerator,denominator=denominator,
                unit=unit,formula=formula,state=state,reason=reason or ('NO_ELIGIBLE_SUPPORT' if value is None else None),
                coverage=dict(expected=expected,eligible=len(sources) if eligible is None else eligible,numeric=len(sources)),
                source_ids=[r['support_key'] for r in sources])


def support_rows(unit):
    for name,d in unit['domains'].items():
        for filter_name in FILTERS:
            f=d['filters'].get(filter_name)
            for depth in DEPTHS:
                scale=d.get('scale');k=(scale or {}).get('k') if depth==DEPTHS[1] else 1.
                state=d['state'];reason=d['reason']
                if depth==DEPTHS[1] and k is not None and f is not None:
                    state='EXTRAPOLATED'
                if k is None and f is not None:
                    state='UNSUPPORTED';reason='SCENARIO_REQUIRES_NONEMPTY_PARENT_SUPPORT'
                value=lambda x: x*k if x is not None and k is not None else None
                row=dict(scene_id=unit['scene_id'],unit_key=unit['unit_key'],target=unit['target'],
                    analysis_group=unit['analysis_group'],variant=unit['variant'],family=unit['family'],
                    raw_unit=unit['raw_unit'],domain=name,filter=filter_name,depth=depth,
                    state=state,reason=reason,domain_id=d.get('domain_id'),
                    parent=d.get('parent'),scale=scale)
                row['support_key']=identity({key:row[key] for key in ('unit_key','domain','filter','depth')})
                if not f or k is None:
                    row.update({key:None for key in ('V','Vm',*COUNTS,'Jw','Jm','Jc','Jn','Vn')})
                    row.update(source_ids=[],excluded_ids=[],unknown_anchor_ids=d.get('unknown_anchor_ids',[]),
                               raw_IDs=0,eligible_IDs=0,net_IDs=0,raw_reason=reason,QC=None)
                    yield row;continue
                whole=d['raw_whole'];mask=f['raw_mask'];complement=f['raw_complement']
                row.update(V=value(d['V_um3']),Vm=value(f['V_mask_um3']),
                    **{key:f[key] if depth==DEPTHS[0] else value(f[key]) for key in COUNTS},
                    Jw=value(whole['J_raw']),Jm=value(mask['J_raw']),Jc=value(complement['J_raw']),
                    Jn=value(f['J_net']),Vn=value(f['V_net_um3']),source_ids=f['source_ids'],
                    excluded_ids=f['excluded_ids'],unknown_anchor_ids=d['unknown_anchor_ids'],
                    raw_IDs=f['raw_IDs'],eligible_IDs=f['eligible_IDs'],net_IDs=f['net_IDs'],
                    raw_reason=whole.get('reason'),QC=f['QC'])
                if depth==DEPTHS[0]:
                    row['raw_support']=f.get('raw_support')
                    row['digital_statistics']={key:{k:v for k,v in stats.items() if k!='hist'}
                        for key,stats in (('WHOLE',whole),('MASK',mask),('COMPLEMENT',complement))}
                yield row


def unavailable_unit(unit):
    """An address in the expected roster with no measured signal or mask support."""
    domains={name:dict(state='MISSING',reason=unit['reason'],filters={},depth=[]) for name in DOMAINS}
    return dict(scene_id=unit['scene_id'],unit_key=unit['key'],target=unit['target'],
                analysis_group=unit['analysis_group'],variant=unit['variant'],
                family=None,raw_unit=None,objects=[],domains=domains,Z_representation=[],
                declared_missing=True)


def metric_rows(rows, axes, expected, *, geometry=True, raw=True):
    known=[r for r in rows if r['V'] is not None]
    n_key=axes['count_rule'];counted=[r for r in known if r[n_key] is not None]
    signal=[r for r in known if r['Jw'] is not None and r['Jm'] is not None and r['Jc'] is not None]
    net=[r for r in signal if r['Jn'] is not None and r['Vn'] is not None]
    empty=expected==0
    V=_total(known,'V') if not empty else 0.
    Vm=_total(known,'Vm') if not empty else 0.
    N=_total(counted,n_key) if not empty else 0
    if axes['depth']==DEPTHS[0] and N is not None:N=int(N)
    Vcount=_total(counted,'V');Vs=_total(signal,'V');Vms=_total(signal,'Vm')
    Jw,Jm,Jc=(_total(signal,key) for key in ('Jw','Jm','Jc'))
    Jn,Vn=_total(net,'Jn'),_total(net,'Vn')
    complete_net=bool(signal) and len(net)==len(signal) and math.isclose(Vn,Vms,rel_tol=1e-9,abs_tol=1e-8)
    if signal:close(Jw,Jm+Jc,'Проектный native RAW: whole = mask + complement.')
    geom_reason=next((r['reason'] for r in rows if r['reason']),None)
    raw_reason=next((r['raw_reason'] for r in rows if r.get('raw_reason')),None)
    output=[]
    def add(metric_id,value,n,d,source,reason=None,eligible=None):
        output.append(_record(axes,metric_id,value,n,d,source,expected,
                              reason=reason if value is None else None,
                              state='VALID_EMPTY' if empty or known and V==0 and value==0 else None,eligible=eligible))
    if geometry:
        add('V',V,V,None,known,geom_reason)
        add('N',N,N,None,counted,'COUNT_RULE_UNAVAILABLE' if known else geom_reason)
        add('DENSITY',ratio(N,Vcount,1e9),N,Vcount,counted,'ZERO_OR_UNKNOWN_COUNTING_SUPPORT')
        add('MASK_V',Vm,Vm,None,known,geom_reason)
        add('MASK_FRACTION',ratio(Vm,V),Vm,V,known,'ZERO_OR_UNKNOWN_PHYSICAL_SUPPORT')
    if raw:
        why=raw_reason or geom_reason or 'NO_REGISTERED_RAW_SUPPORT'
        add('RAW_WHOLE',Jw,Jw,Vs,signal,why,len(known))
        add('RAW_MASK',Jm,Jm,Vms,signal,why,len(known))
        add('RAW_COMPLEMENT',Jc,Jc,Vs-Vms if Vs is not None else None,signal,why,len(known))
        add('RAW_WHOLE_MEAN',ratio(Jw,Vs),Jw,Vs,signal,why,len(known))
        add('RAW_MASK_MEAN',ratio(Jm,Vms),Jm,Vms,signal,why,len(known))
        add('RAW_MASK_ON_SUPPORT',ratio(Jm,Vs),Jm,Vs,signal,why,len(known))
        add('NET_MASK',Jn,Jn,Vn,net,'NO_COMPATIBLE_P10_BACKGROUND',len(signal))
        add('NET_MASK_MEAN',ratio(Jn,Vn),Jn,Vn,net,'ZERO_OR_UNKNOWN_NET_SUPPORT',len(signal))
        add('NET_ON_SUPPORT',ratio(Jn,Vs) if complete_net else None,Jn,Vs,net,'INCOMPLETE_NET_COVERAGE',len(signal))
        for row in output:
            if row['metric_id'].startswith(('RAW','NET')):
                row['coverage'].update(eligible_IDs=sum(v['eligible_IDs'] for v in known),
                    raw_IDs=sum(v['raw_IDs'] for v in signal),net_IDs=sum(v['net_IDs'] for v in net),
                    mask_V_expected_um3=Vm,mask_V_raw_um3=Vms,mask_V_net_um3=Vn)
    return output


def pair_row(a,b,count,intersection,union):
    V=a['V'];require(b['V'] is not None,'DATASET_PAIR','Общая опора отсутствует.')
    close(V,b['V'],'Два канала имеют разные объёмы общей опоры.')
    require(a['domain_id']==b['domain_id'],'DATASET_PAIR','Разные физические определения общей опоры.')
    ak,bk=a['scale']['k'],b['scale']['k']
    if ak is None or bk is None:
        require(ak is bk,'DATASET_PAIR','Только у одного канала доступен перенос 40 мкм.')
    else:
        close(ak,bk,'У двух каналов разные множители 40 мкм.')
    va,vb=a['Vm'],b['Vm'];u=V-vb
    require(u>=-1e-8 and intersection<=min(va,vb)+1e-8,'DATASET_PAIR','Пересечение превышает маску или опору.')
    na,nb=a[count],b[count]
    return dict(scene_id=a['scene_id'],analysis_group=a['analysis_group'],domain=a['domain'],
                domain_id=a['domain_id'],filter=a['filter'],depth=a['depth'],count_rule=count,
                A=a['target'],B=b['target'],V=V,V_A=va,V_B=vb,U=max(0.,u),V_intersect=intersection,
                V_union_all=union,N_A=na,N_B=nb,
                source_ids=[a['support_key'],b['support_key']])


def _pair_summary(rows, expected):
    # Each endpoint uses its own explicitly paired scene set. An unavailable
    # count never suppresses the measured geometry.
    count_rows=[r for r in rows if r['N_A'] is not None and r['N_B'] is not None]
    V,VA,VB,U,I=( _total(rows,key) for key in ('V','V_A','V_B','U','V_intersect'))
    NA,NB,CV,CU=(_total(count_rows,key) for key in ('N_A','N_B','V','U'))
    baseA,baseB=ratio(NA,CV,1e9),ratio(NB,CV,1e9);residual=ratio(NA,CU,1e9)
    return dict(state=('EXTRAPOLATED' if rows[0]['depth']==DEPTHS[1] else 'OBSERVED') if rows else 'VALID_EMPTY' if not expected else 'UNSUPPORTED',
        reason=None if rows else 'NO_SCENES' if not expected else 'PAIRED_TISSUE_OR_COMMON_SUPPORT_UNAVAILABLE',
        coverage=dict(expected=expected,eligible=len(rows),numeric=len(count_rows)),
        V_um3=V,V_A_um3=VA,V_B_um3=VB,U_um3=U,V_intersect_um3=I,
        V_union_all_um3=_total(rows,'V_union_all'),N_A=NA,N_B=NB,count_V_um3=CV,count_U_um3=CU,
        density_A=baseA,density_B=baseB,density_A_residual=residual,ratio_N=ratio(baseA,baseB),
        ratio_N_residual=ratio(residual,baseB),ratio_V=ratio(VA,VB),
        ratio_V_residual=ratio(ratio(VA,U),ratio(VB,V)),
        residual_reason='ZERO_OR_UNKNOWN_RESIDUAL_VOLUME' if U is None or U<=0 else None,
        overlap_A=ratio(I,VA),overlap_B=ratio(I,VB),Dice=ratio(2*I,VA+VB) if I is not None else None,
        scene_ids=[r['scene_id'] for r in rows],count_scene_ids=[r['scene_id'] for r in count_rows],
        source_ids=[key for row in rows for key in row['source_ids']])


def _object_features(row,name):
    d=row['domains'].get(name) or {};c=row['context'];s=row['surface'] or {};axes=c.get('ellipsoid_axes_um') or [None]*3
    return dict(context_volume=c['volume_um3'],intersection_volume=d.get('V_um3'),
                equivalent_diameter=c.get('equivalent_diameter_um'),extent=c.get('bbox_extent'),
                L1=axes[0],L2=axes[1],L3=axes[2],
                L1_L2=c.get('axis_ratio_L1_L2'),L2_L3=c.get('axis_ratio_L2_L3'),
                acquired_Z=len(c['occupied_source_z']),sphericity=s.get('sphericity'),
                mesh_area=s.get('area_um2'),mesh_volume=s.get('enclosed_volume_um3'),
                J_raw=d.get('J_raw'),J_net=d.get('J_net'),q_raw=ratio(d.get('J_raw'),d.get('V_um3')),
                q_net=ratio(d.get('J_net'),d.get('V_um3')))


def collect(scenes,plan,cohort,request,folder,*,boundary=lambda:None):
    """Single traversal of the per-scene commits. JSONL tables remain portable."""
    from .analysis_dataset_upstream import annexes, frozen_clusters

    scope=cohort_sets(cohort['scene_rows']);snapshot=request['snapshot_id']
    cohort_ids={c:cohort['id'] if c=='QC_SELECTED' else identity(dict(kind=c,cohort=cohort['id'],roster=sorted(v)))
                for c,v in scope.items()}
    tables={};table_root=Path(folder)/'tables'
    def save(name,rows):
        manifest=write_rows(table_root,name.lower(),(dict(snapshot_id=snapshot,**row) for row in rows),
                            max_rows=500,max_bytes=16<<20)
        tables[name]=dict(manifest,state='OBSERVED' if manifest['rows'] else 'VALID_EMPTY')
    decisions=[dict(r,decision_origin=decision_origin(r)) for r in cohort['scene_rows']]
    decision_by_scene={r['scene_id']:r for r in decisions}
    save('SCENE_ACCOUNTING',(dict(cohort=k,cohort_id=cohort_ids[k],decision_origin=origin,
        decision=decision,N_scenes=len(subset),scene_ids=subset)
        for k,roster in scope.items() for origin in ('INDIVIDUAL','GROUP','DEFAULT_RETAINED','ORIGIN_UNKNOWN')
        for decision in ('INCLUDE','EXCLUDE')
        for subset in [[r['scene_id'] for r in decisions if r['scene_id'] in roster
                        and (r['decision_origin'],r['decision'])==(origin,decision)]]))
    supports=[];objects=[];depth_rows=[];pairs=[];z_rows=[];retention=[];stats_rows=[]
    histograms={};models=defaultdict(set);unit_commits=[];missing=0
    for measured,proof in scenes:
        boundary();scene=measured['scene_id'];unit_commits.append(proof)
        decision_by_scene[scene]['priority_p16_states']=measured.get('priority_p16_states',[])
        groups=[k for k,s in scope.items() if scene in s]
        local={}
        for unit in measured['units']:
            key=unit['unit_key'];target=unit['target']
            if unit.get('declared_missing'):
                missing+=1
            else:
                models[target].add((unit['analysis_group'],unit['variant']))
            objects.extend(unit['objects']);local[target]={}
            for row in support_rows(unit):
                supports.append(row);local[target][row['domain'],row['filter'],row['depth']]=row
            for domain,d in unit['domains'].items():
                for line in d['depth']:
                    depth_rows.append(dict(line,scene_id=scene,unit_key=key,target=target,domain=domain,domain_id=d['domain_id']))
                whole_hist=None
                for f,filtered in d['filters'].items():
                    if d['raw_whole']['hist'] is None or filtered['raw_mask']['hist'] is None:
                        continue
                    if not unit['family']:
                        continue  # Unregistered acquisitions remain per-scene.
                    if whole_hist is None:whole_hist=unpack_hist(d['raw_whole']['hist'])
                    mask_hist=unpack_hist(filtered['raw_mask']['hist'])
                    for population in groups:
                        k=(population,unit['analysis_group'],unit['variant'],target,unit['family'],domain,f)
                        if k not in histograms:histograms[k]=dict(whole=np.zeros(HIST_BINS),mask=np.zeros(HIST_BINS),rows=0)
                        entry=histograms[k]
                        entry['whole']+=whole_hist;entry['mask']+=mask_hist;entry['rows']+=1
            for record in unit['Z_representation']:
                for f in FILTERS:
                    eligible={r['id'] for r in unit['objects'] if kept(r,f)}
                    rows=[r for r in record['objects'] if r['id'] in eligible]
                    z_rows.append(dict(scene_id=scene,unit_key=key,target=target,filter=f,domain=record['domain'],
                        state=record['state'],reason=record['reason'],margin_um=record.get('margin_um'),
                        **(z_summary(rows) if record['state']!='UNSUPPORTED' else dict(N=None,O=None,E=None,ER=None)),
                        objects=rows))
            if unit.get('raw_retention'):retention.append(dict(unit_key=key,scene_id=scene,target=target,**unit['raw_retention']))
        for cross in measured['cross']:
            domain=cross['domain'];f=cross['filter']
            for p in cross['intersections']:
                for depth in DEPTHS:
                    a=local[p['A']][domain,f,depth];b=local[p['B']][domain,f,depth]
                    if a['V'] is None or b['V'] is None:continue
                    k=a['scale']['k'] if depth==DEPTHS[1] else 1.
                    for count in COUNTS:
                        pairs.append(pair_row(a,b,count,k*p['V_intersect_um3'],k*cross['V_union_all_um3']))
    save('SUPPORTS',supports);save('OBJECTS',objects);save('DEPTH',depth_rows);save('PAIRED_SCENES',pairs)
    save('Z_WINDOW_REPRESENTATION',z_rows);save('NATIVE_RETENTION',retention)
    supports_by=defaultdict(list);pairs_by=defaultdict(list)
    for row in supports:supports_by[row['target'],row['analysis_group'],row['variant'],row['domain'],row['filter'],row['depth']].append(row)
    for row in pairs:pairs_by[row['analysis_group'],row['A'],row['B'],row['domain'],row['filter'],row['depth'],row['count_rule']].append(row)
    metrics=[];pair_aggregates=[];robust=[];z_aggregates=[];qc_aggregates=[];regions=[]
    for name,roster in scope.items():
        boundary()
        for (target,group,variant,domain,f,depth),rows in sorted(supports_by.items()):
            actual=[r for r in rows if r['scene_id'] in roster]
            axes=dict(cohort=name,cohort_id=cohort_ids[name],target=target,analysis_group=group,variant=variant,
                      domain=domain,domain_id=identity([r['domain_id'] for r in actual]),filter=f,depth=depth,
                      aggregate='DATASET',scene_id=None,family=None)
            if f==FILTERS[0] and depth==DEPTHS[0]:
                known=[r for r in actual if r['QC'] is not None]
                statuses=('GOOD','WARN','BAD','UNKNOWN')
                q=qc_statistics(v for status in statuses for v in [status]*sum(r['QC'][status] for r in known))
                qc_aggregates.append(dict(axes,**q,
                    BAD_low=q['BAD_bounds'][0] if q['BAD_bounds'] else None,
                    BAD_high=q['BAD_bounds'][1] if q['BAD_bounds'] else None,
                    expected_scenes=len(actual),numeric_scenes=len(known),
                    state='OBSERVED' if q['T'] else 'VALID_EMPTY' if known else 'UNSUPPORTED',
                    reason='P16_UNKNOWN_FOR_ALL_IDS' if q['T'] and not q['K'] else
                    'PHYSICAL_SUPPORT_UNAVAILABLE' if not known else None,
                    source_ids=[r['support_key'] for r in known]))
            physical=[r for r in actual if r['V'] is not None]
            regions.append(dict(axes,V=_total(physical,'V'),Vm=_total(physical,'Vm'),
                expected=len(actual),numeric=len(physical),source_ids=[r['support_key'] for r in physical],
                state='OBSERVED' if physical else 'UNSUPPORTED',
                reason=None if physical else 'PHYSICAL_SUPPORT_UNAVAILABLE'))
            families=defaultdict(list)
            for row in actual:families[row['family'] or 'UNREGISTERED_SOURCE:'+row['scene_id']].append(row)
            for count in COUNTS:
                metrics.extend(metric_rows(actual,dict(axes,count_rule=count),len(actual),raw=False))
            for family,r in sorted(families.items()):
                metrics.extend(metric_rows(r,dict(axes,count_rule='N_anchor',family=family),len(r),geometry=False))
        for group in sorted({u['analysis_group'] for u in plan['units']}):
            for a,b in PAIRS:
                for domain in ('CORE',*DOMAINS[3:]):
                    for f in FILTERS:
                        for depth in DEPTHS:
                            for count in COUNTS:
                                key=group,a,b,domain,f,depth,count
                                chosen=[r for r in pairs_by[key] if r['scene_id'] in roster]
                                axes=dict(cohort=name,cohort_id=cohort_ids[name],analysis_group=group,A=a,B=b,
                                          domain=domain,filter=f,depth=depth,count_rule=count)
                                pair_aggregates.append(dict(axes,**_pair_summary(chosen,len(roster))))
                                if (a,b)==TARGETS[:2] and depth==DEPTHS[0]:
                                    valid=[r for r in chosen if r['N_A'] is not None and r['N_B'] is not None]
                                    if valid:
                                        robust.append(dict(axes,**sensitivity(sum(r['N_A'] for r in valid),
                                            sum(r['N_B'] for r in valid)),scene_ids=[r['scene_id'] for r in valid],
                                            source_ids=[k for r in valid for k in r['source_ids']]))
        for target in TARGETS:
            for domain in ('CORE','COMMON_CORE','T_COMMON_CORE'):
                for f in FILTERS:
                    rows=[r for r in z_rows if (r['target'],r['domain'],r['filter'])==(target,domain,f)
                          and r['scene_id'] in roster and r['state']!='UNSUPPORTED']
                    axes=dict(cohort=name,cohort_id=cohort_ids[name],target=target,domain=domain,filter=f)
                    z_aggregates.append(dict(axes,state='OBSERVED' if rows else 'UNSUPPORTED',
                        reason=None if rows else 'FROZEN_MARGIN_OR_SUPPORT_UNAVAILABLE',
                        coverage=dict(expected=len(roster),numeric=len(rows)),scene_ids=[r['scene_id'] for r in rows],
                        **(z_summary([o for r in rows for o in r['objects']]) if rows else dict(N=None,O=None,E=None,ER=None))))
    selected=scope['QC_SELECTED'];excluded=scope['ALL_EXPECTED']-selected
    for rows in supports_by.values():
        for field in ('V','Vm','N_anchor','N_intersect','N_P10','Jw','Jm','Jc'):
            known=[r for r in rows if r[field] is not None]
            if known:
                close(_total(known,field),math.fsum(r[field] for r in known if r['scene_id'] in selected)+
                      math.fsum(r[field] for r in known if r['scene_id'] in excluded),
                      'Аддитивность исходного, выбранного и исключённого состава.')
    raw_cdf=[];raw_histograms=[]
    for k,h in histograms.items():
        population,group,variant,target,family,domain,f=k
        for part,bin_mass in (('WHOLE',h['whole']),('MASK',h['mask']),('COMPLEMENT',np.maximum(h['whole']-h['mask'],0))):
            axis=dict(cohort=population,cohort_id=cohort_ids[population],analysis_group=group,
                variant=variant,target=target,family=family,domain=domain,filter=f,depth=DEPTHS[0],part=part,
                coverage=h['rows'])
            stats_rows.append(dict(axis,**distribution(bin_mass)))
            raw_histograms.append(dict(axis,encoding='BASE64_ZLIB_FLOAT64_VOLUME',hist=pack_hist(bin_mass)))
            bins=np.flatnonzero(bin_mass);cdf=np.cumsum(bin_mass[bins])
            if len(bins):
                for i in _cdf_indices(cdf):
                    raw_cdf.append(dict(axis,level=int(bins[i]),cdf=float(cdf[i]/cdf[-1]),
                                        numerator=float(cdf[i]),denominator=float(cdf[-1])))
    save('SCENES',decisions)
    save('METRICS',metrics);save('PAIRS',pair_aggregates);save('SENSITIVITY',robust)
    save('Z_REPRESENTATION_AGGREGATES',z_aggregates);save('RAW_DISTRIBUTIONS',stats_rows)
    save('RAW_CDF',raw_cdf);save('RAW_HISTOGRAMS',raw_histograms)
    save('QC_AGGREGATES',qc_aggregates);save('REGION_COMPARISON',regions)
    numeric_groups=defaultdict(list);populations=Counter()
    for row in objects:
        for name,d in row['domains'].items():
            if not d['V_um3']:continue
            feature_values=_object_features(row,name)
            pop='COMPLETE_P10' if d['P10'] else 'OBSERVED_FRAGMENT' if row['censored'] else 'OBSERVED_OTHER'
            for cohort_name,roster in scope.items():
                if row['scene_id'] not in roster:continue
                for f in FILTERS:
                    if not kept(row,f):continue
                    key=(cohort_name,row['analysis_group'],row['target'],name,f,pop);populations[key]+=1
                    for feature,value in feature_values.items():
                        family=row['acquisition_family'] if feature.startswith(('J_','q_')) else None
                        if feature.startswith(('J_','q_')) and not family:family='UNREGISTERED_SOURCE:'+row['scene_id']
                        numeric_groups[key+(family,feature)].append(value)
    save('OBJECT_STATISTICS',(dict(cohort=k[0],cohort_id=cohort_ids[k[0]],analysis_group=k[1],target=k[2],
        domain=k[3],filter=k[4],population=k[5],family=k[6],feature=k[7],expected=populations[k[:6]],
        **sample(values)) for k,values in numeric_groups.items()))
    def object_cdf():
        for k,values in numeric_groups.items():
            if k[7]!='intersection_volume':continue
            v=sorted(v for v in values if number(v))
            if v:
                level,cdf=np.unique(v,return_counts=True);cdf=np.cumsum(cdf)
                for i in _cdf_indices(cdf):
                    yield dict(cohort=k[0],cohort_id=cohort_ids[k[0]],analysis_group=k[1],target=k[2],
                        domain=k[3],filter=k[4],population=k[5],feature=k[7],family=k[6],
                        level=float(level[i]),cdf=float(cdf[i]/cdf[-1]),numerator=int(cdf[i]),
                        denominator=int(cdf[-1]),expected=populations[k[:6]])
    save('OBJECT_CDF',object_cdf())
    annexes(plan,request,supports,objects,scope,cohort_ids,retention,save,boundary)
    frozen_clusters(plan,request,objects,supports,scope,cohort_ids,folder,save,boundary)
    summary=dict(scenes=len(scope['ALL_EXPECTED']),units=len({r['unit_key'] for r in supports}),objects=len(objects),
        cohorts={k:dict(id=cohort_ids[k],scenes=len(s),scene_ids=sorted(s)) for k,s in scope.items()},
        decisions=dict(Counter(r['decision_origin'] for r in decisions)),
        models={k:[list(v) for v in sorted(values)] for k,values in models.items()},
        numeric_RAW_units=len({r['unit_key'] for r in supports if r['domain']=='CORE' and r['Jw'] is not None}),
        tissue_units=len({r['unit_key'] for r in supports if r['domain']=='T_COMMON' and r['V'] is not None}),
        compatibility_counts=_control_counts(supports,has_gaps=bool(missing)))
    if missing:
        summary.update(verified_units=summary['units']-missing,missing_units=missing)
    guard=plan.get('profiles',{}).get('guard')
    if guard:
        summary['guard_profile']=guard
        if plan['profiles'].get('guard_scope'):
            summary['guard_scope']=plan['profiles']['guard_scope']
    status=plan.get('profiles',{}).get('guard_resolution')
    if status:
        summary['guard_resolution']=status
    return dict(tables=tables,summary=summary,unit_commits=unit_commits,metric_registry=METRICS)


def _cdf_indices(cdf):
    # Exact ranks at the plotted thresholds; full observations are retained.
    return np.unique(np.searchsorted(cdf,np.linspace(0,cdf[-1],101),side='left'))


def _control_counts(supports,*,has_gaps=False):
    result={}
    for target in TARGETS:
        rows=[r for r in supports if r['target']==target and r['depth']==DEPTHS[0] and r['filter']==FILTERS[0]]
        core=[r['N_intersect'] for r in rows if r['domain']=='CORE' and r['N_intersect'] is not None]
        common=[r['N_P10'] for r in rows if r['domain']=='COMMON_ROI' and r['N_P10'] is not None]
        result[target]=dict(CORE_intersect=sum(core) if core or not has_gaps else None,
            COMMON_ROI_P10=sum(common) if common or not has_gaps else None)
    return result
