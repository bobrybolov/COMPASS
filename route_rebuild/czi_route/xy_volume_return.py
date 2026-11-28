"""Independent full-SHA return barrier, subset export and strict shutdown readiness."""
import os,shutil,time
from pathlib import Path
from czi_route import xy_volume_workflow as W,xy_volume_runtime as R
from czi_route.core import atomic_json,file_hash
from czi_route.remote_contracts import read_json,digest,relative,require
from .xy_volume_acceptance import strict_unit,analysis_payload,durable_json,sync
from .xy_volume_execution_context import supports,same_run

MANDATORY={'unit.json','commit.json','labels_core.ome.tif','labels_context.ome.tif','observation_support.ome.tif','objects.jsonl','profile.json','runtime.json'}


def strict_report(root,final=False,context=None):
    root=Path(root);journal=root/'publication-journal.json'
    require(not journal.exists() or read_json(journal).get('state')=='COMMITTED','XV_PUBLICATION_RECOVERING','Незавершённая публикация удерживает приёмку.')
    kwargs=dict(strict=final) if supports(W.read_report,'strict') else {}
    if not final and context and supports(W.read_report,'verification'):kwargs['verification']=context.verification
    return W.read_report(root/'report.json',**kwargs)


def export_unit(root,key,destination,*,context,diagnostics=False):
    context.validate(root);row=context.row(key);source=Path(root)/'units'/key;unit=strict_unit(source/'unit.json');context.unit_binding(row,unit)
    names=MANDATORY-({'labels_context.ome.tif'} if unit['grid']['extent']!='OBSERVED_CONTEXT' else set())
    names|={n for n in unit['files'] if n.startswith('qc_diagnostics/')}
    if any(n.startswith('qc_diagnostics/') for n in names):names|={'input/input.json','input/commit.json'}
    if diagnostics:names|=set(unit['files'])
    dest=Path(destination)/context.identity['project_id']/row['scene_id']/row['target']/row['mode']/row['method']
    files={n:file_hash(source/n) for n in sorted(names)}
    dest.mkdir(parents=True,exist_ok=True)
    for n,h in files.items():
        path=dest/relative(n);path.parent.mkdir(parents=True,exist_ok=True)
        if path.exists():require(file_hash(path)==h,'XV_RETURN_CHANGED','Export destination имеет другой SHA.')
        else:
            temporary=path.with_name('.'+path.name+'.part');shutil.copyfile(source/n,temporary);sync(temporary)
            require(file_hash(temporary)==h,'XV_RETURN_CHANGED','Ошибка возврата.');temporary.replace(path);sync(path.parent)
    stable={k:context.identity[k] for k in ('run_id','project_id','plan_sha256','binding','native_source_hash','helper_sha256','runtime_sha256')}
    value=dict(schema='compass.xy-volume-return-unit/1',identity=stable,key=key,files=files,
               bytes=sum((dest/n).stat().st_size for n in files),closure='COMPLETE' if diagnostics else 'MANDATORY_RETURN_SUBSET',
               scientific_unit_sha256=file_hash(source/'unit.json'),diagnostics_included=diagnostics)
    marker=dest/'return-manifest.json'
    if marker.exists():require(read_json(marker)==value,'XV_RETURN_CHANGED','Другой export manifest.')
    else:durable_json(marker,value)
    return dest


def verify_export(path,*,identity=None):
    path=Path(path);v=read_json(path/'return-manifest.json')
    require(v.get('schema')=='compass.xy-volume-return-unit/1' and (identity is None or same_run(v['identity'],identity)),'XV_RETURN_BINDING','Другой возврат.')
    unit=read_json(path/'unit.json')
    require(file_hash(path/'unit.json')==v['scientific_unit_sha256'] and read_json(path/'commit.json')==dict(schema=R.SCHEMA,sha256=v['scientific_unit_sha256']),
            'XV_RETURN_CHANGED','Изменён return unit/commit.')
    for n,h in v['files'].items():R.checked(path,n,h)
    mandatory=MANDATORY-({'labels_context.ome.tif'} if unit['grid']['extent']!='OBSERVED_CONTEXT' else set())
    require(mandatory<=set(v['files']),'XV_RETURN_CHANGED','Не получен обязательный файл.')
    if v['closure']=='COMPLETE':
        require(set(v['files'])=={'unit.json','commit.json',*unit['files']},'XV_RETURN_CLOSURE','Неполный native экспорт.')
    for n,h in unit['files'].items():
        if n in v['files']:require(h==v['files'][n],'XV_RETURN_CHANGED','SHA не совпал с scientific unit.')
    return v


def verify_returns(root,*,context,keys=None,receiver_label='локальной машине',final=False):
    """Every call hashes actual bytes, even if a receiver metadata cache is warm."""
    root=Path(root);context.validate(root);started=time.monotonic()
    report=strict_report(root,final,context)
    index=root/'return-index.json';old=read_json(index) if index.exists() else None
    require(old is None or same_run(old['identity'],context.identity),'XV_RETURN_BINDING','Return index другого плана/source binding.')
    current={r['key']:r for r in report['rows'] if r.get('unit') and r['state']!='PARTIAL_SOLUTION'}
    units={k:v for k,v in (old or {}).get('units',{}).items() if k in current and current[k].get('unit_sha256')==v['files'].get('unit.json')}
    for row in report['rows']:
        if not row.get('unit') or row['state']=='PARTIAL_SOLUTION':continue
        if not final and keys is not None and row['key'] not in keys:continue
        unit=root/relative(row['unit']);v=strict_unit(unit)
        hashes={n:file_hash(unit.parent/n) for n in ('unit.json','commit.json',*v['files'])}
        destination=export_unit(root,row['key'],root/'project-results',context=context)
        exported=verify_export(destination,identity=context.identity)
        units[row['key']]=dict(files=hashes,export=dict(directory=str(destination.relative_to(root)),manifest_sha256=file_hash(destination/'return-manifest.json'),files=exported['files'],bytes=exported['bytes']),
                               target=row['target'],analysis_payload=analysis_payload(unit,v),verified_at=time.time(),state='FULL_SHA_VERIFIED')
    complete=len(units)==len(context.rows)
    value=dict(schema='compass.xy-volume-return-index/1',identity=context.identity,units=units,receiver_label=receiver_label,
               state='RETURN_VERIFIED' if final and complete else 'PARTIAL_VERIFIED',final_barrier_seconds=time.monotonic()-started if final else (old or {}).get('final_barrier_seconds'),
               report_commit_sha256=file_hash(root/'report-commit.json'),independent_full_SHA=True,
               prior_contexts=[*(old or {}).get('prior_contexts',[]),*([old['identity']] if old and old['identity']!=context.identity else [])])
    value['analysis_payload']=payload_coverage(context.rows,{k:v.get('analysis_payload') for k,v in units.items()})
    durable_json(index,value);return value


def payload_coverage(rows,payloads):
    coverage={}
    for target in sorted({r['target'] for r in rows}):
        entries=[payloads.get(r['key']) or {} for r in rows if r['target']==target]
        coverage[target]=dict(expected=len(entries),working_images=sum(v.get('working_image')=='VERIFIED' for v in entries),
                              xy_logits=sum(v.get('xy_logits')=='VERIFIED' for v in entries),
                              logits_not_recorded=sum(v.get('xy_logits')=='NOT_RECORDED_IN_UNIT' for v in entries))
    return coverage


def shutdown_readiness(root,*,context,live_identity,expected_identity,active_jobs,pending_commands,coordinator_active):
    """Pure gate check. Never sends poweroff, resumes jobs or extends deadlines."""
    root=Path(root);conditions={};reason=[]
    conditions['identity']=live_identity==expected_identity and bool(expected_identity) and all(expected_identity.get(k) for k in ('server_id','workspace_id','boot_id','source_hash','host','host_key_sha256'))
    conditions['quiescent']=active_jobs==[] and pending_commands==[] and coordinator_active is False
    journal=root/'publication-journal.json';conditions['publication']=not journal.exists() or read_json(journal).get('state')=='COMMITTED'
    conditions['pending']=not any(not (p.parent/'accepted.json').exists() for p in (root/'pending').glob('*/prepared.json'))
    try:
        report=strict_report(root,True);conditions['report']=report['completed_units']==report['expected_units'] and report['expected_units']==len(context.rows)
        from czi_route.core import TARGETS
        conditions['three_channels']=all({r['target'] for r in context.rows if r['scene_id']==s}==set(TARGETS) for s in {r['scene_id'] for r in context.rows})
        index=read_json(root/'return-index.json');conditions['return']=index['identity']==context.identity and index['state']=='RETURN_VERIFIED' and index.get('independent_full_SHA') is True and index.get('report_commit_sha256')==file_hash(root/'report-commit.json') and set(index['units'])==set(context.index)
        if conditions['return']:
            for key,value in index['units'].items():
                folder=root/'units'/key
                for n,h in value['files'].items():R.checked(folder,n,h)
                exported=value.get('export');require(exported is not None,'XV_RETURN_CHANGED','Нет проверенного обязательного экспорта.')
                destination=root/relative(exported['directory']);require(file_hash(destination/'return-manifest.json')==exported['manifest_sha256'],'XV_RETURN_CHANGED','Изменён export manifest.')
                verify_export(destination,identity=context.identity)
        conditions['server_full_SHA']=True
    except Exception as error:
        conditions['server_full_SHA']=False;reason.append(getattr(error,'code',str(error)))
    allowed=all(conditions.values())
    return dict(schema='compass.xy-volume-shutdown-readiness/1',ready=allowed,conditions=conditions,reasons=reason,
                action='NONE',poweroff_executed=False,requires_owner_bound_existing_gate=True,checked_at=time.time())
