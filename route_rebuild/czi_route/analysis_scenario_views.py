"""Report measurements restricted to the exact scenes, masks and supports of each recipe."""
from collections import Counter, defaultdict
from itertools import combinations
import math

import numpy as np

from .analysis_contracts import TARGETS, identity, require
from .analysis_dataset_collect import _cdf_indices, _object_features, _pair_summary
from .analysis_dataset_math import DEPTHS, FILTERS, TOL, number, ratio, sample
from .analysis_dataset_report import _exact_rows
from . import analysis_scenario_metrics as M
from . import analysis_scenario_raw as raw
from . import analysis_scenarios as S


def _same(a,b):
    return number(a) and number(b) and math.isclose(a,b,rel_tol=TOL['rtol'],abs_tol=TOL['atol'])


def same_support(a,b,*,ids=True):
    return (b is not None and all(a[k]==b[k] for k in ('unit_key','domain','domain_id','depth'))
            and _same(a['V'],b['V']) and (not ids or
                 set(a['source_ids'])==set(b['source_ids']) and _same(a['Vm'],b['Vm'])))


def _overlaps(spec,selected,parents,pairs,expected):
    """Reuse intersections only on identical per-channel supports and mask memberships."""
    groups=defaultdict(dict)
    by_key={r['support_key']:r for r in selected.values()}
    for r in by_key.values():
        groups[r['scene_id'],r['analysis_group'],r['domain_id']][r['target']]=r
    comparisons=defaultdict(list)
    for channels in groups.values():
        for a,b in combinations(TARGETS,2):
            if not {a,b}<=channels.keys():continue
            A,B=channels[a],channels[b]
            if not _same(A['V'],B['V']):continue
            matches=[]
            for f in FILTERS:
                frozen=[parents.get((r['unit_key'],r['domain'],r['depth'],f)) for r in (A,B)]
                if not all(same_support(r,p) for r,p in zip((A,B),frozen)):continue
                found=pairs.get((*(p['support_key'] for p in frozen),spec['count_rule']))
                if not found:continue
                p,ref=found
                count=spec['count_rule']
                require(all(p[k]==r[count] or _same(p[k],r[count]) for k,r in (('N_A',A),('N_B',B))),
                        'SCENARIO_PAIR_COUNT','Число на той же опоре и масках расходится с архивом.')
                third=next(t for t in TARGETS if t not in (a,b))
                c=channels.get(third)
                union_ok=c and same_support(c,parents.get((c['unit_key'],c['domain'],c['depth'],f)))
                matches.append((p,ref,union_ok))
            if matches:
                p,ref,union_ok=next((m for m in matches if m[2]),matches[0])
                comparisons[a,b].append(dict(p,source_ids=[A['support_key'],B['support_key']],
                    V_union_all=p['V_union_all'] if union_ok else None,parent_ref=ref))
            else:
                comparisons[a,b].append(dict(scene_id=A['scene_id'],source_ids=[A['support_key'],B['support_key']],
                    V_intersect=None,parent_ref=None))
    for a,b in combinations(TARGETS,2):
        eligible=comparisons[a,b]
        known=[r for r in eligible if number(r['V_intersect'])]
        # The existing reducer expects the union column to be available.
        # Pair metrics use the pair's own roster. The triple union has its own gate.
        union_complete=bool(known) and len(known)==len(eligible) and all(number(r['V_union_all']) for r in known)
        summary=_pair_summary([dict(r,V_union_all=0.) for r in known],expected)
        summary['V_union_all_um3']=math.fsum(r['V_union_all'] for r in known) if union_complete else None
        state=('NOT_RECOMPUTED' if eligible and not known else 'PARTIAL' if known and len(known)<expected else
               'PARENT_RESTRICTED' if known else 'UNSUPPORTED')
        yield dict(summary,kind='AGGREGATE',target=a+'/'+b,A=a,B=b,state=state,
            depth=spec['depth'],count_rule=spec['count_rule'],
            value_kind='OBSERVED' if spec['depth']==DEPTHS[0] else 'SCENARIO_ESTIMATE',
            reason=('EXACT_PAIR_INTERSECTION_REQUIRES_MASK_PASS' if len(known)<len(eligible)
                    else 'PARTIAL_PAIRED_SUPPORT' if state=='PARTIAL'
                    else 'PAIRED_SUPPORT_UNAVAILABLE' if not known else None),
            excluded_scene_ids=sorted({r['scene_id'] for r in eligible if not number(r['V_intersect'])}),
            parent_refs=[r['parent_ref'] for r in known],
            union_state='OBSERVED' if union_complete else 'TRIPLE_MEMBERSHIP_UNVERIFIED')
        for r in eligible:
            yield dict(r,kind='FIELD',target=a+'/'+b,depth=spec['depth'],count_rule=spec['count_rule'],
                       state='PARENT_RESTRICTED' if r['parent_ref']
                       else 'NOT_RECOMPUTED',reason=None if r['parent_ref'] else 'MASK_MEMBERSHIP_CHANGED')


def _objects(selected,by_unit):
    values=defaultdict(list)
    chosen={}
    for support in selected.values():
        domain=support['domain'];objects=by_unit[support['unit_key']]
        for oid in support['source_ids']:
            o=objects.get(oid)
            require(o is not None and o['domains'].get(domain,{}).get('V_um3',0)>0,
                    'SCENARIO_REPORT_ID','ID отсутствует в исходной измеренной области.')
            d=o['domains'][domain]
            population='COMPLETE_P10' if d['P10'] else 'OBSERVED_FRAGMENT' if o['censored'] else 'OBSERVED_OTHER'
            chosen[o['object_key']]=(o,population)
            for key,value in _object_features(o,domain).items():
                fluor=key.startswith(('J_','q_'))
                family=(o['acquisition_family'] or 'UNREGISTERED_SOURCE:'+o['scene_id']) if fluor else None
                # Preserve the original observable and its missing-value policy.
                values[o['analysis_group'],o['target'],population,family,key].append(value)
    statistics=[];cdf=[]
    for (group,target,pop,family,key),data in sorted(values.items(),key=lambda item:str(item[0])):
        axis=dict(analysis_group=group,target=target,population=pop,family=family,feature=key,expected=len(data))
        stats=sample(data)
        statistics.append(dict(axis,**stats,state='OBSERVED' if stats['numeric'] else 'UNSUPPORTED',
                               reason=None if stats['numeric'] else 'FROZEN_FEATURE_UNAVAILABLE'))
        if key=='intersection_volume' and stats['numeric']:
            bins,counts=np.unique([v for v in data if number(v)],return_counts=True)
            counts=np.cumsum(counts);n=int(counts[-1])
            cdf.extend(dict(axis,level=float(bins[i]),cdf=int(counts[i])/n,
                            numerator=int(counts[i]),denominator=n,state='OBSERVED') for i in _cdf_indices(counts))
    return chosen,statistics,cdf


def _clusters(chosen,selected,models,assignments,lost):
    for model,ref in models:
        axis={k:model.get(k) for k in ('target','family','mode','reference_group','model_id')}
        def eligible(obj):
            return (obj['target']==axis['target'] and
                    (axis['mode']=='MORPHOLOGY' or obj['acquisition_family']==axis['family']))
        objects=[o['object_key'] for o,pop in chosen.values() if pop=='COMPLETE_P10' and eligible(o)]
        rows=[assignments.get((axis['model_id'],key)) for key in objects]
        counts=Counter(r[0]['component'] for r in rows if r is not None)
        why=Counter((lost.get((axis['target'],axis['family'],axis['mode'],key)) or
                     model.get('reason') or 'ASSIGNMENT_NOT_SAVED')
                    for key,row in zip(objects,rows) if row is None)
        vols=[r['V'] for r in selected.values() if r['target']==axis['target'] and
              (axis['mode']=='MORPHOLOGY' or r['family']==axis['family'])]
        volume=math.fsum(vols) if vols else None
        if model.get('K'):
            yield from (dict(axis,component=i,N=counts[i],fraction=ratio(counts[i],counts.total()),
                density=ratio(counts[i],volume,1e9),expected=len(objects),assigned=counts.total(),
                lost=len(objects)-counts.total(),lost_reasons=dict(why),V_um3=volume,state='OBSERVED',
                parent_ref=ref,assignment_refs=[r[1] for r in rows if r and r[0]['component']==i],
                formula='Зафиксированные назначения P10 / физическая опора',refit=False)
                for i in range(model['K']))
        else:
            yield dict(axis,component=None,N=None,expected=len(objects),assigned=0,lost=len(objects),
                       lost_reasons=dict(why),state='UNSUPPORTED',reason=model.get('reason'),
                       parent_ref=ref,refit=False)


def _rating_inputs(windows,allowed):
    """Independent upstream scores. The scenario may restrict scenes, never change scores."""
    groups=defaultdict(list)
    for r,ref in windows:
        if (r['scene_id'],r['target']) in allowed:
            groups[r['scope'],r['target'],r.get('Q_profile')].append((r,ref))
    for (scope,target,profile),rows in sorted(groups.items(),key=lambda x:str(x[0])):
        admitted=[(r,ref) for r,ref in rows if number(r['H_full']) and number(r['H_window'])]
        m=len(admitted)
        yield dict(scope=scope,target=target,Q_profile=profile,expected=len(rows),M=m,
            delta_H=math.fsum(r['H_window']-r['H_full'] for r,_ in admitted)/m if m else None,
            state=scope if m and scope=='HISTORICAL_CONTEXT' else 'OBSERVED' if m else 'MISSING',
            reason=None if m else 'NO_QUALIFIED_PAIRED_Q',parent_refs=[ref for _,ref in rows]),admitted


def _thresholds(group,rows):
    m=group['M']
    for t in range(101) if m else (None,):
        full={r['scene_id'] for r,_ in rows if r['H_full']>=t}
        window={r['scene_id'] for r,_ in rows if r['H_window']>=t}
        yield dict({k:v for k,v in group.items() if k!='parent_refs'},
            threshold=t,K_full=len(full) if m else None,K_window=len(window) if m else None,
            full_fraction=ratio(len(full),m),window_fraction=ratio(len(window),m),
            ER=ratio(len(window),len(full)),delta_pp=ratio(len(window)-len(full),m,100),
            N_gained=len(window-full) if m else None,N_lost=len(full-window) if m else None,
            low_support=0<len(full)<5,reason='ZERO_REFERENCE' if m and not full else group['reason'])


def _reuse(selected,parents,spec,active,cohorts,spatial,cross,chosen,*,histograms):
    observed=DEPTHS[0]
    same={}
    changed=[]
    for r in selected.values():
        p=parents.get((r['unit_key'],r['domain'],observed,'ALL_IDS'))
        if p and same_support(r,p):
            same[r['unit_key']]=r
        else:
            changed.append(r['unit_key'])
    spatial_scenes=defaultdict(set)
    for (unit,domain),refs in spatial.items():
        r=same.get(unit)
        if r and r['domain']==domain:
            spatial_scenes[r['scene_id']].update(refs)
            yield dict(endpoint='SPATIAL_FIELD',scene_id=r['scene_id'],unit_key=unit,target=r['target'],
                       state='PARENT_RESTRICTED',scope='UNCHANGED_FIELD_ONLY',spatial_run_ids=sorted(refs))
    yield dict(endpoint='SPATIAL_CURVES',state='PARENT_RESTRICTED' if spatial_scenes else 'NOT_RECOMPUTED',
        reason=None if spatial_scenes else 'EXACT_SPATIAL_SUPPORT_OR_MEMBERSHIP_NOT_AVAILABLE',
        scenes=sorted(spatial_scenes),changed_units=changed,scope='UNCHANGED_FIELDS_ONLY_NO_POOLED_CURVES')
    # Parent RAW histograms are already pooled by a legacy roster and filter.
    # Neither a new pooled histogram nor its quantiles can be inferred from J/V.
    legacy_rosters=sorted(name for name,roster in cohorts.items() if active==roster)
    geometry={r['unit_key'] for r in parents.values() if r['depth']==observed and
              r['filter']=='ALL_IDS' and r['domain']==spec['domain'] and r['scene_id'] in active and number(r['V'])}
    for part in raw.PARTS:
        filters=[f for f in FILTERS if legacy_rosters and geometry and geometry==selected.keys() and all(
            same_support(r,parents.get((r['unit_key'],r['domain'],observed,f)),ids=part!='WHOLE')
            for r in selected.values())]
        if histograms is not None:
            proof=[(r,ref) for r,ref in histograms.get((spec['domain'],part),()) if
                   r['cohort'] in legacy_rosters and r['filter'] in filters]
            yield dict(endpoint='NATIVE_RAW_HISTOGRAMS',part=part,
                state='PARENT_REFERENCE' if proof else 'NOT_COMPUTED',
                reason=None if proof else 'EXACT_HISTOGRAM_REQUIRES_NATIVE_PASS',
                cohorts=legacy_rosters if proof else [],filters=filters if proof else [],
                scope='OBSERVED_VOXEL_DISTRIBUTION',parent_refs=[ref for _,ref in proof])
    by_scene=defaultdict(dict)
    for r in selected.values():by_scene[r['scene_id'],r['analysis_group']][r['target']]=r
    for endpoint,rows in cross.items():
        counts=Counter();expected=Counter()
        eligible=defaultdict(list)
        for r,ref in rows:
            own=chosen.get(r['object_key'])
            if own is None:continue
            o,_=own
            if r['source_unit_key']!=o['source_unit_key']:continue
            channels=by_scene[o['scene_id'],o['analysis_group']]
            other=channels.get('488_soma' if endpoint=='TH_IN_NEUN' else '647_soma')
            if not other:continue
            family=(other['family'],o['acquisition_family'])
            expected[family]+=1
            if endpoint=='TH_IN_NEUN':
                v=((r.get('TH_fluorescence') or {}).get('context') or {}).get('mean')
                if number(v):eligible[family].append((v,ref))
            # The matching pool includes context objects outside the report ROI.
            # Only the original unfiltered context is admitted for reuse.
            elif not spec['risk'] and spec['p16']=='ALL_IDS' and spec['censor']=='KEEP':
                counts[family]+=1
                eligible[family].append((r.get('nucleus_soma_volume_ratio'),ref))
        for family,n in sorted(expected.items(),key=lambda x:str(x[0])):
            rr=eligible[family]
            yield dict(endpoint=endpoint,scope='SAVED_OBSERVED_CONTEXT',family=family,expected=n,
                **sample(v for v,_ in rr),state='PARENT_RESTRICTED' if rr else 'NOT_RECOMPUTED',
                reason=None if rr else 'NATIVE_SIGNAL_OR_CONTEXT_MATCHING_REQUIRES_PASS',
                parent_refs=[ref for _,ref in rr],linked_rows=counts[family] if endpoint!='TH_IN_NEUN' else None)


def build_views(folder,numeric,parent,snapshot,boundary):
    """Compute addenda for a verified snapshot. No RAW/labels, CHECK or training runs are opened."""
    def exact(root,manifest,name):
        for i,(r,ref) in enumerate(_exact_rows(root,manifest,name)):
            if i%256==0:boundary()
            yield r,ref
    def old(name):
        return exact(parent,snapshot,name)
    by_unit=defaultdict(dict)
    for r,_ in old('OBJECTS'):
        by_unit[r['source_unit_key']][r['id']]=S._small_object(r) | dict(analysis_group=r['analysis_group'])
    parents={(r['unit_key'],r['domain'],r['depth'],r['filter']):r for r,_ in old('SUPPORTS')}
    pairs={(*r['source_ids'],r['count_rule']):(r,ref) for r,ref in old('PAIRED_SCENES')}
    windows=list(old('P18_WINDOWS'))
    models=list(old('CLUSTER_MODELS'))
    assignments={(r['reference_model_id'],r['object_key']):(r,ref) for r,ref in old('CLUSTER_ASSIGNMENTS')}
    lost={(r['target'],r['family'],r['mode'],r['object_key']):r.get('reason') for r,_ in old('CLUSTER_LOST')}
    spatial=defaultdict(set)
    for r,_ in old('SPATIAL_SPATIAL_CURVES'):
        if (r.get('population'),r.get('representative'),r.get('spatial_role'))==(
                'COUNTING','anchor','OBSERVED_FIELDS') and number(r.get('value')):
            spatial[r['unit_key'],r['domain']].add(r['spatial_run_id'])
    cross={name:list(old(name)) for name in ('TH_IN_NEUN','NEUN_DAPI_LINKS')}
    cohorts={k:set(v['scene_ids']) for k,v in snapshot['summary']['cohorts'].items()}
    cache=raw.cache_path(parent,snapshot)
    histograms=defaultdict(list)
    if cache is None:
        for r,ref in old('RAW_HISTOGRAMS'):
            if r.get('hist') is not None:
                histograms[r['domain'],r['part']].append(({k:r[k] for k in ('cohort','filter')},ref))
    grouped=defaultdict(dict);rosters=defaultdict(set);unscaled=defaultdict(dict)
    for r,_ in exact(folder,numeric,'SCENARIO_SCENES'):
        if r['included'] is True:rosters[r['scenario_id']].add(r['scene_id'])
    for r,_ in exact(folder,numeric,'SCENARIO_SUPPORTS'):
        if r['included'] is not True:continue
        sid,key=r['scenario_id'],r['unit_key']
        if number(r['V']):
            grouped[sid][key]=r
        elif r['depth']==DEPTHS[1] and number(parents[key,r['domain'],DEPTHS[0],'ALL_IDS']['V']):
            unscaled[sid][key]=(r,[])
    if unscaled:
        for r,_ in exact(folder,numeric,'SCENARIO_OBJECTS'):
            v=unscaled.get(r['scenario_id'],{}).get(r['source_unit_key'])
            if v and r['included'] is True:
                v[1].append(by_unit[r['source_unit_key']][r['id']])
    tables=defaultdict(list)
    memberships={};rating_groups={};raw_supports={};raw_scenarios=defaultdict(list)
    for recipe,_ in exact(folder,numeric,'SCENARIO_RECIPES'):
        boundary()
        sid=recipe['scenario_id'];spec=recipe['recipe'];selected=grouped[sid];active=rosters[sid]
        def save(name,rows):
            tables[name].extend(dict(r,scenario_id=sid,domain=spec['domain'],parent_snapshot_id=snapshot['snapshot_id'])
                                for r in rows)
        if recipe['summary'].get('reason'):
            save('VIEW_ENDPOINT_COVERAGE',[dict(endpoint='RECIPE',state='UNSUPPORTED',reason=recipe['summary']['reason'])])
            continue
        save('VIEW_MASK_OVERLAPS',_overlaps(spec,selected,parents,pairs,len(active)))
        # Source IDs describe observed masks even for a recipe with extrapolated scalar totals.
        observed={}
        for key,r in selected.items():
            if r['depth']==DEPTHS[0]:
                observed[key]=r
            else:
                k=r['scale']['k']
                if number(k) and k>0:
                    observed[key]=dict(r,depth=DEPTHS[0],**{name:r[name]/k for name in M.SCALABLE
                                                           if number(r[name])})
        for key,(r,objects) in unscaled[sid].items():
            base=parents[key,r['domain'],DEPTHS[0],'ALL_IDS']
            observed[key]=dict(r,depth=DEPTHS[0],**M.filtered(base,objects))
        membership=identity(dict(domain=spec['domain'],units=[(k,r['domain_id'],sorted(r['source_ids']))
                            for k,r in sorted(observed.items())]))
        if membership not in memberships:
            memberships[membership]=_objects(observed,by_unit)
        chosen,statistics,cdf=memberships[membership]
        raw_supports.setdefault(membership,observed);raw_scenarios[membership].append(sid)
        save('VIEW_OBJECT_STATISTICS',statistics)
        save('VIEW_OBJECT_CDF',cdf)
        save('VIEW_CLUSTER_POPULATIONS',_clusters(chosen,observed,models,assignments,lost))
        save('VIEW_ENDPOINT_COVERAGE',_reuse(observed,parents,spec,active,cohorts,spatial,cross,chosen,
                                            histograms=histograms if cache is None else None))
        allowed={(r['scene_id'],r['target']) for r in selected.values()}
        if not spec['family'] and not spec['variant']:
            allowed={(scene,target) for scene in active for target in TARGETS}
        rid=identity(sorted(allowed))
        if rid not in rating_groups:
            rating_groups[rid]=True
            for result,rows in _rating_inputs(windows,allowed):
                tables['VIEW_P18_INPUTS'].append(dict(result,rating_roster=rid))
                tables['VIEW_P18_THRESHOLDS'].extend(dict(r,rating_roster=rid) for r in _thresholds(result,rows))
        save('VIEW_P18_ROSTERS',[dict(rating_roster=rid,scope='UPSTREAM_SCENE_RATINGS',scene_targets=len(allowed))])
    if cache is not None:
        for hist,cdf in raw.measure(cache,snapshot,raw_supports,boundary):
            scenarios=raw_scenarios[hist['membership_id']]
            tables['VIEW_RAW_HISTOGRAMS'].append(dict(hist,scenario_ids=scenarios))
            tables['VIEW_RAW_CDF'].extend(dict(r,scenario_ids=scenarios) for r in cdf)
    return tables
