"""Immutable logical snapshots and explicit file closures for the two remote jobs."""
from __future__ import annotations
import copy,json,sqlite3
from pathlib import Path
from .core import file_hash,atomic_json
from .remote_contracts import digest,read_json,require

def snapshot(project):
    return dict(schema='compass.project-snapshot/1',project_id=project.meta('id'),title=project.meta('title'),
                specimen=project.meta('specimen'),biological_n=project.meta('biological_n'),source_revision=project.revision,
                records=[dict(kind=row[0],id=row[1],value=__import__('json').loads(row[2]))
                         for row in project.db.execute('SELECT kind,id,value FROM records ORDER BY kind,id')])

def input_snapshot_hash(value):
    return digest(dict(project_id=value['project_id'],biological_n=value['biological_n'],source_revision=value['source_revision'],
        records=[r for r in value['records'] if r['kind'] not in ('remote_result','remote_model')]))

def accept_handoff_archive(marker,manifest,reply):
    """Update only the read-only archive's authority pointer, retaining history."""
    marker=Path(marker);old=read_json(marker)
    from .server.handoff import validate_manifest
    validate_manifest(manifest)
    require(reply.get('state')=='IMPORTED_PAUSED' and reply['project_id']==manifest['project']['id']==old['project_id'] and reply.get('automatic_resume') is False,'HANDOFF_IDENTITY','Нет подтверждённого переноса этого архива.')
    target=manifest['target_identity'];history=list(old.get('handoff_history',[]))
    if not any(x['handoff_id']==manifest['handoff_id'] for x in history):
        history.append(dict(handoff_id=manifest['handoff_id'],source_identity=manifest['source_identity'],target_identity=target,source_closed_receipt_sha256=manifest['source_closed_receipt_sha256']))
    updated=dict(old,state='REMOTE_ACTIVE',server_id=target['server_id'],workspace_id=target['workspace_id'],handoff_history=history,last_handoff_acceptance=reply)
    atomic_json(marker,updated);return updated

def submit_prepared(client,project,operation,profile,payload,*,wall_seconds):
    """Refresh the result revision without accepting a changed source snapshot."""
    latest=client.request('GET','/v1/projects/'+project['id'])
    require(input_snapshot_hash(latest['snapshot'])==input_snapshot_hash(project['snapshot']),'INPUT_SNAPSHOT_CHANGED','Изменились исходные данные проекта; обновите проект перед отправкой.')
    return client.create_job(project['id'],operation,profile['id'],payload,revision=latest['revision'],wall_seconds=wall_seconds,environment_kind=profile['environment_kind'],expected_input_sha256=input_snapshot_hash(project['snapshot']))

def archive_context(directory):
    """A migrated archive is read through SQLite mode=ro, never Project's writer."""
    directory=Path(directory).resolve();marker=read_json(directory/'.remote-authority.json')
    with sqlite3.connect((directory/'project.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
        meta={k:json.loads(v) for k,v in db.execute('SELECT key,value FROM metadata')}
        records=[dict(kind=k,id=i,value=json.loads(v)) for k,i,v in db.execute('SELECT kind,id,value FROM records ORDER BY kind,id')]
    value=dict(schema='compass.project-snapshot/1',project_id=meta['id'],title=meta['title'],specimen=meta.get('specimen'),biological_n=meta['biological_n'],source_revision=meta['revision'],records=records)
    require(marker['project_id']==value['project_id'] and marker['snapshot_hash']==digest(value),'ARCHIVE_IDENTITY','Архив проекта изменился после начала переноса.')
    return dict(snapshot=value,directory=str(directory),scene_id=meta.get('setting:last_scene'),engineering_only=meta.get('validation_scope')=='ENGINEERING_GUI_TEST' or meta.get('setting:data_kind')=='SYNTHETIC_DEMONSTRATION',archive=True,
                training_manifest=meta.get('setting:real_train_input_manifest',''),checkpoint='',author_backends=meta.get('setting:author_backends'))

def scoring_inputs(snapshot_value,scene_ids,profile_path,checkpoint):
    profile=read_json(profile_path);require(profile.get('probe_set')=='FULL8','FULL8_REQUIRED','Нужен закреплённый FULL8 профиль.')
    from .compact_nomination import resolve_profile
    from .scoring_requirements import load_nominations,nomination_settings
    nomination_settings(profile)
    profile=resolve_profile(profile)
    files={'weights/cpsam_v2':Path(checkpoint)};cases=[]
    records={(r['kind'],r['id']):r['value'] for r in snapshot_value['records']}
    require(scene_ids,'SCENES_REQUIRED','Выберите сцены.')
    for id_ in scene_ids:
        load_nominations(profile,records[('scene',id_)],lambda name:Path(profile_path).resolve().parent/Path(name))
    for index,id_ in enumerate(scene_ids):
        scene=copy.deepcopy(records[('scene',id_)]);record=copy.deepcopy(records[('file',scene['file_id'])])
        from .czi import assert_source
        path=assert_source(record);observed=file_hash(path)
        require(observed==record['content_sha256']==scene['source_sha256'],'SOURCE_HASH_CHANGED','CZI не совпал с зарегистрированным источником.')
        name='raw/'+observed+'.czi';files[name]=path
        p=copy.deepcopy(profile)
        for target,settings in p['targets'].items():
            if settings.get('compact_nomination_masks'):
                original=Path(profile_path).resolve().parent/Path(settings['compact_nomination_masks']);logical='nominations/'+file_hash(original)+'.npz'
                files[logical]=original;settings['compact_nomination_masks']=logical
        record.pop('path',None)
        cases.append(dict(file=record,file_path=name,scene=scene,profile=p,window=records.get(('window',id_))))
    return files,dict(base_checkpoint='weights/cpsam_v2',cases=cases)

def training_inputs(input_path,checkpoint,seed=42):
    from .real_training_data import input_manifest,checked_file
    input_path=Path(input_path).resolve();value=input_manifest(input_path)
    files={'train/input_manifest.json':input_path,'weights/cpsam_v2':Path(checkpoint)}
    for descriptor in value['files'].values():
        path=checked_file(input_path.parent,descriptor);logical='train/'+descriptor['file']
        files[logical]=path
    require(len(value['sources'])==2 and value['CHECK_arrays_read']==0)
    request=dict(input_manifest='train/input_manifest.json',base_checkpoint='weights/cpsam_v2',seed=seed)
    return files,request

def application_inputs(path,project_id):
    """A prepared, immutable closure; arbitrary absolute paths are not accepted."""
    from .remote_contracts import fields,relative
    path=Path(path).resolve();value=read_json(path)
    fields(value,('schema','project_id','files','units','roster_sha256'))
    require(value['schema']=='compass.application-inputs/1' and value['project_id']==project_id,'APPLICATION_PROJECT_MISMATCH','Пакет относится к другому проекту.')
    files={}
    for name,item in value['files'].items():
        relative(name);fields(item,('file','sha256','size_bytes'))
        file=(path.parent/relative(item['file'])).resolve()
        require(file.is_relative_to(path.parent) and file.is_file() and not file.is_symlink() and file.stat().st_size==item['size_bytes'] and file_hash(file)==item['sha256'],'APPLICATION_INPUT_CHANGED','Изменился файл подготовленного пакета.')
        files[name]=file
    request=dict(units=value['units'],roster_sha256=value['roster_sha256'])
    from .batch_contracts import expand_units
    expand_units('APPLY_PROJECT_3D',request,'REAL',{name:value['files'][name]['sha256'] for name in files})
    return files,request

def submit_batch_prepared(client,project,operation,profiles,payload,*,wall_seconds):
    latest=client.request('GET','/v1/projects/'+project['id'])
    require(input_snapshot_hash(latest['snapshot'])==input_snapshot_hash(project['snapshot']),'INPUT_SNAPSHOT_CHANGED','Изменился исходный состав проекта.')
    return client.create_batch(project['id'],operation,[p['id'] for p in profiles],payload,revision=latest['revision'],wall_seconds=wall_seconds,environment_kind=profiles[0]['environment_kind'],expected_input_sha256=input_snapshot_hash(project['snapshot']))
