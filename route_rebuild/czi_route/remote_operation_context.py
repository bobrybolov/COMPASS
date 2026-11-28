"""Additive context gate for new dispatch; legacy jobs remain viewable."""
from pathlib import Path
from .core import atomic_json
from .operation_context import OperationContext,CAPABILITY
from .remote_contracts import require,digest,read_json


def capable(client):
    client.bound()
    require({CAPABILITY,'FROZEN_OPERATION_INPUT_V1'}<=set(client.snapshot.get('capabilities',[])),'OPERATION_CONTEXT_UNSUPPORTED',
            'Сервер не поддерживает независимый контекст проектов. Обновите отдельную серверную сборку перед новой передачей. Просмотр и получение прежних заданий доступны.')


def create(spec,*,server,workspace,source,scope=None):
    scope=scope or {};cid=spec['command_id'];target=scope.get('target');generation=scope.get('generation')
    return OperationContext.create(project_id=spec['project_id'],operation=spec['operation'],input_commit=spec['payload_artifact'],
        recipe=dict(source_hash=source,**({'input_snapshot_sha256':spec['expected_input_sha256']} if 'expected_input_sha256' in spec else {})),target=target,generation=generation,
        authority=dict(id=workspace,epoch=1,server_id=server,workspace_id=workspace),source_hash=source,
        project_revision=spec['expected_revision'],run_id=scope.get('run_id',cid),command_id=cid,attempt_id=str(__import__('uuid').uuid5(__import__('uuid').NAMESPACE_URL,'compass-attempt:'+cid)),
        parameters=dict(payload_artifact=spec['payload_artifact'],**({'input_snapshot_sha256':spec['expected_input_sha256']} if 'expected_input_sha256' in spec else {})),runtime=dict(role='SERVER_DISPATCH',server_id=server,workspace_id=workspace,profile_ids=spec.get('profile_ids',[spec.get('profile_id')])))


def attach(client,spec):
    capable(client);scope_file=client.cache/'operation-inputs'/(spec['payload_artifact']+'.json')
    scope=read_json(scope_file) if scope_file.exists() else {}
    if scope:require(scope['project_id']==spec['project_id'],'OPERATION_PROJECT','Пакет подготовлен для другого проекта.')
    p=client.command_path(spec['command_id'])
    if p.exists():
        previous=read_json(p)['payload']
        # A saved legacy command is retried byte-for-byte after reconciliation.
        if 'operation_context' in previous:spec['operation_context']=previous['operation_context']
        return spec
    spec['operation_context']=create(spec,server=client.expected_server,workspace=client.expected_workspace,source=client.expected_source,scope=scope).to_dict()
    return spec


def validate(spec,store):
    context=spec.get('operation_context')
    if context is None:
        require(store.test_fixtures,'OPERATION_CONTEXT_REQUIRED','Новая операция требует адресованного контекста проекта.');return None
    c=OperationContext.read(context,changing=True)
    require(c['project_id']==spec['project_id'] and c['origin_project_id']==spec['project_id']
        and c['operation']==spec['operation'] and c['command_id']==spec['command_id']
        and c['input_commit']==spec['payload_artifact'] and c['source_hash']==store.source_hash
        and c['authority']==dict(id=store.identity['workspace_id'],epoch=1,server_id=store.identity['server_id'],workspace_id=store.identity['workspace_id'])
        and c['recipe']==dict(source_hash=store.source_hash,**({'input_snapshot_sha256':spec['expected_input_sha256']} if 'expected_input_sha256' in spec else {})) and c['runtime'].get('profile_ids')==spec.get('profile_ids',[spec.get('profile_id')]),
        'OPERATION_CONTEXT_MISMATCH','Проект, входы, authority или source операции не совпали.')
    require(c['parameters'].get('input_snapshot_sha256')==spec.get('expected_input_sha256'),'OPERATION_INPUT_BINDING','Не совпал frozen input проекта.')
    return c


def validate_request(context,request):
    if context is None:return
    target=request.get('target');generation=request.get('generation') or request.get('generation_id')
    require(target is None or target==context['target'],'OPERATION_TARGET','Канал не совпал с контекстом.')
    require(generation is None or context['generation']==generation,'OPERATION_GENERATION','Поколение не совпало с контекстом.')
