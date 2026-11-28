"""Pin both branches of the four-animal experiment and retain older numerical products."""
import hashlib
import json
import shutil
from zipfile import ZipInfo, ZipFile, ZIP_DEFLATED

from . import article_domains as G, article_photometry as P, article_profiles as F
from . import article_technical as T, article_cumulative as C, experiment_comparison as E
from .article_intake_io import archive, member
from .analysis_contracts import require, verify_sealed
from .core import file_hash
from .experiment_read_process import local_hint


def sources(root, supplement, *, verify=True):
    _,state=E.inspection_context(root)
    def get(stage, parent, slot, heads, module):
        key=state.get(heads,{}).get(parent)
        require(key and key in state.get(slot,{}),'ARTICLE_RELEASE_WAIT',stage)
        return module.open_result(root,state[slot][key],comparison=state,verify_files=verify)
    g=get('F03',supplement,'article_domain_results','article_domain_heads',G)
    p=get('F04',g['id'],P.SLOT,'article_photometry_heads',P)
    f=get('F05',p['id'],F.SLOT,F.HEADS,F)
    t=get('F06',g['id'],T.SLOT,T.HEADS,T)
    c=get('F07',t['id'],C.SLOT,C.HEADS,C)
    require(f['geometry']==g['id']==t['geometry'] and f['photometry']==p['id'] and c['technical']==t['id']
            and c['projects']==t['projects']==g['projects'] and p['cohorts']==f['cohorts']
            and set(g['projects'])==set(p['cohorts']) and len(g['projects'])==4,'ARTICLE_RELEASE_LINEAGE')
    for animal,project in g['projects'].items():
        require(len(p['cohorts'][animal]['all'])==project['scenes'] and
                len(set(p['cohorts'][animal]['all']))==project['scenes'],'ARTICLE_RELEASE_ROSTER')
    return state,dict(F03=g,F04=p,F05=f,F06=t,F07=c)


def zip_entry(book, name):
    info=ZipInfo(name,(1980,1,1,0,0,0))
    info.external_attr=0o644<<16
    info.compress_type=ZIP_DEFLATED
    return book.open(info,'w',force_zip64=True)


def copy_checked(source, dest, expected, boundary):
    digest=hashlib.sha256()
    while chunk:=source.read(1024*1024):
        boundary()
        digest.update(chunk)
        dest.write(chunk)
    require(digest.hexdigest()==expected,'ARTICLE_RELEASE_BYTES',str(expected))


def spatial_readiness(book, snap):
    table=snap['tables'].get('SPATIAL_READINESS')
    if not table:
        return ['SPATIAL_READINESS_UNRECORDED']
    reasons=set()
    for part in table['shards']:
        for line in book.read('tables/'+part['file']).splitlines():
            row=json.loads(line)
            reasons.add(row.get('reason') or row.get('state') or 'SPATIAL_READINESS_UNRECORDED')
    return sorted(reasons)


def project_history(destination, binding, project, boundary):
    """Archive only files committed in the selected presentation, or its closed numerical ZIP."""
    reports=[]
    directory=destination/'previous'/project['project_id']
    directory.mkdir(parents=True,exist_ok=True)
    for ref in binding.get('presentations',[]):
        src=local_hint(ref['locator'])
        if not src.is_dir():
            reports.append(dict(id=ref['id'],status='REGISTERED_PUBLICATION_OFFLINE'))
            continue
        for key,name in (('manifest','publication.json'),('commit','commit.json')):
            path=member(src,name)
            require(path.stat().st_size==ref[key]['bytes'] and file_hash(path)==ref[key]['sha256'],'ARTICLE_RELEASE_LEGACY_BYTES')
        manifest=verify_sealed(json.loads((src/'publication.json').read_bytes()))
        parent=manifest.get('parent') or manifest
        require(manifest['id']==ref['id'] and parent['numeric_id']==project['numeric_id'],'ARTICLE_RELEASE_LEGACY_PARENT')
        # Previous readers keep their own schema and binding rules.
        if 'parent' in manifest:
            from .analysis_scenario_report import read_publication
        else:
            from .analysis_dataset_report import read_publication
        read_publication(src,verify=False)
        commit=verify_sealed(json.loads((src/'commit.json').read_bytes()))
        files=commit['files']
        require(files.get('publication.json')==ref['manifest']['sha256'] and
                all(manifest[key] in files for key in ('HTML','PDF')),'ARTICLE_RELEASE_LEGACY_BYTES')
        output=directory/(ref['id']+'.zip')
        with ZipFile(output,'w') as pack:
            for name,sha in sorted({**files,'commit.json':ref['commit']['sha256']}.items()):
                with member(src,name).open('rb') as inp, zip_entry(pack,name) as dest:
                    copy_checked(inp,dest,sha,boundary)
        reports.append(dict(id=ref['id'],file=output.relative_to(destination).as_posix(),status='PRESERVED',
                            sha256=file_hash(output,progress=lambda *_:boundary()),
                            panels=len(manifest.get('panels',[])) or (manifest.get('panel_manifest') or {}).get('rows'),
                            numeric_id=parent['numeric_id'],html=manifest['HTML'],pdf=manifest['PDF']))
    if any(r.get('file') for r in reports):
        return reports
    locator=(binding.get('sources') or {}).get('dataset')
    src=local_hint(locator) if locator else None
    if src and src.is_file() and src.suffix.lower()=='.zip':
        output=directory/(project['numeric_id']+'.zip')
        with src.open('rb') as inp, output.open('xb') as dest:
            shutil.copyfileobj(inp,dest,1024*1024)
        with archive(output) as book:
            snap=verify_sealed(json.loads(book.read('snapshot.json')))
            require((snap['id'],snap['project_id'],snap['generation_id'],snap['cohort_id'])==
                    (project['numeric_id'],project['source_project_id'],project['generation'],project['cohort_id']),
                    'ARTICLE_RELEASE_LEGACY_PARENT')
            com=verify_sealed(json.loads(book.read('commit.json')))
            require(set(book.namelist())==set(com['files'])|{'commit.json'} and
                    com['binding']==dict(snapshot_id=snap['snapshot_id']) and com['kind']=='DATASET_NUMERIC'
                    and com['files']['snapshot.json']==hashlib.sha256(book.read('snapshot.json')).hexdigest(),'ARTICLE_RELEASE_LEGACY_BYTES')
            require(all(com['files'].get('tables/'+part['file'])==part['sha256'] for table in snap['tables'].values()
                        for part in table['shards']),'ARTICLE_RELEASE_LEGACY_BYTES')
            for name,sha in com['files'].items():
                boundary()
                with book.open(name) as stream:
                    check=hashlib.file_digest(stream,'sha256').hexdigest()
                require(check==sha,'ARTICLE_RELEASE_LEGACY_BYTES',name)
            spatial=spatial_readiness(book,snap)
        reports.append(dict(id=snap['id'],file=output.relative_to(destination).as_posix(),status='PRESERVED_NUMERIC',
                            sha256=file_hash(output,progress=lambda *_:boundary()),spatial=spatial,
                            tables={k:v['rows'] for k,v in snap['tables'].items()}))
    if not reports:
        reports.append(dict(status='PRIOR_PUBLICATION_UNAVAILABLE',id=project['numeric_id']))
    return reports
