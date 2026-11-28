"""Persisted authority and content addresses for M07a."""
import math
from pathlib import Path

from .analysis_contracts import file_binding, identity, read
from .remote_contracts import require, sha256

POLICY = 'compass.experiment-onboarding-policy/1'
QUEUE = 'compass.experiment-onboarding-queue/1'
SOURCE = 'compass.experiment-onboarding-analysis-source/1'
MiB = 1024**2
GiB = 1024**3
DEFAULT_RESOURCES = dict(max_jobs=3, receive_workers=2, high_bytes=8*GiB, low_bytes=4*GiB,
                         reserve_bytes=4*GiB)
LOCAL_APPLICATION = identity({'mode':'LOCAL_M10D'})


def configuration(path):
    ref = file_binding(Path(path).expanduser())
    require(ref['bytes']<=1024*1024,'ONBOARDING_CONNECTION','Выберите сохранённый профиль сервера.')
    cfg = read(ref['path'])
    require(cfg.get('mode') in ('SSH','LOOPBACK_TEST') and all(isinstance(cfg.get(k),str) and cfg[k]
            for k in ('expected_server','expected_workspace','token_file')),
            'ONBOARDING_CONNECTION','Требуется проверенный профиль COMPASS.')
    keys = ('mode','expected_server','expected_workspace')
    endpoint = {k:cfg[k] for k in keys}
    if cfg['mode']=='SSH':
        from .remote_connection import pinned_key_lines
        ssh=cfg['ssh']
        pinned_key_lines(ssh)
        endpoint['ssh']={k:ssh[k] for k in ('host','user','ssh_port','api_port','host_key_fingerprint')}
    else:
        from urllib.parse import urlsplit
        url=urlsplit(cfg.get('url',''))
        require(url.scheme=='http' and url.hostname in ('127.0.0.1','::1','localhost') and url.port
                and not(url.username or url.password or url.path.strip('/') or url.query or url.fragment),
                'ONBOARDING_CONNECTION','Тестовый профиль принимает локальный адрес.')
        endpoint['url']=cfg['url']
    require(file_binding(ref['path'])==ref,'ONBOARDING_CONNECTION_CHANGED','Профиль сервера изменился во время проверки.')
    return ref, identity(endpoint)


def resource_limits(value):
    require(set(value)==set(DEFAULT_RESOURCES) and all(type(v) is int for v in value.values())
            and 1<=value['max_jobs']<=8 and 1<=value['receive_workers']<=4
            and 0<value['low_bytes']<value['high_bytes']<=100*GiB
            and value['reserve_bytes']>=64*MiB,'ONBOARDING_RESOURCES',
            'Задайте число заданий, резерв и нижний/верхний пороги диска.')
    return value


def execution(value):
    require(set(value)=={'policy_id','endpoint','deadline','resources'} and type(value['deadline']) in (float,int)
            and math.isfinite(value['deadline']) and value['deadline']>0,
            'ONBOARDING_AUTHORITY','Неверное основание серверного применения.')
    for k in ('policy_id','endpoint'):
        sha256(value[k])
    resource_limits(value['resources'])
    return value


def addresses(experiment, project, target, item, prep, release, environment):
    """The project is stable across experiment membership and factorial revisions."""
    # Source row includes either the exact frozen SYN W source id or CZI/W/Z pins.
    prediction=identity(dict(op='PREDICT',experiment=experiment,project=project,target=target,
                             environment=environment,input=item,preparation=prep,
                             model=release['weights']['sha256'],inference=release['inference'],
                             route=release['route'],engine=release['model_engine']))
    profile=(release['assembly'] or {}).get('profiles',{}).get(target)
    final=identity(dict(op='ASSEMBLE',prediction=prediction,profile=profile,release=release['id']))
    return prediction,final


def disk_gate(held,available,previous,policy,*,next_bytes=0):
    """Admission and hysteresis do not stop receiving already finished units."""
    limits=resource_limits(policy)
    blocked=held>=limits['high_bytes'] or previous and held>limits['low_bytes']
    if available<limits['reserve_bytes']+max(0,next_bytes):
        return True,'WAIT_DISK_RESERVE'
    return bool(blocked),'WAIT_RETURN_BACKLOG' if blocked else None
