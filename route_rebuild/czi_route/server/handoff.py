"""Closed logical handoff: one source tombstone, one bound destination, no live DB."""
from __future__ import annotations
import base64,copy,json,os,time,zlib
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import RemoteError,digest,canonical,fields,identifier,read_json,relative,require,sha256
from .batches import Batches,ACTIVE,writable

SCHEMA='compass.closed-handoff/1'
MAX_MANIFEST_BYTES=256*1024**2

def manifest_envelope(manifest):
    raw=canonical(manifest);require(len(raw)<=MAX_MANIFEST_BYTES,'HANDOFF_MANIFEST_TOO_LARGE','Слишком большой logical manifest.')
    return dict(schema='compass.handoff-envelope/1',encoding='zlib+base64',size_bytes=len(raw),sha256=digest(manifest),data=base64.b64encode(zlib.compress(raw)).decode('ascii'))

def unpack_envelope(value):
    fields(value,('schema','encoding','size_bytes','sha256','data'))
    require(value['schema']=='compass.handoff-envelope/1' and value['encoding']=='zlib+base64' and type(value['size_bytes']) is int and 0<value['size_bytes']<=MAX_MANIFEST_BYTES,'HANDOFF_ENVELOPE','Некорректный bounded manifest.')
    try:
        encoded=base64.b64decode(value['data'],validate=True);decoder=zlib.decompressobj();raw=decoder.decompress(encoded,value['size_bytes']+1)
        require(len(raw)==value['size_bytes'] and decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail,'HANDOFF_ENVELOPE','Неполный/слишком большой manifest.')
        manifest=json.loads(raw);require(digest(manifest)==value['sha256'],'HANDOFF_ENVELOPE','Не совпал logical manifest SHA.')
    except (ValueError,zlib.error,TypeError) as error:raise RemoteError('HANDOFF_ENVELOPE','Повреждён manifest envelope.') from error
    return manifest

def recovery_path(name):
    return name.startswith(('fields/','prediction/','scoring/','adaptive/')) or name=='fixture-state.json' or name.startswith('training/') and ('/checkpoints/' in name or name.endswith('/latest.json'))

def validate_manifest(value):
    fields(value,('schema','handoff_id','project','source_identity','target_identity','source_hash','source_closed_receipt',
                  'source_closed_receipt_sha256','artifacts','recovery','prepared_train','resume_class_cache','batches','legacy_jobs'))
    require(value['schema']==SCHEMA);identifier(value['handoff_id'])
    for identity in (value['source_identity'],value['target_identity']):
        fields(identity,('server_id','workspace_id'))
        for v in identity.values():identifier(v)
    require(value['source_identity']!=value['target_identity'],'HANDOFF_SAME_WORKSPACE','Нужен другой workspace.')
    require(digest(value['source_closed_receipt'])==value['source_closed_receipt_sha256'],'HANDOFF_IDENTITY','Повреждён close receipt.')
    require(value['source_closed_receipt']['project_id']==value['project']['id'] and value['source_closed_receipt']['target_identity']==value['target_identity'],'HANDOFF_IDENTITY','Close receipt относится к другому проекту/получателю.')
    hashes={}
    for item in value['artifacts']:
        fields(item,('sha256','size_bytes','name'));sha256(item['sha256'])
        require(type(item['size_bytes']) is int and item['size_bytes']>=0 and isinstance(item['name'],str))
        if item['sha256'] in hashes:require(hashes[item['sha256']]==item['size_bytes'])
        hashes[item['sha256']]=item['size_bytes']
    for record in value['recovery']:
        fields(record,('batch_id','unit_key','files','source_profile_sha256'));identifier(record['batch_id']);sha256(record['unit_key'])
        if record['source_profile_sha256'] is not None:sha256(record['source_profile_sha256'])
        for name,h in record['files'].items():
            relative(name);require(recovery_path(name),'HANDOFF_FILE_SCOPE','Недопустимый recovery path.');require(h in hashes)
    for name,h in value['prepared_train'].items():
        relative(name);require(name.startswith('prepared-train/') and h in hashes,'HANDOFF_FILE_SCOPE','Недопустимый TRAIN cache path.')
    for name,h in value['resume_class_cache'].items():
        relative(name);require(name.startswith(('resume-class-qualifications/','resume-qualification-evidence/')) and name.endswith('.json') and h in hashes,'HANDOFF_FILE_SCOPE','Недопустимый class-qualification cache path.')
    return hashes

def export(store,value):
    fields(value,('command_id','project_id','target_identity'))
    prior=store.prior_command(value['command_id'],value)
    if prior is not None:return prior
    fields(value['target_identity'],('server_id','workspace_id'))
    for v in value['target_identity'].values():identifier(v)
    require(value['target_identity']!=store.identity,'HANDOFF_SAME_WORKSPACE','Получатель должен быть другим workspace.')
    with store.mutex:
        project=store.project(value['project_id']);writable(store,project['id'])
        jobs=store.list_jobs(project['id'])
        require(all(j['state'] in ('SUCCEEDED','FAILED','PAUSED','CANCELLED','INTERRUPTED') for j in jobs),'HANDOFF_NOT_QUIESCENT','Сначала нужна подтверждённая остановка всех заданий.')
        from .scheduler import alive
        for job in jobs:
            if not job['attempt']:continue
            attempt=store.root/'jobs'/job['id']/'attempts'/job['attempt']
            for name in ('owner.json','child.json'):
                path=attempt/name
                require(not path.exists() or not alive(read_json(path),attempt),'HANDOFF_NOT_QUIESCENT','Исходный процесс ещё жив.')
        batches=Batches(store).list(project['id']);recovery=[];prepared={};datasets=set();class_cache={}
        for batch in batches:
            dispatches={d['id']:d for d in batch['dispatches']}
            for unit in batch['units']:
                if unit['state'] in ('DONE','BLOCKED','CANCELLED'):continue
                d=dispatches.get(unit['dispatch']);mapping={}
                if d and d['job']:
                    root=store.root/'jobs'/d['job']/'units'/unit['key']
                    for path in sorted(root.rglob('*')) if root.exists() else []:
                        if not path.is_file():continue
                        name=str(path.relative_to(root))
                        if not recovery_path(name):continue
                        require(not path.is_symlink(),'HANDOFF_FILE_SCOPE','Symlink не переносится.')
                        artifact=store.register_output(project['id'],path,'handoff-recovery/'+unit['key']+'/'+name);mapping[name]=artifact['sha256']
                if not mapping:mapping=copy.deepcopy(unit['definition'].get('resume_files',{}))
                for name,h in mapping.items():
                    relative(name);require(recovery_path(name),'HANDOFF_FILE_SCOPE','Недопустимый recovery path.')
                    artifact=store.artifact(project['id'],h)
                    if name.endswith('/latest.json'):datasets.add(read_json(artifact['path']).get('dataset_sha256'))
                profile_hash=batch['spec']['profile_hashes'].get(d['profile']) if d else unit['definition'].get('resume_profile_sha256')
                if mapping:recovery.append(dict(batch_id=batch['id'],unit_key=unit['key'],files=mapping,source_profile_sha256=profile_hash))
        cache=store.root/'prepared-train'
        if cache.exists():
            for dataset in cache.glob('*/dataset.json'):
                if file_hash(dataset) not in datasets:continue
                for path in sorted(dataset.parent.rglob('*')):
                    if path.is_file():
                        name=str(path.relative_to(store.root));artifact=store.register_output(project['id'],path,'handoff-cache/'+name);prepared[name]=artifact['sha256']
        for path in (store.root/'resume-class-qualifications').glob('*.json'):
            certificate=read_json(path)
            if certificate.get('source_hash')!=store.source_hash:continue
            evidence=(store.root/certificate['evidence_file']).resolve()
            require(evidence.is_relative_to(store.root) and evidence.is_file() and file_hash(evidence)==certificate['evidence_sha256'],'GPU_EVIDENCE_CHANGED','Изменился сохранённый class certificate.')
            for source in (path,evidence):
                name=str(source.relative_to(store.root));artifact=store.register_output(project['id'],source,'handoff-cache/'+name);class_cache[name]=artifact['sha256']
        with store.db() as c:artifacts=[dict(sha256=r['hash'],size_bytes=r['size'],name=r['name']) for r in c.execute('SELECT * FROM artifacts WHERE project=? ORDER BY hash',(project['id'],))]
        proof=dict(project_id=project['id'],source_identity=store.identity,target_identity=value['target_identity'],closed_at=time.time(),jobs=[dict(id=j['id'],state=j['state'],attempt=j['attempt'],fence=j['fence']) for j in jobs])
        manifest=dict(schema=SCHEMA,handoff_id=value['command_id'],project=project,source_identity=store.identity,target_identity=value['target_identity'],source_hash=store.source_hash,
                      source_closed_receipt=proof,source_closed_receipt_sha256=digest(proof),artifacts=artifacts,recovery=recovery,prepared_train=prepared,resume_class_cache=class_cache,batches=batches,
                      legacy_jobs=[j for j in jobs if j['spec']['operation']!='EXECUTE_UNITS'])
        validate_manifest(manifest)
        folder=store.root/'handoffs'/value['command_id'];folder.mkdir(parents=True,exist_ok=True)
        path=folder/'manifest.json';atomic_json(path,manifest)
        artifact=store.register_output(project['id'],path,'handoff-manifest.json')
        with store.db() as c:
            def action():
                c.execute('INSERT INTO transferred_projects VALUES(?,?,?)',(project['id'],canonical(value['target_identity']).decode(),artifact['sha256']))
                store.event(c,project['id'],'PROJECT_AUTHORITY_CLOSED',dict(handoff_id=value['command_id'],target=value['target_identity'],manifest_sha256=artifact['sha256']))
                return dict(state='SOURCE_CLOSED',handoff_id=value['command_id'],project_id=project['id'],manifest=artifact,target_identity=value['target_identity'])
            return store.command(c,value['command_id'],value,action)

def prepare_import(store,value):
    fields(value,('command_id',),('manifest','manifest_envelope'));require(('manifest' in value)!=('manifest_envelope' in value),'HANDOFF_ENVELOPE','Нужен один вариант manifest.')
    manifest=value['manifest'] if 'manifest' in value else unpack_envelope(value['manifest_envelope']);validate_manifest(manifest)
    require(manifest['target_identity']==store.identity,'HANDOFF_TARGET_MISMATCH','Пакет привязан к другому серверу/workspace.')
    prior=store.prior_command(value['command_id'],value)
    if prior is not None:return prior
    project=manifest['project']['id'];identifier(project)
    with store.mutex:
        with store.db() as c:old=c.execute('SELECT manifest FROM handoff_imports WHERE project=?',(project,)).fetchone();exists=c.execute('SELECT id FROM projects WHERE id=?',(project,)).fetchone()
        if exists:require(old is not None and json.loads(old[0])==manifest,'HANDOFF_PROJECT_EXISTS','Получатель уже содержит другой проект.')
        else:store.import_project(dict(command_id=digest(dict(handoff=value['command_id'],stage='PROJECT')),snapshot=manifest['project']['snapshot']))
        with store.db() as c:
            def action():
                c.execute('INSERT OR IGNORE INTO handoff_imports VALUES(?,?,?)',(project,canonical(manifest).decode(),'STAGING'))
                return dict(state='STAGING',project_id=project,manifest_sha256=digest(manifest),objects=len(manifest['artifacts']))
            return store.command(c,value['command_id'],value,action)

def finalize_import(store,value):
    fields(value,('command_id','project_id','profile_ids'))
    require(isinstance(value['profile_ids'],list) and value['profile_ids'])
    prior=store.prior_command(value['command_id'],value)
    if prior is not None:return prior
    with store.mutex:
        with store.db() as c:row=c.execute('SELECT * FROM handoff_imports WHERE project=?',(value['project_id'],)).fetchone()
        require(row is not None,'HANDOFF_NOT_PREPARED','Сначала подготовьте перенос.')
        manifest=json.loads(row['manifest']);objects=validate_manifest(manifest)
        require(not manifest['batches'] or manifest['source_hash']==store.source_hash,'HANDOFF_SOURCE_INCOMPATIBLE','Продолжение партий другой версии требует отдельной миграции; исторические данные не перепривязываются.')
        profiles={p['id']:p for p in store.profiles()};require(all(i in profiles for i in value['profile_ids']),'PROFILE_NOT_CONFIGURED','Не найден профиль получателя.')
        eligible={}
        for old in manifest['batches']:
            eligible[old['id']]=[i for i in value['profile_ids'] if profiles[i]['environment_kind']==old['spec']['environment_kind'] and old['spec']['operation'] in profiles[i]['operations']]
            require(eligible[old['id']],'HANDOFF_OPERATION_PROFILE_REQUIRED','Нет карты получателя для одной из сохранённых операций.',operation=old['spec']['operation'])
        for h,size in objects.items():
            item=store.artifact(value['project_id'],h)
            require(item['size_bytes']==size and file_hash(item['path'])==h,'HANDOFF_INCOMPLETE','Не все объекты перенесены целиком.')
        for name,h in {**manifest['prepared_train'],**manifest['resume_class_cache']}.items():
            target=store.root/relative(name);require(target.resolve().is_relative_to(store.root.resolve()) and not target.is_symlink())
            target.parent.mkdir(parents=True,exist_ok=True);source=store.artifact(value['project_id'],h)['path']
            if target.exists():require(file_hash(target)==h,'HANDOFF_FILE_CONFLICT','Другой TRAIN cache уже существует.')
            else:os.link(source,target)
        batches=Batches(store);created=[]
        recovery={(r['batch_id'],r['unit_key']):r for r in manifest['recovery']}
        for old in manifest['batches']:
            spec=old['spec'];project=store.project(value['project_id'])
            target_hashes={digest(profiles[i]) for i in eligible[old['id']]}
            new=dict(schema='compass.batch/1',command_id=digest(dict(handoff=manifest['handoff_id'],batch=old['id'])),project_id=project['id'],operation=spec['operation'],profile_ids=eligible[old['id']],
                     payload_artifact=spec['payload_artifact'],wall_seconds=spec['wall_seconds'],environment_kind=spec['environment_kind'],expected_revision=project['revision'],unit_batch_size=spec.get('unit_batch_size',4),initial_intent='PAUSE')
            reply=batches.create(new,restoring=True);current=batches.get(reply['id']);bykey={u['key']:u for u in current['units']}
            for unit in old['units']:
                require(unit['key'] in bykey,'HANDOFF_UNIT_IDENTITY','Изменился семантический состав партии.')
                definition=copy.deepcopy(bykey[unit['key']]['definition'])
                for field in ('archived_recovery_files','cache_disposition'):
                    if field in unit['definition']:definition[field]=copy.deepcopy(unit['definition'][field])
                record=recovery.get((old['id'],unit['key']))
                if record:
                    same_profile=record['source_profile_sha256'] in target_hashes
                    if spec['operation'] in ('APPLY_PROJECT_3D','COMPARE_ABC','SUITABILITY_RANK3') and not same_profile:
                        definition['archived_recovery_files']=record['files']
                        definition['cache_disposition']='NEW_RUNTIME_INCOMPLETE_UNIT_RESTARTS_IN_NEW_GENERATION'
                    else:
                        definition['resume_files']=record['files'];definition['resume_profile_sha256']=record['source_profile_sha256']
                state='DONE' if unit['state']=='DONE' else 'BLOCKED' if unit['state']=='BLOCKED' else 'CANCELLED' if unit['state']=='CANCELLED' else 'PAUSED'
                with store.db() as c:c.execute('UPDATE batch_units SET definition=?,state=?,result=?,error=? WHERE batch=? AND key=?',(canonical(definition).decode(),state,canonical(unit['result']).decode() if unit['result'] else None,canonical(unit['error']).decode() if unit['error'] else None,reply['id'],unit['key']))
            atomic_json(store.root/'batches'/reply['id']/'parent_handoff.json',dict(handoff_id=manifest['handoff_id'],source_identity=manifest['source_identity'],source_batch=old['id'],source_spec=spec,source_hash_matches=manifest['source_hash']==store.source_hash))
            created.append(reply['id'])
        folder=store.root/'handoffs'/manifest['handoff_id'];folder.mkdir(parents=True,exist_ok=True);atomic_json(folder/'source_history.json',manifest)
        with store.db() as c:
            def action():
                c.execute("UPDATE handoff_imports SET state='READY' WHERE project=?",(value['project_id'],))
                return dict(state='IMPORTED_PAUSED',project_id=value['project_id'],batch_ids=created,source_hash_matches=manifest['source_hash']==store.source_hash,legacy_jobs_archived=len(manifest['legacy_jobs']),automatic_resume=False)
            return store.command(c,value['command_id'],value,action)
