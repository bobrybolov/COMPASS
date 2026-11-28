"""Register a cumulative study as a versioned research result on an existing F06 publication."""
import gzip
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import article_cumulative_math as M, article_cumulative_sources as S, article_technical as F
from . import article_intake, experiment_comparison as E, learning_catalog
from .analysis_contracts import require, sealed, verify_sealed
from .article_check_sources import Evidence
from .article_intake_io import Store, check, document, loads, member
from .core import TARGETS, canonical, file_hash

SCHEMA='compass.article-cumulative-training/1'
FOLDER,SLOT,HEADS='article-cumulative','article_cumulative_results','article_cumulative_heads'


def register(root, technical_ref, expected, directory, *, boundary=lambda:None, progress=lambda n,total,s:None):
    root=Path(root)
    require(not (root/'PORTABLE.json').exists(),'EXPERIMENT_PORTABLE_READ_ONLY')
    base,state=E.inspection_context(root)
    require(tuple(expected)==E.revisions(base,state),'ARTICLE_REVISION')
    f=F.open_result(root,technical_ref,comparison=state)
    tables=F.read_tables(root,f)
    with ZipFile(member(root,f['files'][F.EVIDENCE]['file'])) as z:
        f_input=verify_sealed(loads(z.read('check/inputs.json')),'article.check-inputs/1')
    check(f_input['id']==f['inputs'],'F06 inputs')
    ev=Evidence(directory)
    boundary()
    intake,a,specs,complete,archived,pool,scans,ready=learning_catalog.cumulative_archive(ev,f_input['article_intake_id'],f['experiment_id'])
    by_exp={(r['model'],r['target']):r for r in tables['exposure']}
    points=[]
    for spec in specs:
        t,b=spec['target'],spec['branch']
        boundary()
        if b=='A':
            parent=S.archive_point(ev,a,spec,complete,scans,by_exp['A',t])
            releases=[parent]
        else:
            parent=next(p for p in points if p['branch']=='A' and p['target']==t)
            releases=S.subsequent(ev,spec,intake,a,parent,scans,by_exp)
        for p in releases:
            M.audit_dose(p,spec,parent,by_exp[p['model'],t])
            points.append(p)
        progress(len(points),len(TARGETS)*5,b+' · '+t)
    check(len({p['operator'] for p in points if p['branch']!='A'})==1,'incompatible research operators')
    fields,groups=M.paired(tables['cells'],tables['cases'],points)
    archive=M.compare_archive(archived,tables['cells'],tables['cases'],points)
    counts=dict(points=len(points),research_jobs=len({p['job'] for p in points if p['branch']!='A'}),
                new_updates=sum(s['updates'] for s in specs if s['branch']!='A'),animals=len(f['projects']),
                base_bytes_verified=S.verified_bytes(scans,'BASE/model.pt',S.MODEL_SHA256),
                dataset_bytes_verified=S.verified_bytes(scans,'dataset/dataset.json',ready['dataset_sha256']),
                source_train_verified=sum(r['bytes_verified'] for r in pool),source_train_expected=len(pool),
                fields=len(tables['cases']),observed_pairs=sum(r['state']=='OBSERVED' for r in fields),
                expected_pairs=len(fields),project_contrasts=len(groups),archive=dict(Counter(r['state'] for r in archive)),
                weight_evidence=dict(Counter(p['weight_state'] for p in points)))
    data=dict(points=points,paired_fields=fields,project_contrasts=groups,archive=archive,pool=pool,
              cases=tables['cases'],train_plan=specs,dataset_sha256=ready['dataset_sha256'])
    tmpdir=article_intake.staging(root)
    tmpdir.mkdir(exist_ok=True,parents=True)
    with TemporaryDirectory(dir=tmpdir) as tmp:
        path=Path(tmp)
        (path/F.TABLES).write_bytes(gzip.compress(canonical(data),mtime=0))
        F.archive_sources(ev,path/F.EVIDENCE,boundary)
        store=Store(root,boundary)
        for name in (F.TABLES,F.EVIDENCE):
            store.add(path,name)
    release=sealed(dict(schema=SCHEMA,experiment_id=f['experiment_id'],technical=f['id'],projects=f['projects'],
        intake=intake['id'],guard=f['guard'],reference=f['reference'],counts=counts,files=store.files,
        protocol={m:file_hash(Path(__file__).with_name(m+'.py')) for m in
            ('article_cumulative','article_cumulative_math','article_cumulative_sources','learning_cumulative','article_check_math')},
        research_only=True,CHECK_used_for_selection=False,scientific_qualification=False))
    boundary()
    if state.get(HEADS,{}).get(f['id'])==release['id']:
        require(E.revisions(*E.inspection_context(root))==tuple(expected),'ARTICLE_REVISION')
        return state[SLOT][release['id']],release
    def attach(manager,draft):
        require(manager['experiment_id']==release['experiment_id'] and draft[F.SLOT].get(f['id'])==technical_ref,'ARTICLE_REFERENCE')
        ref=E.store(root,FOLDER,release)
        ref['technical']=f['id']
        draft.setdefault(SLOT,{})[ref['id']]=ref
        draft.setdefault(HEADS,{})[f['id']]=ref['id']
    saved=E.update(root,expected,attach)
    return saved[SLOT][release['id']],release


def open_result(root,ref,*,comparison=None,verify_files=True):
    if comparison is None:
        _,comparison=E.inspection_context(root)
    require(ref and ref['file']==FOLDER+'/'+ref['id']+'.json' and comparison.get(SLOT,{}).get(ref['id'])==ref,'ARTICLE_REFERENCE')
    result=E.load(root,ref,SCHEMA)
    require(result['technical']==ref['technical'] and ref['technical'] in comparison[F.SLOT] and
            result['experiment_id']==comparison['experiment_id'] and result['research_only'] is True
            and result['CHECK_used_for_selection'] is False and result['scientific_qualification'] is False
            and set(result['files'])=={F.TABLES,F.EVIDENCE},'ARTICLE_REFERENCE')
    for row in result['files'].values():
        require(row['file']=='objects/'+row['sha256'],'ARTICLE_REFERENCE')
        if verify_files:
            p=member(root,row['file'])
            require(p.is_file() and p.stat().st_size==row['bytes'] and file_hash(p)==row['sha256'],'EXPERIMENT_EXPORT_BYTES')
    return result
