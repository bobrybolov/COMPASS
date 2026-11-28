"""Durable local launch intent: reconcile a lost acknowledgement before replay."""
import fcntl,os,subprocess,time
from pathlib import Path
from .core import atomic_json
from .remote_contracts import read_json,require,RemoteError,digest


def service(unit,system,env):
    try:
        r=subprocess.run(['systemctl']+([] if system else ['--user'])+['show',unit,'-p','LoadState','-p','ActiveState'],
            capture_output=True,text=True,env=env,timeout=3)
    except (OSError,subprocess.TimeoutExpired):return None
    fields=dict(line.split('=',1) for line in r.stdout.splitlines() if '=' in line)
    if fields.get('LoadState')=='not-found':return False
    if r.returncode:return None
    if fields.get('ActiveState') in ('active','activating','reloading','deactivating'):return True
    if fields.get('ActiveState') in ('inactive','failed'):return False
    return None


def dispatch(root,command,active,env):
    """Caller has already selected the exact phase/sequence and immutable entry."""
    root=Path(root);path=root/'dispatch-intent.json'
    with (root/'dispatch.lock').open('a+b') as owner:
        fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        old=read_json(path) if path.exists() else None
        if old:
            state=service(old['active']['unit'],old['active']['system'],env)
            require(state is not None,'LEARNING_LAUNCH_UNKNOWN','Состояние прежнего сервиса неизвестно. Повторная отправка удерживается.')
            require(not state,'LEARNING_ALREADY_RUNNING','Прежний сервис ещё работает.')
            # A proven terminal service permits a new control sequence only.
            require(old['active']['unit']!=active['unit'] and old['signature']!=digest(dict(command=command,active=active)),'LEARNING_LAUNCH_RECONCILED',
                'Прежняя попытка завершилась. Нажмите «Продолжить этот запуск» для явного продолжения.')
        value=dict(signature=digest(dict(command=command,active=active)),active=active,at=time.time(),state='LAUNCHING')
        atomic_json(path,value);atomic_json(root/'active-operation.json',active)
        try:r=subprocess.run(command,capture_output=True,text=True,env=env,timeout=30)
        except (OSError,subprocess.TimeoutExpired) as error:
            value.update(state='OUTCOME_UNKNOWN',error=type(error).__name__);atomic_json(path,value)
            raise RemoteError('LEARNING_LAUNCH_UNKNOWN','Ответ на запуск не получен. Прежний сервис будет сверен перед продолжением.') from error
        value.update(state='ACKNOWLEDGED' if r.returncode==0 else 'REJECTED',exit_code=r.returncode,message=r.stderr[-2000:]);atomic_json(path,value)
        require(r.returncode==0,'LEARNING_LAUNCH','Ubuntu не подтвердила запуск; сохранённая попытка доступна в мониторе.',reason=r.stderr[-2000:])
        return r
