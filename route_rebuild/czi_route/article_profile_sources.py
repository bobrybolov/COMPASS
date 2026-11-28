"""Bind F03 supports, native F04 ranks and acquired morphological scalars by original ID."""
from collections import Counter, defaultdict
from pathlib import Path

from . import article_qc_math as Q, article_qc_views as V, experiment_cluster_model as M
from .analysis_contracts import require
from .article_intake_io import document, loads, member
from .article_qc_sources import field_document
from .core import TARGETS, MODEL_SHA256, identity
from .experiment_cluster_sources import acquired_morphology
from .article_inventory import _identifier as is_sha

SPACES = (M.MORPH, M.RELATIVE)
REGIONS = ('I','E','D')
FEATURES = tuple(d['name'] for d in M.definitions(M.MORPH))
RANK = M.definitions(M.RELATIVE)[-1]['name']
SCALARS = (*FEATURES[:-1], 'sphericity')
FIT_DOMAIN = 'I_GEOMETRY_COMPLETE_UNION_4_Z3_ARCHIVED'
SPLIT = 'F04_FIRST_CEILING_THIRD_BY_MOUSE_CHANNEL_MODE_CZI_GROUPED_EXCLUDE_CHECK/1'
BALANCE = 'SHA256_SEED_ANIMAL_CHANNEL_OBJECT_EQUAL_MINIMUM/1'


def partition(index, excluded):
    source_animals = defaultdict(set)
    for field in index:
        source_animals[field['animal']].add(field['source'])
    owners = Counter(s for group in source_animals.values() for s in group)
    require(max(owners.values(), default=0) <= 1, 'ARTICLE_PROFILE_CZI_BINDING')
    checked = set(excluded or ())
    result = {}
    for animal, sources in sorted(source_animals.items()):
        fit = set(Q.split_sources(sources, checked)) if excluded is not None else set()
        result[animal] = dict(fit=sorted(fit), held=sorted(sources-fit), check=sorted(sources & checked))
    return result


def channel_partitions(index, excluded, references):
    """Use F04's predeclared optical strata. A mixed-mode CZI never straddles a model split."""
    roster = partition(index, excluded)
    result = {}
    for t in TARGETS:
        by_mouse = {}
        for a,group in roster.items():
            modes = {m:r for (animal,target,m),r in references.items() if (animal,target)==(a,t)}
            sources = set(group['fit']+group['held'])
            seen = {s for r in modes.values() for s in r['eligible_sources']}
            fit = {s for r in modes.values() for s in r['fit']}
            if excluded is not None:
                fit.update(Q.split_sources(sources-seen,excluded))
            require(fit<=sources and not fit.intersection(group['check']), 'ARTICLE_PROFILE_CHECK_LEAK')
            by_mouse[a]=dict(fit=sorted(fit),held=sorted(sources-fit),check=group['check'],
                             mode_split={m:sorted(r['fit']) for m,r in sorted(modes.items())})
        result[t]=by_mouse
    return result


def balanced(samples, animals, target):
    grouped = defaultdict(list)
    for sample in samples:
        grouped[sample['animal']].append(sample)
    n = min((len(s) for s in grouped.values()), default=0)
    chosen, audit = [], {}
    for animal in sorted(animals):
        offered = grouped[animal]
        def order(row):
            return identity([M.DEFAULT_POLICY['seed'],animal,target,row['field_key'],row['object_key']])
        selected = sorted(offered, key=order)[:n]
        chosen.extend(selected)
        audit[animal] = dict(eligible=len(offered), used=len(selected), fields=len({r['field_key'] for r in selected}),
                             keys=[r['object_key'] for r in selected])
    return chosen, audit


def operator(unit, guard):
    if unit.get('mode') != 'BASE' or unit.get('model') != MODEL_SHA256 or unit.get('method') != 'G0':
        return None
    keys = ('model','normalization','profile','runtime','code')
    policy = unit.get('preparation_policy') or unit.get('recipe')
    if not all(is_sha(unit.get(k)) for k in (*keys,'W','recipe')) or not is_sha(guard) or not is_sha(policy):
        return None
    # W bytes vary by scene; the preparation recipe/normalization must be common.
    return identity(dict(kind='BASE_W_G0', P10=guard, preparation_policy=policy, **{k:unit[k] for k in keys}))


def comparability(groups):
    counts = Counter(f['operator'] for f in groups if f['operator'])
    expected = len(groups)
    matched = max(counts.values(), default=0)
    common = expected > 0 and matched == expected
    return dict(state='COMMON_OPERATOR' if common else 'WAIT_COMMON_BASE_W_G0_P10',
                operator=next(iter(counts)) if common else None, matched=matched, expected=expected,
                signatures=dict(counts), missing=sum(f['operator'] is None for f in groups))


class Sources:
    def __init__(self, root, supplement, reader, directory):
        self.root, self.reader = Path(root), reader
        self.incoming = Path(directory) if directory else None
        self.files = {r['sha256']:r for r in supplement['files'].values()}
        units = document(member(root,supplement['files'][supplement['ledger']]['file']))
        self.units = {(u['animal'],u['scene'],u['target']):u for u in units}
        self.guard = (supplement.get('tables') or {}).get('guard')
        # This verified 682-field ledger came from biology_fields / COMPASS measurement_mesh.
        measured=supplement['files'].get('article-tables/field-sha256.csv',{})
        self.surface_method=('MARCHING_CUBES_0_5_ENCLOSED_MESH_VOLUME' if measured.get('sha256')==
                             '94c4471519b8ba8488e83042f83c75ab265336ffa09421ec4ba023a9c6eae088'
                             else 'ARCHIVED_SURFACE_METHOD_UNSPECIFIED')
        self.cached_book, self.cached_entries = None, {}

    def prior_values(self, field, target):
        entry = self.cached_entries.get((field['animal'],field['scene']))
        if entry is None:
            return {}
        saved = loads(self.cached_book.read(entry['prefix']+'/'+target+'.json'))
        current = self.reader.entries[field['animal'],field['scene']]
        if saved['source_evidence']!=current['evidence'] or saved['unit']!=field['channels'][target]['unit']:
            return {}
        return {o['key']:dict(o['values'],surface_method=o['surface_method']) for o in saved['rows']}

    def raw(self, field):
        a,s = field['animal'],field['scene']
        digest = self.reader.entries[a,s]['evidence']
        if all('morphology' in o for ch in field['channels'].values() for o in ch['objects']):
            return None
        path = member(self.incoming, f'biology/{a}/{s}.json.gz') if self.incoming else None
        if (path is None or not path.is_file()) and digest in self.files:
            path = member(self.root,self.files[digest]['file'])
        if path is None or not path.is_file():
            return None
        r = field_document(path,digest)
        require((r['animal'],r['scene'],r['source_sha256'],r['selectors']) ==
                (a,s,field['source'],field['selectors']), 'ARTICLE_PROFILE_SOURCE')
        return r


def values_for(obj, scalars, rank):
    """Ratios are named by their numerator and denominator; never deduce orientation from magnitude."""
    vals = acquired_morphology(scalars, obj['z'])
    vals['sphericity'] = scalars.get('sphericity')
    convention=scalars.get('axis_definition')
    require(convention in (None,'L1_OVER_L2_AND_L2_OVER_L3','L2_OVER_L1_AND_L3_OVER_L2'), 'ARTICLE_PROFILE_AXES')
    if convention == 'L2_OVER_L1_AND_L3_OVER_L2':
        for k in ('axis_ratio_L1_L2','axis_ratio_L2_L3'):
            v = vals[k]
            vals[k] = 1/v if M.numeric(v) and 0 < v <= 1 else None
    for k in SCALARS:
        v = vals[k]
        if not M.numeric(v) or v <= 0 or k.startswith('axis_ratio') and v < 1 or k == 'bbox_extent' and v > 1:
            vals[k] = None
    vals[RANK] = rank
    return vals


def field_rows(sources, field, frozen, legacy, raw):
    a,s = field['animal'],field['scene']
    by_channel = {}
    for t in TARGETS:
        c = field['channels'][t]
        unit = sources.units[a,s,t]
        require((c['unit'],c['labels'],c['weights']) == (unit['unit'],unit['label']['sha256'],unit['model']),
                'ARTICLE_PROFILE_SOURCE')
        old = {}
        if raw:
            channel = raw['channels'][t]
            require((channel['unit'],channel['labels'],channel['weights'])==(c['unit'],c['labels'],c['weights']),
                    'ARTICLE_PROFILE_SOURCE')
            old = {o['id']:o for o in channel['objects']}
            require(set(old)=={o['id'] for o in c['objects']}, 'ARTICLE_QC_IDS')
        supports = {z:c['domains'].get(z+'|GEOMETRY',{}) for z in REGIONS}
        ids = {z:set(r['ids']) if r.get('ids') is not None and r.get('V') is not None else None
               for z,r in supports.items()}
        if all(v is not None for v in ids.values()):
            require(not ids['I'] & ids['E'] and ids['I'] | ids['E'] == ids['D'], 'ARTICLE_PROFILE_PARTITION')
        cache = sources.prior_values(field,t) if not raw and any('morphology' not in o for o in c['objects']) else {}
        mode = (c.get('acquisition') or {}).get('fingerprint')
        rec = dict(animal=a, scene=s, source=field['source'], target=t, mode=mode, archived_mode=c['archived_mode'],
                   unit=c['unit'], legacy_volume=legacy.field_volume(field,t), source_evidence=sources.reader.entries[a,s]['evidence'],
                   pitch=unit['grid']['spacing_zyx_um'], operator=operator(unit,sources.guard),
                   volumes={z:r.get('V') if ids[z] is not None else None for z,r in supports.items()},
                   reference=field['source'] in frozen[t][a]['fit'], rows=[])
        for o in c['objects']:
            previous = old.get(o['id'],{})
            require(not previous or (o['key'],o['complete'],o['z'])==(previous['key'],previous['complete'],previous['z']),
                    'ARTICLE_PROFILE_SOURCE')
            scalars = o.get('morphology', previous or cache.get(o['key'],{}))
            rank, rank_status = V.rank_value(sources.reader,field,t,o)
            flags, known = Q.bits(o)
            rec['rows'].append(dict(id=o['id'],key=o['key'],complete=o['complete'],
                regions=[z for z in REGIONS if ids[z] is not None and o['id'] in ids[z]],
                flags=flags, known=known, values=values_for(o,scalars,rank), rank_status=rank_status,
                surface_method=scalars.get('surface_method') or sources.surface_method,
                legacy=legacy.object_labels(field,t,o)))
        by_channel[t] = rec
    return by_channel
