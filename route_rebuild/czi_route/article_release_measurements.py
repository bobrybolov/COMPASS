"""Build field, photometry and feature panels using the accepted F03–F05 definitions."""
from collections import Counter, defaultdict
from itertools import combinations
from math import fsum
from statistics import median

from . import article_domain_math as G, article_qc_math as Q
from .article_release_panels import TARGETS, common_masks
from .analysis_contracts import require


def quotient(n, d):
    return n/d if n is not None and d is not None and d > 0 else None


def field_panels(out, geo, photo, boundary):
    pooled = {}
    for animal, cohort in photo.result['cohorts'].items():
        fields = [geo.field(animal,s) for s in cohort['all']]
        for name, scenes in (('ALL',cohort['all']),('QC',cohort['selected'])):
            selected = set(scenes or ())
            data = [f for f in fields if f['scene'] in selected]
            base = dict(animal=animal,cohort=name)
            unknown = 'WAIT_QC_REVIEW' if scenes is None else None
            for metric, n in (('FIELDS',len(data)),('CZI',len({f['source'] for f in data}))):
                out.add('coverage',metric,n if not unknown else None,'fields' if metric=='FIELDS' else 'CZI',
                        status=unknown,covered=len(data),expected=len(fields),**base)
            exposure = G.Exposure()
            by_czi = defaultdict(list)
            for f in data:
                boundary()
                exposure.add(f)
                for r in f['rows']:
                    if r['region']!='D' or r['domain']!='GEOMETRY':
                        continue
                    out.add('fields','FIELD_DENSITY',r['density_mm3'],'objects/mm³',target=r['target'],
                            address=f['scene'],series=f['source'],numerator=r['N'],denominator=r['V'],status=r['status'],**base)
                    by_czi[r['target'],f['source']].append(r)
            for (target,czi), rows in by_czi.items():
                valid=[r for r in rows if r['N'] is not None and r['V'] is not None]
                n=sum(r['N'] for r in valid) if valid else None
                v=fsum(r['V'] for r in valid) if valid else None
                out.add('fields','CZI_DENSITY',G.density(n,v),'objects/mm³',target=target,address=czi,
                        numerator=n,denominator=v,covered=len(valid),expected=len(rows),**base)
            results = exposure.finish(len(data))
            if name=='ALL':
                require(results==geo.projects[animal], 'ARTICLE_RELEASE_PROJECT_TOTAL', animal)
            # The full source roster gives empty/unreviewed cohorts their expected cells.
            cells={(r['target'],r['region'],r['domain']):r for r in results}
            for original in geo.projects[animal]:
                key=G.key(original)
                cell=cells.get(key) or {}
                dims=dict(**base,target=key[0],region=key[1],domain=key[2])
                for measure in ('N','N40','complete','complete40'):
                    m=cell.get(measure,{})
                    status=unknown or m.get('status','NO_SELECTED_FIELDS')
                    physical=dict(covered=m.get('fields',0),expected=len(data),**dims)
                    out.add('depth',measure,m.get('n'),'objects',denominator=m.get('v'),status=status,**physical)
                    if measure=='N':
                        value=m.get('density_mm3')
                        if value is None and status=='OBSERVED':
                            status='ZERO_SUPPORT'
                        out.add('density','DENSITY',value,'objects/mm³',numerator=m.get('n'),denominator=m.get('v'),
                                status=' / '.join(m.get('reasons',[])) if value is None and m.get('reasons') else status,**physical)
                        pooled[(animal,name,*key)]=(value,status,m.get('fields',0),len(data))
            pairs={(p['a'],p['b'],p['region']):p for p in exposure.pairs(len(data))}
            for a,b in combinations(TARGETS,2):
                for region in ('D','I','E'):
                    p=pairs.get((a,b,region),{})
                    for axis in ('target','donor'):
                        side=p.get(axis,{})
                        support_status=unknown or ('NO_SELECTED_FIELDS' if not data else
                                'PAIR_MASKS_OR_SUPPORT_MISSING' if not p else
                                'PARTIAL' if p['fields']<len(data) else None)
                        dims=dict(target=a,domain=b,region=region,series=axis,covered=p.get('fields',0),
                                  expected=len(data),**base)
                        out.add('pairs','INTERSECTION_FRACTION',side.get('fraction'),'fraction',target=a,domain=b,
                                region=region,series=axis,covered=p.get('fields',0),expected=len(data),
                                numerator=p.get('intersection'),denominator=side.get('volume'),
                                status='ZERO_MASK_VOLUME' if p and side['volume']==0 else support_status,**base)
                        for degree in ('zero','one','multiple','linked'):
                            out.add('pairs','CONTACT_'+degree.upper(),side.get(degree),'objects',
                                    status=support_status,**dims)
    return pooled


def contrasts(out, pooled, eligibility, animals):
    for left,right in combinations(animals,2):
        for (a,cohort,target,region,domain),(x,s,n,expected) in pooled.items():
            if a!=left:
                continue
            y,t,m,total=pooled[right,cohort,target,region,domain]
            reason=None
            if not common_masks(eligibility,target,domain):
                reason='WAIT_COMMON_BASE_W_G0_P10'
            elif x is None or y is None or n!=expected or m!=total:
                reason='INCOMPLETE_PAIRED_SUPPORT'
            dims=dict(animal=left,series=right,target=target,cohort=cohort,region=region,domain=domain,
                      covered=n+m,expected=expected+total)
            out.add('comparison','RIGHT_MINUS_LEFT',None if reason else y-x,'objects/mm³',status=reason,**dims)
            out.add('comparison','RIGHT_OVER_LEFT',None if reason else quotient(y,x),'ratio',
                    status=reason or ('ZERO_REFERENCE' if not x else None),numerator=y if not reason else None,
                    denominator=x if not reason else None,**dims)


def photometry_panels(out, reader, boundary):
    modes=defaultdict(dict)
    for animal, group in reader.result['cohorts'].items():
        fields=reader.project(animal)
        for cohort, ids in (('ALL',group['all']),('QC',group['selected'])):
            included=set(ids or ())
            by_mode=defaultdict(list)
            diag=defaultdict(list)
            sampled=defaultdict(list)
            backgrounds=defaultdict(list)
            for f in fields:
                if f['scene'] not in included:
                    continue
                boundary()
                for target,ch in f['channels'].items():
                    mode=(ch['acquisition'] or {}).get('fingerprint') or 'UNKNOWN'
                    for k,cell in ch['domains'].items():
                        sampled[target,mode,k].append((cell.get('N') if 'N' in cell else (len(cell['ids']) if cell.get('ids') is not None else None),cell.get('V')))
                    for rule in ('ALL','UNION_4'):
                        keep={o['id'] for o in ch['objects'] if Q.keep(Q.bits(o),rule)}
                        by_mode[target,mode,rule].append(Q.photons(ch,keep))
                        for o in ch['objects']:
                            if o['core'] and o['id'] in keep:
                                bg=o.get('background') or {}
                                backgrounds[target,mode,rule,'NET'].append(o.get('q_net') if bg.get('state')=='OBSERVED' else None)
                                backgrounds[target,mode,rule,'BACKGROUND'].append(bg.get('median') if bg.get('state')=='OBSERVED' else None)
                    for region in ('I','E','D'):
                        for domain in ('GEOMETRY','TISSUE','DONOR_UNION','DONOR_FRAME','HISTORICAL_RESIDUAL'):
                            if domain in ('DONOR_FRAME','DONOR_UNION','HISTORICAL_RESIDUAL') and target not in G.DONORS:
                                continue
                            for donor in (('ALL','UNION_4') if domain in ('DONOR_UNION','HISTORICAL_RESIDUAL') else ('ALL',)):
                                m=Q.measure(f,target,region,domain,'UNION_4',donor)
                                diag[target,region,domain,donor].append((f['scene'],m))
            for (target,region,domain,donor),rows in diag.items():
                valid=[(s,m) for s,m in rows if not m['reason']]
                reasons=Counter(m['reason'] for _,m in rows if m['reason'])
                tally=Q.paired_summary(valid,len(rows),reasons)
                for phase in ('before','after'):
                    n,v,rho=tally[phase]
                    out.add('quality',phase.upper(),rho,'objects/mm³',animal=animal,target=target,region=region,
                            domain=domain,rule='UNION_4',series=donor,cohort=cohort,numerator=n,denominator=v,
                            covered=len(valid),expected=len(rows),status=('PARTIAL' if len(valid)<len(rows) else None)
                            if valid else ' / '.join(sorted(reasons)))
                for metric,value,unit in zip(('DELTA_N','DELTA_V','DELTA_DENSITY'),tally['delta'],
                                             ('objects','µm³','objects/mm³'),strict=True):
                    status=(' / '.join(sorted(reasons)) or 'NO_PAIRED_FIELDS') if not valid else (
                        'ZERO_SUPPORT' if value is None else 'PARTIAL' if len(valid)<len(rows) else None)
                    out.add('quality',metric,value,unit,animal=animal,target=target,region=region,domain=domain,
                            rule='UNION_4',series=donor,cohort=cohort,covered=len(valid),expected=len(rows),status=status)
            for (target,mode,rule),rows in by_mode.items():
                dims=dict(animal=animal,cohort=cohort,target=target,mode=mode,rule=rule)
                for metric,j,v in (('WINDOW','J_window','V_window'),('MASK','J_mask','V_mask'),('MASK_CONTRIBUTION','J_mask','V_window')):
                    valid=[r for r in rows if r[j] is not None and r[v] is not None]
                    num=fsum(r[j] for r in valid) if valid else None
                    den=fsum(r[v] for r in valid) if valid else None
                    out.add('raw',metric,quotient(num,den) if mode!='UNKNOWN' else None,'ADU',numerator=num,
                            denominator=den,covered=len(valid),expected=len(rows),**dims)
                    if metric=='WINDOW' and rule=='ALL' and mode!='UNKNOWN':
                        support={}
                        for (t,setting,domain),amounts in sampled.items():
                            if (t,setting)!=(target,mode):
                                continue
                            paired=[(n,v) for n,v in amounts if n is not None and v is not None]
                            support[domain]=(sum(n for n,v in paired) if paired else None,
                                             fsum(v for n,v in paired) if paired else None,len(paired),len(amounts))
                        modes[animal,cohort,target][mode]=(num,den,len(valid),len(rows),support)
            for (target,mode,rule,metric),values in backgrounds.items():
                available=[v for v in values if Q.finite(v)]
                out.add('background',metric,median(available) if available else None,'ADU',
                        animal=animal,target=target,cohort=cohort,mode=mode,rule=rule,covered=len(available),expected=len(values))
            for target in TARGETS:
                address = (animal, cohort, target)
                if address not in modes:
                    modes[address] = ('WAIT_QC_REVIEW' if ids is None else 'NO_SELECTED_FIELDS'
                                      if not included else 'MODE_INVENTORY_UNAVAILABLE')
                calibrated=[f for f in reader.result['calibrations'] if fields and f['project']==fields[0]['project'] and f['target']==target and f['scene'] in included]
                if not calibrated:
                    out.add('amplitude','CALIBRATED',None,'calibrated',animal=animal,cohort=cohort,target=target,
                            covered=0,expected=len(included),status='CALIBRATION_UNAVAILABLE' if ids is not None else 'WAIT_QC_REVIEW')
                for i,f in enumerate(calibrated):
                    out.add('amplitude','CALIBRATED',f['value'],f['units'],animal=animal,cohort=cohort,target=target,
                            address=f['scene'],mode=f['mode'],series=f['report'] if 'report' in f else str(i),
                            status=f.get('reason'))
    return modes


def matched_modes(out, modes, animals):
    for left,right in combinations(animals,2):
        for target in TARGETS:
            for cohort in ('ALL','QC'):
                lm,rm=(modes.get((a,cohort,target),'MODE_INVENTORY_UNAVAILABLE') for a in (left,right))
                dims=dict(animal=left,series=right,target=target,cohort=cohort)
                missing=[f'{side}: {group}' for side,group in (('LEFT',lm),('RIGHT',rm)) if isinstance(group,str)]
                if missing:
                    out.add('matched','SHARED_MODES',None,'modes',status=' / '.join(missing),**dims)
                    continue
                common=sorted(lm.keys() & rm.keys())
                out.add('matched','SHARED_MODES',len(common),'modes',**dims)
                for mode in common:
                    for side,stats in (('LEFT',lm[mode]),('RIGHT',rm[mode])):
                        num,den,n,total,support=stats
                        out.add('matched',side,quotient(num,den),'ADU',mode=mode,numerator=num,denominator=den,
                                covered=n,expected=total,status='WITHIN_MODE_NATIVE' if quotient(num,den) is not None else 'RAW_UNAVAILABLE',**dims)
                        for k,(count,volume,seen,expected) in support.items():
                            region,domain=k.split('|')
                            out.add('matched',side+'_DENSITY',G.density(count,volume),'objects/mm³',mode=mode,
                                    region=region,domain=domain,numerator=count,denominator=volume,covered=seen,expected=expected,
                                    status='LOCAL_DESCRIPTIVE' if volume else 'SUPPORT_UNAVAILABLE',**dims)
