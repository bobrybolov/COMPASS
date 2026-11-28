"""Owned budget guardian survives API restart; no ML imports in this process."""
import os,signal,subprocess,sys,time
from pathlib import Path
from ..core import atomic_json
from ..remote_contracts import read_json,require
from .scheduler import process_identity

def owned_tree(pid):
    records={}
    for p in Path('/proc').iterdir():
        if not p.name.isdigit():continue
        try:
            stat=(p/'stat').read_text().split(') ',1)[1].split();rss=sum(int(line.split()[1])*1024 for line in (p/'status').read_text().splitlines() if line.startswith('VmRSS:'))
            records[int(p.name)]=dict(ppid=int(stat[1]),pgid=int(stat[2]),birth=stat[19],RSS=rss)
        except (OSError,IndexError,ValueError):continue
    selected={pid} if pid in records else set()
    while True:
        more={p for p,r in records.items() if r['ppid'] in selected}-selected
        if not more:break
        selected|=more
    return {p:records[p] for p in selected}

def signal_owned_tree(records,sig):
    groups=set()
    for pid,r in records.items():
        now=process_identity(pid)
        if now and now['birth']==r['birth']:
            try:
                pgid=os.getpgid(pid)
                if pgid==r['pgid'] and pgid!=os.getpgrp():groups.add(pgid)
            except ProcessLookupError:pass
    for pgid in sorted(groups,reverse=True):
        try:os.killpg(pgid,sig)
        except ProcessLookupError:pass

def main():
    request_path=Path(sys.argv[1]);request=read_json(request_path);attempt=Path(request['attempt']);folder=Path(request['folder'])
    lease_fd=int(os.environ.pop('COMPASS_RESOURCE_LEASE_FD'));os.fstat(lease_fd)
    atomic_json(attempt/'owner.json',process_identity(os.getpid()))
    env=dict(os.environ)
    from ..batch_contracts import execution_scope
    from ..xy_volume_remote import OPERATIONS as VOLUME_OPS
    volume=execution_scope(request['operation'],request['request']) in VOLUME_OPS
    if request['environment_kind']=='REAL':env['CUDA_VISIBLE_DEVICES']=request['profile']['gpu_uuid'] if request['profile'].get('device')=='cuda' else ''
    overlay=Path(__file__).resolve().parents[3]/'dependencies/cellpose-native'
    if overlay.exists():env['PYTHONPATH']=env.get('PYTHONPATH','')+os.pathsep+str(overlay)
    python=request['profile']['python']
    with (attempt/'worker.log').open('ab') as log:
        child=subprocess.Popen([python,'-B','-m','czi_route.server.worker',str(request_path)],env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,pass_fds=(lease_fd,))
        atomic_json(attempt/'child.json',process_identity(child.pid));reason=None
        exhausted=None;last_heartbeat=0
        while child.poll() is None:
            now=time.time()
            try:
                rss=sum(int(line.split()[1])*1024 for line in Path('/proc',str(child.pid),'status').read_text().splitlines() if line.startswith('VmRSS:'))
            except OSError:rss=0
            tree=owned_tree(child.pid) if volume else None
            if tree is not None:rss=sum(r['RSS'] for r in tree.values())
            if now-last_heartbeat>=1:
                atomic_json(attempt/'heartbeat.json',dict(at=now,child_pid=child.pid,RSS_bytes=rss,deadline=request['deadline'],stop_reason=reason));last_heartbeat=now
            if now>request['deadline'] or time.monotonic()>request['deadline_monotonic'] or rss>request['admission']['budget']['max_RSS_bytes']:
                if exhausted is None:
                    exhausted=time.monotonic();reason='SERVER_RSS_BUDGET' if rss>request['admission']['budget']['max_RSS_bytes'] else 'SERVER_BUDGET'
                    atomic_json(folder/'intent.json',dict(intent='PAUSE',fence=request['fence'],reason=reason))
            if exhausted is not None and time.monotonic()>exhausted+60:
                reason='SERVER_HARD_BUDGET'
                if tree is not None:signal_owned_tree(tree,signal.SIGTERM)
                else:os.killpg(child.pid,signal.SIGTERM)
                try:child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    if tree is not None:signal_owned_tree(tree,signal.SIGKILL)
                    else:os.killpg(child.pid,signal.SIGKILL)
                    child.wait(timeout=5)
                if tree is not None:signal_owned_tree(tree,signal.SIGKILL)
                break
            time.sleep(.2)
    worker=attempt/'worker_terminal.json'
    if worker.exists() and child.returncode==0:
        terminal=read_json(worker)
    else:terminal=dict(state='FAILED',error=dict(code=reason or 'WORKER_EXIT_WITHOUT_RECEIPT',exit_code=child.returncode))
    if terminal['state']=='PAUSED' and (time.time()>=request['deadline'] or time.monotonic()>=request['deadline_monotonic']):reason=reason or 'SERVER_BUDGET'
    if terminal['state']=='PAUSED':reason=reason or 'OWNER_PAUSE'
    if terminal['state']=='CANCELLED':reason=reason or 'OWNER_CANCEL'
    atomic_json(attempt/'heartbeat.json',dict(at=time.time(),child_pid=child.pid,child_exit=child.returncode,RSS_bytes=0,deadline=request['deadline'],stop_reason=reason))
    terminal.update(fence=request['fence'],runner_exit=time.time())
    atomic_json(attempt/'terminal.json',terminal)
    os.close(lease_fd)
    return 0

if __name__=='__main__':raise SystemExit(main())
