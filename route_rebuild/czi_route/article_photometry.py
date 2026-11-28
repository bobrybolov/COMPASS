"""Immutable, local F04 release under the accepted field book. Per-object evidence stays offline."""
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import article_domains as D, article_intake as intake, experiment_comparison as E
from . import article_qc_native, article_qc_sources as S
from .analysis_contracts import require, sealed
from .article_domain_sources import native_registrations, verified_rectangle
from .article_intake_io import Store, document, loads, member
from .article_qc_math import FORMULA, RANK, eligible, finite, rank_reference, split_sources
from .core import TARGETS, file_hash, identity

FOLDER = 'article-photometry'
SCHEMA = 'compass.article-photometry/1'
SLOT = 'article_photometry_results'
HEADS = 'article_photometry_heads'


def calibration_reports(root, state, source, units, groups):
    from . import experiment_fluorometry_protocol as P, experiment_fluorometry_registry as registry
    from . import experiment_raw_inventory as inventories
    projects = {v['project_id']:a for a,v in source['projects'].items()}
    passports={}
    profiles={}
    found = []
    for ref in state.get(registry.SLOT,{}).values():
        if ref['schema'] != P.REPORT:
            continue
        report = registry.load(root,ref)
        q = report['question']
        if q['scale'] not in ('DIRECT','AFFINE') or not set(projects).intersection(q['projects']):
            continue
        registry._check_refs(report,state)
        if q['inventory_id'] not in passports:
            inventory=inventories.load(root,state[inventories.SLOT][q['inventory_id']])
            passports[q['inventory_id']]={r['id']:r for r in inventory['rows']}
        for f in report['fields']:
            if f['project_id'] not in projects or groups[projects[f['project_id']]]['environment']!=q['environment']:
                continue
            u=units.get((projects[f['project_id']],f['scene_id'],q['target']))
            passport=passports[q['inventory_id']].get(f['id'],{})
            native=passport.get('native') or {}
            if (u is None or native.get('sha256')!=u['source_sha'] or native.get('selectors')!=u['selector']
                or native.get('channel_index')!=u['capture']['channel_map'][q['target']]
                or f['native_address']!=passport.get('native_address') or passport.get('core_z')!=u['grid']['core_source_z']):
                continue
            if q['domain']==P.MASK and (passport.get('archive') or {}).get('numeric_id')!=source['projects'][u['animal']]['numeric_id']:
                continue
            profile = None
            if f.get('scale_profile'):
                if f['scale_profile'] not in profiles:
                    doc=registry.load(root,state[registry.SLOT][f['scale_profile']])
                    profiles[f['scale_profile']]=dict(id=doc['id'],scopes=doc.get('scopes') or doc.get('plan',{}).get('scopes'),
                                                      fit=doc.get('fit'),state=doc.get('state'),
                                                      limits_adu={k:doc['plan'][k] for k in
                                                          ('maximum_abs_bias_adu','maximum_p95_residual_adu')
                                                          if k in (doc.get('plan') or {})})
                profile=f['scale_profile']
            found.append(dict(report=report['id'],target=q['target'],question=q['id'],domain=q['domain'],
                estimand=q['estimand'], project=f['project_id'],scene=f['scene_id'],source=f['source_sha256'],
                native_address=f['native_address'],mode=f['mode'],evidence=f['scale_evidence'],profile=profile,
                session=f['session'],stain_batch=f['stain_batch'],value=f['value'],reason=f['reason'],
                scale_root=f.get('scale_root'),units=report['unit']))
    return found,profiles


def implementation():
    from sys import version_info
    import numpy
    modules=('article_qc_math','article_qc_sources','article_photometry','article_domain_field','article_domain_geometry',
             'article_qc_cohort','article_qc_native','article_qc_views','experiment_raw_metadata',
             'article_domain_sources','analysis_field_inputs','analysis_domains')
    sources={name:file_hash(Path(__file__).with_name(name+'.py')) for name in modules}
    return dict(numpy=numpy.__version__,python=list(version_info[:3]),sources=identity(sources))


def registered(root, ref, expected, incoming, *, boundary=lambda:None, progress=lambda *_:None):
    root = Path(root)
    require(not (root/'PORTABLE.json').exists(),'EXPERIMENT_READ_ONLY_REPLICA')
    base,state = E.inspection_context(root)
    require(tuple(expected)==E.revisions(base,state),'ARTICLE_REVISION')
    geometry = D.open_result(root,ref,comparison=state)
    reader = D.Reader(root,geometry)
    src = intake.open_result(root,state['article_supplements'][geometry['supplement']],comparison=state,boundary=boundary)
    groups = S.cohorts(root,src,reader.index)
    active=state.get(HEADS,{}).get(geometry['id'])
    cohort_files={}
    if active:
        prior=open_result(root,state[SLOT][active],comparison=state)
        for a,group in prior['cohorts'].items():
            if group['cohort_id']!=groups[a]['cohort_id']:
                require(group['snapshot']==groups[a]['snapshot'] and group['all']==groups[a]['all'],
                        'ARTICLE_COHORT_BINDING')
                name='cohorts/'+group['cohort_id']+'.json'
                require(name in prior['files'],'ARTICLE_COHORT_BINDING')
                groups[a]=group
                cohort_files[name]=prior['files'][name]
    directory = Path(incoming)
    modes,window_hashes = S.acquisition(directory,src,reader.index)
    excluded = S.check_sources(directory,src,reader.index)
    direct,margin_receipt = S.margins(directory,src)
    ledger = document(member(root,src['files'][src['ledger']]['file']))
    units = {(u['animal'],u['scene'],u['target']):u for u in ledger}
    require(len(units)==len(ledger),'ARTICLE_REFERENCE')
    require(set(direct)<=units.keys(),'ARTICLE_MARGIN_BINDING')
    native,native_pins = article_qc_native.archive_rows(root,directory,src,state,units,boundary)
    calibrations,profiles = calibration_reports(root,state,src,units,groups)
    legacy = S.legacy_common(root,src,boundary)
    from .article_intake_artifacts import arrays
    by_sha = {v['sha256']:(k,v) for k,v in src['files'].items()}
    registrations = native_registrations(root,src['files'],boundary)
    pins = {(u['animal'],u['scene']):u['table_field_sha256'] for u in ledger}
    require(all(u['table_field_sha256']==pins[u['animal'],u['scene']] for u in ledger),'ARTICLE_REFERENCE')
    opts = dict(geometry=geometry['id'],formula=FORMULA,rank=RANK,operator=implementation(),
                fields=identity(sorted((a,s,sha) for (a,s),sha in pins.items())),modes=identity(window_hashes),
                intake=src['check']['intake'] if excluded is not None else None,
                margin=margin_receipt,object_shards=identity(native_pins),calibrations=sorted({r['report'] for r in calibrations}),
                cohorts={a:g['cohort_id'] for a,g in groups.items()})
    for previous in state.get(SLOT,{}).values():
        if previous['recipe']==identity(opts):
            existing=open_result(root,previous,comparison=state)
            if previous['id']==active:
                return previous,existing
            return publish(root,existing,ref,expected)

    # The split is frozen using addresses only. All scenes of any withheld CZI stay out of FIT.
    sources = defaultdict(set)
    unknown_modes = set()
    for entry in reader.index:
        for t in TARGETS:
            a,s = entry['animal'],entry['scene']
            mode = modes.get((a,s,t),{}).get('fingerprint')
            if mode:
                sources[a,t,mode].add(entry['source'])
            else:
                unknown_modes.add((a,t))
    split = {k:split_sources(v,excluded) if excluded is not None and k[:2] not in unknown_modes else [] for k,v in sources.items()}
    samples, keys = defaultdict(list),defaultdict(list)
    counters = defaultdict(Counter)
    index = []
    tmp_root = intake.staging(root)
    tmp_root.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=tmp_root,prefix='.qc-photometry-') as tmp:
        book = Path(tmp)/'photometry.zip'
        with ZipFile(book,'w',allowZip64=True) as out:
            for i,entry in enumerate(reader.index):
                boundary()
                a,s = entry['animal'],entry['scene']
                geo = reader.field(a,s)
                digest = pins[a,s]
                require(digest and geo.get('source_field') in (None,digest),'ARTICLE_PHOTOMETRY_BINDING')
                path = member(directory,f'biology/{a}/{s}.json.gz')
                if not path.is_file() and digest in by_sha:
                    path = member(root,by_sha[digest][1]['file'])
                require(path.is_file(),'ARTICLE_FIELD_RECORD_MISSING',field=a+'/'+s)
                record = S.field_document(path,digest)
                def array(t,role):
                    u = units[a,s,t]
                    sha = u['available'].get(role)
                    if not sha:
                        return None
                    name,r = by_sha[sha]
                    return arrays(member(root,r['file']),name,role,u)
                @lru_cache(maxsize=1)
                def donor_load(target,donor):
                    import numpy as np
                    labels = array(donor,'3D')
                    if labels is None:
                        return None
                    joint = np.ones(labels.shape,bool)
                    for t in (target,donor):
                        support = array(t,'SUPPORT')
                        if support is not None:
                            joint &= support.astype(bool,copy=False)
                        else:
                            unit = units[a,s,t]
                            upstream = not unit.get('support') and unit['authority']=='UPSTREAM_RECTANGULAR_ACQUIRED'
                            if not upstream and not verified_rectangle(unit,registrations.get(unit['unit'])):
                                return None
                    return labels,joint
                for t,c in record['channels'].items():
                    u = units[a,s,t]
                    require(c['weights']==u['model'] and c['labels']==u['label']['sha256'] and c['mode']==u['mode'],
                            'ARTICLE_PHOTOMETRY_BINDING')
                f = S.normalize(record,geo,modes,direct,loader=donor_load,legacy=legacy,native=native)
                field_name = f'fields/{i:06d}.json'
                D.write_entry(out,field_name,f)
                index.append(dict(animal=a,scene=s,source=entry['source'],file=field_name,evidence=digest,
                                  name=f['name'],selectors=f['selectors']))
                for t,ch in f['channels'].items():
                    mode = (ch['acquisition'] or {}).get('fingerprint')
                    k = a,t,mode
                    counter = counters[a,t]
                    for o in ch['objects']:
                        counter['objects'] += 1
                        bg = o['background']
                        if o.get('native_object_shard'):
                            counter['native_objects'] += 1
                        if finite(bg.get('inner_um')) and finite(bg.get('outer_um')):
                            counter['documented_rings'] += 1
                        observed = bg.get('state')=='OBSERVED' and finite(bg.get('median'))
                        counter['observed_background' if observed else 'missing_background'] += 1
                        if not observed:
                            counter['reason/'+str(bg.get('reason') or bg.get('state') or 'UNKNOWN')] += 1
                        if observed and o['original_background'] not in (None,'OBSERVED'):
                            counter['restored_background'] += 1
                        if entry['source'] in split.get(k,()) and eligible(o):
                            samples[k].append((s,o['q_net']))
                            keys[k].append(o['key'])
                progress(i+1,len(reader.index),a+' / '+entry['scene'][:10])
            refs = []
            for (a,t,m),fit in sorted(split.items()):
                k = a,t,m
                refs.append(dict(animal=a,target=t,mode=m,fit=fit,eligible_sources=sorted(sources[k]-set(excluded or [])),
                                 object_keys_sha256=identity(sorted(keys[k])),incomplete_modes=(a,t) in unknown_modes,**rank_reference(samples[k])))
            D.write_entry(out,'references.json',refs)
            D.write_entry(out,'index.json',index)
        store = Store(root,boundary)
        store.add(book.parent,book.name)
        data = sealed(dict(schema=SCHEMA,experiment_id=src['experiment_id'],geometry=geometry['id'],supplement=src['id'],
                           recipe=opts,files={**store.files,**cohort_files},fields=len(index),cohorts=groups,excluded_check_czi=excluded,
                           counts={a:{t:dict(counters[a,t]) for t in TARGETS} for a in groups},native_object_shards=native_pins,
                           calibrations=calibrations,calibration_profiles=profiles,scientific_qualification=False))
        boundary()
        return publish(root,data,ref,expected)


def publish(root,data,geometry_ref,expected,*,parent=None):
    def attach(current,draft):
        require(draft['article_domain_results'].get(data['geometry'])==geometry_ref and
                current['experiment_id']==data['experiment_id'],'ARTICLE_REFERENCE')
        if parent:
            require(draft.get(HEADS,{}).get(data['geometry'])==parent,'ARTICLE_REVISION')
        new=E.store(root,FOLDER,data)
        new.update(geometry=data['geometry'],recipe=identity(data['recipe']))
        draft.setdefault(SLOT,{})[data['id']]=new
        draft.setdefault(HEADS,{})[data['geometry']]=data['id']
    updated=E.update(root,expected,attach)
    return updated[SLOT][data['id']],data


def revised_cohort(root,ref,expected,animal,cohort_path):
    from .article_qc_cohort import replace_cohort
    require(not (Path(root)/'PORTABLE.json').exists(),'EXPERIMENT_READ_ONLY_REPLICA')
    base,state=E.inspection_context(root)
    require(tuple(expected)==E.revisions(base,state),'ARTICLE_REVISION')
    previous=open_result(root,ref,comparison=state)
    require(state.get(HEADS,{}).get(previous['geometry'])==ref['id'],'ARTICLE_REVISION')
    cohort=document(cohort_path)
    groups=replace_cohort(previous['cohorts'],animal,cohort)
    if groups is previous['cohorts']:
        return ref,previous
    opts=dict(previous['recipe'],cohorts={a:g['cohort_id'] for a,g in groups.items()})
    store=Store(root)
    name='cohorts/'+cohort['id']+'.json'
    store.data(name,cohort)
    value=sealed(dict(previous,cohorts=groups,recipe=opts,supersedes=ref['id'],files={**previous['files'],**store.files}))
    return publish(root,value,state['article_domain_results'][previous['geometry']],expected,parent=ref['id'])


def open_result(root,ref,*,comparison=None,verify_files=True):
    if comparison is None:
        _,comparison = E.inspection_context(root)
    require(ref['file']==FOLDER+'/'+ref['id']+'.json','ARTICLE_REFERENCE')
    value = E.load(root,ref,SCHEMA)
    require(comparison.get(SLOT,{}).get(value['id'])==ref and value['experiment_id']==comparison['experiment_id']
            and value['geometry']==ref['geometry'] and value['geometry'] in comparison['article_domain_results']
            and comparison['article_domain_results'][value['geometry']]['supplement']==value['supplement']
            and identity(value['recipe'])==ref['recipe'],'ARTICLE_REFERENCE')
    require(value['fields']==sum(len(group['all']) for group in value['cohorts'].values())
            and 'photometry.zip' in value['files'],'ARTICLE_REFERENCE')
    if value.get('supersedes'):
        previous=comparison.get(SLOT,{}).get(value['supersedes'],{})
        require(previous.get('geometry')==value['geometry'],'ARTICLE_REFERENCE')
    if verify_files:
        for item in value['files'].values():
            p = member(root,item['file'])
            require(item['file']=='objects/'+item['sha256'] and p.is_file() and
                    p.stat().st_size==item['bytes'] and file_hash(p)==item['sha256'],'EXPERIMENT_EXPORT_BYTES')
    return value


class Reader:
    def __init__(self,root,value):
        self.result = value
        self.path = member(root,value['files']['photometry.zip']['file'])
        with ZipFile(self.path) as book:
            self.index = loads(book.read('index.json'))
            self.references = {(r['animal'],r['target'],r['mode']):r for r in loads(book.read('references.json'))}
        self.entries = {(r['animal'],r['scene']):r for r in self.index}
        require(len(self.entries)==len(self.index)==value['fields'],'ARTICLE_QC_IDS')
        require({(a,s) for a,g in value['cohorts'].items() for s in g['all']}==set(self.entries),
                'ARTICLE_COHORT_BINDING')
        self.project = lru_cache(maxsize=1)(self._project)

    def _project(self,animal):
        with ZipFile(self.path) as book:
            result = []
            for e in self.index:
                if e['animal']==animal:
                    f = loads(book.read(e['file']))
                    require((f['animal'],f['scene'],f['source'])==(animal,e['scene'],e['source']),'ARTICLE_REFERENCE')
                    result.append(f)
            return result

    def fields(self,animal,cohort):
        sels = self.result['cohorts'][animal]['selected' if cohort=='QC' else 'all']
        if sels is None:
            return []
        sel = set(sels)
        return [f for f in self.project(animal) if f['scene'] in sel]
