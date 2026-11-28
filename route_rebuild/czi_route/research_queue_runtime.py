"""One finite background queue worker, one child at a time, no CHECK reader."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import shutil
import sys
import time

from .core import RouteError, atomic_json
from . import grouped_run as group, research_queue as api
from .process import execute_worker


def _execute(request, progress=None):
    root=Path(request['study_directory']).resolve()
    plan, _, state=api.validate_study(root,execution=True)
    with api.owner(root):
        state=api.read_state(root)
        if state['state'] in ('COMPLETE','CANCELLED','TIME_LIMIT','FAILED','PLANNING_ONLY'):
            return state
        started=time.monotonic()
        limit=min(plan['wall_seconds'],max(0,plan['deadline_unix']-time.time()))
        current_nice=os.getpriority(os.PRIO_PROCESS,0)
        if current_nice<10:os.nice(10-current_nice)
        state['runtime']=dict(pid=os.getpid(),CPU_threads=1,nice=os.getpriority(os.PRIO_PROCESS,0),
            concurrency=1,profile=api.PROFILE,execution='SYN_ONLY',CHECK_access='FORBIDDEN')
        def save(event):
            published=api.publish(root,state,event)
            for key in ('schema','generation','previous','event','at','plan_sha256'):
                state[key]=published[key]
        def stop_intent():
            intent=group.read(root/'control.json')['intent']
            if intent=='CANCEL':return 'CANCELLED'
            if time.time()>=plan['deadline_unix'] or time.monotonic()-started>=limit:return 'TIME_LIMIT'
            if intent=='PAUSE':return 'PAUSED'
            return None
        def stopped(reason):
            if reason in ('CANCELLED','TIME_LIMIT'):
                # The parent may be idle after PAUSE or a lost transport. An
                # acknowledgement requires the original child lock, never a
                # second ML dispatch or merely changing the parent label.
                for cell in selected:
                    row=state['cells'][cell['key']]
                    child=api.child_root(root,cell)
                    if child is None:
                        if row['run_id'] is not None or row['model'] is not None:
                            raise RouteError('RESEARCH_QUEUE_CHILD_MISSING','Исходный child пропал; отмена не подтверждена.')
                        row.update(state=reason,error='QUEUE_'+reason+'_BEFORE_START')
                        continue
                    child_plan=api.validate_child(root,cell,child,execution=True)
                    if row['run_id'] not in (None,child_plan['run_id']) or child.name!=child_plan['run_id']:
                        raise RouteError('RESEARCH_QUEUE_CHILD_BINDING','Исходный child UUID заменён; отмена не подтверждена.')
                    try:
                        with api.owner(child):
                            status=group.read(child/'run.json')
                            if (child/'result/manifest.json').exists():
                                model=api.verified_model(root,cell,child)
                                if row['model'] not in (None,model):
                                    raise RouteError('RESEARCH_QUEUE_MODEL_CHANGED','Сохранённая модель изменилась.')
                                if status['state']!='COMPLETE':atomic_json(child/'run.json',dict(status,state='COMPLETE',phase='COMPLETE'))
                                row.update(state='ENGINEERING_MODEL_FROZEN',run_id=child.name,model=model,error=None)
                            else:
                                if row['model'] is not None:
                                    raise RouteError('RESEARCH_QUEUE_MODEL_MISSING','Сохранённая модель пропала; пересчёт запрещён.')
                                # CANCEL latches the same UUID for both terminal
                                # causes; TIME_LIMIT stays explicit in status.
                                group.control(child,'CANCEL')
                                terminal=status['state'] if status['state'] in ('FAILED','CANCELLED','TIME_LIMIT') else reason
                                atomic_json(child/'run.json',dict(status,state=terminal,
                                    queue_stop_reason=reason,queue_terminal_acknowledged_at=time.time()))
                                row.update(state=terminal,run_id=child.name,phase=status['phase'],
                                    updates=status['updates'],checkpoint_generation=status.get('checkpoint_generation'),error='QUEUE_'+reason)
                    except RouteError as error:
                        if error.code!='RESEARCH_QUEUE_OWNED':raise
                        group.control(child,'CANCEL')
                        state.update(state='RECOVERY_REQUIRED',active_cell=cell['key'],error=error.as_dict())
                        save('CHILD_STOP_REQUESTED_ACK_PENDING');return state
            state.update(state=reason,active_cell=None,error=None)
            save(reason)
            return state
        selected=[c for c in plan['cells'] if c['selected'] and c['executable']]
        reason=stop_intent()
        if reason:return stopped(reason)
        if not selected:
            state.update(state='PLANNING_ONLY',active_cell=None);save('NO_EXECUTABLE_SELECTION');return state
        # This lock serializes research queues across output directories. It
        # does not claim to preempt unrelated product jobs or qualify T35.
        resource=Path.home()/'.cache/czi-route-research-cpu.lock'
        resource.parent.mkdir(parents=True,exist_ok=True)
        if resource.is_symlink():raise RouteError('RESEARCH_QUEUE_RESOURCE','Ссылка вместо resource lock запрещена.')
        with resource.open('a+b') as stream:
            waiting=False
            while True:
                reason=stop_intent()
                if reason:return stopped(reason)
                try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB);break
                except BlockingIOError:
                    if not waiting:
                        state.update(state='RUNNING',active_cell=None,resource_state='WAITING_RESEARCH_CPU');save('WAITING_RESOURCE');waiting=True
                    time.sleep(.1)
            state['resource_state']='ACQUIRED'
            for cell in selected:
                reason=stop_intent()
                if reason:return stopped(reason)
                row=state['cells'][cell['key']]
                child=api.child_root(root,cell)
                if child is not None:
                    child_plan=api.validate_child(root,cell,child,execution=True)
                    if row['run_id'] not in (None,child_plan['run_id']) or child.name!=child_plan['run_id']:
                        raise RouteError('RESEARCH_QUEUE_CHILD_BINDING','Исходный child UUID заменён; автоматический повтор запрещён.')
                    try:
                        with api.owner(child):
                            if (child/'result/manifest.json').exists():
                                candidate=api.verified_model(root,cell,child)
                                if row['model'] is not None and row['model']!=candidate:
                                    raise RouteError('RESEARCH_QUEUE_MODEL_CHANGED','Сохранённая модель изменилась; переисполнение запрещено.')
                                old_status=group.read(child/'run.json')
                                if old_status['state']!='COMPLETE':
                                    atomic_json(child/'run.json',dict(old_status,state='COMPLETE',phase='COMPLETE'))
                    except RouteError as error:
                        if error.code!='RESEARCH_QUEUE_OWNED':raise
                        state.update(state='RECOVERY_REQUIRED',error=error.as_dict(),active_cell=cell['key'])
                        save('CHILD_STILL_OWNED_NO_REPLAY');return state
                    if (child/'result/manifest.json').exists():
                        model=api.verified_model(root,cell,child)
                        if row['model'] is not None and row['model']!=model:
                            raise RouteError('RESEARCH_QUEUE_MODEL_CHANGED','Сохранённая модель изменилась; старый ledger не перезаписывается.')
                        row.update(state='ENGINEERING_MODEL_FROZEN',run_id=child.name,model=model,error=None)
                        state.update(active_cell=None,state='RUNNING');save('COMPLETE_CHILD_RECONCILED_WITHOUT_EXECUTION');continue
                    if row['model'] is not None:
                        raise RouteError('RESEARCH_QUEUE_MODEL_MISSING','Ранее замороженная модель пропала; пересчёт запрещён.')
                elif row['run_id'] is not None or row['model'] is not None:
                    raise RouteError('RESEARCH_QUEUE_CHILD_MISSING','Зарегистрированный child пропал; повтор с новым UUID запрещён.')
                if child is None:
                    used=sum(p.stat().st_size for p in root.rglob('*') if p.is_file())
                    if used>=plan['resources']['max_bytes'] or shutil.disk_usage(root).free<64*1024**2:
                        raise RouteError('RESEARCH_QUEUE_DISK_BUDGET','Исчерпан отдельный дисковый бюджет исследования.')
                    remaining=int(min(limit-(time.monotonic()-started),plan['deadline_unix']-time.time()))-2
                    if remaining<1:return stopped('TIME_LIMIT')
                    child=group.create_run(root/'bound_plan',root/'jobs'/str(cell['index']).zfill(2),
                        cell['scenario_id'],cell['target'],cycles=plan['cycles'],wall_seconds=remaining)
                    api.validate_child(root,cell,child,execution=True)
                child_status=group.read(child/'run.json')
                if child_status['state'] in ('CANCELLED','TIME_LIMIT'):
                    row.update(state=child_status['state'],run_id=child.name)
                    return stopped(child_status['state'])
                row.update(state='RUNNING',run_id=child.name,error=None)
                state.update(state='RUNNING',active_cell=cell['key']);save('CHILD_START_OR_SAME_UUID_RESUME')
                group.control(child,'RUN')
                child_started=time.monotonic();last_progress=None;last_disk_check=child_started
                sent='RUN'
                def tick():
                    nonlocal sent,last_progress,last_disk_check
                    reason=stop_intent()
                    intent='CANCEL' if reason=='CANCELLED' else ('PAUSE' if reason else 'RUN')
                    if intent!=sent:
                        group.control(child,intent);sent=intent
                    status=group.read(child/'run.json')
                    signature=(status['state'],status['phase'],tuple(sorted(status['updates'].items())))
                    if signature!=last_progress:
                        row.update(phase=status['phase'],updates=status['updates'],checkpoint_generation=status.get('checkpoint_generation'))
                        save('CHILD_PROGRESS');last_progress=signature
                        if progress:
                            done=sum(c['state']=='ENGINEERING_MODEL_FROZEN' for c in state['cells'].values())
                            progress(done,len(selected),cell['key']+' · '+status['phase'])
                    if time.monotonic()-last_disk_check>=5:
                        last_disk_check=time.monotonic()
                        if sum(p.stat().st_size for p in root.rglob('*') if p.is_file())>api.DISK_LIMIT:
                            group.control(child,'PAUSE')
                            raise RouteError('RESEARCH_QUEUE_DISK_BUDGET','Достигнут дисковый бюджет. Запрошена пауза; фактический checkpoint проверяется перед продолжением.')
                failure=None
                try:
                    execute_worker(sys.executable,dict(operation='grouped_training',run_directory=str(child)),
                        child/'queue-transport',timeout=max(1,limit-(time.monotonic()-started))+20,tick=tick)
                except Exception as error:failure=error
                # publish() replaces the state copy; reacquire the current row.
                row=state['cells'][cell['key']]
                row['observed_worker_seconds']+=time.monotonic()-child_started
                status=group.read(child/'run.json')
                row.update(phase=status['phase'],updates=status['updates'],checkpoint_generation=status.get('checkpoint_generation'))
                if (child/'result/manifest.json').exists():
                    row.update(state='ENGINEERING_MODEL_FROZEN',model=api.verified_model(root,cell,child),error=None)
                    state['active_cell']=None;save('ENGINEERING_MODEL_FROZEN')
                else:
                    reason=stop_intent()
                    if reason or status['state'] in ('PAUSED','CANCELLED','TIME_LIMIT'):
                        terminal=reason or status['state'];row['state']=terminal;return stopped(terminal)
                    row.update(state='FAILED',error=str(failure or status.get('error','CHILD_RESULT_MISSING')))
                    state.update(state='RECOVERY_REQUIRED',error=row['error']);save('CHILD_ENDED_NO_AUTOMATIC_RETRY');return state
            state.update(state='COMPLETE',active_cell=None,error=None);save('SELECTED_BATCH_COMPLETE')
            return state


def execute(request, progress=None):
    try:
        return _execute(request,progress)
    except Exception as error:
        root=Path(request['study_directory'])
        try:
            api.validate_study(root)
            with api.owner(root):
                state=api.read_state(root)
                if state['state'] not in ('COMPLETE','CANCELLED','TIME_LIMIT'):
                    state.update(state='RECOVERY_REQUIRED',error=getattr(error,'code',type(error).__name__)+': '+str(error))
                    api.publish(root,state,'ERROR_NO_AUTOMATIC_RETRY')
        except Exception:
            # A busy owner or corrupt source must never be overwritten.
            pass
        raise
