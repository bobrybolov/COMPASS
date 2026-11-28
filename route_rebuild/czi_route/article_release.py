"""A closed four-animal numerical release and deterministic, offline report editions."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import article_domains as G, article_photometry as P, article_profile_views as F, article_technical as T
from . import article_release_measurements as M, article_release_projections as J
from .article_release_panels import FAMILIES, COLUMNS, Rows
from .article_release_sources import sources, project_history, copy_checked
from .article_intake_io import member
from .analysis_contracts import require, sealed, verify_sealed
from .core import canonical, file_hash, identity
from . import __version__

SCHEMA='compass.four-animal-numeric/1'
EDITION='compass.four-animal-publication/1'


def write_json(path, value):
    path.write_bytes(canonical(value)+b'\n')


def read_json(path):
    return json.loads(path.read_bytes())


def checkpoint(root, records):
    state,current=sources(root,records['F03']['supplement'],verify=False)
    require({k:v['id'] for k,v in current.items()}=={k:v['id'] for k,v in records.items()},
            'ARTICLE_RELEASE_STALE','The selected F03–F07 editions changed.')
    return state


def numerical_recipe():
    return {n:file_hash(Path(__file__).with_name(n+'.py')) for n in (
        'article_release','article_release_sources','article_release_measurements','article_release_projections',
        'article_release_panels','article_release_history','article_domain_math','article_qc_math',
        'article_profile_views')}

def find_numeric(destination,records):
    """Locate the matching snapshot. The publisher verifies its contents before use."""
    pins={k:v['id'] for k,v in records.items()}
    for path in sorted(Path(destination).iterdir()):
        if not path.is_dir() or path.is_symlink() or len(path.name)!=64 or not (path/'snapshot.json').is_file():
            continue
        if read_json(path/'snapshot.json').get('schema')!=SCHEMA:
            continue
        data=open_numeric(path,verify=False)
        if data['recipe']==numerical_recipe() and {k:v['id'] for k,v in data['sources'].items()}==pins and all(
                all(entry.get('file') for entry in entries) for entries in data['previous'].values()):
            return path
    return None


def numerical(root, dest, supplement, *, boundary=lambda:None, progress=lambda *_:None):
    dest=Path(dest)
    dest.mkdir(parents=True,exist_ok=True)
    stage_steps=10
    notify=lambda i,label:progress(i,stage_steps,label)
    notify(0,'F03–F07')
    state,r=sources(root,supplement)
    g,p,f,t,c=(r[k] for k in ('F03','F04','F05','F06','F07'))
    animals=sorted(g['projects'],key=lambda a:(f['weeks'].get(a) is None,f['weeks'].get(a),a))
    recipe=numerical_recipe()
    with TemporaryDirectory(dir=dest,prefix='.compass-numbers-') as tmp:
        stage=Path(tmp)/'numeric'
        stage.mkdir()
        out=Rows()
        geo,photo=G.Reader(root,g),P.Reader(root,p)
        notify(1,'F03')
        pools=M.field_panels(out,geo,photo,boundary)
        M.contrasts(out,pools,f['comparability'],animals)
        notify(2,'F04')
        modes=M.photometry_panels(out,photo,boundary)
        M.matched_modes(out,modes,animals)
        photo.project.cache_clear()
        notify(3,'F05')
        J.features(out,F.Reader(root,f),boundary)
        notify(4,'F06 / F07')
        J.technical(out,T.read_tables(root,t),T.read_tables(root,c),animals)
        (stage/'sources').mkdir()
        source_files={}
        for code,v in r.items():
            folder=stage/'sources'/code
            folder.mkdir()
            write_json(folder/'manifest.json',v)
            for name,info in v['files'].items():
                boundary()
                with member(root,info['file']).open('rb') as inp, member(folder,name).open('xb') as dst:
                    copy_checked(inp,dst,info['sha256'],boundary)
            source_files[code]=dict(id=v['id'],manifest='sources/'+code+'/manifest.json',
                                     files={k:info['sha256'] for k,info in v['files'].items()})
        # The F02 exact observation tables and field ledger underpin the F03--F05 projections.
        from . import article_intake as intake
        original=intake.open_result(root,state['article_supplements'][supplement],comparison=state,files=False)
        upstream=stage/'sources'/'F02'
        upstream.mkdir()
        write_json(upstream/'manifest.json',original)
        for name,info in original['files'].items():
            if not (name.startswith('article-tables/') or name==original['ledger']):
                continue
            destfile=member(upstream,name)
            destfile.parent.mkdir(parents=True,exist_ok=True)
            with member(root,info['file']).open('rb') as inp,destfile.open('xb') as dst:
                copy_checked(inp,dst,info['sha256'],boundary)
        from .article_release_history import cache_index, cached_history
        history_cache=cache_index(dest)
        previous={}
        for i,animal in enumerate(animals):
            notify(5+i,animal)
            project=g['projects'][animal]
            binding=next(b for b in state['bindings'][project['project_id']] if b['id']==project['id'])
            previous[animal]=(cached_history(history_cache,stage,project,binding,boundary) or
                              project_history(stage,binding,project,boundary))
            for item in previous[animal]:
                for reason in item.get('spatial',[]):
                    out.add('spatial','SPATIAL_READINESS',None,'status',animal=animal,address=item['id'],
                            series=reason,status=reason)
                numeric='tables' in item
                out.add('spatial','NUMERICAL_TABLES' if numeric else 'PANELS',len(item['tables']) if numeric else item.get('panels'),
                        'tables' if numeric else 'panels',animal=animal,address=item['id'],status=item['status'])
        notify(9,'CSV')
        (stage/'tables').mkdir()
        panels={}
        for family,(authority,ru,en,definition) in FAMILIES.items():
            rows=out.families[family]
            path=stage/'tables'/(family+'.csv')
            with path.open('w',encoding='utf-8',newline='') as stream:
                writer=csv.DictWriter(stream,COLUMNS,lineterminator='\n')
                writer.writeheader()
                writer.writerows(rows)
            panels[family]=dict(source=authority,path=path.relative_to(stage).as_posix(),rows=len(rows),
                                measured=sum(row['value'] is not None for row in rows),definition=definition,
                                title={'ru':ru,'en':en},row_key='row_id')
        # Each historical archive was hashed when created or verified while copying into this private directory.
        copied={entry['file']:entry['sha256'] for entries in previous.values()
                for entry in entries if 'file' in entry and 'sha256' in entry}
        files={}
        for path in sorted(stage.rglob('*')):
            if path.is_file():
                boundary()
                rel=path.relative_to(stage).as_posix()
                files[rel]=copied.get(rel) or file_hash(path,progress=lambda *_:boundary())
        document=sealed(dict(schema=SCHEMA,experiment=g['experiment_id'],projects=g['projects'],order=animals,
            weeks=f['weeks'],sources=source_files,cohorts=p['cohorts'],common=f['comparability'],previous=previous,
            classifier_common={t:{space:ref['common'] for space,ref in refs.items()} for t,refs in f['classifiers'].items()},
            supplement=supplement,panels=panels,files=files,recipe=recipe,version=__version__,
            biological_n_per_project=1,scientific_qualification=False))
        write_json(stage/'snapshot.json',document)
        boundary()
        checkpoint(root,r)
        final=dest/document['id']
        publish_directory(stage,final,lambda:open_numeric(final))
        notify(10,'READY')
        return final,document


def publish_directory(stage, final, existing):
    try:
        stage.rename(final)
    except OSError:
        if not final.is_dir():
            raise
        existing()


def open_numeric(folder, *, verify=True, boundary=lambda:None):
    folder=Path(folder)
    snapshot=verify_sealed(read_json(member(folder,'snapshot.json')),SCHEMA)
    require(set(snapshot['panels'])==set(FAMILIES) and set(snapshot['sources'])=={'F03','F04','F05','F06','F07'}
            and len(snapshot['order'])==4 and set(snapshot['order'])==set(snapshot['projects']),'ARTICLE_RELEASE_SCHEMA')
    for key,panel in snapshot['panels'].items():
        require(panel['path']=='tables/'+key+'.csv' and panel['path'] in snapshot['files'],'ARTICLE_RELEASE_SCHEMA')
    from . import article_intake as intake, article_profiles as profiles, article_cumulative as cumulative
    manifests = {}
    schemas = {'F03':G.SCHEMA, 'F04':P.SCHEMA, 'F05':profiles.SCHEMA, 'F06':T.SCHEMA, 'F07':cumulative.SCHEMA}
    for code,authority in snapshot['sources'].items():
        require(authority['manifest']=='sources/'+code+'/manifest.json','ARTICLE_RELEASE_SOURCE')
        doc=verify_sealed(read_json(member(folder,authority['manifest'])),schemas[code])
        manifests[code]=doc
        require(doc['id']==authority['id'] and doc['experiment_id']==snapshot['experiment']
                and snapshot['files'].get(authority['manifest']) is not None and
                {k:v['sha256'] for k,v in doc['files'].items()}==authority['files'] and
                all(snapshot['files'].get('sources/'+code+'/'+k)==v for k,v in authority['files'].items()),
                'ARTICLE_RELEASE_SOURCE')
    intake_path='sources/F02/manifest.json'
    parent=verify_sealed(read_json(member(folder,intake_path)),intake.SCHEMA)
    g,p,f,t,c=(manifests[k] for k in schemas)
    require(intake_path in snapshot['files'] and parent['experiment_id']==snapshot['experiment'] and
            parent['id']==snapshot['supplement']==g['supplement']==p['supplement']==f['supplement']==t['supplement'] and
            g['id']==p['geometry']==f['geometry']==t['geometry'] and p['id']==f['photometry'] and t['id']==c['technical']
            and g['projects']==snapshot['projects']==t['projects']==c['projects']
            and snapshot['common']==f['comparability'] and snapshot['cohorts']==p['cohorts']==f['cohorts'],
            'ARTICLE_RELEASE_LINEAGE')
    if 'classifier_common' in snapshot:
        require(snapshot['classifier_common']=={marker:{space:v['common'] for space,v in refs.items()}
                for marker,refs in f['classifiers'].items()},'ARTICLE_RELEASE_LINEAGE')
    if verify:
        verify_files(folder,snapshot['files'],boundary)
    return snapshot


def verify_files(folder, files, boundary):
    for name,sha in files.items():
        p=member(folder,name)
        boundary()
        require(p.is_file() and file_hash(p,progress=lambda *_:boundary())==sha,'ARTICLE_RELEASE_BYTES',name)


def edition(folder, options=None, *, boundary=lambda:None, progress=lambda *_:None):
    from . import article_release_render as R
    folder=Path(folder)
    snapshot=open_numeric(folder,boundary=boundary)
    options=R.settings(snapshot,options)
    renderer={n:file_hash(Path(__file__).with_name(n+'.py')) for n in
              ('article_release_render','article_release_print','article_release_atlas','article_release_graphics','article_release_panels','article_release')}
    key=identity(dict(snapshot=snapshot['id'],options=options,renderer=renderer))
    dest=folder.parent/('edition-'+key)
    if dest.exists():
        return dest,open_edition(dest,boundary=boundary)
    with TemporaryDirectory(dir=folder.parent,prefix='.compass-report-') as tmp:
        stage=Path(tmp)/'edition'
        stage.mkdir()
        reports=R.render_all(stage,folder,snapshot,options,boundary,progress)
        files={p.relative_to(stage).as_posix():file_hash(p,progress=lambda *_:boundary()) for p in sorted(stage.rglob('*')) if p.is_file()}
        doc=sealed(dict(schema=EDITION,snapshot=snapshot['id'],numerics='../'+snapshot['id']+'/snapshot.json',
                        options=options,renderer=renderer,reports=reports,files=files,key=key))
        write_json(stage/'publication.json',doc)
        boundary()
        publish_directory(stage,dest,lambda:open_edition(dest))
    return dest,doc


def open_edition(folder, *, verify=True, boundary=lambda:None):
    folder=Path(folder)
    doc=verify_sealed(read_json(member(folder,'publication.json')),EDITION)
    require(doc['numerics']=='../'+doc['snapshot']+'/snapshot.json' and len(doc['snapshot'])==64
            and all(c in '0123456789abcdef' for c in doc['snapshot']),'ARTICLE_RELEASE_SCHEMA')
    numeric=open_numeric(member(folder.parent,doc['snapshot']),verify=verify,boundary=boundary)
    require(numeric['id']==doc['snapshot'] and len(doc['reports'])==10 and
            {(r['scope'],r['language']) for r in doc['reports']}==
            {(a,lang) for a in [*numeric['order'],'EXPERIMENT'] for lang in ('ru','en')},'ARTICLE_RELEASE_SCHEMA')
    require(doc['key']==identity(dict(snapshot=numeric['id'],options=doc['options'],renderer=doc['renderer'])),
            'ARTICLE_RELEASE_SCHEMA')
    for r in doc['reports']:
        slug='experiment' if r['scope']=='EXPERIMENT' else numeric['projects'][r['scope']]['project_id']
        stem=slug+'/'+r['language']
        require(r['html']==stem+'.html' and r['pdf']==stem+'.pdf' and
                all(k in doc['files'] for k in (r['html'],r['pdf'],slug+'/tables.zip')) and
                set(r['panels'])==set(FAMILIES),'ARTICLE_RELEASE_SCHEMA')
    if verify:
        verify_files(folder,doc['files'],boundary)
    return doc
