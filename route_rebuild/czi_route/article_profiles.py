"""Immutable four-project descriptive references and applications on F03/F04 supports."""
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import article_domains as D, article_intake as intake, article_photometry as P
from . import article_profile_legacy as H, article_profile_sources as S
from . import experiment_cluster_model as M, experiment_clusters as clusters, experiment_comparison as E
from .analysis_contracts import require, sealed, verify_sealed
from .article_intake_io import Store, document, loads, member
from .core import TARGETS, file_hash, identity

SCHEMA = 'compass.article-profile-application/1'
REFERENCE = 'compass.article-descriptive-classifier/1'
FOLDER, SLOT, HEADS = 'article-profiles','article_profile_results','article_profile_heads'


def recipe():
    modules = ('article_profiles','article_profile_sources','article_profile_legacy','article_qc_math',
               'article_qc_views','analysis_features','experiment_cluster_model','experiment_cluster_sources')
    return dict(version='COMPASS_F05/1', split=S.SPLIT, balance=S.BALANCE, fit_domain=S.FIT_DOMAIN,
                geometry='PHYSICAL_VOXEL_CENTERS_PLUS_DIAG_PITCH_SQUARED_OVER_12',
                ratios='DESCENDING_L1_OVER_L2_AND_L2_OVER_L3', surface='SECONDARY_WITH_METHOD_AND_PITCH',
                policy=M.DEFAULT_POLICY, source_fingerprint=identity({n:file_hash(Path(__file__).with_name(n+'.py')) for n in modules}))


def eligibility(row, space):
    if not row['regions']:
        return 'OUTSIDE_MEASURED_SUPPORT'
    if row['complete'] is not True:
        return 'INCOMPLETE_OR_UNKNOWN_BOUNDARY'
    values = row['values']
    if not M.ready(values, M.definitions(M.MORPH)):
        return 'MISSING_MORPHOLOGY'
    if space == M.RELATIVE and not M.numeric(values[S.RANK]):
        return row['rank_status']
    return None


def fit_reference(fields, animals, target, space, split, bounds, pins, boundary, python):
    candidates = []
    for field in fields:
        if not field['reference']:
            continue
        for o in field['rows']:
            if 'I' in o['regions'] and not o['flags'] and eligibility(o,space) is None:
                candidates.append(dict(animal=field['animal'],field_key=field['animal']+'/'+field['scene'],
                                       object_key=o['key'],values=o['values']))
    samples,balance = S.balanced(candidates,animals,target)
    fitted = clusters.fit_descriptive(samples,space,python=python,boundary=boundary)
    # The reference binds the fit-domain data, independently of application regions or QC cohort.
    feature_range = {d['name']:[min(r['values'][d['name']] for r in samples), max(r['values'][d['name']] for r in samples)]
                     for d in M.definitions(space)} if samples else {}
    return sealed(dict(schema=REFERENCE, feature_range=feature_range, target=target, space=space, definitions=M.definitions(space),
        protocol=recipe(), split=split, fit_fields=sorted(f['animal']+'/'+f['scene'] for f in fields if f['reference']),
        held_fields=sorted(f['animal']+'/'+f['scene'] for f in fields if not f['reference']),
        balance=balance, population=pins, common=bounds,
        fit_data=identity([[r['object_key'],[r['values'][d['name']] for d in M.definitions(space)]] for r in samples]),
        result=fitted, scientific_qualification=False))


def label_field(field, reference):
    space = reference['space']
    result = reference['result']
    ready = []
    for o in field['rows']:
        why = eligibility(o,space)
        label = dict(eligible=why is None, component=None, confidence=None, posterior=None,
                     reason=why or result['reason'])
        o.setdefault('assignments',{})[space] = label
        if why is None and result['model'] is not None:
            constant_changed = any(abs(o['values'][k]-lo)>M.DEFAULT_POLICY['range_tolerance']*max(1.,abs(lo))
                                   for k,(lo,hi) in reference['feature_range'].items() if lo==hi)
            if constant_changed:
                label['reason']='OUTSIDE_TRAIN_RANGE'
            else:
                ready.append(o)
    for o, r in zip(ready, M.assign(result['model'],[{'values':o['values']} for o in ready]) if ready else [], strict=True):
        o['assignments'][space] = {k:r[k] for k in ('eligible','component','confidence','posterior','reason')}


def application_split(groups, original):
    """New CZI only receive assignments. A retained CZI cannot move to another animal or into CHECK."""
    owners={s:a for a,g in original.items() for s in (*g['fit'],*g['held'])}
    out={}
    for a,g in groups.items():
        current=set(g['fit']) | set(g['held'])
        require(all(owners.get(s,a)==a for s in current),'ARTICLE_PROFILE_CZI_BINDING')
        fit=set(original.get(a,{}).get('fit',()))
        if a in original:
            require(fit<=current, 'ARTICLE_PROFILE_REFERENCE_CHANGED')
        require(not fit.intersection(g['check']), 'ARTICLE_PROFILE_CHECK_LEAK')
        out[a]=dict(fit=sorted(fit),held=sorted(current-fit),check=g['check'])
    return out


def check_reuse(old, pins, bounds):
    verify_sealed(old, REFERENCE)
    for a in old['population'].keys() & pins.keys():
        require(old['population'][a] == pins[a], 'ARTICLE_PROFILE_REFERENCE_CHANGED')
    if old['common']['state'] == 'COMMON_OPERATOR':
        require(bounds['operator']==old['common']['operator'], 'ARTICLE_PROFILE_REFERENCE_CHANGED')


def register(root, photometry_ref, expected, directory=None, *, reuse=None, python=None,
             boundary=lambda:None, progress=lambda *_:None):
    root = Path(root)
    require(not (root/'PORTABLE.json').exists(), 'EXPERIMENT_READ_ONLY_REPLICA')
    base,state = E.inspection_context(root)
    require(tuple(expected)==E.revisions(base,state), 'ARTICLE_REVISION')
    active = state.get(HEADS,{}).get(photometry_ref['id'])
    if active and directory is None and reuse is None:
        previous = open_result(root,state[SLOT][active],comparison=state)
        if previous['protocol']==recipe() and previous['reused_from'] is None:
            return state[SLOT][active],previous
    photometry = P.open_result(root,photometry_ref,comparison=state)
    reader = P.Reader(root,photometry)
    supplement = intake.open_result(root,state['article_supplements'][photometry['supplement']],comparison=state,boundary=boundary)
    sources = S.Sources(root,supplement,reader,directory)
    historical = H.Historical(root,supplement,boundary)
    animals = sorted(photometry['cohorts'])
    catalog=supplement['files'].get('catalog/catalog.json')
    weeks={}
    if catalog:
        for entry in document(member(root,catalog['file'])):
            weeks[entry['animal']]=entry['week']
    split = S.channel_partitions(reader.index,photometry['excluded_check_czi'],reader.references)
    old = None
    if reuse is not None:
        old = open_result(root,state.get(SLOT,{}).get(reuse,{}),comparison=state)
        require(photometry['excluded_check_czi'] is not None,'ARTICLE_PROFILE_CHECK_LEAK')
        for t in TARGETS:
            original=old['classifiers'][t][M.MORPH]['split']
            split[t]=application_split(split[t],original)
    stage = intake.staging(root)
    stage.mkdir(exist_ok=True,parents=True)
    total = len(reader.index)
    done = 0
    with TemporaryDirectory(dir=stage,prefix='.f05-') as tmp:
        tmp = Path(tmp)
        roster = []
        classes, conditions = {}, {}
        with ExitStack() as files, ZipFile(tmp/'population.zip','w') as cache:
            prior = old
            if prior is None:
                for pid,rid in sorted(state.get(HEADS,{}).items(), key=lambda item:item[0]!=photometry['id']):
                    if state[P.SLOT][pid]['geometry']==photometry['geometry']:
                        prior=open_result(root,state[SLOT][rid],comparison=state)
                        break
            if prior:
                sources.cached_book=files.enter_context(ZipFile(member(root,prior['files']['profiles.zip']['file'])))
                sources.cached_entries={(i['animal'],i['scene']):i for i in loads(sources.cached_book.read('index.json'))}
            for animal in animals:
                for field in reader.project(animal):
                    boundary()
                    raw = sources.raw(field)
                    records = S.field_rows(sources,field,split,historical,raw)
                    item = dict(animal=animal,scene=field['scene'],source=field['source'],name=field['name'],
                                selectors=field['selectors'],prefix=f'fields/{done:06d}')
                    for t,rec in records.items():
                        D.write_entry(cache,item['prefix']+'/'+t+'.json',rec)
                    roster.append(item)
                    done += 1
                    progress(done,total+len(TARGETS)*2,'F03 / F04')
        del historical.assignments, historical.fields
        rank_pins = defaultdict(list)
        for (a,t,_),r in sorted(reader.references.items()):
            rank_pins[a,t].append(identity(r))
        with ZipFile(tmp/'population.zip') as cache, ZipFile(tmp/'profiles.zip','w') as book:
            for t in TARGETS:
                boundary()
                fields = [loads(cache.read(i['prefix']+'/'+t+'.json')) for i in roster]
                bounds = conditions[t] = S.comparability(fields)
                classes[t] = {}
                for space in S.SPACES:
                    boundary()
                    pins = {a:dict(project=supplement['projects'][a]['project_id'], guard=sources.guard,
                            fit_sources=identity(sorted((f['scene'],f['source_evidence']) for f in fields
                                if f['animal']==a and f['reference'])),
                            rank_references=rank_pins[a,t] if space==M.RELATIVE else None) for a in animals}
                    if old is None:
                        ref = fit_reference(fields,animals,t,space,split[t],bounds,pins,boundary,python)
                    else:
                        ref = old['classifiers'][t][space]
                        check_reuse(ref,pins,bounds)
                    classes[t][space] = ref
                    for f in fields:
                        boundary()
                        label_field(f,ref)
                    done += 1
                    progress(done,total+len(TARGETS)*2,t+' / '+space)
                for i,f in zip(roster,fields,strict=True):
                    D.write_entry(book,i['prefix']+'/'+t+'.json',f)
                del fields
            D.write_entry(book,'index.json',roster)
        store = Store(root,boundary)
        store.add(tmp,'profiles.zip')
        store.add(H.TEMPLATES.parent,H.TEMPLATES.name,H.DIGEST)
        payload = sealed(dict(schema=SCHEMA,experiment_id=photometry['experiment_id'],
            photometry=photometry['id'], geometry=photometry['geometry'], supplement=supplement['id'],
            protocol=recipe(), classifiers=classes, comparability=conditions, cohorts=photometry['cohorts'], weeks=weeks,
            legacy=dict(model=H.DIGEST, ledger=historical.ledger, available=historical.available),
            fields=len(roster), reused_from=reuse, files=store.files, application_split=split, scientific_qualification=False))
        boundary()
        if state.get(HEADS,{}).get(photometry['id']) == payload['id']:
            base2,state2=E.inspection_context(root)
            require(tuple(expected)==E.revisions(base2,state2),'ARTICLE_REVISION')
            return state[SLOT][payload['id']],payload
        def attach(manager,draft):
            require(manager['experiment_id']==payload['experiment_id'] and
                    draft[P.SLOT].get(photometry['id'])==photometry_ref,'ARTICLE_REFERENCE')
            ref = E.store(root,FOLDER,payload)
            ref['photometry'] = photometry['id']
            draft.setdefault(SLOT,{})[payload['id']] = ref
            draft.setdefault(HEADS,{})[photometry['id']] = payload['id']
        updated = E.update(root,expected,attach)
        return updated[SLOT][payload['id']],payload


def open_result(root, ref, *, comparison=None, verify_files=True):
    if comparison is None:
        _,comparison = E.inspection_context(root)
    require(ref and ref.get('file')==FOLDER+'/'+ref['id']+'.json' and comparison.get(SLOT,{}).get(ref['id'])==ref,
            'ARTICLE_REFERENCE')
    v = E.load(root,ref,SCHEMA)
    parent = comparison[P.SLOT].get(v['photometry'],{})
    require(v['experiment_id']==comparison['experiment_id'] and v['photometry']==ref['photometry']
            and parent.get('geometry')==v['geometry'] and v['legacy']['model']==H.DIGEST
            and set(v['files'])=={'profiles.zip',H.TEMPLATES.name} and v['files'][H.TEMPLATES.name]['sha256']==H.DIGEST
            and set(v['classifiers'])==set(TARGETS), 'ARTICLE_REFERENCE')
    if v['reused_from']:
        require(v['reused_from'] in comparison[SLOT] and v['reused_from']!=v['id'], 'ARTICLE_REFERENCE')
        original=E.load(root,comparison[SLOT][v['reused_from']],SCHEMA)
        require(v['classifiers']==original['classifiers'], 'ARTICLE_PROFILE_REFERENCE_CHANGED')
    for t,results in v['classifiers'].items():
        require(set(results)==set(S.SPACES),'ARTICLE_REFERENCE')
        for space,r in results.items():
            verify_sealed(r,REFERENCE)
            require((r['target'],r['space'],r['definitions'])==(t,space,M.definitions(space)), 'ARTICLE_REFERENCE')
            if r['result']['model'] is not None:
                M.validate_model(r['result']['model'])
    if verify_files:
        for r in v['files'].values():
            p = member(root,r['file'])
            require(r['file']=='objects/'+r['sha256'] and p.is_file() and p.stat().st_size==r['bytes']
                    and file_hash(p)==r['sha256'], 'EXPERIMENT_EXPORT_BYTES')
    return v
