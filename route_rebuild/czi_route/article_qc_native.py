"""Join optional native object archives by the exact F02 shards and original object address."""
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from .analysis_contracts import require
from .article_intake_io import JSON_LIMIT, loads, member, safe
from .article_qc_math import close, finite


def archive_rows(root, directory, source, state, units, boundary):
    records={}
    pins={}
    for animal,p in source['projects'].items():
        numeric=p['numeric_id']
        prefix=f'datasets/{numeric}/'
        ref=source['files'][prefix+'snapshot.json']
        with member(root,ref['file']).open('rb') as stream:
            data=stream.read(JSON_LIMIT+1)
        require(len(data)<=JSON_LIMIT and sha256(data).hexdigest()==ref['sha256'],'ARTICLE_FIELD_CHECKSUM')
        snapshot=loads(data)
        require(snapshot['id']==numeric,'ARTICLE_PHOTOMETRY_BINDING')
        shards=snapshot['tables'].get('OBJECTS',{}).get('shards',[])
        binding=next((r for r in state.get('bindings',{}).get(p['project_id'],[])
                      if r['id']==p['id'] and r['numeric_id']==numeric),{})
        locator=binding.get('sources',{}).get('dataset')
        directory_source=Path(locator) if locator else None
        if directory_source and directory_source.is_dir() and not (directory_source/'tables').is_dir():
            directory_source=directory_source/'snapshot'
        with ExitStack() as stack:
            archive_path=member(directory,prefix+'objects.zip')
            if not archive_path.is_file() and directory_source and directory_source.is_file():
                archive_path=directory_source
            archive=stack.enter_context(ZipFile(archive_path)) if archive_path.is_file() else None
            if archive:
                require(len(archive.namelist())==len(set(archive.namelist())),'ARTICLE_FIELD_RECORD')
            for sh in shards:
                boundary()
                name='tables/'+sh['file']
                safe(name)
                pin=source['files'].get(prefix+name)
                path=member(root,pin['file']) if pin else member(directory,prefix+name)
                if not path.is_file() and directory_source and directory_source.is_dir():
                    path=member(directory_source,name)
                if path.is_file():
                    stream=path.open('rb')
                elif archive is not None and name in archive.NameToInfo:
                    require(archive.getinfo(name).file_size==sh['bytes'],'ARTICLE_FIELD_CHECKSUM')
                    stream=archive.open(name)
                else:
                    continue
                with stream:
                    data=stream.read(sh['bytes']+1)
                require(len(data)==sh['bytes'] and sha256(data).hexdigest()==sh['sha256'],'ARTICLE_FIELD_CHECKSUM')
                pins[prefix+name]=sh['sha256']
                lines=data.splitlines()
                require(len(lines)==sh['rows'],'ARTICLE_FIELD_RECORD')
                for line in lines:
                    r=loads(line)
                    address=animal,r['scene_id'],r['target']
                    u=units.get(address)
                    raw=r.get('fluorescence') or {}
                    require(u and r['source_unit_key']==u['unit'] and r['snapshot_id']==snapshot['snapshot_id'],
                            'ARTICLE_PHOTOMETRY_BINDING')
                    if raw.get('source_identity') is None:
                        continue
                    require(raw['source_identity']==u['source_sha'],'ARTICLE_PHOTOMETRY_BINDING')
                    obj_address=(*address,r['id'])
                    require(obj_address not in records,'ARTICLE_QC_IDS')
                    context=raw.get('context') or {}
                    records[obj_address]=dict(key=r['object_key'],background=raw.get('background') or {},
                        q_raw=context.get('q_raw_J_over_V'),digital_endpoint_fraction=context.get('digital_endpoint_fraction'),
                        detector_saturation_fraction=context.get('detector_saturation_fraction'),
                        endpoint_reason=context.get('endpoint_reason'),background_reason=r.get('background_reason'),
                        q_raw_common=(r.get('values') or {}).get('q_raw_common'),shard=sh['sha256'])
    return records,pins


def enrich(obj,source):
    if source is None:
        return
    require(obj['key']==source['key'],'ARTICLE_QC_IDS')
    for metric in ('q_raw','digital_endpoint_fraction','detector_saturation_fraction','q_raw_common'):
        value=source.get(metric)
        if finite(value):
            if finite(obj.get(metric)):
                require(close(obj[metric],value),'ARTICLE_PHOTOMETRY_BINDING')
            # Digitally bounded or missing RAW in the accepted calculation keeps its original rank eligibility.
            if metric in ('detector_saturation_fraction','q_raw_common'):
                obj[metric]=value
    obj['native_object_shard']=source['shard']
    obj['endpoint_reason']=obj.get('endpoint_reason') or source.get('endpoint_reason')
    archive=source['background']
    active=obj['background']
    old_median,new_median=archive.get('median'),active.get('median')
    if archive.get('state')=='OBSERVED' and active.get('state')=='OBSERVED':
        require(finite(old_median) and finite(new_median) and close(old_median,new_median),'ARTICLE_BACKGROUND_BINDING')
    if archive and archive.get('state')==active.get('state'):
        obj['background']={**archive,**active}
        if not obj['background'].get('reason'):
            obj['background']['reason']=archive.get('reason') or source.get('background_reason')
    elif archive and active.get('state')!='OBSERVED' and archive.get('state')!='OBSERVED':
        obj['background']={**archive,**active,'reason':active.get('reason') or archive.get('reason') or source.get('background_reason')}
