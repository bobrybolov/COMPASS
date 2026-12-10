"""Closed, data-only COMPASS Analysis + source masks package for MARIA.

The committed Analysis is copied byte-for-byte. No weights, GT arrays, source
code, new predictions or newly assembled labels are exported by this operation.
"""
import hashlib,json,os,shutil,stat,unicodedata,uuid,zipfile
from pathlib import Path,PurePosixPath
from .analysis_contracts import *

SCHEMA='compass.maria-package/1'


def qc_comparison(report_path,payload,add,boundary,*,typed_evidence=False,report_files=None):
    """Close both immutable cohorts, not just the currently displayed subset."""
    cohort=payload['cohort'];baseline_id=cohort.get('baseline_cohort_id')
    if not baseline_id:return None
    from .analysis_report import validate_report
    root=Path(report_path).parents[2];baseline=None
    for path in sorted((root/'reports').glob('*/report.json')):
        boundary();candidate=read(path)
        if candidate.get('cohort',{}).get('id')==baseline_id:
            candidate=validate_report(path)
            require(candidate['plan_id']==payload['plan_id'] and candidate['project_id']==payload['project_id'],'MARIA_QC_BASELINE','Исходный Analysis другого плана/проекта.')
            baseline=(path,candidate);break
    require(baseline is not None,'MARIA_QC_BASELINE','Сначала сохраните отчёт исходной выборки для сравнения QC.')
    path,base=baseline;commit_=verify_commit(path.parent,kind='REPORT')
    for name,sha in commit_['files'].items():add('baseline-analysis/'+name,inside(path.parent,name),'BASELINE_COMMITTED_ANALYSIS',sha)
    add('baseline-analysis/commit.json',path.parent/'commit.json','BASELINE_ANALYSIS_COMMIT')
    evidence=[]
    for row in cohort['scene_rows']:
        for item in row.get('evidence',[]):
            binding=item.get('binding')
            if not binding:continue
            if typed_evidence:
                # The /2 writer decides after the existing mask/RAW inventory
                # is known whether to reference, include or externalize bytes.
                evidence.append(dict(scene_id=row['scene_id'],binding=binding,role=item.get('role','AF488_REVIEW_EVIDENCE')))
            else:
                name='qc-evidence/'+binding['sha256']+'.json';add(name,check_binding(binding),'AF488_REVIEW_EVIDENCE',binding['sha256'])
                evidence.append(dict(scene_id=row['scene_id'],file=name,sha256=binding['sha256']))
    # route_qc is a sealed value, not a {path,sha256,bytes} file binding.
    # Keep it in the sealed package as well as the exact SourcePlan, so a
    # compatible TRAIN-derived profile needs no invented external file.
    profile=payload['source_plan']['profiles'].get('route_qc');profile_ref=None
    from .analysis_xy_qc_contracts import validate_profile
    inline=dict(value=validate_profile(profile,verify_evidence=False),sha256=identity(profile)) if profile else None
    if profile and profile.get('schema')=='compass.analysis-qc-profile/2':
        # The existing data-only MARIA consumer accepts an opaque, SHA-bound
        # profile file. Do not send v2 through its legacy v1 inline interpreter.
        source=Path(report_path).parent/'qc_diagnostics/profile.json'
        require(read(source)==profile,'MARIA_QC_PROFILE','Нет точного замыкания профиля /2.')
        name='analysis/qc_diagnostics/profile.json';digest=file_hash(source)
        # Already in the byte-exact committed Analysis. Do not index the
        # same report member a second time under a different role.
        declared=(report_files or {}).get('qc_diagnostics/profile.json')
        if declared is not None:
            require(declared==digest,'MARIA_QC_PROFILE','Нет точного замыкания профиля /2.')
        else:
            require(not typed_evidence,'MARIA_QC_PROFILE','Нет точного замыкания профиля /2.')
            add(name,source,'AF488_QC_PROFILE',digest)
        profile_ref=dict(file=name,sha256=digest);inline=None
    return dict(schema='compass.analysis-qc-comparison/1',priority_target='488_soma',
        baseline=dict(report='baseline-analysis/report.json',sha256=file_hash(path),report_id=base['id'],cohort_id=base['cohort']['id']),
        selected=dict(report='analysis/report.json',sha256=file_hash(report_path),report_id=payload['id'],cohort_id=cohort['id']),
        decisions=cohort['scene_rows'],evidence=evidence,profile=profile_ref,profile_inline=inline,
        decision_scope='TH_SCENE_SET_APPLIED_TO_ALL_CHANNELS',automatic_exclusion=False,
        low_count_policy='FLAG_ONLY; N_ANCHOR_LT_5; EMPTY_SEPARATE',upstream_roster_unchanged=True)


def collect_data_closure(report_path,add,*,include_raw=False,boundary=lambda:None,typed_evidence=False):
    """Exact existing data closure. /2 uses typed references, not disguised RAW.

    /1 calls this with the legacy policy; its paths and fields do not change.
    """
    from .analysis_report import validate_report
    from .analysis_received import Package,find_index
    from .analysis_maria_transfer_archive import media_type
    report_path=Path(report_path)
    p=validate_report(report_path);root=report_path.parent;source_commit=verify_commit(root,kind='REPORT')
    for name,sha in source_commit['files'].items():add('analysis/'+name,inside(root,name),'COMMITTED_ANALYSIS',sha)
    add('analysis/commit.json',root/'commit.json','ANALYSIS_COMMIT')
    comparison=qc_comparison(report_path,p,add,boundary,typed_evidence=typed_evidence,report_files=source_commit["files"])
    masks=[];omissions=[]
    for source in p['source_plan']['sources']:
        marker=find_index(source['source_path']);require(marker,'MARIA_PACKAGE_MASK_SOURCE','Для этого экспорта нужен индекс полученного XY-пакета; legacy отчёт можно передать отдельно.')
        pack=Package(marker)
        require(not pack.native or pack.index['primary_scope']=='project','MARIA_PACKAGE_MASK_SOURCE','Для передачи в MARIA нужен архив PROJECT.')
        report,_=pack.report('project');require(report['project_id']==p['project_id'],'MARIA_PACKAGE_PROJECT','Маски другого проекта.')
        package_key=pack.evidence['index']['sha256'];prefix='masks/'+package_key+'/'
        if any(m['index_sha256']==package_key for m in masks):continue
        add(prefix+'RETURN_INDEX.json',marker,'MASK_SOURCE_INDEX')
        if (pack.root/'RETURN_VERIFIED.json').exists():add(prefix+'RETURN_VERIFIED.json',pack.root/'RETURN_VERIFIED.json','MASK_RECEIVER_RECEIPT')
        for name,row in pack.index['files'].items():
            allowed=name.startswith('project/') or name=='PROJECT_IMAGES.json' or name.startswith('models/') and name.endswith('.json') or '/frozen/' in name and name.endswith('.json')
            allowed=allowed and Path(name).suffix.lower() in ('.json','.jsonl','.csv','.html','.tif')
            if pack.native and name.startswith('project/units/'):
                allowed=allowed and Path(name).name!='image.ome.tif'
            if typed_evidence and Path(name).suffix.lower()=='.tif':
                allowed=allowed and Path(name).name in ('labels_core.ome.tif','labels_context.ome.tif','observation_support.ome.tif','labels.ome.tif')
            if allowed and pack._safe(name).is_file():add(prefix+name,pack.checked(name),'EXISTING_MASK_OR_PROVENANCE',row['sha256'])
            else:omissions.append(dict(source_index=package_key,file=name,reason='NOT_REQUIRED_DATA_ONLY_CLOSURE; WEIGHTS_GT_AND_W_EXCLUDED' if not allowed else 'NOT_RETURNED_BY_SOURCE'))
        masks.append(dict(index=prefix+'RETURN_INDEX.json',index_sha256=package_key,project_id=report['project_id'],expected_units=report['expected_units'],declared_complete=pack.index['complete'],scope='EXACT_ANALYSIS_AND_MASK_CONSUMER_SUBSET'))
    rows=[];raw={};raw_eligible=set()
    for u in p['source_plan']['units']:
        native=u.get('native') or {};prep=native.get('preparation_manifest');prepared=None
        if prep:
            prepared='preparation/'+prep['sha256']+'.json';add(prepared,check_binding(prep),'ORIGINAL_PUBLISHED_PREPARATION',prep['sha256'])
        n=native.get('file')
        if n:
            # Only explicitly registered original CZI bytes may be included
            # in the /2 payload. Synthetic RAW or any other binary stays a ref.
            is_czi=Path(n['path']).suffix.lower()=='.czi' and native.get('kind')=='ORIGINAL_CZI'
            if is_czi:raw_eligible.add(n['sha256'])
            raw[n['sha256']]=n
            if include_raw and (not typed_evidence or is_czi):add('raw/'+n['sha256']+'.czi',check_binding(n),'NATIVE_RAW_CZI',n['sha256'])
        rows.append(dict(source_unit_key=u['key'],scene_id=u['scene_id'],target=u['target'],state=u['state'],reason=u.get('reason'),
            upstream_sha256=(u.get('upstream') or {}).get('sha256'),source_CZI_sha256=u.get('source_file_id'),
            native_scene=(native.get('scene') or {}).get('selectors'),preparation=prepared,preparation_sha256=u.get('preparation_sha256'),
            native_registration=native.get('preparation_binding'),source_ID_scope='ACQUIRED_CONTEXT_IDS; ANALYSIS_ROWS_INTERSECT_CORE',
            analysis_included=u['scene_id'] in p['cohort']['included_scenes']))
    fields=dict(schema=SCHEMA,project_id=p['project_id'],biological_n=1,report_id=p['id'],plan_id=p['plan_id'],cohort_id=p['cohort']['id'],
        report='analysis/report.json',mask_packages=masks,units=rows,expected_units=p['coverage']['expected'],measured_units=p['coverage']['measured'],
        upstream_cohort_immutable=True,raw_included=include_raw,raw_sources=[(dict(sha256=h,bytes=b['bytes'],media_type=media_type(b['path']),
            package_file='raw/'+h+'.czi' if include_raw and h in raw_eligible else None)
            if typed_evidence else dict(sha256=h,bytes=b['bytes'],alias=b['path'],package_file='raw/'+h+'.czi' if include_raw else None)) for h,b in sorted(raw.items())],
        omitted=omissions,
        **({'qc_comparison':comparison} if comparison else {}),
        scientific_qualification=False,training_performed=False,segmentation_performed=False,
        ZIP_timestamps='DOS_RANGE_CLAMP_ONLY; SCIENTIFIC_FILE_SHA_UNCHANGED')
    return fields,p


def export_package(report_path,destination,*,include_raw=False,maximum_MiB=2048,boundary=lambda:None,progress=lambda **kw:None):
    report_path=Path(report_path);destination=Path(destination)
    require(destination.suffix.lower()=='.zip' and not destination.exists(),'ANALYSIS_EXPORT_EXISTS','Выберите имя нового ZIP-комплекта MARIA.')
    entries={};folded={}
    def add(name,path,role,expected=None):
        boundary();name=str(PurePosixPath(name));parts=PurePosixPath(name).parts
        require(parts and not name.startswith('/') and all(v not in ('..','.') for v in parts) and '\\' not in name,'MARIA_PACKAGE_PATH','Небезопасный путь комплекта.')
        key=unicodedata.normalize('NFC',name).casefold();require(key not in folded or folded[key]==name,'MARIA_PACKAGE_PATH','Несовместимые с переносом имена файлов.')
        b=file_binding(path);require(expected is None or b['sha256']==expected,'MARIA_PACKAGE_SOURCE','Изменились исходные файлы комплекта.')
        if name in entries:
            # Different scene-specific evidence paths can legitimately have
            # identical bytes. The old content-addressed member is unchanged;
            # preserve each separate scene reference in qc_comparison.
            prev=entries[name]
            require(prev['role']==role and all(prev['binding'][k]==b[k] for k in ('sha256','bytes')),
                    'MARIA_PACKAGE_DUPLICATE','Разные источники одного файла.')
            return
        entries[name]=dict(binding=b,role=role);folded[key]=name
    fields,_=collect_data_closure(report_path,add,include_raw=include_raw,boundary=boundary)
    total=sum(v['binding']['bytes'] for v in entries.values());limit=int(maximum_MiB*1024**2)
    require(0<maximum_MiB<=65536 and total<=limit,'MARIA_PACKAGE_BUDGET','Комплект превышает выбранный бюджет.',required_bytes=total)
    destination.parent.mkdir(parents=True,exist_ok=True);require(shutil.disk_usage(destination.parent).free>total+64*1024**2,'MARIA_PACKAGE_DISK','Недостаточно места для атомарного ZIP.')
    manifest=sealed(dict(fields,files={n:dict(sha256=v['binding']['sha256'],bytes=v['binding']['bytes'],role=v['role']) for n,v in sorted(entries.items())}))
    staging=destination.with_name('.maria-building-'+str(uuid.uuid4())+'.zip')
    try:
        with zipfile.ZipFile(staging,'x',allowZip64=True,strict_timestamps=False) as z:
            for i,(name,row) in enumerate(sorted(entries.items())):
                boundary();path=check_binding(row['binding']);before=path.stat();z.write(path,name,compress_type=zipfile.ZIP_STORED if row['role']=='NATIVE_RAW_CZI' else zipfile.ZIP_DEFLATED)
                after=path.stat();require((before.st_size,before.st_mtime_ns,before.st_ctime_ns)==(after.st_size,after.st_mtime_ns,after.st_ctime_ns),'MARIA_PACKAGE_SOURCE_BUSY','Источник менялся во время экспорта.')
                progress(stage='COPY',completed=i+1,total=len(entries),bytes=total)
            data=canonical(manifest)+b'\n';z.writestr('maria-package.json',data,compress_type=zipfile.ZIP_DEFLATED)
            z.writestr('maria-package-commit.json',canonical(dict(schema='compass.maria-package-commit/1',manifest_sha256=hashlib.sha256(data).hexdigest()))+b'\n')
        verify_package(staging,maximum_MiB=maximum_MiB,boundary=boundary)
        boundary();require(not destination.exists(),'ANALYSIS_EXPORT_EXISTS','Путь уже занят; прежний файл сохранён.');os.link(staging,destination);staging.unlink();return destination
    except BaseException:staging.unlink(missing_ok=True);raise


def verify_package(path,*,maximum_MiB=2048,boundary=lambda:None):
    with zipfile.ZipFile(path) as z:
        items=z.infolist();names=[x.filename for x in items]
        require(len(items)==len(set(names))<=100000 and sum(x.file_size for x in items)<=maximum_MiB*1024**2,'MARIA_PACKAGE_BUDGET','Повтор файлов или превышен бюджет.')
        for item in items:
            n=item.filename;parts=PurePosixPath(n).parts
            require(n and not n.startswith('/') and all(p not in ('.','..') for p in parts) and '\\' not in n and not item.is_dir() and not stat.S_ISLNK(item.external_attr>>16),'MARIA_PACKAGE_PATH','Небезопасный член ZIP.')
        data=z.read('maria-package.json');m=verify_sealed(json.loads(data),SCHEMA);c=json.loads(z.read('maria-package-commit.json'))
        require(c==dict(schema='compass.maria-package-commit/1',manifest_sha256=hashlib.sha256(data).hexdigest()) and set(names)==set(m['files'])|{'maria-package.json','maria-package-commit.json'},'MARIA_PACKAGE_COMMIT','Изменён комплект/его состав.')
        for name,row in m['files'].items():
            boundary();h=hashlib.sha256();size=0
            with z.open(name) as f:
                for chunk in iter(lambda:f.read(1024**2),b''):boundary();h.update(chunk);size+=len(chunk)
            require(h.hexdigest()==row['sha256'] and size==row['bytes'],'MARIA_PACKAGE_CHANGED','Изменён файл комплекта.',file=name)
        require(m['biological_n']==1 and m['scientific_qualification'] is False and m['training_performed'] is False and m['segmentation_performed'] is False,'MARIA_PACKAGE_SCOPE','Изменены пределы комплекта.')
        if m.get('qc_comparison'):
            c=m['qc_comparison'];require(c.get('schema')=='compass.analysis-qc-comparison/1' and c.get('priority_target')=='488_soma' and c.get('automatic_exclusion') is False,'MARIA_QC_COMPARISON','Неизвестный контракт QC.')
            reports=[]
            for key in ('baseline','selected'):
                ref=c[key];require(m['files'].get(ref['report'],{}).get('sha256')==ref['sha256'],'MARIA_QC_COMPARISON','Подменён отчёт сравнения.')
                report=verify_sealed(json.loads(z.read(ref['report'])),SCHEMAS['report']);require(report['id']==ref['report_id'] and report['cohort']['id']==ref['cohort_id'] and report['project_id']==m['project_id'] and report['plan_id']==m['plan_id'],'MARIA_QC_COMPARISON','Чужая редакция сравнения.');reports.append(report)
            require(c['decisions']==reports[1]['cohort']['scene_rows'] and {r['scene_id'] for r in reports[0]['cohort']['scene_rows']}=={r['scene_id'] for r in c['decisions']},'MARIA_QC_COMPARISON','Изменился полный состав сцен.')
            if c.get('profile_inline'):
                from .analysis_xy_qc_contracts import validate_profile
                inline=c['profile_inline'];profile=validate_profile(inline['value'],verify_evidence=False)
                require(inline['sha256']==identity(profile) and profile==reports[1]['source_plan']['profiles'].get('route_qc'),
                    'MARIA_QC_PROFILE','Профиль QC не совпадает с закреплённым Analysis.')
            if c.get('profile'):
                from .analysis_xy_qc_contracts import validate_profile
                ref=c['profile'];require(m['files'].get(ref['file'],{}).get('sha256')==ref['sha256'],
                    'MARIA_QC_PROFILE','Не замкнут файл QC-профиля.')
                profile=validate_profile(json.loads(z.read(ref['file'])),verify_evidence=False)
                require(profile==reports[1]['source_plan']['profiles'].get('route_qc'),'MARIA_QC_PROFILE','QC-профиль другого Analysis.')
        return m
