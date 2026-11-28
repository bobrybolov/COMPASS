"""Read sealed Dataset results and retain their scalar support for experiment comparisons."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unicodedata
from zipfile import ZipFile

from . import analysis_dataset as D, analysis_scenarios as S, experiment_comparison as E
from .analysis_contracts import (TARGETS, commit, file_binding, file_hash, identity, inside, iter_rows, read,
                                 require, sealed, verify_commit, verify_sealed, write_rows)
from .analysis_scenario_metrics import SCALABLE, _raw_fields
from .xy_volume_acceptance import durable_json, sync

SCHEMA = 'compass.experiment-analysis-binding/1'
ALIAS = 'compass.experiment-project-alias/1'
AXES = 'compass.comparison-czi-axes/1'
SUPPORT_FIELDS = ('scene_id', 'unit_key', 'target', 'domain', 'domain_id', 'variant', 'family',
                  'depth', 'state', 'reason', 'raw_reason', 'support_key', 'included', 'scenario_id',
                  'filter', 'scale', 'native_support_id', 'eligible_IDs', 'raw_IDs', 'net_IDs', *SCALABLE)
MODEL_FIELDS = ('model_sha256', 'route', 'mode', 'method', 'profile_sha256',
                'inference_profile_sha256', 'model_input_contract_sha256')


def folder(path):
    p = Path(path).expanduser().resolve(strict=True)
    return p.parent if p.is_file() else p


def pointer(path):
    b = file_binding(path)
    return dict(sha256=b['sha256'], bytes=b['bytes'])


def numeric_candidate(path):
    """Resolve a producer's latest pointer or a selected immutable result."""
    here = folder(path)
    latest = here/'latest-dataset.json'
    if latest.is_file() and (Path(path).is_dir() or Path(path).name==latest.name):
        index = read(latest)
        manifest = inside(here,index['path'])
        require(manifest.name=='publication.json' and manifest.parent.name=='publication'
                and manifest.parent.parent.name==index['snapshot_id']
                and verify_sealed(read(manifest))['id']==index['publication_id'],
                'WAIT_VALID_SNAPSHOT', 'Указатель Dataset относится к другой редакции.')
        return manifest.parent.parent,manifest.parent
    return here,None


@contextmanager
def source_paths(dataset, scenarios=None, publication=None):
    """Publication ZIPs are interchangeable with their original numeric directories."""
    dataset=Path(dataset).expanduser()
    ext=dataset.suffix.lower() if dataset.is_file() else ''
    presentation=dataset if ext in ('.pdf','.html') else None
    if presentation and not (dataset.parent/'publication.json').is_file():
        require(ext=='.pdf' and not publication, 'WAIT_VALID_SNAPSHOT', 'Нужен проверяемый численный снимок.')
        from .analysis_dataset_report import _verify_attachment
        with TemporaryDirectory(prefix='compass-pdf-attachment-') as temp:
            zipped=Path(temp)/'numeric.zip'
            with zipped.open('xb') as stream:
                _verify_attachment(dataset,None,lambda:None,output=stream)
            with source_paths(zipped,scenarios) as inputs:
                yield inputs
        return
    here, discovered = numeric_candidate(dataset)
    pub = folder(publication) if publication else discovered
    manifest = None
    if ext!='.zip' and (here/'publication.json').is_file() and not (here/'snapshot.json').is_file():
        pub = here
    elif ext!='.zip' and not pub and (here/'publication/publication.json').is_file():
        pub = here/'publication'
    if pub:
        from .analysis_scenario_report import SCHEMA as SCENARIO_PUBLICATION, read_publication
        from .analysis_dataset_report import read_publication as read_dataset_publication
        pub = pub/'publication' if (pub/'publication/publication.json').is_file() else pub
        manifest = (read_publication(pub) if read(pub/'publication.json')['schema'] == SCENARIO_PUBLICATION
                    else read_dataset_publication(pub))
        files=read(pub/'commit.json')['files']
        require({manifest['HTML'],manifest['PDF'],'publication.json'}<=set(files),
                'COMPARISON_PUBLICATION_PARENT','Публикация не содержит заявленные отчёты.')
    if presentation:
        require(manifest and presentation.resolve()==inside(pub,manifest['PDF' if ext=='.pdf' else 'HTML']),
                'COMPARISON_PUBLICATION_PARENT','Файл не принадлежит выбранной публикации.')
    attachment=manifest.get('attachment') if manifest else None
    bundle=inside(pub,attachment['file']) if attachment else None
    if bundle:
        require(files.get(attachment['file'])==attachment['sha256']==pointer(bundle)['sha256'],
                'COMPARISON_PUBLICATION_PARENT','Изменилось численное вложение.')
    if ext=='.zip':
        bundle = dataset.resolve()
    native = (here/'snapshot.json').is_file() or (here/'snapshot/snapshot.json').is_file()
    if native and ext!='.zip':
        yield here, folder(scenarios) if scenarios else None, (pub, manifest)
        return
    require(bundle and bundle.is_file(), 'WAIT_VALID_SNAPSHOT', 'Нет проверяемого численного снимка.')
    with TemporaryDirectory(prefix='compass-numeric-import-') as temp, ZipFile(bundle) as archive:
        root = Path(temp)
        files = archive.infolist()
        require(0<len(files)<=50000, 'COMPARISON_ZIP_BUDGET', 'Слишком много членов численного ZIP.')
        names = set()
        needed = []
        flat = 'snapshot.json' in archive.namelist()
        for item in files:
            rel = Path(item.filename)
            key = unicodedata.normalize('NFC', item.filename).casefold()
            require(not rel.is_absolute() and rel.parts and '..' not in rel.parts
                    and all(part not in ('','.','..') for part in item.filename.split('/'))
                    and '\\' not in item.filename and ':' not in item.filename
                    and not item.is_dir() and (item.external_attr >> 16) & 0o170000 != 0o120000
                    and key not in names, 'COMPARISON_ZIP_PATH', 'Небезопасный член численного архива.')
            names.add(key)
            if (flat and (rel.parts[0] in ('snapshot.json','commit.json','lookup.json','review-queue.json','tables','models'))
                    or not flat and rel.parts[0] in ('parent','scenarios','snapshot')):
                needed.append(item)
        size = sum(i.file_size for i in needed)
        require(0 < len(needed) <= 50000 and size <= min(6*1024**3, shutil.disk_usage(root).free),
                'COMPARISON_ZIP_BUDGET', 'Численное вложение превышает бюджет импорта.', bytes=size)
        for item in needed:
            target = root/item.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as inp, target.open('xb') as out:
                shutil.copyfileobj(inp, out)
            require(target.stat().st_size == item.file_size, 'COMPARISON_ZIP_CHANGED', 'Изменён член ZIP.')
        d = root if flat else root/'parent' if (root/'parent/snapshot.json').is_file() else root/'snapshot'
        yield d, (folder(scenarios) if scenarios else
                  root/'scenarios' if (root/'scenarios/scenarios.json').is_file() else None), (pub, manifest)


def _closed_tables(path, manifest_name, tables, kind, binding, manifest_sha):
    doc=verify_sealed(read(path/'commit.json'),'compass.analysis-commit/1')
    files=doc['files']
    require(doc['kind']==kind and doc['binding']==binding and files.get(manifest_name)==manifest_sha
            and all(files.get('tables/'+part['file'])==part['sha256']
                    for table in tables.values() for part in table['shards']),
            'COMPARISON_DATASET','Численный манифест и адреса таблиц не совпадают с commit.')


def verified(dataset, scenarios, publication, *, verify_files=True):
    """Bind exact manifests. Lazy consumers verify each committed shard when reading it."""
    path, snap = D.read_snapshot(dataset, verify=verify_files)
    require(type(snap['biological_n']) is int and snap['biological_n']==1 and snap['environment'] in ('REAL','SYNTHETIC'),
            'COMPARISON_DATASET', 'Нужен численный Dataset одного образца.')
    sources = dict(dataset=dict(id=snap['id'], snapshot_id=snap['snapshot_id'], locator=str(dataset),
                                manifest=pointer(path/'snapshot.json'), commit=pointer(path/'commit.json')))
    _closed_tables(path,'snapshot.json',snap['tables'],'DATASET_NUMERIC',dict(snapshot_id=snap['snapshot_id']),
                   sources['dataset']['manifest']['sha256'])
    sc_path = sc = None
    if scenarios:
        sc_path, sc = S.read_scenarios(scenarios, verify=verify_files)
        require(sc['parent'] == S._ref(path, snap) and sc['confirmed_cohort_id']==snap['cohort_id']
                and sc['environment']==snap['environment'] and sc['biological_n']==1,
                'COMPARISON_SCENARIO_PARENT', 'Сценарии относятся к другой сводке или составу QC.')
        sources['scenarios'] = dict(id=sc['id'], locator=str(scenarios),
                                    manifest=pointer(sc_path/'scenarios.json'), commit=pointer(sc_path/'commit.json'))
        _closed_tables(sc_path,'scenarios.json',sc['tables'],'SCENARIOS_NUMERIC',dict(run_id=sc['run_id'],parent=sc['parent']),
                       sources['scenarios']['manifest']['sha256'])
    pub, manifest = publication
    if manifest:
        if manifest.get('run_id'):
            good = (sc is not None and manifest['parent']==sc['parent'] and manifest['numeric_id']==sc['id']
                    and manifest['numeric_commit']==sources['scenarios']['commit']['sha256'])
        else:
            good = manifest['numeric_id']==snap['id'] and manifest['numeric_commit']==sources['dataset']['commit']['sha256']
        require(good, 'COMPARISON_PUBLICATION_PARENT', 'Публикация относится к другим числам.')
        sources['publication'] = dict(id=manifest['id'], locator=str(pub),
                                      manifest=pointer(pub/'publication.json'), commit=pointer(pub/'commit.json'))
    return path, snap, sc_path, sc, sources


def numeric_refs(sources):
    return {k:{a:b for a,b in v.items() if a!='locator'} for k,v in sources.items()}


def inspect(dataset, scenarios=None, publication=None):
    with source_paths(dataset,scenarios,publication) as inputs:
        _,snap,_,sc,sources=verified(*inputs)
        return dict(project_id=snap['project_id'],environment=snap['environment'],
                    generation=snap['generation_id'],cohort_id=snap['cohort_id'],
                    qc=bool(snap['owner_acceptance']),scenes=snap['summary']['scenes'],
                    units=snap['summary']['units'],scenarios=sc['tables']['SCENARIO_RECIPES']['rows'] if sc else 0,
                    sources=numeric_refs(sources))


def support(row, ranges):
    value = {k:row.get(k) for k in SUPPORT_FIELDS}
    if not row.get('scenario_id'):
        value.update({k:v for k,v in _raw_fields(row).items() if k in SCALABLE})
    value['raw_range_ADU'] = ranges.get(row.get('parent_support_key',row['support_key']))
    for key in ('eligible_IDs','raw_IDs','net_IDs'):
        value[key] = value[key] or 0
    value['row_sha256'] = identity(row)
    return value


def native_address(record):
    native = record.get('native') or {}
    scene = native.get('scene') or {}
    return dict(scene_id=record['scene_id'],target=record['target'],source_sha256=record.get('source_file_id'),
                raw_sha256=(native.get('file') or {}).get('sha256'),
                **{k:scene.get(k) for k in ('selectors','channel_map','source_z','shape_yx','spacing_xyz_um')})


def alias_proof(project, old_snapshot, snap, provenance, axes, *, author, reason):
    require(old_snapshot['project_id']==project['project_id'] and snap['project_id']!=project['project_id'],
            'COMPARISON_ALIAS_PROJECT', 'Нужны два адреса одного наблюдения.')
    require(axes.get('schema')==AXES and isinstance(axes.get('files'), dict), 'COMPARISON_ALIAS_AXES',
            'Нужна квитанция сверки SHA и диапазонов CZI.')
    old = {row['id']:row['value'] for row in old_snapshot['records'] if row['kind']=='scene'}
    seen = set()
    rows = []
    for record in provenance:
        scene_id, target = record['scene_id'], record['target']
        native = record.get('native') or {}
        native_scene, raw = native.get('scene') or {}, native.get('file') or {}
        scene = old.get(scene_id)
        require(scene and target in TARGETS and (scene_id,target) not in seen
                and record['project_id']==snap['project_id'] and raw.get('sha256')==scene['source_sha256']
                and record.get('source_file_id')==scene['source_sha256']
                and all(scene[k]==native_scene.get(k) for k in ('channel_map','source_z','shape_yx','spacing_xyz_um')),
                'COMPARISON_ALIAS_CONFLICT', 'Разные исходные сцены, каналы или геометрия.', scene_id=scene_id)
        sha = scene['source_sha256']
        proof = axes['files'].get(sha)
        require(proof and proof['source_sha256']==sha and proof['bytes']==raw['bytes'] and proof['dimensions'],
                'COMPARISON_ALIAS_AXES', 'Для SHA CZI отсутствует проверенный диапазон осей.', scene_id=scene_id)
        a,b = scene['selectors'],native_scene['selectors']
        s = b.get('S',0)
        dims = [d for d in proof['dimensions'] if d.get('S',[0,1])[0] <= s < d.get('S',[0,1])[1]]
        require(dims and all(a[k]==b[k] for k in a.keys()&b.keys()) and all(
                    all(d.get(k,[0,1])[0]<=v<d.get(k,[0,1])[1] for k,v in b.items()) for d in dims),
                'COMPARISON_ALIAS_SELECTORS',
                'Конфликт native selectors.', scene_id=scene_id)
        for axis in a.keys()^b.keys():
            v = a.get(axis,b.get(axis))
            require(axis in ('H','T') and v==0 and all(d.get(axis,[0,1])==[0,1] for d in dims),
                    'COMPARISON_ALIAS_SELECTORS', 'Опущенная ось не подтверждена CZI.', scene_id=scene_id, axis=axis)
        seen.add((scene_id,target))
        rows.append(native_address(record))
    expected={(s,t) for s,row in old.items() for t in row['channel_map']}
    require(seen==expected and rows, 'COMPARISON_ALIAS_ROSTER', 'Ожидается точное совпадение исходного состава.')
    return sealed(dict(schema=ALIAS, registered_project_id=project['project_id'], source_project_id=snap['project_id'],
                       biological_unit_id=project['biological_unit_id'], numeric_id=snap['id'],
                       manager_source_revision=old_snapshot['source_revision'], reader=axes.get('reader'),
                       reader_version=axes.get('version'), axes_sha256=identity(axes),
                       sources=axes['files'], addresses=sorted(rows,key=lambda r:(r['scene_id'],r['target'])),
                       author=E.text(author), reason=E.text(reason)))


def _model_summary(provenance):
    result = {}
    for t in TARGETS:
        rows = [r for r in provenance if r['target']==t]
        result[t] = {k:sorted({r.get(k) for r in rows},key=lambda x:x or '') for k in MODEL_FIELDS}
        result[t]['units'] = len(rows)
    return result


def _compact_metric(row):
    value = {k:v for k,v in row.items() if k not in ('source_ids','scene_ids','included_scenes')}
    value['row_sha256'] = identity(row)
    return value


def scenario_semantics(recipe):
    core = {k:v for k,v in recipe.items() if k not in ('parent','scenario_id','cohort_id','queue_id','source',
                                                        'scientific_qualification')}
    return identity(core)


def _write_binding(stage, project, member, provenance, paths, alias, analysis_offer=None):
    d, snap, sc_dir, sc, sources = paths
    def dataset(name):
        return D.rows(d,snap,name)
    def scenario(name):
        return S.rows(sc_dir,sc,name) if sc else iter(())
    support_source=list(dataset('SUPPORTS'))
    ranges={}
    for row in support_source:
        whole=(row.get('digital_statistics') or {}).get('WHOLE') or {}
        limits=[whole.get('minimum'),whole.get('maximum')]
        if all(map(E.finite,limits)):
            ranges[row['support_key']]=limits
    observed_ranges={(r['unit_key'],r['domain'],r['filter']):ranges[r['support_key']] for r in support_source
                     if r['depth']=='OBSERVED_CORE' and r['support_key'] in ranges}
    for row in support_source:
        key=tuple(row[k] for k in ('unit_key','domain','filter'))
        if key in observed_ranges:
            ranges.setdefault(row['support_key'],observed_ranges[key])
    roles = dict(
        SUPPORTS=(support(row,ranges) for row in support_source),
        PAIR_SUPPORTS=(dict(row,row_sha256=identity(row)) for row in dataset('PAIRED_SCENES')),
        METRICS=(_compact_metric(row) for row in dataset('METRICS')),
        PAIRS=(_compact_metric(row) for row in dataset('PAIRS')),
        SCENARIO_SUPPORTS=(support(row,ranges) for row in scenario('SCENARIO_SUPPORTS')),
        SCENARIO_SCENES=(_compact_metric(row) for row in scenario('SCENARIO_SCENES')),
        RISK_COVERAGE=(_compact_metric(row) for row in scenario('RISK_COVERAGE')),
        SCENARIO_METRICS=(_compact_metric(row) for row in scenario('SCENARIO_METRICS')),
        Z=(_compact_metric(row) for row in dataset('Z_REPRESENTATION_AGGREGATES')),
    )
    contributions={}
    if analysis_offer:
        # D06/D07 boundary: retain exact per-ID/per-scene contributions too.
        # Existing compact comparison tables above keep their original meaning.
        for namespace,source,reader in [('DATASET',snap,dataset),('SCENARIOS',sc,scenario)]:
            if source:
                contributions[namespace]={}
                for name in sorted(source['tables']):
                    E.identifier(name)
                    output='D06_'+namespace+'_'+name
                    roles[output]=reader(name)
                    contributions[namespace][name]=output
    tables = {name:write_rows(stage, name.lower(), rows) for name,rows in roles.items()}
    scenes = {row['scene_id']:dict(included=row['included'], decision=row['decision'],
              origin=row.get('decision_origin'), evidence_sha256=identity(row),families={}) for row in dataset('SCENES')}
    units={(r['scene_id'],r['target']) for r in provenance}
    require(len(scenes)==snap['summary']['scenes'] and len(provenance)==len(units)==snap['summary']['units']
            and all(r['project_id']==snap['project_id'] and r['scene_id'] in scenes and r['target'] in TARGETS
                    for r in provenance),
            'COMPARISON_DATASET_ROSTER', 'Не совпал знаменатель сводки.')
    for row in support_source:
        if row['family']:
            require((row['scene_id'],row['target']) in units, 'COMPARISON_DATASET_ROSTER', 'Опора чужой сцены.')
            families=scenes[row['scene_id']]['families'].setdefault(row['target'],set())
            families.add(row['family'])
    for scene in scenes.values():
        scene['families']={k:sorted(v) for k,v in scene['families'].items()}
    recipes={r['scenario_id']:dict(label=r['label'], recipe=r['recipe'], state=r['state'],
                                 reason=r.get('reason'), summary=r.get('summary')) for r in scenario('SCENARIO_RECIPES')}
    readiness = {name:list(dataset(name)) for name in ('EVIDENCE_READINESS','SPATIAL_READINESS','CLUSTER_MODELS')}
    refs = numeric_refs({k:v for k,v in sources.items() if k!='publication'})
    value = sealed(dict(schema=SCHEMA, project_id=project['project_id'], source_project_id=snap['project_id'],
                        observation_id=member['observation_id'], biological_unit_id=project['biological_unit_id'],
                        environment=snap['environment'], generation=snap['generation_id'],
                        cohort_id=snap['cohort_id'], owner_acceptance=snap['owner_acceptance'],
                        sources=refs, alias_id=alias['id'] if alias else None,
                        models=_model_summary(provenance), summary=snap['summary'], scenes=scenes,
                        recipes=recipes, tables=tables, readiness=readiness,
                        families={t:sorted({r['family'] for r in support_source if r['target']==t and r['family']})
                                  for t in TARGETS},
                        scenario_operator=sc['runtime'] if sc else None,
                        evidence_tables={k:v['rows'] for k,v in snap['tables'].items()}))
    if analysis_offer:
        value=sealed({**value,'analysis_offer_id':analysis_offer['id'],
                      'analysis_selection':analysis_offer['selection'],
                      'confirmed_QC':analysis_offer['confirmed_QC'],
                      'contribution_tables':contributions})
    durable_json(stage/'binding.json', value)
    paths = ['binding.json', *[p['file'] for table in tables.values() for p in table['shards']]]
    commit(stage, paths, binding=dict(id=value['id']), kind='EXPERIMENT_BINDING')
    for name in paths:
        sync(stage/name)
    sync(stage/'commit.json')
    sync(stage)
    return value


def bind(root, project_id, dataset, *, expected, scenarios=None, publication=None, axes_path=None,
         author=None, reason=None, original_project=None, reviewed_sources=None, analysis_offer=None):
    """Read and stage outside the writer. Reconcile and publish in one CAS update."""
    base = E.M.read(root)
    project_id=E.M.canonical(base,project_id)
    state = E.read_registry(root,base)
    require(E.revisions(base,state)==tuple(expected), 'COMPARISON_STALE', 'Обновите реестр перед приёмом.')
    member = E.members(base,state).get(project_id)
    require(member and not member['archived'], 'COMPARISON_PROJECT', 'Выберите активный проект.')
    project = base['projects'][project_id]
    store = E.root_path(root)/'bindings'
    require(not store.is_symlink(),'COMPARISON_PATH','Ссылка вместо хранилища сводок.')
    store.mkdir(parents=True,exist_ok=True)
    with source_paths(dataset,scenarios,publication) as inputs, TemporaryDirectory(prefix='.incoming-',dir=store) as temp:
        paths = verified(*inputs)
        d,snap,_,_,sources = paths
        if analysis_offer:
            folders=[p for p in (paths[0],paths[2]) if p]
            size=sum(p.stat().st_size for folder in folders for p in folder.rglob('*') if p.is_file())
            require(size<=6*1024**3 and shutil.disk_usage(store).free>size*2+64*1024**2,
                    'ANALYSIS_BINDING_DISK','Недостаточно диска для автономных численных вкладов.',bytes=size)
        require(reviewed_sources is None or reviewed_sources==numeric_refs(sources),
                'COMPARISON_STALE', 'Численные входы изменились после предпросмотра.')
        require(snap['environment']==member['environment'], 'COMPARISON_ENVIRONMENT', 'Различаются REAL и SYN.')
        if analysis_offer:
            from .project_analysis_handoff import SCHEMA as OFFER
            verify_sealed(analysis_offer,OFFER)
            registered=next((r for r in state.get('analysis_offers',{}).get(project_id,[]) if r['id']==analysis_offer['id']),None)
            require(registered and E.load(root,registered,OFFER)==analysis_offer,
                    'ANALYSIS_OFFER_CHANGED','Предложение не зарегистрировано в этой редакции эксперимента.')
            require(analysis_offer['project_id']==project_id and analysis_offer['source_project_id']==snap['project_id']
                    and analysis_offer['observation_id']==member['observation_id']
                    and analysis_offer['biological_unit_id']==member['biological_unit_id']
                    and analysis_offer['generation']==snap['generation_id']
                    and analysis_offer['cohort_id']==snap['cohort_id']
                    and analysis_offer['numeric']==numeric_refs({k:v for k,v in sources.items() if k!='publication'})
                    and analysis_offer['confirmed_QC']==snap.get('confirmed_QC'),
                    'ANALYSIS_OFFER_CHANGED','Предложение относится к другому численному снимку/QC/наблюдению.')
        provenance=list(D.rows(d,snap,'MODEL_PROVENANCE'))
        alias=None
        if snap['project_id']!=project_id:
            require(snap['project_id'] not in base['projects'], 'COMPARISON_ALIAS_PROJECT',
                    'UUID сводки уже зарегистрирован отдельным образцом.')
            current=state['aliases'].get(snap['project_id'])
            if current:
                alias=E.load(root,current,ALIAS)
                require(alias['registered_project_id']==project_id and alias['biological_unit_id']==member['biological_unit_id'],
                        'COMPARISON_ALIAS_PROJECT', 'Этот UUID связан с другим образцом.')
                addresses=list(map(native_address,provenance))
                require(sorted(addresses,key=lambda r:(r['scene_id'],r['target']))==alias['addresses'],
                        'COMPARISON_ALIAS_ROSTER','Состав сводки требует новой сверки UUID.')
            else:
                require(axes_path and author and reason, 'PROJECT_ID_RECONCILIATION_REQUIRED',
                        'Нужна проверка исходных осей CZI и основания связи двух UUID.')
                old,_=E.M.project_snapshot(original_project or project['directory'])
                alias=alias_proof(project,old,snap,provenance,read(axes_path),author=author,reason=reason)
        stage=Path(temp)/'ready'
        stage.mkdir()
        value=_write_binding(stage,project,member,provenance,paths,alias,analysis_offer)
        cluster_results=[]
        if state.get('common_cluster_active'):
            from . import experiment_clusters as clusters
            cluster_results=clusters.prepare_applications(root,state,project_id,value['id'],clusters.S.Dataset(d))
        # Store user-facing locators separately. Import through ZIP uses paths in temp.
        locators=dict(dataset=str(Path(dataset).resolve()), scenarios=str(Path(scenarios).resolve()) if scenarios else None,
                      publication=sources.get('publication',{}).get('locator'))
        def action(_, draft):
            if alias:
                draft['aliases'][alias['source_project_id']]=E.store(root,'aliases',alias)
            dest=store/value['id']
            require(not dest.is_symlink(), 'COMPARISON_PATH', 'Ссылка вместо сводки.')
            if dest.exists():
                verify_commit(dest, binding=dict(id=value['id']),kind='EXPERIMENT_BINDING')
            else:
                stage.replace(dest)
                sync(store)
            ref=dict(id=value['id'],sha256=file_hash(dest/'binding.json'),sources=locators,
                     source_project_id=value['source_project_id'],alias_id=value['alias_id'],
                     confirmed_qc=bool(value['owner_acceptance']),cohort_id=value['cohort_id'],families=value['families'],
                     recipes=[dict(id=k,semantic=scenario_semantics(v['recipe']),label=v['label'],
                                   **{a:v['recipe'][a] for a in ('domain','depth','count_rule','cohort')})
                              for k,v in value['recipes'].items()],
                     environment=value['environment'],scenes=len(value['scenes']),
                     numeric_id=snap['id'],generation=value['generation'],scenario_count=len(value['recipes']))
            if analysis_offer:
                ref.update(analysis_offer_id=analysis_offer['id'],analysis_selection=analysis_offer['selection'])
            history=draft['bindings'].setdefault(project_id,[])
            previous=next((v for v in history if v['id']==ref['id']),None)
            if previous is None:
                previous=ref
                history.append(ref)
            if cluster_results:
                clusters.publish_applications(root,draft,cluster_results)
            presentation=sources.get('publication')
            if presentation and all(p['id']!=presentation['id'] for p in previous.get('presentations',[])):
                previous.setdefault('presentations',[]).append(presentation)
        new=E.update(root,expected,action)
    return value,new


def open_binding(root, ref):
    marker=Path(root)/'PORTABLE.json'
    require(not marker.exists() or read(marker)['scope']=='analysis-portable','NOT_ANALYSIS_PORTABLE',
        'Это перенос только метаданных; точные таблицы не включены.')
    path=E.root_path(root)/'bindings'/E.identifier(ref['id'])
    require(not path.is_symlink() and file_hash(path/'binding.json')==ref['sha256'],
            'COMPARISON_BINDING_CHANGED', 'Сводка была изменена.')
    value=verify_sealed(read(path/'binding.json'),SCHEMA)
    verify_commit(path,binding=dict(id=value['id']),kind='EXPERIMENT_BINDING')
    require(value['id']==ref['id'],'COMPARISON_BINDING_CHANGED','Чужая привязка.')
    return path,value


def rows(path,binding,name):
    return iter_rows(path,binding['tables'][name])


def article_contribution(root, ref, name):
    """Read one registered result offline and verify exactly the bytes requested."""
    from .article_intake import open_result
    from .article_intake_io import member, check
    value = open_result(root, ref, files=False)
    entry = value['files'].get(name)
    check(entry and entry['file'] == 'objects/'+entry['sha256'], name)
    path = member(root, entry['file'])
    check(path.is_file() and path.stat().st_size == entry['bytes'] and file_hash(path) == entry['sha256'], name)
    return path
