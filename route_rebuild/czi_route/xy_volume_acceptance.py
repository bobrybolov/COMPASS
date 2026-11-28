"""Durable pending units and crash-recoverable single-writer batch publication."""
import os,shutil,time
from pathlib import Path
from czi_route import xy_volume_runtime as R,xy_volume_workflow as W
from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route.remote_contracts import read_json,digest,relative,require,new_id
from .xy_volume_execution_context import supports


def sync(path):
    path=Path(path);fd=os.open(path,os.O_RDONLY|(os.O_DIRECTORY if path.is_dir() else 0))
    try:os.fsync(fd)
    finally:os.close(fd)


def durable_json(path,value):atomic_json(path,value);sync(path);sync(Path(path).parent)


def strict_unit(path,*,reuse_verification=False):
    # Reject extra GT/diagnostic payload names before opening their bytes.
    from .xy_qc_diagnostics import ASSEMBLED_FILES
    value=read_json(path)
    allowed={'profile.json','runtime.json','diagnostics.json','objects.jsonl','nodes.json','candidates.json','labels_core.ome.tif','observation_support.ome.tif','image.ome.tif',
             'input/input.json','input/commit.json','input/labels.ome.tif','input/image.ome.tif','input/observation_support.ome.tif'}
    if value.get('grid',{}).get('extent')=='OBSERVED_CONTEXT':allowed.add('labels_context.ome.tif')
    qc=set(ASSEMBLED_FILES)
    if set(value.get('files',{}))&qc:
        require(value.get('target') in TARGETS and qc<=set(value['files']),'XV_RETURN_CLOSURE','Неполная или чужая QC-диагностика.')
        allowed|=qc
    require(set(value.get('files',{}))==allowed,'XV_RETURN_CLOSURE','Незамкнутый native unit или лишний PROJECT payload.')
    if supports(R.read,'strict'):return R.read(path,strict=not reuse_verification)
    signature=R._read_signature(path);value=R._read(Path(path),False)
    require(signature==R._read_signature(path),'XV_CHANGED','Legacy unit изменился во время строгой проверки.')
    return value


def analysis_payload(path,unit):
    """Report evidence actually committed to a verified native unit."""
    from .xy_qc_diagnostics import ASSEMBLED_FILES
    files=unit['files']
    if set(ASSEMBLED_FILES)&set(files):
        require(set(ASSEMBLED_FILES)<=set(files),'XV_RETURN_CLOSURE','Неполная QC-диагностика.')
        from .analysis_sources import _xy_unit
        from .analysis_xy_qc_contracts import diagnostics
        keys={k:unit[k] for k in ('project_id','scene_id','target')}
        diagnostics({**keys,**_xy_unit(path,unit)},arrays=False)
        return dict(working_image='VERIFIED',xy_logits='VERIFIED')
    return dict(working_image='VERIFIED',xy_logits='NOT_RECORDED_IN_UNIT')


def _verify_pending(folder,context,*,contents=True):
    v=read_json(folder/'prepared.json');require(v['schema']=='compass.xy-volume-pending/1' and v['identity']==context.identity,
          'XV_PENDING_BINDING','Pending другого run/source/input generation.')
    require(read_json(folder/'prepared-commit.json')==dict(sha256=file_hash(folder/'prepared.json')),'XV_PENDING_CHANGED','Повреждён pending commit.')
    unit=folder/'unit'
    if contents and unit.exists():
        require({str(p.relative_to(unit)) for p in unit.rglob('*') if p.is_file()}==set(v['files']),'XV_PENDING_CHANGED','Незамкнутый pending unit.')
        for n,h in v['files'].items():R.checked(unit,n,h)
        context.unit_binding(context.row(v['key']),strict_unit(unit/'unit.json'))
    return v


def prepare_received(root,receipt,received=None,*,context=None,unit_keys=None,boundary=lambda:None,max_pending_bytes=2*1024**3):
    from .xy_volume_execution_context import ExecutionContext
    from czi_route.remote_receive import safe_path
    root=Path(root);context=context or ExecutionContext(root);context.validate(root)
    received=Path(received) if received else root/'returns'
    ordered=[context.row(k) for k in unit_keys] if unit_keys else context.rows
    prepared=[]
    for item in receipt['units']:
        boundary();context.validate(root)
        require(type(item['ordinal']) is int and 0<=item['ordinal']<len(ordered),'XV_RETURN_BINDING','Чужая ordinal результата.')
        row=ordered[item['ordinal']]
        require(row['scene_id']==item['scene_id'] and row['target']==item['target'],'XV_RETURN_BINDING','Чужая scene/target результата.')
        if not item['received']:
            if item['server_state'] in ('FAILED','BLOCKED','CANCELLED'):
                error=item.get('error');error=error if isinstance(error,dict) else dict(message=str(error))
                value=dict(code=error.get('code','REMOTE_'+item['server_state']),message=error.get('message',str(error)),state=item['server_state'])
                errors=root/'pending-errors';path=errors/(row['key']+'.json')
                if not path.exists() or read_json(path)!=value:durable_json(path,value)
            continue
        found=[a for a in item['requested'] if Path(a['export_path']).name=='unit.json']
        if not found:continue
        require(len(found)==1,'XV_RETURN_BINDING','Неоднозначный unit manifest.')
        path=safe_path(received,found[0]['export_path']);unit=strict_unit(path);context.unit_binding(row,unit)
        if found[0].get('sha256'):require(file_hash(path)==found[0]['sha256'],'XV_RETURN_CHANGED','Unit отличается от receipt.')
        manifest={n:file_hash(path.parent/n) for n in (*unit['files'],'unit.json','commit.json')}
        folder=root/'pending'/row['key'];published=root/'units'/row['key']
        if (published/'commit.json').exists():
            require(all((published/n).is_file() and file_hash(published/n)==h for n,h in manifest.items()),'XV_RETURN_CHANGED','Другой SHA по принятому ключу.')
            continue
        if (folder/'prepared-commit.json').exists():
            old=_verify_pending(folder,context);require(old['files']==manifest,'XV_RETURN_CHANGED','Повторный receipt содержит другие байты.')
            prepared.append(old);continue
        pending_bytes=sum(p.stat().st_size for p in (root/'pending').rglob('*') if p.is_file()) if (root/'pending').exists() else 0
        size=sum((path.parent/n).stat().st_size for n in manifest)
        require(pending_bytes+size<=max_pending_bytes,'XV_BACKPRESSURE','Pending budget исчерпан; сначала публикация.')
        staging=folder/'unit';staging.mkdir(parents=True,exist_ok=True)
        for n,h in manifest.items():
            source=path.parent/relative(n);dest=staging/n
            require(not source.is_symlink(),'XV_RETURN_CHANGED','Ссылка вместо файла результата.')
            dest.parent.mkdir(parents=True,exist_ok=True)
            if dest.exists():require(file_hash(dest)==h,'XV_RETURN_CHANGED','Неполная копия содержит другие байты.')
            else:
                temp=dest.with_name('.'+dest.name+'.copy');shutil.copyfile(source,temp);sync(temp)
                require(file_hash(temp)==h,'XV_RETURN_CHANGED','Ошибка копирования pending.');temp.replace(dest)
            sync(dest)
        for directory in sorted([staging,*[p for p in staging.rglob('*') if p.is_dir()]],key=lambda p:-len(p.parts)):sync(directory)
        strict_unit(staging/'unit.json')
        value=dict(schema='compass.xy-volume-pending/1',key=row['key'],identity=context.identity,files=manifest,bytes=size,
                   prepared_at=time.time(),receipt_sha256=digest(item),ordinal=item['ordinal'],state='PREPARED')
        durable_json(folder/'prepared.json',value);durable_json(folder/'prepared-commit.json',dict(sha256=file_hash(folder/'prepared.json')))
        prepared.append(value)
    return prepared


def pending(root,context):
    values=[]
    for p in (Path(root)/'pending').glob('*/prepared-commit.json'):
        value=_verify_pending(p.parent,context,contents=False)
        if not (p.parent/'accepted.json').exists():values.append(value)
    return sorted(values,key=lambda v:context.index[v['key']])


def publish_prepared(root,prepared=None,*,context=None,boundary=lambda:None,force=False,maximum_wait=120,crash=lambda stage:None):
    from .xy_volume_execution_context import ExecutionContext
    root=Path(root);context=context or ExecutionContext(root);context.validate(root)
    journal=root/'publication-journal.json';recovering=journal.exists() and read_json(journal).get('state')!='COMMITTED'
    if journal.exists() and not recovering:
        committed=read_json(journal)
        for item in committed['units']:
            accepted=root/'pending'/item['key']/'accepted.json'
            if not accepted.exists():durable_json(accepted,dict(publication_id=committed['id'],report_commit_sha256=committed['report_commit_sha256']))
    if recovering:
        value=read_json(journal);require(value['identity']==context.identity,'XV_PUBLICATION_BINDING','Журнал другого input generation.')
    else:
        values=prepared if prepared is not None else pending(root,context)
        values=sorted({v['key']:v for v in values}.values(),key=lambda v:context.index[v['key']])[:16]
        has_errors=any((root/'pending-errors').glob('*.json'))
        if not values and not has_errors:return None
        if not force and len(values)<16 and not has_errors and time.time()-min(v['prepared_at'] for v in values)<min(120,maximum_wait) and context.deadline()-time.time()>10:return None
        boundary();context.validate(root)
        value=dict(schema='compass.xy-volume-publication/1',id=new_id(),identity=context.identity,state='PREPARED',units=values,
                   errors={p.name:read_json(p) for p in (root/'pending-errors').glob('*.json')},created_at=time.time())
        if journal.exists():
            previous=read_json(journal);durable_json(root/'publication-history'/(previous['id']+'.json'),previous)
        durable_json(journal,value);crash('JOURNAL_PREPARED')
    def install():
        value['state']='INSTALLING';durable_json(journal,value)
        for item in value['units']:
            folder=root/'pending'/item['key'];_verify_pending(folder,context)
            dest=root/'units'/item['key'];dest.parent.mkdir(exist_ok=True)
            if dest.exists():
                require(all((dest/n).is_file() and file_hash(dest/n)==h for n,h in item['files'].items()),'XV_RETURN_CHANGED','Destination имеет другие файлы.')
            else:
                (folder/'unit').replace(dest);sync(dest.parent);sync(folder)
            strict_unit(dest/'unit.json');W.clear_error(root,item['key']);crash('UNIT_INSTALLED')
        for name,error in value['errors'].items():durable_json(root/'errors'/name,error)
        value['state']='REPORT_PENDING';durable_json(journal,value);crash('BEFORE_REPORT')
    kwargs=dict(verification=context.verification) if context.verification and supports(W.publish_change,'verification') else {}
    report=W.publish_change(root,install,**kwargs)
    for name in ('report.json','report.csv','report-summary.csv','report.html','report-commit.json'):sync(root/name)
    sync(root);crash('REPORT_COMMITTED')
    value['state']='COMMITTED';value['report_commit_sha256']=file_hash(root/'report-commit.json');value['committed_at']=time.time();durable_json(journal,value)
    for item in value['units']:durable_json(root/'pending'/item['key']/'accepted.json',dict(publication_id=value['id'],report_commit_sha256=value['report_commit_sha256']))
    for name,error in value['errors'].items():
        path=root/'pending-errors'/name
        if path.exists() and read_json(path)==error:path.unlink();sync(path.parent)
    crash('ACCEPTED');W.read_report(root/'report.json',**(dict(verification=context.verification) if supports(W.read_report,'verification') else {}))
    return report


def recover(root,*,context=None):return publish_prepared(root,context=context,force=True)
