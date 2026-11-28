"""Reconcile only this campaign's original batch command before any upload."""
from pathlib import Path
from .core import atomic_json
from .remote_contracts import read_json,require

def reconcile_batch(client,marker,intent,project,operation,profile):
    if intent.get('reply'):return intent['reply']
    if not hasattr(client,'command_path'):return None  # declared in-process test clients
    path=client.command_path(intent['command_id'])
    if not path.exists():return None
    if getattr(client,'online',True) is False:client.connect()  # read-only identity refresh, no new command
    saved=read_json(path);payload=saved['payload']
    require(saved['path']=='/v2/batches' and payload['command_id']==intent['command_id'] and payload['project_id']==project and payload['operation']==operation and payload['profile_ids']==[profile],'XV_REMOTE_CHANGED','Неподтверждённая команда относится к другому этапу; отправка удержана.')
    require(saved['state']!='REJECTED','XV_REMOTE_REJECTED','Сервер отклонил исходную команду. Причина сохранена; новое задание не отправлено.')
    reply=saved.get('result') if saved['state']=='CONFIRMED' else client.reconcile(intent['command_id'])
    if reply.get('found') is False:reply=client.command(saved['path'],payload)
    require(reply.get('id'),'REMOTE_OUTCOME_UNKNOWN','Исходное задание ещё не удалось сверить.')
    atomic_json(Path(marker),dict(intent,reply=reply,reconciled_original_command=True));return reply
