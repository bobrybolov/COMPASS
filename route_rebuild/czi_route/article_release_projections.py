"""Project F05–F07 panels into typed values. The original evidence books stay addressable."""
from collections import Counter, defaultdict
from math import fsum

from .article_profile_sources import SPACES, RANK
from .article_profile_views import distribution
from .article_release_panels import TARGETS


def feature_unit(key):
    if key=='volume_um3':
        return 'µm³'
    if key==RANK:
        return 'percentile'
    if key=='acquired_Z':
        return 'planes'
    return 'ratio'


def features(out, reader, boundary):
    for target in TARGETS:
        fields=reader.channel(target)
        for animal,cohorts in reader.result['cohorts'].items():
            for cohort,ids in (('ALL',cohorts['all']),('QC',cohorts['selected'])):
                chosen=set(ids or ())
                base=dict(animal=animal,target=target,cohort=cohort)
                members=defaultdict(list)
                volumes=defaultdict(list)
                for field in fields:
                    if field['animal']!=animal or field['scene'] not in chosen:
                        continue
                    boundary()
                    axial=Counter()
                    for region in ('I','E','D'):
                        if field['volumes'][region] is not None:
                            volumes[region].append(field['volumes'][region])
                    for obj in field['rows']:
                        for region in obj['regions']:
                            if field['volumes'][region] is not None:
                                members[region,'ALL'].append(obj)
                                if obj['flags']==0:
                                    members[region,'UNION_4'].append(obj)
                        if 'D' in obj['regions']:
                            axial[obj['values']['acquired_Z']]+=1
                    for z,n in axial.items():
                        out.add('strata','OBJECTS',n,'objects',region='D',series='Z='+str(z),
                                address=field['source']+'/'+field['scene'],mode=field['mode'] or 'UNKNOWN',**base)
                for region in ('I','E','D'):
                    measured=len(volumes[region])
                    volume=fsum(volumes[region]) if measured else None
                    for rule in ('ALL','UNION_4'):
                        objects=members[region,rule]
                        dims=dict(**base,region=region,rule=rule)
                        for feature in ('volume_um3','acquired_Z','axis_ratio_L1_L2','axis_ratio_L2_L3',
                                        'bbox_extent','sphericity',RANK):
                            d=distribution(o['values'].get(feature) for o in objects)
                            for i,q in ((1,'Q25'),(2,'MEDIAN'),(3,'Q75')):
                                value=d['quantiles'][i] if d['quantiles'] else None
                                out.add('shape',feature,value,feature_unit(feature),series=q,covered=d['n'],
                                        expected=len(objects),**dims)
                        for space in SPACES:
                            classifier=reader.result['classifiers'][target][space]['result']
                            model=classifier['model']
                            labels=[o['assignments'][space] for o in objects]
                            counts=Counter(v['component'] for v in labels if v['component'] is not None)
                            n=sum(counts.values())
                            eligible=sum(v['eligible'] for v in labels)
                            reason=('WAIT_QC_REVIEW' if ids is None else 'NO_SELECTED_FIELDS' if not chosen
                                    else 'SUPPORT_UNAVAILABLE' if not measured
                                    else classifier.get('reason') if model is None else None)
                            for metric,count in (('SELECTED',len(objects)),('ELIGIBLE',eligible),
                                                 ('ASSIGNED',n)):
                                available=measured and (metric!='ASSIGNED' or model)
                                out.add('clusters',metric,count if available else None,'objects',space=space,
                                        covered=measured,expected=len(chosen),status=None if available else reason,**dims)
                            for k in range(model['components'] if model else 0):
                                count=counts[k] if measured else None
                                component=dict(**dims,space=space,series=str(k+1),covered=measured,expected=len(chosen))
                                status=reason or ('PARTIAL' if measured<len(chosen) else None)
                                out.add('clusters','COMPONENT_COUNT',count,'objects',status=status,**component)
                                for metric,den,scale,unit,empty in (
                                    ('COMPONENT_SHARE',n,1,'fraction','NO_ASSIGNED_OBJECTS'),
                                    ('COMPONENT_PER_ELIGIBLE',eligible,1,'fraction','NO_ELIGIBLE_OBJECTS'),
                                    ('COMPONENT_DENSITY',volume,1e9,'objects/mm³','ZERO_SUPPORT')):
                                    value=scale*count/den if count is not None and den else None
                                    out.add('clusters',metric,value,unit,numerator=count,denominator=den if measured else None,
                                            status=(reason or empty) if value is None else status,**component)


def metric_unit(metric):
    if 'DENSITY' in metric:
        return 'objects/mm³'
    if 'AP' in metric:
        return 'fraction'
    return 'objects'


def technical(out, f, c, animals):
    for w in f['windows']:
        for t,ch in w['channels'].items():
            out.add('windows','DELTA_MEAN',ch.get('delta_mean'),'score',animal=w['animal'],target=t,address=w['scene'])
    for i,r in enumerate(f['training']['summaries']):
        d=dict(animal=r['animal'],target=r['target'],series=r['mode'],address=r.get('source_sha256') or str(i))
        for field,unit in (('best_AP50','fraction'),('final_updates','updates')):
            raw=r[field]
            value=(int(raw) if field=='final_updates' else float(raw)) if raw not in ('',None) else None
            out.add('history',field,value,unit,status=r['state'],**d)
    for r in f['factorial']:
        for metric,effects in r['effects'].items():
            for effect,value in effects.items():
                out.add('factorial',metric,value,metric_unit(metric),animal=r['animal'],target=r['target'],series=effect,
                        covered=r['fields'],expected=r['expected'])
    for r in f['stitching']['choices']:
        out.add('stitch','TRAIN_MEAN_AP50',r['TRAIN_mean_AP50'],'fraction',animal=r['animal'],target=r['target'],
                series=r['method'] or '',status=r['state'])
    for r in f['stitching']['checks']:
        out.add('stitch','CHECK_AP50',r['AP50'],'fraction',animal=r['animal'],target=r['target'],address=r['case'],status=r['state'])
    for r in f['extents']:
        for metric in ('AP9','APextended','accuracy_outside'):
            out.add('stitch',metric,r[metric],'fraction',animal=r['animal'],target=r['target'],address=r['case'],
                    status=r['reason'] if r[metric] is None else None)
    for r in f['transfer']:
        for metric,value in r['metrics'].items():
            out.add('transfer',metric,value,metric_unit(metric),animal=r['recipient'],target=r['target'],series=r['donor'],
                    covered=r['fields'],expected=r['expected'],status=r['state'])
    for p in c['points']:
        for animal in animals:
            for metric,col in (('CURRENT','current_by_animal'),('INHERITED','inherited_by_animal')):
                out.add('dose',metric,p[col].get(animal,0),'updates',animal=animal,target=p['target'],series=p['model'],
                        address=p['card'],status=p['dose_basis'])
    for r in c['project_contrasts']:
        for metric,value in r['difference'].items():
            out.add('cumulative',metric,value,metric_unit(metric),animal=r['animal'],target=r['target'],
                    series=r['left']+' → '+r['right'],covered=r['matched'],expected=r['expected'])
