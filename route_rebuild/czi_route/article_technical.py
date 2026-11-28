"""Publish reproducible, read-only CHECK diagnostics on the accepted four-project field roster."""
import gzip
import hashlib
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import article_check_context as context, article_check_math as calc, article_check_sources as source
from . import article_domains as domains, article_intake as intake, experiment_comparison as E
from .analysis_contracts import require, sealed
from .article_intake_io import Store, check, document, member
from .core import TARGETS, canonical, file_hash

SCHEMA = 'compass.article-technical-panels/1'
FOLDER, SLOT, HEADS = 'article-technical','article_technical_results','article_technical_heads'
TABLES, EVIDENCE = 'tables.json.gz','evidence.zip'


def archive_sources(ev, destination, boundary):
    """Keep the verified original receipts and detect a change during publication."""
    with ZipFile(destination,'w') as archive:
        for name, sha in sorted(ev.files.items()):
            boundary()
            raw=member(ev.directory,name).read_bytes()
            check(hashlib.sha256(raw).hexdigest()==sha, 'source changed: '+name)
            entry=ZipInfo(name,(1980,1,1,0,0,0))
            entry.compress_type=ZIP_DEFLATED
            entry.external_attr=0o600<<16
            archive.writestr(entry,raw)


def register(root, geometry_ref, expected, directory, *, boundary=lambda:None, progress=lambda n,total,stage:None):
    root=Path(root)
    require(not (root/'PORTABLE.json').exists(),'EXPERIMENT_PORTABLE_READ_ONLY')
    base,state=E.inspection_context(root)
    require(tuple(expected)==E.revisions(base,state),'ARTICLE_REVISION')
    geometry=domains.open_result(root,geometry_ref,comparison=state)
    sup=intake.open_result(root,state['article_supplements'][geometry['supplement']],comparison=state,boundary=boundary)
    ledger={(u['animal'],u['scene'],u['target']):u for u in document(member(root,sup['files'][sup['ledger']]['file']))}
    guard=document(member(root,geometry['files']['guard.json']['file']))
    ev=source.Evidence(directory)
    inputs,plan,cases,trains,weights=source.intake(ev,ledger,sup,guard)
    animals=list(sup['projects'])
    total=len(plan['roster'])+6
    done=0
    def step(name):
        nonlocal done
        boundary()
        done+=1
        progress(done,total,name)
    cells,report=source.read_cells(ev,plan,cases,weights,ledger,lambda:step('CHECK'))
    comparisons=calc.comparisons(cells,cases,animals,TARGETS)
    step('RAW/W × BASE/LOCAL')
    windows=context.windows(ev,ledger,boundary)
    step('P(z)')
    histories=context.training(ev,animals,trains,weights)
    step('TRAIN')
    stitching=context.assembly(ev,cases,trains,weights,sup['projects'])
    step('G0/G1/U0')
    extents=context.extents(ev,cases,guard['id'])
    step('Z')
    data=dict(**comparisons, cells=cells,cases=cases,exposure=report['model_exposure'],limitations=report['limitations'],windows=windows,training=histories,stitching=stitching,extents=extents)
    complete=[r for r in cells if r['state']=='COMPLETE']
    counts=dict(planned=len(cells),completed=len(complete),cases=len(cases),animals=len(animals),
                predictions=len({r['prediction_id'] for r in complete}),
                paired_fields=sum(r['complete'] for r in comparisons['paired_fields']),
                paired_cells=4*sum(r['fields'] for r in comparisons['factorial']),
                transfer_cells=sum(r['fields'] for r in comparisons['transfer']),
                reused_between_panels=2*sum(r['fields'] for r in comparisons['factorial']),
                windows=dict(Counter(r['state'] for r in windows)), training_runs=len(histories['summaries']),
                stitch_choices=sum(c['state']=='TRAIN_FROZEN' for c in stitching['choices']),
                stitch_checks=len(stitching['checks']),transitions=len(stitching['transitions']),extents=len(extents))
    stage=intake.staging(root)
    stage.mkdir(exist_ok=True,parents=True)
    with TemporaryDirectory(dir=stage) as tmp:
        folder=Path(tmp)
        (folder/TABLES).write_bytes(gzip.compress(canonical(data),compresslevel=3,mtime=0))
        archive_sources(ev,folder/EVIDENCE,boundary)
        store=Store(root,boundary)
        for name in (TABLES,EVIDENCE):
            store.add(folder,name)
    v=sealed(dict(schema=SCHEMA,experiment_id=sup['experiment_id'],geometry=geometry['id'],supplement=sup['id'],
                  projects=sup['projects'],inputs=inputs['id'],plan=plan['id'],guard=guard['id'],counts=counts,
                  report_sha256=ev.files['check/report.json'], operator=plan['operator_sha256'],
                  input_operator=inputs['operator_sha256'],publication_operator=report['publication_operator_sha256'],
                  protocol=dict(arm_order=['RAW_BASE','W_BASE','RAW_LOCAL','W_LOCAL'],matching='COMPASS_OBJECT_MATCHING_V2',
                                thresholds=list(calc.THRESHOLDS),effects=list(calc.EFFECTS),factorial_stitch='G0',
                                endpoint='COMMON_THREE_CHANNEL_P10_ON_GT_NINE_ACQUIRED_PLANES',density_unit='1/mm3',
                                source_modules={m:file_hash(Path(__file__).with_name(m+'.py')) for m in
                                    ('article_technical','article_check_math','article_check_sources','article_check_context','windowing','xy_volume_selection')}),
                  evidence_files=len(ev.files),files=store.files,reference='ARCHIVAL_MODEL_ASSISTED_NOT_INDEPENDENT_V03',
                  CHECK_used_for_selection=False,scientific_qualification=False))
    step('SHA-256')
    if state.get(HEADS,{}).get(geometry['id'])==v['id']:
        b,s=E.inspection_context(root)
        require(tuple(expected)==E.revisions(b,s),'ARTICLE_REVISION')
        return s[SLOT][v['id']],v
    def attach(manager,draft):
        require(manager['experiment_id']==v['experiment_id'] and draft['article_domain_results'].get(geometry['id'])==geometry_ref,
                'ARTICLE_REFERENCE')
        ref=E.store(root,FOLDER,v)
        ref['geometry']=geometry['id']
        draft.setdefault(SLOT,{})[v['id']]=ref
        draft.setdefault(HEADS,{})[geometry['id']]=v['id']
    updated=E.update(root,expected,attach)
    return updated[SLOT][v['id']],v


def open_result(root, ref, *, comparison=None, verify_files=True):
    if comparison is None:
        _,comparison=E.inspection_context(root)
    require(ref and ref['file']==FOLDER+'/'+ref['id']+'.json' and comparison.get(SLOT,{}).get(ref['id'])==ref,'ARTICLE_REFERENCE')
    v=E.load(root,ref,SCHEMA)
    parent=comparison['article_domain_results'].get(ref['geometry'],{})
    require(parent.get('supplement')==v['supplement'] and v['geometry']==ref['geometry'] and
            comparison['experiment_id']==v['experiment_id'] and v['CHECK_used_for_selection'] is False and
            v['scientific_qualification'] is False and set(v['files'])=={TABLES,EVIDENCE},'ARTICLE_REFERENCE')
    for obj in v['files'].values():
        require(obj['file']=='objects/'+obj['sha256'],'ARTICLE_REFERENCE')
        if verify_files:
            p=member(root,obj['file'])
            require(p.is_file() and p.stat().st_size==obj['bytes'] and file_hash(p)==obj['sha256'],'EXPERIMENT_EXPORT_BYTES')
    return v


def read_tables(root, result):
    return document(member(root,result['files'][TABLES]['file']),compressed=True,limit=128*1024**2)
