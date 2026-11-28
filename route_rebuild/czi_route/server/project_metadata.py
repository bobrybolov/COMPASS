"""Compact input identity and project-owned immutable artifact references."""
import json,os
from czi_route.core import RouteError,atomic_bytes,file_hash
from czi_route.remote_contracts import RemoteError,canonical,digest,fields,input_bundle,read_json,relative,require,sha256

SCHEMA='compass.project-metadata/1'

def ensure_inputs(store,project):
    from czi_route.remote_contracts import identifier
    identifier(project)
    with store.db() as c:
        row=c.execute('SELECT id,revision FROM projects WHERE id=?',(project,)).fetchone()
        require(row is not None,'PROJECT_NOT_FOUND','Нет серверного проекта.')
        frozen=c.execute('SELECT value FROM project_input_metadata WHERE project=?',(project,)).fetchone()
        if frozen is None:
            snapshot=json.loads(c.execute('SELECT snapshot FROM projects WHERE id=?',(project,)).fetchone()[0])
            from czi_route.remote_inputs import input_snapshot_hash
            records=[r for r in snapshot['records'] if r['kind'] not in ('remote_result','remote_model')]
            value=dict(input_revision=snapshot['source_revision'],input_sha256=input_snapshot_hash(snapshot),
                       bindings_sha256=digest(records))
            c.execute('INSERT INTO project_input_metadata VALUES(?,?)',(project,canonical(value).decode()))
            clean=dict(snapshot,records=records)
            c.execute('INSERT INTO project_frozen_inputs VALUES(?,?)',(project,canonical(clean).decode()))
            for r in snapshot['records']:
                if r['kind']=='remote_result':c.execute('INSERT OR IGNORE INTO project_outputs VALUES(?,?,?)',(project,r['id'],canonical(r['value']).decode()))
        else:value=json.loads(frozen[0])
    return row,value


def metadata(store,project):
    row,value=ensure_inputs(store,project)
    with store.db() as c:
        closed=c.execute('SELECT target FROM transferred_projects WHERE project=?',(project,)).fetchone()
        staging=c.execute('SELECT state FROM handoff_imports WHERE project=?',(project,)).fetchone()
    return dict(schema=SCHEMA,id=project,project_id=project,**value,output_revision=row['revision'],revision=row['revision'],
                server_id=store.identity['server_id'],workspace_id=store.identity['workspace_id'],source_hash=store.source_hash,
                authority_state='TRANSFERRED' if closed else 'IMPORTING' if staging and staging[0]!='READY' else 'SERVER')


def input_project(store,project):
    value=metadata(store,project)
    with store.db() as c:snapshot=json.loads(c.execute('SELECT snapshot FROM project_frozen_inputs WHERE project=?',(project,)).fetchone()[0])
    return dict(id=project,revision=value['revision'],snapshot=snapshot,authority_state=value['authority_state'])


def input_refs(store,project,value):
    fields(value,('command_id','operation','input_sha256','expected_revision','files','request'))
    require(value['operation']=='ASSEMBLE_XY_3D','XV_REF_SCOPE','Refs пока допускаются только для PROJECT сборки.')
    prior=store.prior_command(value['command_id'],dict(project_id=project,**value))
    if prior is not None:return prior
    info=metadata(store,project)
    require(info['authority_state']=='SERVER' and info['input_sha256']==value['input_sha256'],'INPUT_SNAPSHOT_CHANGED','Чужой source/input binding refs.')
    require(type(value['expected_revision']) is int and value['expected_revision']>=0,'XV_REF_SCOPE','Некорректная наблюдавшаяся output revision.')
    from .batches import writable
    writable(store,project)
    require(isinstance(value['files'],dict) and 0<len(value['files'])<=10000,'XV_REF_SCOPE','Нет замкнутого manifest refs.')
    mapping={}
    for name,ref in value['files'].items():
        relative(name);fields(ref,('sha256','size_bytes','role'));sha256(ref['sha256'])
        require(type(ref['size_bytes']) is int and ref['size_bytes']>=0,'XV_REF_SCOPE','Некорректный размер ref.')
        role='NEUTRAL_INPUT' if name.startswith('neutral/') else 'ASSEMBLY_PROFILE' if name.startswith('profiles/') else None
        require(role is not None and role==ref['role'],'XV_REF_SCOPE','GT или произвольный путь не является PROJECT ref.')
        obj=store.artifact(project,ref['sha256'])
        require(obj['size_bytes']==ref['size_bytes'] and file_hash(obj['path'])==ref['sha256'],'INPUT_INTEGRITY','Повреждён зарегистрированный ref.')
        mapping[name]=ref['sha256']
    from czi_route.xy_volume_remote import expand
    from czi_route.xy_qc_diagnostics import SOURCE_FILES,source_folder,validate_source_manifest
    expand('ASSEMBLE_XY_3D',value['request'],'REAL',mapping)
    allowed=set()
    for row in value['request']['units']:
        if row.get('blockers'):continue
        name=row['task']['input'];manifest=read_json(store.artifact(project,mapping[name])['path'])
        require(manifest['project_id']==project and manifest['scene_id']==row['scene_id'] and manifest['target']==row['target']
                and manifest['role']=='PROJECT','XV_REF_SCOPE','Refs относятся к другому PROJECT input.')
        require(set(manifest['files'])=={'labels.ome.tif','image.ome.tif','observation_support.ome.tif'},'XV_GT_FIREWALL','Лишний neutral ref.')
        prefix=name.rsplit('/',1)[0]
        allowed.update([name,prefix+'/commit.json',row['task']['profile'],*[prefix+'/'+n for n in manifest['files']]])
        require(all(mapping.get(prefix+'/'+n)==h for n,h in manifest['files'].items()),'INPUT_INTEGRITY','Closure refs не совпала с input.')
        commit=read_json(store.artifact(project,mapping[prefix+'/commit.json'])['path'])
        require(commit==dict(schema='compass.xy-volume-input-commit/1',sha256=mapping[name]),'INPUT_INTEGRITY','Неверный neutral commit ref.')
        sidecar=source_folder(name)
        qc={n:str(sidecar/n) for n in SOURCE_FILES}
        if any(path in mapping for path in qc.values()):
            require(all(path in mapping for path in qc.values()),'XV_REF_SCOPE','Неполная XY-диагностика в PROJECT refs.')
            source_hash=mapping[qc['source.json']]
            try:
                source=read_json(store.artifact(project,source_hash)['path'])
                qc_commit=read_json(store.artifact(project,mapping[qc['commit.json']])['path'])
                validate_source_manifest(manifest,source,qc_commit,neutral_sha256=mapping[name],source_sha256=source_hash,
                                         field_sha256=mapping[qc['cellprob.npy']])
            except RouteError as error:
                raise RemoteError(error.code,str(error),**error.details) from error
            except ValueError as error:
                raise RemoteError('XV_REF_SCOPE','Некорректный манифест XY-диагностики.') from error
            allowed.update(qc.values())
    require(allowed==set(mapping),'XV_REF_SCOPE','Ref manifest содержит лишние файлы.')
    bundle=input_bundle(dict(schema='compass.remote-inputs/1',files=mapping,request=value['request']))
    raw=canonical(bundle);h=digest(bundle);obj=store.root/'objects'/h
    if obj.exists():require(file_hash(obj)==h,'INPUT_INTEGRITY','Повреждён CAS manifest.')
    else:atomic_bytes(obj,raw);obj.chmod(0o444)
    fd=os.open(obj.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
    with store.db() as c:
        def action():
            current=json.loads(c.execute('SELECT value FROM project_input_metadata WHERE project=?',(project,)).fetchone()[0])
            require(current['input_sha256']==value['input_sha256'],'INPUT_SNAPSHOT_CHANGED','Изменились frozen inputs до commit refs.')
            require(c.execute('SELECT 1 FROM transferred_projects WHERE project=?',(project,)).fetchone() is None,'PROJECT_AUTHORITY_TRANSFERRED','Project writer передан другому серверу.')
            c.execute('INSERT OR IGNORE INTO artifacts VALUES(?,?,?,?)',(project,h,len(raw),'input-bundle.json'))
            return dict(artifact_id=h,sha256=h,size_bytes=len(raw),schema='compass.project-artifact-refs/1',project_id=project,files=len(mapping))
        return store.command(c,value['command_id'],dict(project_id=project,**value),action)
