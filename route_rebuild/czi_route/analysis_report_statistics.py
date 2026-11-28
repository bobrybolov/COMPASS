"""Full-population descriptive statistics; decimation never changes ECDF ranks."""
from collections import Counter, defaultdict
import math
import numpy as np
from .analysis_contracts import TARGETS, identity


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def ecdf(values, *, maximum=2000):
    """Input (value, source_row) pairs; exact ordinates from the full population."""
    ordered=sorted((float(v),int(i)) for v,i in values if finite(v))
    n=len(ordered)
    if not n:return dict(numeric=0,shown=0,x=[],y=[],source_rows=[],median=None,quartiles=None)
    indices=np.unique(np.linspace(0,n-1,min(n,maximum),dtype=int))
    data=np.fromiter((v for v,i in ordered),dtype=float,count=n)
    return dict(numeric=n,shown=len(indices),x=[ordered[i][0] for i in indices],
                y=[(int(i)+1)/n for i in indices],source_rows=[ordered[i][1] for i in indices],
                median=float(np.median(data)),quartiles=np.percentile(data,[25,75],method='linear').tolist())


def population(rows, included_scenes, *, maximum=2000, boundary=lambda:None):
    """Full statistics separated by model generation and acquisition family."""
    included=set(included_scenes);counts=defaultdict(Counter);values=defaultdict(list);signals=defaultdict(list)
    missing=defaultdict(Counter);names={};generations=set()
    for index,row in enumerate(rows):
        if index%250==0:boundary()
        if row['scene_id'] not in included:continue
        generation=row.get('analysis_group','LEGACY_UNSPECIFIED');generations.add(generation)
        target=row['target'];key=(generation,target);c=counts[key];c['intersects_core']+=1
        complete=row['observed_complete'] is True;anchor=row.get('anchor_in_core') is True
        c['complete_observed' if complete else 'censored']+=1
        c['anchor_in_core' if anchor else 'anchor_outside_core']+=1
        guard=row.get('guard',{}).get('eligible')
        c['guard_eligible' if guard is True else 'guard_excluded' if guard is False else 'guard_unknown']+=1
        f=row.get('fluorescence') or {}
        c['raw_numeric' if f.get('context') else 'raw_missing']+=1
        c['net_numeric' if (f.get('net') or {}).get('context') else 'net_missing']+=1
        c['background_numeric' if (f.get('background') or {}).get('state')=='OBSERVED' else 'background_missing']+=1
        if not complete or not anchor:continue
        c['complete_anchor_in_core']+=1
        context=row['context'];raw=f.get('context') or {};net=(f.get('net') or {}).get('context') or {};surface=row.get('surface') or {}
        features={'observed_complete_volume_um3':context['volume_um3'],'axis_ratio_L1_L2':context.get('axis_ratio_L1_L2'),'sphericity':surface.get('sphericity')}
        if guard is True:features['guarded_volume_um3']=context['volume_um3']
        for name,value in features.items():
            if finite(value):values[key+(name,)].append((value,index))
            else:missing[key][name]+=1
        family=row.get('acquisition_family') or 'UNQUALIFIED_PER_SOURCE:'+row.get('source_file_id',row['scene_id'])
        for name,value in [('raw_mean_ADU',raw.get('mean')),('net_mean_ADU',net.get('q_net'))]:
            if finite(value):signals[key+(family,name)].append((value,index))
            else:missing[key][name]+=1
        names[index]=row['object_key']
    channels=[];used=set()
    for generation in sorted(generations or {'LEGACY_UNSPECIFIED'}):
        for target in TARGETS:
            key=(generation,target)
            d={name:ecdf(v,maximum=maximum) for (g,t,name),v in values.items() if (g,t)==key}
            families={family:{name:ecdf(v,maximum=maximum) for (g,t,f,name),v in signals.items() if (g,t,f)==(generation,target,family)} for family in sorted({f for g,t,f,n in signals if (g,t)==key})}
            # Compatibility of the statistics API only when one signal family
            # exists. Multiple families never acquire a pooled numeric median.
            if len(families)==1:d.update(next(iter(families.values())))
            for part in [d,*families.values()]:
                for distribution in part.values():used.update(distribution['source_rows'])
            channels.append(dict(target=target,analysis_group=generation,counts=dict(counts[key]),missing_features=dict(missing[key]),distributions=d,signal_distributions=families,signal_pooling='ONE_VERIFIED_FAMILY_OR_SINGLE_UNKNOWN_SOURCE'))
    return dict(schema='compass.analysis-population-summary/1',scope='COMPLETE_OBSERVED_ANCHOR_IN_CORE_BY_GENERATION',
        source_rows_visited=sum(c['intersects_core'] for c in counts.values()),channels=channels,
        display_points_per_distribution=maximum,statistics_use_full_population=True,unknown_guard_is_exclusion=False,
        display_object_keys={str(i):names[i] for i in sorted(used)})


def readiness(payload, population_summary):
    """Independent input/calculation/content coverage, not a single PASS flag."""
    charts=payload['charts']+payload.get('extra_charts',[]);units=payload['source_plan']['units']
    result=dict(schema='compass.analysis-report-readiness/1',
                masks=dict(expected=len(units),measured=payload['coverage']['measured']),
                native=dict(expected=len(units),bound=sum(bool(u.get('native') and u['native'].get('kind')!='REGISTERED_NATIVE_GEOMETRY') for u in units)),
                objects=population_summary,
                charts=dict(expected=len(charts),numeric=sum(bool(c.get('traces')) for c in charts),
                            rows=[dict(id=c['id'],state=c['state'],reason=c['reason'],numeric_rows=c.get('expected_rows',0),display_points=c.get('display_rows',0)) for c in charts]),
                scientific_qualification=False,
                technical_measurements_complete=payload['technical_completion'])
    result['content_state']='COMPLETE_AVAILABLE_SCOPE' if result['charts']['numeric']==len(charts) else 'PARTIAL_CONTENT'
    chapters=[]
    for index,title in enumerate(payload['chapters'],1):
        rows=[c for c in charts if c['specification']['chapter']==index];numeric=sum(bool(c['traces']) for c in rows)
        blockers=sorted({c['reason'] or 'NO_NUMERIC_SOURCE' for c in rows if not c['traces']})
        chapters.append(dict(chapter=index,title=title,state='OBSERVED' if numeric==len(rows) else 'PARTIAL' if numeric else 'NOT_RUN',
            expected_charts=len(rows),numeric_charts=numeric,blockers=blockers,
            action='Подключите указанные основания и создайте новую версию. Готовые маски не пересчитываются.' if blockers else 'Откройте точные строки или график.'))
    result['chapters']=chapters
    return result
