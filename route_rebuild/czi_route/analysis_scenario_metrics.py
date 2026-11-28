"""Conservative scenario sums on frozen physical and native-RAW supports."""
from __future__ import annotations

from collections import defaultdict
import math

from .analysis_contracts import TARGETS, identity, require
from .analysis_dataset_collect import METRICS
from .analysis_dataset_math import COUNTS, DEPTHS, TOL, close, number, ratio

def _close(a,b):
    return math.isclose(a,b,rel_tol=TOL["rtol"],abs_tol=TOL["atol"])


FORMULAS = {**METRICS,
    'RAW_COMPLEMENT_ON_SUPPORT': ('ADU','ΣJ вне масок / ΣV RAW-опоры'),
    'RAW_COMPLEMENT_MEAN': ('ADU','ΣJ вне масок / ΣV RAW вне масок'),
    'RAW_MASK_SIGNAL_FRACTION': ('1','ΣJ масок / ΣJ всей RAW-опоры'),
    'RAW_SUPPORT_COVERAGE': ('1','ΣV RAW-опоры / ΣV геометрии'),
    'NET_VOLUME_COVERAGE': ('1','ΣV с пригодным фоном / ΣV RAW масок'),
    'RAW_MASK_VOLUME': ('мкм³','ΣV RAW внутри оставшихся масок'),
    'RAW_SUPPORT_VOLUME': ('мкм³','ΣV физического пересечения области с native RAW'),
    'RATIO_N': ('1','(ΣN_A / ΣV) / (ΣN_B / ΣV)'),
    'RATIO_N_RESIDUAL': ('1','(ΣN_A / Σ(V−V_B)) / (ΣN_B / ΣV)'),
    'DELTA_N': ('обнаружения','ΣN_A − ΣN_B на общей опоре'),
}
SIGNAL = ('Jw','Jm','Jc','Jn','Vn','V_RAW','Vm_RAW','Vc_RAW')
SCALABLE = ('V','Vm',*COUNTS,*SIGNAL)


def total(rows,key):
    return math.fsum(r[key] for r in rows) if rows else None


def _raw_fields(row):
    if row.get('raw_support') and row['raw_support'].get('Jw') is not None:
        return dict(row['raw_support'])
    if not number(row.get('Jw')):
        return dict(V_RAW=None,Vm_RAW=None,Vc_RAW=None,Jw=None,Jm=None,Jc=None,Jn=None,Vn=None)
    # v1 only emits an integral for complete native coverage. A missing v1
    # integral cannot be reconstructed from the covered volume alone.
    stats=row.get('digital_statistics') or {}
    for part,key in (('WHOLE','V'),('MASK','Vm')):
        v=(stats.get(part) or {}).get('V_um3')
        if number(v):close(v,row[key],'V1 native RAW не совпал с геометрической опорой.')
    return dict(V_RAW=row['V'],Vm_RAW=row['Vm'],Vc_RAW=max(0.,row['V']-row['Vm']),
        **{k:row.get(k) for k in ('Jw','Jm','Jc','Jn','Vn')})


def filtered(base, retained, *, reference=None):
    """Retain exact prior scalar results when an identical filter exists."""
    source=reference or base
    scalar={k:source.get(k) for k in ('V','Vm',*COUNTS,'raw_reason','state','reason',
                                     'eligible_IDs','raw_IDs','net_IDs','source_ids','excluded_ids')}
    scalar.update(_raw_fields(source))
    if reference is not None or base['V'] is None:
        scalar['distribution_state']='COMMITTED_LEGACY' if scalar['Jw'] is not None else 'MISSING'
        return scalar

    domain=base['domain'];ds=[(r['id'],r['domains'][domain]) for r in retained if domain in r['domains']]
    masks=[(id_,d) for id_,d in ds if d['V_um3']>0]
    numeric_counts=dict(N_intersect=len(masks),N_anchor=sum(d['anchor'] is True for _,d in ds),
        N_P10=sum(d['P10'] is True for _,d in ds) if base['N_P10'] is not None else None)
    kept_ids=[id_ for id_,_ in masks]
    Vm=math.fsum(d['V_um3'] for _,d in masks)
    scalar.update(numeric_counts,Vm=Vm,eligible_IDs=len(masks),source_ids=kept_ids,
                  excluded_ids=sorted(set(base['source_ids'])-set(kept_ids)),distribution_state='NOT_COMPUTED')
    if number(scalar['Jw']):
        partial=not _close(scalar['V_RAW'],scalar['V'])
        def native(d):
            signal=d.get('J_raw_covered',d.get('J_raw'))
            v=d.get('V_RAW_um3') if partial else d['V_um3']
            net=d.get('J_net_covered',d.get('J_net'))
            return signal,v,net
        raw=[native(d) for _,d in masks if number(native(d)[0]) and number(native(d)[1])]
        if len(raw)==len(masks):
            Jm=math.fsum(signal for signal,_,_ in raw)
            Vmr=math.fsum(v for _,v,_ in raw)
            require(Jm<=scalar['Jw'] or _close(Jm,scalar['Jw']),
                    'SCENARIO_RAW_CONSERVATION','Интеграл масок превышает интеграл всей опоры.')
            require(Vmr<=scalar['V_RAW'] or _close(Vmr,scalar['V_RAW']),
                    'SCENARIO_RAW_CONSERVATION','Объём RAW масок превышает опору.')
            net=[(v,j) for _,v,j in raw if number(j)]
            scalar.update(Jm=Jm,Jc=max(0.,scalar['Jw']-Jm),Vm_RAW=Vmr,
                Vc_RAW=max(0.,scalar['V_RAW']-Vmr),Jn=math.fsum(j for _,j in net)
                if net or not masks else None,
                Vn=math.fsum(v for v,_ in net),raw_IDs=sum(v>0 for _,v,_ in raw),net_IDs=len(net))
        else:
            scalar.update(Jm=None,Jc=None,Vm_RAW=None,Vc_RAW=None,Jn=None,Vn=None,raw_IDs=len(raw),
                          net_IDs=0,raw_reason='PER_ID_NATIVE_SUPPORT_UNAVAILABLE')
    return scalar


def support_row(base, recipe, retained, included, *, legacy=None, reason=None):
    key={k:base[k] for k in ('scene_id','target','unit_key','domain','domain_id','family','variant','analysis_group')}
    depth=recipe['depth'];id_=recipe['scenario_id']
    key.update(scenario_id=id_,depth=depth,count_rule=recipe['count_rule'],parent_support_key=base['support_key'],
               support_key=identity(dict(scenario_id=id_,unit_key=base['unit_key'],domain=base['domain'])),
               included=included,scale=base.get('scale'),value_kind=(
                   'SCENARIO_ESTIMATE' if depth==DEPTHS[1] else 'OBSERVED'))
    k=(base.get('scale') or {}).get('k') if depth==DEPTHS[1] else 1.
    if included is not True or k is None:
        return dict(key,**dict.fromkeys(SCALABLE),state='NOT_INCLUDED' if included is False else 'UNSUPPORTED',
            reason=reason or ('SCENE_OUTSIDE_SCENARIO' if included is False else 'SCENARIO_REQUIRES_PARENT_SUPPORT'),
            raw_reason=reason,eligible_IDs=0,raw_IDs=0,net_IDs=0,source_ids=[],excluded_ids=[])
    scalar=filtered(base,retained,reference=legacy)
    if depth==DEPTHS[1]:
        for name in SCALABLE:
            if scalar.get(name) is not None:scalar[name]*=k
        if scalar['V'] is not None:scalar['state']='EXTRAPOLATED'
    return dict(key,**scalar)


def metric_rows(rows, axes, expected, *, geometry=True, raw=True, unavailable=None):
    """Aggregate exact rosters separately for geometric, RAW and net endpoints."""
    good=[r for r in rows if number(r['V'])]
    count_key=axes['count_rule'];counted=[r for r in good if number(r[count_key])]
    whole=[r for r in good if number(r['Jw']) and number(r['V_RAW'])]
    signal=[r for r in whole if all(number(r[k]) for k in ('Jm','Jc','Vm_RAW','Vc_RAW'))]
    net=[r for r in signal if number(r['Jn']) and number(r['Vn'])]
    empty=expected==0 and not unavailable
    v=total(good,'V') if not empty else 0.
    vm=0. if empty else total(good,'Vm') if all(number(r['Vm']) for r in good) else None
    n=total(counted,count_key) if not empty else 0
    if n is not None and axes['depth']==DEPTHS[0]:n=int(n)
    vc=total(counted,'V')
    vs=total(signal,'V_RAW');vms=total(signal,'Vm_RAW');vcs=total(signal,'Vc_RAW')
    vwhole=total(whole,'V_RAW');jw0=total(whole,'Jw')
    jw,jm,jc=(total(signal,k) for k in ('Jw','Jm','Jc'))
    jn,vn=total(net,'Jn'),total(net,'Vn')
    if signal:
        close(jw,jm+jc,'J whole = J mask + J complement.')
        close(vs,vms+vcs,'V RAW whole = V RAW mask + V RAW complement.')
    full_net=(bool(signal) and len(signal)==len(net)==len(good)==expected
        and all(_close(r['V_RAW'],r['V']) and _close(r['Vm_RAW'],r['Vn']) for r in net))
    why_geom=next((r.get('reason') for r in rows if r.get('reason')),None)
    why_raw=next((r.get('raw_reason') for r in rows if r.get('raw_reason')),None) or why_geom
    results=[]

    def add(mid,value,num,den,source,reason=None,raw_metric=False):
        unit,formula=FORMULAS[mid]
        if empty and mid in {'RAW_WHOLE','RAW_MASK','RAW_COMPLEMENT','RAW_SUPPORT_VOLUME','RAW_MASK_VOLUME','NET_MASK'}:
            value=num=0.
        partial_net=mid in ('NET_MASK','NET_MASK_MEAN') and number(vms) and number(vn) and not _close(vms,vn)
        state=('UNSUPPORTED' if unavailable or value is None and rows and all(r['state']=='UNSUPPORTED' for r in rows) else 'VALID_EMPTY' if empty else 'MISSING' if value is None else
            'PARTIAL' if len(source)<expected or partial_net or raw_metric and any(
                not _close(r['V_RAW'],r['V']) for r in source) else
            'EXTRAPOLATED' if axes['depth']==DEPTHS[1] else 'VALID_ZERO' if value==0 else 'OBSERVED')
        sources=[r['support_key'] for r in source]
        scene_ids=[r['scene_id'] for r in source]
        results.append(dict(axes,metric_id=mid,unit=unit,formula=formula,value=value,numerator=num,denominator=den,
            state=state,reason=unavailable or (reason or 'NO_ELIGIBLE_SUPPORT' if value is None else
                'INCOMPLETE_PHYSICAL_OR_SCENE_COVERAGE' if state=='PARTIAL' else None),
            coverage=dict(expected=expected,numeric=len(source),eligible=len(good)),scene_ids=scene_ids,
            source_ids=sources,physical_support_sha256=identity([(r['scene_id'],r['domain_id'],r['V'],
                r['V_RAW'] if raw_metric else None,r.get('native_support_id') if raw_metric else None) for r in source]),
            value_kind='SCENARIO_ESTIMATE' if axes['depth']==DEPTHS[1] else 'OBSERVED'))

    if geometry:
        add('V',v,v,None,good,why_geom)
        add('N',n,n,None,counted,why_geom or 'COUNT_RULE_UNAVAILABLE')
        add('DENSITY',ratio(n,vc,1e9),n,vc,counted,'ZERO_OR_UNKNOWN_COUNTING_SUPPORT')
        add('MASK_V',vm,vm,None,good,why_geom)
        add('MASK_FRACTION',ratio(vm,v),vm,v,good,'ZERO_OR_UNKNOWN_PHYSICAL_SUPPORT')
    elif raw:
        add('MASK_FRACTION',ratio(vm,v),vm,v,good,'ZERO_OR_UNKNOWN_PHYSICAL_SUPPORT')
    if raw:
        add('RAW_WHOLE',jw0,jw0,vwhole,whole,why_raw,True)
        add('RAW_MASK',jm,jm,vms,signal,why_raw,True)
        add('RAW_COMPLEMENT',jc,jc,vcs,signal,why_raw,True)
        add('RAW_WHOLE_MEAN',ratio(jw0,vwhole),jw0,vwhole,whole,why_raw,True)
        add('RAW_MASK_ON_SUPPORT',ratio(jm,vs),jm,vs,signal,why_raw,True)
        add('RAW_COMPLEMENT_ON_SUPPORT',ratio(jc,vs),jc,vs,signal,why_raw,True)
        add('RAW_MASK_MEAN',ratio(jm,vms),jm,vms,signal,'ZERO_OR_UNKNOWN_RAW_MASK_VOLUME',True)
        add('RAW_COMPLEMENT_MEAN',ratio(jc,vcs),jc,vcs,signal,'ZERO_OR_UNKNOWN_RAW_COMPLEMENT_VOLUME',True)
        add('RAW_MASK_SIGNAL_FRACTION',ratio(jm,jw),jm,jw,signal,'ZERO_OR_UNKNOWN_RAW_INTEGRAL',True)
        add('RAW_SUPPORT_VOLUME',vwhole,vwhole,None,whole,why_raw,True)
        add('RAW_MASK_VOLUME',vms,vms,None,signal,why_raw,True)
        add('RAW_SUPPORT_COVERAGE',ratio(vwhole,v),vwhole,v,whole,why_raw,True)
        add('NET_MASK',jn,jn,vn,net,'NO_COMPATIBLE_BACKGROUND',True)
        add('NET_MASK_MEAN',ratio(jn,vn),jn,vn,net,'ZERO_OR_UNKNOWN_NET_SUPPORT',True)
        add('NET_VOLUME_COVERAGE',ratio(vn,vms),vn,vms,net,'ZERO_OR_UNKNOWN_MASK_SUPPORT',True)
        add('NET_ON_SUPPORT',ratio(jn,vs) if full_net else None,jn,vs,net,'INCOMPLETE_NET_COVERAGE',True)
        for r in results:
            if r['metric_id'].startswith(('RAW','NET')):
                r['coverage'].update(V_geom=v,V_RAW=vwhole,Vm_geom=vm,Vm_RAW=vms,V_net=vn,
                    eligible_IDs=sum(i['eligible_IDs'] for i in good),raw_IDs=sum(i['raw_IDs'] for i in signal),
                    net_IDs=sum(i['net_IDs'] for i in net),raw_scenes=[i['scene_id'] for i in whole],
                    mask_raw_scenes=[i['scene_id'] for i in signal],net_scenes=[i['scene_id'] for i in net])
    return results


def paired_supports(rows,count_rule):
    by_scene=defaultdict(dict)
    for r in rows:
        if number(r['V']) and number(r[count_rule]):
            per_scene=by_scene[r['scene_id']]
            require(r['target'] not in per_scene,'SCENARIO_MULTIPLE_UNITS','В сцене есть несколько единиц одного канала.')
            per_scene[r['target']]=r
    for pair in zip(TARGETS,TARGETS[1:]):
        group=[]
        for scene,units in sorted(by_scene.items()):
            a,b=(units.get(t) for t in pair)
            if a and b and a['domain_id']==b['domain_id'] and _close(a['V'],b['V']):
                group.append((a,b))
        yield pair,group


def pair_metrics(rows,axes,expected,unavailable):
    for pair,pairs in paired_supports([] if unavailable else rows,axes['count_rule']):
        a=[x for x,_ in pairs];b=[y for _,y in pairs];key=axes['count_rule']
        na,nb=total(a,key),total(b,key)
        V=total(a,'V')
        U=math.fsum(max(0.,y['V']-y['Vm']) for y in b) if b else None
        if expected==0 and not unavailable:na=nb=V=U=0.
        sources=[r['support_key'] for x in pairs for r in x]
        for name,value,den in (
            ('RATIO_N',ratio(na,nb),nb),
            ('RATIO_N_RESIDUAL',ratio(ratio(na,U),ratio(nb,V)),ratio(nb,V)),
            ('DELTA_N',na-nb if na is not None else None,None)):
            unit,formula=FORMULAS[name]
            yield dict(axes,target='/'.join(pair),family=None,metric_id=name,unit=unit,formula=formula,
                numerator=ratio(na,U) if name=='RATIO_N_RESIDUAL' else na,
                denominator=den,N_A=na,N_B=nb,V=V,U=U,value=value,
                state='UNSUPPORTED' if unavailable else 'VALID_EMPTY' if not expected else 'MISSING' if value is None else 'PARTIAL' if len(pairs)<expected else
                    'EXTRAPOLATED' if axes['depth']==DEPTHS[1] else 'OBSERVED',
                reason=unavailable or ('NO_PAIRED_SUPPORT_OR_ZERO_DENOMINATOR' if value is None else None),
                coverage=dict(expected=expected,numeric=len(pairs),eligible=len(pairs)),
                source_ids=sources,scene_ids=[r['scene_id'] for r in a],
                physical_support_sha256=identity([(r['scene_id'],r['domain_id'],r['V']) for r in a]),
                value_kind='SCENARIO_ESTIMATE' if axes['depth']==DEPTHS[1] else 'OBSERVED')


def compare(a,b):
    require(a['metric_id']==b['metric_id'] and a['unit']==b['unit'],
            'SCENARIO_CONTRAST','Сравнивать можно только одинаковые показатели и единицы.')
    changes=[]
    if a['included_scenes']!=b['included_scenes']:changes.append('MEMBERSHIP_CHANGE')
    if a['domain']!=b['domain'] or a['scene_ids']!=b['scene_ids'] and not changes:
        changes.append('DOMAIN_CHANGE')
    elif not changes and a['depth']==b['depth'] and a['physical_support_sha256']!=b['physical_support_sha256']:
        changes.append('DOMAIN_CHANGE')
    if a.get('model_variant')!=b.get('model_variant'):changes.append('MODEL_VARIANT_CHANGE')
    if a.get('acquisition_selection')!=b.get('acquisition_selection'):changes.append('ACQUISITION_FAMILY_CHANGE')
    if a['depth']!=b['depth']:changes.append('DEPTH_MODEL_CHANGE')
    if a['count_rule']!=b['count_rule']:changes.append('COUNT_RULE_CHANGE')
    if not changes:changes=['PAIRED_COMMON_SUPPORT']
    x,y=a['value'],b['value']
    delta=y-x if number(x) and number(y) else None
    pct=100*delta/x if delta is not None and x else None
    return dict(type=changes[0] if len(changes)==1 else 'MULTI_AXIS',changes=changes,
        value_a=x,value_b=y,denominator_a=a['denominator'],denominator_b=b['denominator'],
        denominator_changed=a['denominator']!=b['denominator'],delta=delta if number(delta) else None,percent=pct if number(pct) else None,
        reason='ZERO_BASELINE' if delta is not None and x==0 else 'ENDPOINT_UNAVAILABLE' if delta is None else None)
