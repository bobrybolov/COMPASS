"""Verified raw relocation, separately recorded from scientific revisions."""
import copy,uuid
from pathlib import Path
from .core import RouteError,identity
from .czi import source_identity
from .dependency_graph import file_receipt


def prepare_relocation(record,path,cancel=None):
    if not record or not record.get('content_sha256'):raise RouteError('SOURCE_HASH_REQUIRED','Без зарегистрированного SHA нельзя подтвердить переезд источника.')
    path=Path(path).expanduser().resolve();receipt=file_receipt(path,record['content_sha256'],cancel=cancel)
    if receipt['state']!='VERIFIED':raise RouteError('SOURCE_RELOCATION_MISMATCH','Новый файл не подтверждён как прежние bytes; источник не заменён.',reason=receipt['reason'])
    replacement=copy.deepcopy(record);replacement.update(path=str(path),identity=receipt['identity'])
    return dict(schema='czi-route.source-relocation/1',command_id=str(uuid.uuid4()),file_id=record['id'],before=record,
        replacement=replacement,verified_sha256=receipt['sha256'],verified_bytes=receipt['bytes'],raw_bytes_changed=False,
        scientific_revision_changed=False,downstream_recompute_requested=False)


def commit_relocation(project,request):
    if request.get('schema')!='czi-route.source-relocation/1':raise RouteError('SOURCE_RELOCATION_SCHEMA','Неизвестная версия переезда источника.')
    previous=project.get('source_locator',request['command_id'])
    if previous:
        if previous!=request:raise RouteError('SOURCE_LOCATOR_COMMAND_CONFLICT','Та же команда имеет другое содержимое.')
        return previous
    if project.get('file',request['file_id'])!=request['before']:raise RouteError('SOURCE_LOCATOR_REVISION_CONFLICT','Регистрация источника изменилась; повторите проверку.')
    replacement=request['replacement']
    if source_identity(Path(replacement['path']))!=replacement['identity']:raise RouteError('SOURCE_CHANGED','Файл изменился после проверки bytes; locator не принят.')
    if replacement['content_sha256']!=request['verified_sha256'] or request['before']['content_sha256']!=request['verified_sha256']:
        raise RouteError('SOURCE_RELOCATION_MISMATCH','SHA исходника не совпадает с подтверждением.')
    project.put_many([('file',request['file_id'],replacement),('source_locator',request['command_id'],request)])
    return request
