"""Independent owner-held watcher. Starts only after an explicit saved policy."""
from argparse import ArgumentParser
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from . import experiment_onboarding as O
from .core import RouteError
from .remote_contracts import RemoteError
from .xy_volume_acceptance import durable_json


def start_application(path, configuration, *, reconcile_only=False):
    from .learning_application import launch
    return launch(path,configuration=configuration,reconcile_only=reconcile_only)


def run(root, *, once=False, start=start_application, interval=4):
    root=Path(root)
    stop=False
    def stopped(*_):
        nonlocal stop
        stop=True
    signal.signal(signal.SIGTERM,stopped)
    with O.lock(root,'watcher') as base:
        activity=base/'watcher.json'
        try:
            while not stop:
                auth=O.authority(root)
                durable_json(activity,dict(state='RUNNING',updated=time.time(),policy=(auth or {}).get('id')))
                try:
                    result=O.tick(root,start=start)
                except (OSError,RemoteError,RouteError) as error:
                    durable_json(activity,dict(state='WAIT',updated=time.time(),
                        reason=getattr(error,'code',None),message=str(error)))
                    if once or getattr(error,'code',None) in ('ONBOARDING_AUTHORITY_CHANGED','HOST_KEY_MISMATCH'):
                        return
                else:
                    if auth and auth['intent']=='CANCEL' and O.settled(result,auth):
                        return
                if once or not auth or auth['intent']!='CANCEL' and time.time()>=auth['execution']['deadline']:
                    return
                end=time.monotonic()+interval
                while not stop and time.monotonic()<end:
                    time.sleep(.2)
        finally:
            durable_json(activity,dict(state='STOPPED',updated=time.time()))


def launch(root):
    """Do not attach to any application process or to the display lifecycle."""
    base=O.folder(root)
    O.context(root,writing=True)
    with O.lock(root,'launch'):
        try:
            with O.lock(root,'watcher'):
                pass
        except RouteError as error:
            if error.code!='ONBOARDING_BUSY':
                raise
            return
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),PYTHONNOUSERSITE='1',
                 OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='2')
        env.pop('PYTHONHOME',None)
        with (base/'watcher.log').open('ab') as log:
            subprocess.Popen([sys.executable,'-B','-m','czi_route.experiment_onboarding_worker',str(Path(root).resolve())],
                             stdin=subprocess.DEVNULL,stdout=log,stderr=log,env=env,start_new_session=True)


if __name__=='__main__':
    p=ArgumentParser()
    p.add_argument('experiment',type=Path)
    p.add_argument('--once',action='store_true')
    args=p.parse_args()
    try:
        run(args.experiment,once=args.once)
    except RouteError as error:
        if error.code!='ONBOARDING_BUSY':
            raise
