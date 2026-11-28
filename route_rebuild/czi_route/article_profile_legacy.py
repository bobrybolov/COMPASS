"""Read-only application of the original SRC-017 classifiers to their bound object ledger."""
from collections import defaultdict
import gzip
from pathlib import Path

import numpy as np
from scipy.special import logsumexp
from scipy.stats import chi2

from .analysis_contracts import require
from .article_intake_io import document, loads, member
from .core import file_hash
from .experiment_cluster_model import numeric

TEMPLATES = Path(__file__).with_name('assets') / 'SRC-017.json'
DIGEST = 'cdfe7e9b5c1448d84b1778d5c57a91766feb390b2ac08a637ab8e171e7df3039'
LEDGER = 'catalog/old-pair/objects.jsonl.gz'
FIELDS = 'catalog/old-pair/fields.json'
FIELD_DIGEST = '0e12270126aa80a3b871204dd4edc78e11fbe9fd0f3766b0fba0b68b31a3f934'


def classify(template, rows):
    """The historical rank is a fraction and both original rejection thresholds apply."""
    joint = template['basis'] == 'RELATIVE_RAW_RANKS'
    accepted, outputs = [], []
    for values in rows:
        reason = None
        if joint and values.get('raw_digital_top') != 0:
            reason = 'DIGITAL_ENDPOINT_OR_UNKNOWN'
        elif not all(numeric(values.get(k)) for k in template['eligibility_features']):
            reason = 'MISSING_FEATURE'
        elif any(values[k] <= 0 for k in ('volume_um3', 'acquired_Z') if k in template['features']):
            reason = 'MISSING_FEATURE'
        outputs.append(dict(component=None, posterior=None, confidence=None, eligible=reason is None, reason=reason))
        if reason is None:
            accepted.append((len(outputs)-1, values))
    if not accepted:
        return outputs
    cols = []
    for k in template['features']:
        col = np.asarray([v[k] for _, v in accepted], dtype=float)
        if k in ('volume_um3', 'acquired_Z'):
            col = np.log(col)
        elif joint and k in ('q_net', 'internal_spread', 'background_contrast'):
            ref = template['rank_reference'][k]
            col = (np.searchsorted(ref, col, 'left') + np.searchsorted(ref, col, 'right')) / (2*len(ref))
        if joint and k=='q_net':
            for (idx,_), rank in zip(accepted,col,strict=True):
                outputs[idx]['source_q_rank']=float(rank)
        cols.append((col - template['center'][k]) / template['scale'][k])
    x = np.column_stack(cols)
    m = template['model']
    var = np.asarray(m['covars'])
    dist = ((x[:,None,:] - m['means'])**2 / var).sum(axis=2)
    logp = np.log(m['weights']) - .5*(dist + np.log(var).sum(axis=1))
    prob = np.exp(logp - logsumexp(logp, axis=1, keepdims=True))
    limit = chi2.ppf(template['mahalanobis_quantile'], x.shape[1])
    for (i,_), p, d in zip(accepted, prob, dist, strict=True):
        k = int(p.argmax())
        reason = ('POSTERIOR_BELOW_FROZEN_THRESHOLD' if p[k] < template['min_posterior'] else
                  'OUTSIDE_MAHALANOBIS' if d[k] > limit else None)
        outputs[i].update(component=k if reason is None else None, posterior=p.tolist(),
                          confidence=float(p[k]), reason=reason)
    return outputs


class Historical:
    def __init__(self, root, supplement, boundary):
        require(file_hash(TEMPLATES) == DIGEST, 'ARTICLE_SRC017_MODEL')
        frozen = document(TEMPLATES)
        self.templates = frozen['profiles']
        self.ledger = frozen['ledger_source_sha']
        self.by_scope = {(t['animal'], t['target'], t['basis']): t for t in self.templates}
        require(len(self.by_scope) == len(self.templates), 'ARTICLE_SRC017_MODEL')
        self.assignments = {}
        self.fields = {}
        ref = supplement['files'].get(LEDGER)
        field_ref = supplement['files'].get(FIELDS)
        self.available = bool(ref and ref['sha256'] == self.ledger and field_ref and field_ref['sha256']==FIELD_DIGEST)
        if not self.available:
            return
        field_path = member(root,field_ref['file'])
        require(file_hash(field_path)==FIELD_DIGEST, 'ARTICLE_SRC017_LEDGER')
        for f in document(field_path):
            self.fields[f['animal'],f['scene'],f['target']] = f
        path = member(root, ref['file'])
        require(file_hash(path) == self.ledger, 'ARTICLE_SRC017_LEDGER')
        groups = defaultdict(list)
        with gzip.open(path,'rt') as stream:
            for i,line in enumerate(stream):
                if i % 1000 == 0:
                    boundary()
                r = loads(line)
                address = (r['animal'], r['scene'], r['target'], r['object_id'])
                require(address not in self.assignments, 'ARTICLE_QC_IDS')
                item = dict(key=r['key'], source=r['native_source_sha'], mode=r['mode'], labels={'_P10':r['COMMON_P10'], '_UNION_4':r['UNION_4']})
                self.assignments[address] = item
                groups[r['animal'], r['target'], r['mode']].append((item, r['values']))
        for t in self.templates:
            boundary()
            items = groups[t['animal'],t['target'],t['mode']]
            for (obj,_), label in zip(items, classify(t, [v for _,v in items]), strict=True):
                obj['labels'][t['basis']] = label

    def field_volume(self, field, target):
        original = self.fields.get((field['animal'],field['scene'],target))
        if original is None:
            return None
        require((original['source_sha'],original['mode'])==(field['source'],field['channels'][target]['archived_mode']),
                'ARTICLE_SRC017_BINDING')
        return original['volume_um3']

    def object_labels(self, field, target, obj):
        ch = field['channels'][target]
        r = self.assignments.get((field['animal'], field['scene'], target, obj['id']))
        if r:
            require((r['key'],r['source'],r['mode']) == (obj['key'],field['source'],ch['archived_mode']),
                    'ARTICLE_SRC017_BINDING')
            return r['labels']
        return {}
