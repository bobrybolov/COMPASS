"""Original command identity plus exact input/source binding before dispatch."""
from pathlib import Path
from czi_route import xy_volume_workflow as W
from czi_route.core import atomic_json,file_hash
from czi_route.remote_contracts import read_json,digest,require,new_id

def submit(provider,root,label,operation,files,request,*,context=None):
    client,project,profile=provider;root=Path(root);p=context.plan if context else W.plan(root);marker=root/'pipeline-intents'/(label+'.json');signature=digest(dict(operation=operation,request=request,files={n:file_hash(f) for n,f in files.items()},profile_id=profile['id']))
    require(operation in profile.get('operations',[]) and profile['environment_kind']==p['environment_kind'],'XV_CAPABILITY','Нужен проверенный профиль этой операции.')
    if marker.exists():
        intent=read_json(marker);require(intent['signature']==signature,'XV_PIPELINE_CHANGED','Изменился исходный unit intent.')
        if intent.get('reply'):return intent['reply']
    else:intent=dict(command_id=new_id(),signature=signature,operation=operation,profile_id=profile['id']);atomic_json(marker,intent)
    from czi_route.xy_volume_resume import reconcile_batch
    restored=reconcile_batch(client,marker,intent,project['id'],operation,profile['id'])
    if restored:return restored
    if context:context.boundary()
    from .xy_volume_execution_context import supports
    use_refs=operation=='ASSEMBLE_XY_3D' and context is not None and supports(client.upload_inputs,'operation')
    payload=client.upload_inputs(project['id'],files,request,**(dict(operation=operation,project_binding=project) if use_refs else {}))
    if hasattr(client,'project_revision'):revision=client.project_revision(project)
    else:
        latest=client.request('GET','/v1/projects/'+project['id'])
        from czi_route.remote_inputs import input_snapshot_hash
        require(input_snapshot_hash(latest['snapshot'])==input_snapshot_hash(project['snapshot']),'XV_PROJECT_CHANGED','Изменён source snapshot проекта.');revision=latest['revision']
    require(read_json(root/'control.json')['intent']=='RUN','XV_PAUSED','Пауза до отправки: прежний intent сохранён.')
    if context:context.boundary()
    exact=bool(context and supports(client.create_batch,'owner_deadline_utc') and 'XY_VOLUME_PIPELINE_V1' in client.snapshot.get('capabilities',[]))
    if 'wall_seconds' not in intent:
        seconds=context.remaining() if context else W.remaining_budget(root)
        if context and not exact:seconds-=int(2*getattr(client,'timeout',15)+5)
        require(seconds>=10,'XV_AUTO_LIMIT','Legacy timeout reserve не позволяет новую подачу.')
        intent=dict(intent,wall_seconds=seconds,revision=revision)
        if exact:
            intent['owner_deadline_utc']=context.deadline()
            if operation=='ASSEMBLE_XY_3D' and supports(client.create_batch,'expected_input_sha256'):
                from czi_route.remote_inputs import input_snapshot_hash
                intent['expected_input_sha256']=input_snapshot_hash(project['snapshot'])
        atomic_json(marker,intent)
    reply=client.create_batch(project['id'],operation,[profile['id']],payload,revision=intent.get('revision',revision),wall_seconds=intent['wall_seconds'],environment_kind=p['environment_kind'],command_id=intent['command_id'],unit_batch_size=1,**{k:intent[k] for k in ('owner_deadline_utc','expected_input_sha256') if k in intent})
    atomic_json(marker,dict(intent,reply=reply));return reply
