"""Local VM backing-space admission and a separate, bounded storage watcher.

This changes no model, optimizer, numerical profile, training dose or input.
The existing immutable plan and tensor checkpoint remain authoritative.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from .core import RouteError,atomic_json,file_hash

GIB=1024**3


def read(path):return json.loads(Path(path).read_text())


def profile():
    path=Path.home()/'.local/share/compass-czi63x/real_training_execution_storage.json'
    if not path.exists():
        raise RouteError('TRAIN_STORAGE_PROFILE_REQUIRED','Не подтверждён физический диск хранения Ubuntu.')
    value=read(path)
    if value.get('schema')!='czi-route.local-vm-storage/1' or not Path(value['backing_pool_guest_path']).is_dir():
        raise RouteError('TRAIN_STORAGE_PROFILE_REQUIRED','Физическое хранилище Ubuntu недоступно.')
    return value


def require_storage(project_directory,base_checkpoint,run_directory=None):
    cfg=profile();project_directory=Path(project_directory)
    budget=Path(base_checkpoint).stat().st_size*27+2*GIB
    retained=0
    if run_directory:
        run_directory=Path(run_directory)
        for target in ('488_soma','647_soma','DAPI_nucleus'):
            folder=run_directory/target
            for p in (folder/'checkpoint_history').glob('*.json'):
                d=read(p);payload=(folder/d['file']).resolve()
                if not payload.is_relative_to(folder.resolve()):
                    raise RouteError('TRAIN_STORAGE_PATH','Неверный путь контрольной точки.')
                if payload.is_file():retained+=payload.stat().st_size
            model=folder/'last_model.pt'
            if model.is_file():retained+=model.stat().st_size
    required=max(5*GIB,budget-retained)
    native=shutil.disk_usage(project_directory).free
    backing=shutil.disk_usage(cfg['backing_pool_guest_path']).free
    if min(native,backing)<required:
        raise RouteError('TRAIN_STORAGE_CAPACITY',
            f'Для оставшегося обучения нужно {required/GIB:.1f} ГиБ. '
            f'В Ubuntu свободно {native/GIB:.1f} ГиБ, на физическом диске ВМ {backing/GIB:.1f} ГиБ.',
            required_bytes=required,native_free=native,backing_free=backing)
    return dict(state='READY',required_additional_bytes=required,native_free=native,backing_free=backing,
                profile=cfg,previous_plan_not_modified=True)


def owned(directory):
    p=Path(directory)/'owner.lock'
    if not p.exists():return False
    with p.open('rb') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return True
    return False


def request_storage_pause(directory,reason):
    directory=Path(directory)
    with (directory/'control.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        old=read(directory/'control.json')
        if old['intent']!='RUN':return False
        atomic_json(directory/'control.json',dict(intent='PAUSE',sequence=old['sequence']+1,
                                                reason=reason))
    return True


def watch(directory):
    directory=Path(directory).resolve();cfg=profile();started=time.monotonic()
    out=directory/'storage_guard.json';lock=(directory/'storage_guard.lock').open('a+b')
    try:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return 0
        expected=file_hash(directory/'plan.json')
        while time.monotonic()-started<604800:
            native=shutil.disk_usage(directory).free
            try:backing=shutil.disk_usage(cfg['backing_pool_guest_path']).free
            except OSError:backing=None
            value=dict(state='MONITORING',pid=os.getpid(),at=time.time(),native_free=native,
                backing_free=backing,physical_floor_bytes=8*GIB,native_floor_bytes=GIB,
                plan_sha256=expected,watcher_source_sha256=file_hash(Path(__file__)))
            if file_hash(directory/'plan.json')!=expected:
                request_storage_pause(directory,'STORAGE_GUARD_PLAN_CHANGED');value['state']='PAUSE_REQUESTED_PLAN_CHANGED'
            elif backing is None or backing<8*GIB or native<GIB:
                request_storage_pause(directory,'PHYSICAL_STORAGE_RESERVE');value['state']='PAUSE_REQUESTED_LOW_STORAGE'
            if not owned(directory) and time.monotonic()-started>30:
                value['state']='TRAINING_NOT_ACTIVE';atomic_json(out,value);return 0
            atomic_json(out,value)
            time.sleep(5)
        request_storage_pause(directory,'STORAGE_GUARD_TIME_LIMIT')
        atomic_json(out,dict(state='TIME_LIMIT_PAUSE_REQUESTED',pid=os.getpid(),at=time.time()))
        return 0
    finally:lock.close()


def launch_storage_guard(directory):
    directory=Path(directory).resolve();cfg=profile()
    old=read(directory/'control.json');unit='compass-real-store-'+directory.name+'-s'+str(old['sequence'])
    env=dict(os.environ)
    env.setdefault('XDG_RUNTIME_DIR','/run/user/'+str(os.getuid()))
    env.setdefault('DBUS_SESSION_BUS_ADDRESS','unix:path='+env['XDG_RUNTIME_DIR']+'/bus')
    command=['systemd-run','--user','--unit='+unit,'--collect','--property=RuntimeMaxSec=604800',
        '--setenv=PYTHONPATH='+str(Path(__file__).resolve().parents[1]),
        sys.executable,'-B','-m','czi_route.real_training_storage','--run',str(directory)]
    result=subprocess.run(command,env=env,capture_output=True,text=True,timeout=30)
    if result.returncode:
        request_storage_pause(directory,'STORAGE_GUARD_START_FAILED')
        raise RouteError('TRAIN_STORAGE_GUARD_START','Защита физического хранилища не запустилась; запрошена пауза.',reason=result.stderr)
    receipt=dict(unit=unit,at=time.time(),plan_sha256=file_hash(directory/'plan.json'),profile=cfg,
                 source_sha256=file_hash(Path(__file__)),mode='RESOURCE_ONLY_NO_NUMERICAL_CHANGE')
    atomic_json(directory/'storage_guard_launches'/(str(old['sequence'])+'.json'),receipt)
    return receipt


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--run',type=Path,required=True)
    raise SystemExit(watch(parser.parse_args().run))
