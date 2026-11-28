"""Paired counts and physical exposures for the four-animal field definitions."""
from collections import defaultdict
from math import fsum, isclose, isfinite

from .analysis_contracts import require
from .analysis_dataset_math import ratio

FORMULA = 'BBOX_ANCHOR_ACQUIRED_FRACTIONAL_CORE/1'
DONORS = {'488_soma': '647_soma', '647_soma': 'DAPI_nucleus'}
MASK_DOMAINS = {'TISSUE', 'DONOR_UNION', 'HISTORICAL_RESIDUAL'}


def density(n, volume):
    return ratio(n,volume,1e9)


def row(target, region, domain, n, volume, complete, depth, *, ids=None, complete_ids=None,
        source, reason=None, depth_model=True):
    for value in (n, complete):
        require(value is None or (type(value) is int and value >= 0), 'ARTICLE_COUNT')
    require(complete is None or n is not None and complete <= n, 'ARTICLE_COUNT')
    require(volume is None or isfinite(volume) and volume >= 0, 'ARTICLE_VOLUME')
    require(domain == 'HISTORICAL_RESIDUAL' or volume != 0 or n in (0, None), 'ARTICLE_EMPTY_COUNT')
    require(ids is None or len(ids) == n and len(set(ids)) == n, 'ARTICLE_COUNT_IDS')
    require(complete_ids is None or len(complete_ids) == complete and set(complete_ids) <= set(ids),
            'ARTICLE_COMPLETE_IDS')
    k = 40/depth if depth is not None and depth > 0 and (domain not in MASK_DOMAINS or depth_model) else None
    missing = n is None or volume is None
    status=(reason or 'INPUT_MISSING') if missing else 'OBSERVED'
    if not missing and volume==0:
        status='ZERO_RESIDUAL_VOLUME' if domain=='HISTORICAL_RESIDUAL' else 'VALID_EMPTY'
    return dict(target=target, region=region, domain=domain, N=n, V=volume, complete=complete,
                ids=ids, complete_ids=complete_ids, density_mm3=density(n,volume), h_um=depth, k=k,
                N40=None if n is None or k is None else k*n,
                V40=None if volume is None or k is None else k*volume,
                complete40=None if complete is None or k is None else k*complete,
                model=('CONSTANT_OCCUPANCY' if domain in MASK_DOMAINS else 'RECTANGULAR_COLUMN') if k else None,
                model_reason=None if k else 'DEPTH_MODEL_UNKNOWN', source=source,
                status=status)


def key(r):
    return r['target'], r['region'], r['domain']


def check_partition(rows):
    for r in rows.values():
        if r['region'] != 'D' or r['domain'] == 'DONOR_FRAME':
            continue
        for a,b in (('I','E'),('IC','EC')):
            parts = [rows.get((r['target'],z,r['domain'])) for z in (a,b)]
            if not all(parts):
                continue
            for m in ('N','complete','V','N40','V40','complete40'):
                if all(p[m] is not None for p in [r,*parts]):
                    require(isclose(r[m],parts[0][m]+parts[1][m], rel_tol=2e-9, abs_tol=2e-5),
                            'ARTICLE_PARTITION', metric=m, domain=r['domain'], target=r['target'])


class Exposure:
    """Pool only paired contributions. One project contributes one biological animal."""
    def __init__(self):
        self.cells = defaultdict(list)
        self.associations = defaultdict(list)

    def add(self, field):
        for p in field.get('pairs',[]):
            if p['rows'] is not None:
                self.associations[p['a'],p['b'],p['region']].append((p['intersection'],p['target'],p['donor']))
        for r in field['rows']:
            self.cells[key(r)].append({k:r[k] for k in ('N','V','N40','V40','complete','complete40','status','model_reason','k')})

    def finish(self, expected):
        result = []
        for (target, region, domain), rows in sorted(self.cells.items()):
            out = dict(target=target, region=region, domain=domain, expected=expected, biological_n=1)
            for nk,vk in (('N','V'),('complete','V'),('N40','V40'),('complete40','V40')):
                seen = [r for r in rows if r[nk] is not None and r[vk] is not None]
                add=sum if nk in ('N','complete') else fsum
                n = add(r[nk] for r in seen) if seen else None
                v = fsum(r[vk] for r in seen) if seen else None
                reasons=set()
                for r in rows:
                    if r[nk] is None or r[vk] is None:
                        if r['N'] is None or r['V'] is None:
                            reasons.add(r['status'])
                        else:
                            reasons.add(r['model_reason'] or 'COMPLETE_COUNT_UNKNOWN')
                out[nk] = dict(n=n, v=v, density_mm3=density(n,v), fields=len(seen),
                               status='UNAVAILABLE' if not seen else 'PARTIAL' if len(seen)<expected else 'OBSERVED',
                               factors=sorted({r['k'] for r in seen if r['k'] is not None}),reasons=sorted(reasons))
            result.append(out)
        return result


    def pairs(self,expected):
        totals=[]
        for (a,b,z),parts in sorted(self.associations.items()):
            volume=fsum(p[0] for p in parts)
            total=dict(a=a,b=b,region=z,fields=len(parts),expected=expected,intersection=volume)
            for i,axis in ((1,'target'),(2,'donor')):
                group=[p[i] for p in parts]
                v=fsum(p['volume'] for p in group)
                total[axis]={k:sum(p[k] for p in group) for k in ('zero','one','multiple','linked')}
                total[axis].update(volume=v,fraction=volume/v if v>0 else None)
            totals.append(total)
        return totals
