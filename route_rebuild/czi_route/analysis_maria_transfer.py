"""AQ03: prepare, verify and publish independent whole-scene selection transfers.

No model, mask, Analysis revision, experiment binding or MARIA geometry is
created by export. A missing baseline may be created explicitly from already
committed measurements by the existing report writer. /1 stays available.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
from pathlib import Path
import zipfile

from .analysis_contracts import SCHEMAS, file_binding, identity, read, require, sealed, verify_commit, verify_sealed
from .core import RouteError
from . import analysis as A, analysis_anatomical_review as R
from .analysis_anatomical_qc_inputs import _get, _lock
from .analysis_anatomical_qc_contracts import sha
from .analysis_scene_review import require_review
from .analysis_maria_package import collect_data_closure, verify_package
from .analysis_maria_transfer_archive import (Archive, Entries, LEGACY, FULL, DELTA,
    destination_budget, media_type, publish, required_bytes, limit_bytes, _signature,
    cluster_npz_member, MAX_CLUSTER_NPZ)
from .analysis_maria_transfer_base import (BASE_PIN, base_context, crosswalk, accepted_pin, require_ref)
from .analysis_maria_transfer_overlay import (BASELINE_REPORT, build_overlay, validate_overlay)

WAIT_CONSUMER='WAIT_CONSUMER_AQ04'
FULL_OK='VERIFIED_FULL'
DELTA_OK='VERIFIED_DELTA_BASE_MATCHED'
WAIT_BASE='WAIT_BASE_PACKAGE'
WAIT_REPORT='WAIT_BASELINE_REPORT'


def workspace_for_report(report_path):
    if not report_path:return None
    p=Path(report_path).resolve()
    if p.name=='report.json' and p.parent.parent.name=='reports':
        root=p.parents[2]
        if (root/'plan.json').is_file() and (root/'owner.lock').is_file():return root
    return None


def catalogue(root=None,report_path=None):
    """Lightweight selector: no raw/mask calculation and no automatic choice."""
    root=Path(root).resolve() if root else workspace_for_report(report_path)
    report=None
    if report_path:
        p=verify_sealed(read(report_path),SCHEMAS['report'])
        report=dict(id=p['id'],project_id=p['project_id'],plan_id=p['plan_id'],cohort_id=p['cohort']['id'],path=str(Path(report_path).resolve()))
    if root is None:return dict(root=None,report=report,selections=[],damaged=[])
    cat=R.catalogue(root);out=[];damaged=list(cat['damaged'])
    if report:require(cat['plan_id']==report['plan_id'] and cat['project_id']==report['project_id'],
                      'AQ03_BASE_MISMATCH','Исходный отчёт относится к другому запуску Analysis.')
    for row in cat['drafts']:
        if row['state']!='CONFIRMED':continue
        try:
            v=_get(root/'anatomical_qc/selections',row['selection_id'],R.SELECTION)
            require(v['draft_id']==row['draft_id'] and v['target']==row['target'] and v['plan_id']==cat['plan_id'],
                    'AQ03_DOCUMENT','Чужая редакция черновика.')
            if report and (v['baseline']['cohort_id']!=report['cohort_id']
                    or v['baseline']['report']['state']=='COMMITTED' and v['baseline']['report']['report_id']!=report['id']):continue
            out.append(dict(id=v['id'],target=v['target'],generation=v['generation_id'],baseline_cohort_id=v['baseline']['cohort_id'],
                report_state=v['baseline']['report']['state'],report_id=v['baseline']['report']['report_id'],
                confirmed_at=v['confirmed_at'],approval_state=v['approval_state'],owner_acceptance=v['owner_acceptance'],
                included=len(v['effective_included_scenes']),excluded=len(v['effective_excluded_scenes']),
                geometry_requested=len(v['geometry_requested_scenes'])))
        except (RouteError,OSError,KeyError,ValueError):damaged.append(row['selection_id'])
    return dict(root=str(root),project_id=cat['project_id'],report=report,selections=out,damaged=damaged)


def _bundle(root,selection_id,boundary):
    v=_get(Path(root)/'anatomical_qc/selections',selection_id,R.SELECTION)
    b=R.open_draft(root,v['target'],v['profile_id'],v['draft_id'],fresh=True,boundary=boundary)
    require(b.get('selection')==v,'AQ03_DOCUMENT','Редакция не имеет завершённого подтверждения.')
    return b


def _gate(root,bundle):
    p,l,_=A.read_run(root);s=bundle['scope'];b=bundle['selection']['baseline']
    require(p['id']==s['plan_id'] and identity(l['units'])==s['source_revision'],
            'AQ03_BASE_MISMATCH','Исходная редакция изменилась. Подготовьте новую очередь.')
    require_review(root,p,cohort_id=b['cohort_id'],allow_baseline=True)
    gaps=A.declared_gaps(p,l)
    require(all(e['state']=='DONE' or key in gaps for key,e in l['units'].items()),
            'AQ03_MEASUREMENTS','Нужны принятые измерения и маски исходного выпуска.')
    return p,l


def _report_pin(root,bundle,report_path=None):
    """Attach only a report with the exact same unit ledger to the selection."""
    s=bundle['scope'];b=bundle['selection']['baseline'];r=b['report']
    if report_path:
        path=Path(report_path).resolve()
        require(workspace_for_report(path)==Path(root).resolve(),
                'AQ03_BASE_MISMATCH','Исходный отчёт относится к другому запуску Analysis.')
    else:
        found=r if r['state']=='COMMITTED' else R._baseline_report(root,s['plan_id'],b['cohort_id'],s['source_revision'])
        if found['state']!='COMMITTED':return None,None
        path=Path(found['binding']['path']).resolve()
    from .analysis_report import validate_report
    p=validate_report(path);c=verify_commit(path.parent,kind='REPORT');f=file_binding(path);commit=file_binding(path.parent/'commit.json')
    require(p['id'] and p['project_id']==s['project_id'] and p['plan_id']==s['plan_id'] and p['cohort']['id']==b['cohort_id']
            and identity(p['source_ledger']['units'])==s['source_revision'] and c['binding']['ledger']==identity(p['source_ledger']),
            'AQ03_BASE_MISMATCH','Не совпал исходный численный отчёт.')
    if r['state']=='COMMITTED':
        require(p['id']==r['report_id'] and f['sha256']==r['binding']['sha256'] and commit['sha256']==r['commit']['sha256'],
                'AQ03_BASE_MISMATCH','Подменена закреплённая редакция отчёта.')
    pin=sealed(dict(schema=BASELINE_REPORT,project_id=s['project_id'],plan_id=s['plan_id'],source_revision=s['source_revision'],
        cohort_id=b['cohort_id'],report_id=p['id'],report_sha256=f['sha256'],report_commit_sha256=commit['sha256'],
        attachment='PINNED_AT_SELECTION' if r['state']=='COMMITTED' else 'ATTACHED_TO_EXACT_LEDGER'))
    return path,pin


@contextmanager
def _exclusive_report_lock(root):
    # Same order as AQ01/AQ02; do not bypass the existing Analysis writer lock.
    with (root/'owner.lock').open('a+b') as owner,(root/'anatomical_qc/.lock').open('a+b') as overlay:
        try:
            fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(overlay,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:raise RouteError('ANATOMICAL_QC_BUSY','Analysis или диагностика уже выполняется.') from error
        yield


def create_baseline_report(root,selection_id,*,boundary=lambda:None,progress=lambda **kw:None):
    """Explicitly requested ordinary report, using committed measurements only."""
    root=Path(root).resolve()
    from .analysis_report import create_analysis_report
    from .analysis_report_data import export_boundary
    with _exclusive_report_lock(root):
        b=_bundle(root,selection_id,boundary);_gate(root,b);path,pin=_report_pin(root,b)
        if path is not None:return dict(path=str(path),baseline_report=pin,created=False)
        budget=export_boundary(root)
        def check():boundary();budget()
        progress(stage='BASELINE_REPORT',completed=0,total=1)
        path=create_analysis_report(root,b['selection']['baseline']['cohort_id'],boundary=check,_locked=True)
        # This is not a new selection and does not replace its original WAIT
        # snapshot. The transfer pins the newly committed report separately.
        again=_bundle(root,selection_id,boundary);require(again['selection']==b['selection'],'AQ03_BASE_MISMATCH','Редакция изменилась во время экспорта.')
        path,pin=_report_pin(root,again,path);progress(stage='BASELINE_REPORT',completed=1,total=1)
        return dict(path=str(path),baseline_report=pin,created=True)


def _payload_policy(m):
    """New /2 and delta members are closed by role and actual type."""
    schema=m['schema'];files=m['files']
    if schema==DELTA:
        require(all(n.startswith('anatomical/') and media_type(n)=='application/json' for n in files),
                'AQ03_DELTA_PAYLOAD','Компактная редакция не содержит масок, RAW или копии Analysis.')
        require(m.get('raw_included') is False and m.get('raw_requested') is False,
                'AQ03_DELTA_PAYLOAD','Компактная редакция не содержит масок, RAW или копии Analysis.')
        return
    allowed=('analysis/','baseline-analysis/','masks/','preparation/','raw/','anatomical/')
    require(all(n.startswith(allowed) for n in files),'AQ03_MEDIA','Неверный тип файла комплекта.')
    raw=[]
    for n,r in files.items():
        media=r['media_type'];name=Path(n).name.lower()
        if n.startswith('raw/'):
            require(m['raw_requested'] is True and r['role']=='NATIVE_RAW_CZI' and media=='application/x-zeiss-czi'
                    and n=='raw/'+r['sha256']+'.czi','AQ03_MEDIA','RAW разрешён только явной опцией оригинальных CZI.')
            raw.append(n)
        elif media=='image/tiff':
            require(n.startswith(('analysis/view-cache/','baseline-analysis/view-cache/','masks/'))
                    and name in ('labels.ome.tif','support.ome.tif','labels_core.ome.tif','labels_context.ome.tif',
                                 'observation_support.ome.tif','labels.tif','support.tif'),
                    'AQ03_MEDIA','В новый комплект допускаются только принятые маски и опора.')
        elif media=='application/x-npy':
            # Previously committed P16 fields are part of the original
            # Analysis closure, not novel evidence payloads. Verify their
            # exact manifest and unit membership in report_closure().
            parts=n.split('/')
            require(len(parts)==4 and parts[0] in ('analysis','baseline-analysis')
                    and parts[1]=='qc_diagnostics' and sha(parts[2]) and parts[3]=='cellprob.npy'
                    and r['role'] in ('COMMITTED_ANALYSIS','BASELINE_COMMITTED_ANALYSIS'),
                    'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.')
        elif media=='application/x-npz':
            require(cluster_npz_member(n) and r['bytes']<=MAX_CLUSTER_NPZ
                    and r['role'] in ('COMMITTED_ANALYSIS','BASELINE_COMMITTED_ANALYSIS'),
                    'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=n)
        else:
            require(media in ('application/json','application/x-ndjson','text/csv','text/html','text/javascript'),
                    'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.')
        if n.startswith('anatomical/'):require(media=='application/json','AQ03_MEDIA','Неверный тип файла комплекта.')
    declared=[]
    for r in m['raw_sources']:
        require(set(r)=={'sha256','bytes','media_type','package_file','role','state','recheck'}
                and sha(r['sha256']) and type(r['bytes']) is int and r['bytes']>=0 and r['role']=='NATIVE_RAW',
                'AQ03_MEDIA','Некорректная привязка RAW.')
        if r['package_file']:
            require(r['state']=='PACKAGE_MEMBER' and r['media_type']=='application/x-zeiss-czi'
                    and r['recheck']=='EXACT_BYTES','AQ03_MEDIA','Некорректная привязка RAW.')
            require_ref(files,r['package_file'],r['sha256'],r['bytes']);declared.append(r['package_file'])
        else:require(r['state']=='EXTERNAL_REFERENCE' and r['recheck']=='NOT_AVAILABLE',
                     'AQ03_MEDIA','Некорректная привязка RAW.')
    require(sorted(raw)==sorted(declared) and type(m['raw_included']) is bool
            and m['raw_included']==bool(raw) and type(m['raw_requested']) is bool,
            'AQ03_MEDIA','Не согласованы включение RAW и список файлов.')


def _validate_raw_sources(m,context):
    expected={}
    for u in context['report']['source_plan']['units']:
        native=u.get('native') or {};b=native.get('file')
        if not b:continue
        h=b['sha256'];kind=media_type(b['path'])
        included=m['raw_requested'] and native.get('kind')=='ORIGINAL_CZI' and kind=='application/x-zeiss-czi'
        v=dict(sha256=h,bytes=b['bytes'],media_type=kind,package_file='raw/'+h+'.czi' if included else None,
               role='NATIVE_RAW',state='PACKAGE_MEMBER' if included else 'EXTERNAL_REFERENCE',
               recheck='EXACT_BYTES' if included else 'NOT_AVAILABLE')
        require(h not in expected or expected[h]==v,'AQ03_MEDIA','Некорректная привязка RAW.')
        expected[h]=v
    require(m['raw_sources']==[expected[h] for h in sorted(expected)],'AQ03_MEDIA','Подменён список исходных RAW.')


def _full_checked(store,boundary):
    m=store.manifest;require(m['schema']==FULL,'AQ03_BASE_MISMATCH','Нужен полный комплект Analysis и масок.')
    _payload_policy(m);context=base_context(store,m,boundary=boundary);_validate_raw_sources(m,context)
    v=validate_overlay(store,m['anatomical_selection'],context,comparison=m.get('qc_comparison'),boundary=boundary)
    s=v['scope'];sel=v['selection'];rw={r['scene_id'] for r in s['roster']};chosen=set(sel['effective_included_scenes'])
    by={u['source_unit_key']:u for u in context['data']['units']}
    require(m['base_data_closure_id']==context['data']['id'] and m['source_revision']==s['source_revision']
            and m['generation_id']==s['generation_id'] and m['roster_id']==s['roster_id']
            and m['compatibility']==WAIT_CONSUMER,'AQ03_BASE_MISMATCH','Не совпал закреплённый выпуск масок.')
    for row in m['units']:
        u=by[row['source_unit_key']];in_scope=u['generation_id']==s['generation_id'] and row['scene_id'] in rw
        require(row['generation_id']==u['generation_id'] and row['anatomical_included']==(row['scene_id'] in chosen if in_scope else None)
                and row['anatomical_state']==('IN_SELECTED_ROSTER' if in_scope else 'OTHER_GENERATION'),
                'AQ03_BASE_MISMATCH','Изменена карта выбранных сцен.')
    return context,v


@contextmanager
def _base_archive(path,*,maximum_MiB,boundary,progress=lambda **kw:None):
    with Archive(path,maximum_MiB=maximum_MiB,boundary=boundary) as store:
        require(store.manifest['schema'] in (LEGACY,FULL),'AQ03_BASE_MISMATCH','Нужен полный базовый комплект, не delta.')
        store.verify(progress=lambda **kw:progress(**dict(kw,stage='VERIFY_BASE')))
        if store.manifest['schema']==LEGACY:
            # Preserve the exact legacy QC contract; new code is not a
            # permissive replacement for the old reader.
            verify_package(path,maximum_MiB=maximum_MiB,boundary=boundary)
            context=base_context(store,store.manifest,boundary=boundary)
        else:context,_=_full_checked(store,boundary)
        h,n=store.digest();pin=accepted_pin(context,store.manifest,h,n)
        yield store,context,pin


def _check_delta_fields(m,v):
    pin=verify_sealed(m['accepted_base'],BASE_PIN);s=v['scope'];walk=v['crosswalk'];bs=m['anatomical_selection']['baseline_report']
    require(pin['package_schema'] in (LEGACY,FULL) and pin['acceptance']=='OWNER_DECLARED; MARIA_MUST_VERIFY_ACCEPTED_BASE'
            and all(sha(pin.get(k)) for k in ('manifest_id','archive_sha256','data_closure_id','plan_id','report_id','cohort_id','report_sha256','source_revision'))
            and type(pin['archive_bytes']) is int and pin['archive_bytes']>0
            and m['compatibility']==WAIT_CONSUMER
            and all(m.get(k)==s[k] for k in ('project_id','plan_id','generation_id','roster_id','source_revision'))
            and all(pin[k]==bs[k] for k in ('project_id','plan_id','report_id','cohort_id','report_sha256','source_revision'))
            and walk['data_closure_id']==pin['data_closure_id'],
            'AQ03_BASE_MISMATCH','Компактная редакция относится к другому базовому комплекту.')


def verify_transfer(path,*,base_path=None,maximum_MiB=2048,base_maximum_MiB=65536,boundary=lambda:None,progress=lambda **kw:None):
    """Dual/three-format local consumer; no extraction or automatic import."""
    try:
        with Archive(path,maximum_MiB=maximum_MiB,boundary=boundary) as store:
            m=store.verify(progress);schema=m['schema'];v=None
            if schema==LEGACY:
                verify_package(path,maximum_MiB=maximum_MiB,boundary=boundary);state='VERIFIED_LEGACY'
            elif schema==FULL:
                _,v=_full_checked(store,boundary);state=FULL_OK
            else:
                _payload_policy(m)
                if base_path:
                    with _base_archive(base_path,maximum_MiB=base_maximum_MiB,boundary=boundary,progress=progress) as (base,ctx,pin):
                        require(pin==m['accepted_base'],'AQ03_BASE_MISMATCH','Компактная редакция относится к другому базовому комплекту.')
                        v=validate_overlay(store,m['anatomical_selection'],ctx,base_store=base,boundary=boundary)
                        _check_delta_fields(m,v);state=DELTA_OK
                else:
                    v=validate_overlay(store,m['anatomical_selection'],None,allow_deferred=True,boundary=boundary)
                    _check_delta_fields(m,v);state=WAIT_BASE
            h,n=store.digest()
            return dict(path=str(Path(path).absolute()),manifest=m,sha256=h,bytes=n,state=state,
                        verification_scope='LOCAL_ENGINEERING_READBACK; NO_MARIA_IMPORT',compatibility='LEGACY_READER' if schema==LEGACY else WAIT_CONSUMER,
                        **(v or {}))
    except (zipfile.BadZipFile,KeyError,ValueError,TypeError,IndexError,OverflowError,UnicodeError) as error:
        raise RouteError('AQ03_INVALID_PACKAGE','Комплект MARIA повреждён или имеет несовместимый состав.') from error


def _common(bundle):
    s=bundle['scope']
    return dict(project_id=s['project_id'],plan_id=s['plan_id'],generation_id=s['generation_id'],
                roster_id=s['roster_id'],source_revision=s['source_revision'],biological_n=1,
                scientific_qualification=False,training_performed=False,segmentation_performed=False,
                compatibility=WAIT_CONSUMER)


def _raw_registry(fields,requested):
    fields['raw_requested']=requested;fields['raw_included']=any(r['package_file'] for r in fields['raw_sources'])
    fields['raw_sources']=[dict(r,role='NATIVE_RAW',state='PACKAGE_MEMBER' if r['package_file'] else 'EXTERNAL_REFERENCE',
                              recheck='EXACT_BYTES' if r['package_file'] else 'NOT_AVAILABLE') for r in fields['raw_sources']]


def _prepare_full(root,bundle,report_path,pin,include_raw,boundary):
    entries=Entries(boundary);fields,p=collect_data_closure(report_path,entries.add,include_raw=include_raw,boundary=boundary,typed_evidence=True)
    _raw_registry(fields,include_raw);context=base_context(entries,fields,boundary=boundary);walk=crosswalk(context,bundle['scope'])
    overlay,comparison=build_overlay(root,bundle,entries,entries.files,p,walk,FULL,pin,fields)
    fields.pop('qc_comparison',None)
    if comparison:fields['qc_comparison']=comparison
    fields.update(_common(bundle),schema=FULL,base_data_closure_id=context['data']['id'],anatomical_selection=overlay)
    chosen=set(bundle['selection']['effective_included_scenes']);by={u['source_unit_key']:u for u in context['data']['units']}
    for r in fields['units']:
        gen=by[r['source_unit_key']]['generation_id'];active=gen==bundle['scope']['generation_id']
        r.update(generation_id=gen,anatomical_included=r['scene_id'] in chosen if active else None,
                 anatomical_state='IN_SELECTED_ROSTER' if active else 'OTHER_GENERATION')
    manifest=sealed(dict(fields,files=entries.files));_payload_policy(manifest)
    return entries,manifest


def _prepare_delta(root,bundle,pin,base_path,base_maximum_MiB,boundary,progress):
    entries=Entries(boundary)
    with _base_archive(base_path,maximum_MiB=base_maximum_MiB,boundary=boundary,progress=progress) as (base,ctx,accepted):
        d=ctx['data']
        require(all(pin[k]==accepted[k] for k in ('project_id','plan_id','cohort_id','report_id','report_sha256','source_revision')),
                'AQ03_BASE_MISMATCH','Компактная редакция относится к другому базовому комплекту.')
        walk=crosswalk(ctx,bundle['scope'])
        overlay,_=build_overlay(root,bundle,entries,base.files,ctx['report'],walk,DELTA,pin)
        manifest=sealed(dict(_common(bundle),schema=DELTA,accepted_base=accepted,anatomical_selection=overlay,
                             raw_requested=False,raw_included=False,files=entries.files))
        _payload_policy(manifest)
    return entries,manifest


def _summary(bundle):
    s=bundle['selection'];b=s['baseline'];by={r['scene_id']:r for r in b['rows']}
    return dict(selection_id=s['id'],target=s['target'],project_id=s['project_id'],generation_id=s['generation_id'],
        baseline_cohort_id=b['cohort_id'],baseline_included=len(b['included_scenes']),included=len(s['effective_included_scenes']),
        excluded=len(s['effective_excluded_scenes']),geometry_requested=len(s['geometry_requested_scenes']),
        owner_acceptance=s['owner_acceptance'],approval_state=s['approval_state'],anatomy=s['anatomy'],
        rows=[dict(scene_id=r['scene_id'],baseline=by[r['scene_id']]['decision'],decision=r['decision'],
            effective='INCLUDE' if r['scene_id'] in s['effective_included_scenes'] else 'EXCLUDE',
            reason=r['reason'],comment=r['comment'],geometry_requested=r['scene_id'] in s['geometry_requested_scenes']) for r in s['rows']],
        channels=s['summary']['channels'])


def compact_receipt(v):
    m=v['manifest'];value=dict(path=v['path'],schema=m['schema'],manifest_id=m['id'],sha256=v['sha256'],bytes=v['bytes'],
        state=v['state'],compatibility=v['compatibility'],files=len(m['files'])+2,expected_units=m.get('expected_units'),
        measured_units=m.get('measured_units'),accepted_base=m.get('accepted_base'),raw_included=m['raw_included'])
    if v.get('selection'):
        value['selection']=_summary(dict(selection=v['selection']))
        value['source_selection_id']=m['anatomical_selection']['source_selection_id']
        value['baseline_report']=m['anatomical_selection']['baseline_report']
        value['external_references']=sum(r['state']=='EXTERNAL_REFERENCE' for r in v['bindings']['rows'])
    return value


def _parameters(mode,include_raw,base_path,base_accepted):
    require(mode in ('FULL','DELTA') and type(include_raw) is bool and type(base_accepted) is bool,
            'AQ03_DOCUMENT','Неизвестная операция передачи MARIA.')
    if mode=='DELTA':
        require(not include_raw,'AQ03_DELTA_PAYLOAD','Компактная редакция не содержит масок, RAW или копии Analysis.')
        return bool(base_path and base_accepted)
    require(not base_path and not base_accepted,'AQ03_BASE_MISMATCH','Базовый ZIP нужен только для компактной редакции.')
    return True


def _prepare(root,selection_id,*,mode,report_path,include_raw,base_path,base_accepted,base_maximum_MiB,boundary,progress):
    can_delta=_parameters(mode,include_raw,base_path,base_accepted)
    b=_bundle(root,selection_id,boundary);summary=_summary(b)
    try:_gate(root,b)
    except RouteError as error:
        if error.code in ('WAIT_QC_REVIEW','QC_REVIEW_CHANGED','AQ03_MEASUREMENTS'):
            return None,None,b,dict(state=error.code,reason=str(error),selection=summary,can_create_report=False)
        raise
    path,pin=_report_pin(root,b,report_path)
    if path is None:return None,None,b,dict(state=WAIT_REPORT,selection=summary,can_create_report=True)
    if not can_delta:return None,None,b,dict(state=WAIT_BASE,selection=summary,baseline_report=pin,report_path=str(path),can_create_report=False)
    progress(stage='PREFLIGHT',completed=0,total=1)
    entries,manifest=(_prepare_full(root,b,path,pin,include_raw,boundary) if mode=='FULL'
        else _prepare_delta(root,b,pin,base_path,base_maximum_MiB,boundary,progress))
    return entries,manifest,b,dict(state='READY',selection=summary,baseline_report=pin,report_path=str(path),
        compatibility=WAIT_CONSUMER,manifest_id=manifest['id'],schema=manifest['schema'],accepted_base=manifest.get('accepted_base'),
        external_references=sum(r['state']=='EXTERNAL_REFERENCE' for r in entries.json('anatomical/bindings.json')['rows']),
        can_create_report=False)


def preflight(root,selection_id,*,mode='FULL',report_path=None,include_raw=False,base_path=None,base_accepted=False,
              destination=None,maximum_MiB=2048,base_maximum_MiB=65536,boundary=lambda:None,progress=lambda **kw:None):
    root=Path(root).resolve();limit_bytes(maximum_MiB)
    with _lock(root):
        _,m,_,r=_prepare(root,selection_id,mode=mode,report_path=report_path,include_raw=include_raw,base_path=base_path,
            base_accepted=base_accepted,base_maximum_MiB=base_maximum_MiB,boundary=boundary,progress=progress)
        if m:
            total,_,_=required_bytes(m);r['budget']=dict(uncompressed_bytes=total,files=len(m['files'])+2)
            if destination:r['budget']=destination_budget(destination,m,maximum_MiB)[0]
            else:require(total<=limit_bytes(maximum_MiB),'MARIA_PACKAGE_BUDGET','Комплект превышает выбранный бюджет.',required_bytes=total)
        return r


def export_transfer(root,selection_id,destination,*,mode='FULL',report_path=None,include_raw=False,base_path=None,
                    base_accepted=False,expected_manifest_id=None,maximum_MiB=2048,base_maximum_MiB=65536,
                    boundary=lambda:None,progress=lambda **kw:None):
    root=Path(root).resolve();limit_bytes(maximum_MiB)
    with _lock(root):
        entries,m,b,r=_prepare(root,selection_id,mode=mode,report_path=report_path,include_raw=include_raw,base_path=base_path,
            base_accepted=base_accepted,base_maximum_MiB=base_maximum_MiB,boundary=boundary,progress=progress)
        require(r['state']=='READY',r['state'],'Нет готового основания для передачи MARIA.')
        require(expected_manifest_id is None or expected_manifest_id==m['id'],'AQ03_STALE_PREVIEW','Источники изменились после предпросмотра. Проверьте комплект заново.')
        base_signature=_signature(base_path) if mode=='DELTA' else None
        def final_check():
            progress(stage='FINAL_CHECK',completed=0,total=1)
            current=_bundle(root,selection_id,boundary);_gate(root,current)
            require(current['selection']==b['selection'],'AQ03_STALE_PREVIEW','Источники изменились после предпросмотра. Проверьте комплект заново.')
            _,pin=_report_pin(root,current,r['report_path'])
            require(pin==r['baseline_report'],'AQ03_STALE_PREVIEW','Источники изменились после предпросмотра. Проверьте комплект заново.')
            if base_signature is not None:
                require(_signature(base_path)==base_signature,'AQ03_STALE_PREVIEW','Источники изменились после предпросмотра. Проверьте комплект заново.')
        return publish(entries,m,destination,maximum_MiB=maximum_MiB,boundary=boundary,progress=progress,
            verify=lambda p:verify_transfer(p,base_path=base_path,maximum_MiB=maximum_MiB,base_maximum_MiB=base_maximum_MiB,
                                            boundary=boundary,progress=progress),final_check=final_check)


def legacy_preflight(report_path,destination=None,*,include_raw=False,maximum_MiB=2048,boundary=lambda:None,progress=lambda **kw:None):
    """Estimate the existing /1 writer without changing its format."""
    entries=Entries(boundary)
    fields,_=collect_data_closure(report_path,entries.add,include_raw=include_raw,boundary=boundary)
    m=sealed(dict(fields,files={k:{j:v[j] for j in ('sha256','bytes','role')} for k,v in entries.files.items()}))
    total,_,_=required_bytes(m);require(total<=limit_bytes(maximum_MiB),'MARIA_PACKAGE_BUDGET','Комплект превышает выбранный бюджет.',required_bytes=total)
    budget=destination_budget(destination,m,maximum_MiB)[0] if destination else dict(uncompressed_bytes=total,files=len(m['files'])+2)
    return dict(state='READY',schema=LEGACY,budget=budget,manifest_id=m['id'],compatibility='LEGACY_READER',
                can_create_report=False)
