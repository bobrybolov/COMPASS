"""Paired numbers and physical distributions projected from one immutable F05 application."""
from collections import Counter, defaultdict
from functools import lru_cache
from math import fsum
from zipfile import ZipFile

import numpy as np

from . import article_profile_legacy as H, article_profile_sources as S
from .analysis_contracts import require
from .article_intake_io import loads, member, document
from .article_qc_math import keep
from .experiment_cluster_model import numeric

LOCAL, COMMON = 'LOCAL','COMMON'
OLD = 'SRC-017'
FEATURES = (*S.FEATURES, S.RANK, 'sphericity')


def fraction(n,d):
    return n/d if d else None


def distribution(values):
    v = [x for x in values if numeric(x)]
    if not v:
        return dict(n=0, quantiles=None)
    return dict(n=len(v), quantiles=np.percentile(v,[0,25,50,75,100]).tolist())


class Reader:
    def __init__(self, root, result):
        self.result = result
        self.path = member(root,result['files']['profiles.zip']['file'])
        with ZipFile(self.path) as book:
            self.index = loads(book.read('index.json'))
        self.templates = document(member(root,result['files'][H.TEMPLATES.name]['file']))['profiles']
        self.by_scope = {(t['animal'],t['target'],t['basis']):t for t in self.templates}
        require(len(self.index)==result['fields'] and
                {(f['animal'],f['scene']) for f in self.index}=={(a,s) for a,g in result['cohorts'].items() for s in g['all']},
                'ARTICLE_PROFILE_SOURCE')
        self.channel = lru_cache(maxsize=1)(self._channel)

    def _channel(self, target):
        fields = []
        with ZipFile(self.path) as book:
            for r in self.index:
                f = loads(book.read(r['prefix']+'/'+target+'.json'))
                require((f['animal'],f['scene'],f['source'],f['target'])==(r['animal'],r['scene'],r['source'],target),
                        'ARTICLE_PROFILE_SOURCE')
                fields.append(f)
        return fields

    def project(self, target, space, branch, region, cohort, rule, partition, z_group='ALL', boundary=lambda:None):
        require(region in S.REGIONS and branch in (LOCAL,COMMON,OLD) and partition in ('ALL','REFERENCE','HELD')
                and cohort in ('ALL','QC') and rule in ('ALL','UNION_4','COMPLETE_DIAGNOSTICS')
                and z_group in ('ALL','3','4','5+') and (target=='488_soma' or z_group=='ALL'),
                'ARTICLE_PROFILE_FILTER')
        result = self.result
        data = self.channel(target)
        summary, objects, shapes, totals = [], [], [], Counter()
        model = result['classifiers'][target][space]
        basis = 'MORPHOLOGY' if space == S.SPACES[0] else 'RELATIVE_RAW_RANKS'
        weeks=result.get('weeks',{})
        for a in sorted(result['cohorts'],key=lambda name:(weeks.get(name) is None,weeks.get(name),name)):
            boundary()
            scope = result['cohorts'][a]
            sel = scope['selected' if cohort=='QC' else 'all']
            scope_ids = set(sel or ())
            reason = None
            template = self.by_scope.get((a,target,basis))
            if sel is None:
                reason = 'WAIT_QC_REVIEW'
            elif branch == COMMON and (result['comparability'][target]['state']!='COMMON_OPERATOR' or
                    model['common']['state']!='COMMON_OPERATOR' or model['common']['operator']!=result['comparability'][target]['operator']):
                reason = 'WAIT_COMMON_BASE_W_G0_P10'
            elif branch == OLD:
                if template is None:
                    reason = 'NO_SOURCE_CLASSIFIER' if a in {t['animal'] for t in self.templates} else 'OUTSIDE_SOURCE_PROJECTS'
                elif not result['legacy']['available']:
                    reason = 'SOURCE_LEDGER_MISSING'
            reasons = Counter()
            selected, volumes, members = [], [], defaultdict(list)
            expected = available = compatible = 0
            if reason:
                reasons[reason] += 1
            for f in data:
                if f['animal']!=a or f['scene'] not in scope_ids:
                    continue
                if partition != 'ALL' and f['reference']!=(partition=='REFERENCE'):
                    continue
                expected += 1
                if reason:
                    continue
                if branch == OLD and template['mode'] != f['archived_mode']:
                    reasons['INCOMPATIBLE_ACQUISITION_MODE'] += 1
                    continue
                compatible += 1
                historical_inner = branch == OLD and region == 'I'
                volume = f['legacy_volume'] if historical_inner else f['volumes'][region]
                if volume is None:
                    reasons['SUPPORT_UNAVAILABLE'] += 1
                    continue
                available += 1
                volumes.append(volume)
                for o in f['rows']:
                    inside = o['legacy'].get('_P10') if historical_inner else region in o['regions']
                    passed = (o['legacy'].get('_UNION_4') if historical_inner and rule=='UNION_4'
                              else keep((o['flags'],o['known']),rule))
                    if not inside or not passed:
                        continue
                    z = o['values']['acquired_Z']
                    if z_group!='ALL' and (z is None or (z<5 if z_group=='5+' else z!=int(z_group))):
                        continue
                    if branch == OLD:
                        label = o['legacy'].get(basis,dict(eligible=False, reason='SOURCE_OBJECT_MISSING',component=None,posterior=None))
                    else:
                        label = o['assignments'][space]
                    measured=o['values']
                    if branch==OLD:
                        rank=label.get('source_q_rank')
                        measured=dict(measured, **{S.RANK:100*rank if numeric(rank) else None})
                    item = dict(animal=a,scene=f['scene'],source=f['source'],mode=f['mode'],reference=f['reference'],values=measured,
                                pitch=f['pitch'],object=o,label=label)
                    selected.append(item)
                    if label['component'] is not None:
                        members[label['component']].append(item)
                        totals[label['component']] += 1
                    elif label['reason']:
                        reasons[label['reason']] += 1
            n = len(selected)
            eligible = sum(r['label']['eligible'] for r in selected)
            assigned = sum(map(len,members.values()))
            v = fsum(volumes) if volumes else None
            fitted = model['result']['model']
            ks = (len(template['model']['weights']) if branch==OLD and template else
                  fitted['components'] if fitted and branch!=OLD else 0)
            if not reason and branch!=OLD and fitted is None:
                reason = model['result']['reason']
            if not reason and not available:
                reason = ('INCOMPATIBLE_ACQUISITION_MODE' if branch==OLD and expected and not compatible else
                          'SUPPORT_UNAVAILABLE' if expected else 'NO_SELECTED_FIELDS')
            summary.append(dict(animal=a,selected=n if available else None,eligible=eligible if available else None,
                                assigned=assigned if available and ks else None,volume=v,expected=expected,fields=available,
                                compatible=compatible,unknown=sum(i['object']['known']!=15 for i in selected),
                                boundary=sum(i['object']['complete'] is not True for i in selected),
                                reasons=dict(reasons),status=reason or 'OBSERVED',components=[]))
            for k in range(ks):
                rr = members[k]
                czi = Counter(r['source'] for r in rr)
                modes = Counter(r['mode'] for r in rr if r['mode'])
                narrow = Counter(r['object']['values']['acquired_Z'] for r in rr)
                cnt = len(rr) if available else None
                pair = template['candidate_components'] if branch==OLD and template else []
                summary[-1]['components'].append(dict(component=k, pair=pair.index(k)+1 if k in pair else None, n=cnt,
                    per_assigned=fraction(cnt,assigned) if available else None, per_selected=fraction(cnt,n) if available else None, per_eligible=fraction(cnt,eligible) if available else None,
                    density=cnt*1e9/v if cnt is not None and v else None, fields=len({r['scene'] for r in rr}),
                    czi=len(czi), max_czi=fraction(max(czi.values(),default=0),len(rr)),
                    modes=len(modes), mode_known=sum(modes.values()), max_mode=fraction(max(modes.values(),default=0),len(rr)),
                    z3=fraction(narrow[3],len(rr)),z4=fraction(narrow[4],len(rr)),
                    z5=fraction(sum(n for z,n in narrow.items() if z is not None and z>=5),len(rr)),
                    physical={key:distribution(r['values'].get(key) for r in rr) for key in FEATURES}))
            shapes.append(dict(animal=a,features={k:distribution(r['values'].get(k) for r in selected) for k in FEATURES}))
            objects.extend(selected)
        for row in summary:
            for c in row['components']:
                c['mouse_share']=fraction(c['n'],totals[c['component']]) if c['n'] is not None and branch!=OLD else None
        return dict(summary=summary,objects=objects,distributions=shapes)
