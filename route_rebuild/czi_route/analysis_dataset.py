"""Owner-confirmed dataset analysis, bounded resumable computation and publication."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from contextlib import contextmanager
import argparse
import fcntl
import gzip
import importlib.metadata
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import sys
import time

from . import analysis as A
from .analysis_contracts import (TARGETS, RouteError, atomic_bytes, atomic_json, canonical, check_binding,
                                 commit, file_binding, file_hash, identity, iter_rows, read, require,
                                 sealed, verify_commit, verify_sealed, application_scope)
from .analysis_scene_review import read_review_state, require_review

SCHEMA = 'compass.dataset-analysis-snapshot/1'
REQUEST = 'compass.dataset-analysis-request/1'
PINS = ('analysis_dataset.py','analysis_dataset_math.py','analysis_dataset_units.py','analysis_dataset_collect.py',
        'analysis_dataset_upstream.py','analysis_dataset_abc.py','analysis_native.py','analysis_native_domains.py','analysis_domains.py',
        'analysis_features.py','analysis_clusters.py','analysis_cluster_worker.py','analysis_feature_io.py',
        'analysis_contrasts.py','analysis_model_pairs.py','analysis_cross_channel.py','measurement_guard.py',
        'analysis_dataset_supplements.py','analysis_qc.py','analysis_xy_qc.py','analysis_xy_qc_contracts.py','xy_check_abc.py')


@contextmanager
def _writer(path):
    with Path(path).open('a+b') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RouteError('DATASET_RUNNING','Для этого каталога уже работает сводка.') from error
        yield


def _runtime():
    code=Path(__file__).parent
    return dict(code={name:file_hash(code/name) for name in PINS},Python=list(sys.version_info[:3]),
                versions={name:importlib.metadata.version(name)
                          for name in ('numpy','scipy','tifffile','aicspylibczi')})


def source_inventory(source, cohort_id=None):
    source=Path(source).resolve(strict=True);plan,ledger,status=A.read_run(source)
    state=read_review_state(source,plan['id'])
    require(state and state['state']=='QC_REVIEW_CONFIRMED','WAIT_QC_REVIEW','Подтвердите состав сцен AF488.')
    cohort=require_review(source,plan,cohort_id=cohort_id)
    units=plan['units'];scenes={u['scene_id'] for u in units}
    targets=application_scope(units)
    require(units and all(u['role']=='PROJECT' for u in units) and len({u['generation_id'] for u in units})==1
            and {(u['scene_id'],u['target']) for u in units}=={(s,t) for s in scenes for t in targets}
            and len(units)==len(scenes)*len(targets),
            'DATASET_PROJECT_ROSTER','Нужно одно полное поколение PROJECT со всеми заявленными каналами.')
    require(set(cohort['included_scenes'])<=scenes and {r['scene_id'] for r in cohort['scene_rows']}==scenes,
            'DATASET_PROJECT_ROSTER','QC относится к другому составу сцен.')
    synthetic=all(u['environment_kind']=='SYNTHETIC' for u in units)
    require(synthetic or (cohort.get('owner_acceptance') is True and
                          all(u['environment_kind']!='SYNTHETIC' for u in units)),
            'DATASET_OWNER_QC','Для реального PROJECT нужен подтверждённый владельцем состав.')
    declared=A.declared_gaps(plan,ledger)
    missing=[dict(unit_key=u['key'],scene_id=u['scene_id'],target=u['target'],
                  reason=u.get('reason') or ledger['units'][u['key']].get('reason') or ledger['units'][u['key']]['state'])
             for u in units if u['key'] not in declared
             and (u['state']!='READY' or ledger['units'][u['key']]['state']!='DONE')]
    return plan,cohort,state,dict(scenes=sorted(scenes),units=len(units),synthetic=synthetic,
        source_state=status['state'],missing=missing,declared_missing=declared,
        commits={u['key']:ledger['units'][u['key']].get('commit_id') for u in units})


def durable_rename(source,target):
    os.rename(source,target)
    fd=os.open(Path(target).parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def _input_pins(source, plan, inventory, boundary=lambda:None):
    """Read independently committed primary/optional inputs, never a future writer."""
    unit_files={};cross_files={};input_files={}
    groups=defaultdict(list)
    for u in plan['units']:
        boundary();key=u['key'];path=source/'units'/key
        groups[u['analysis_group'],u['scene_id']].append(key)
        if key in inventory['declared_missing']:
            require(not (path/'commit.json').exists(),'DATASET_INPUT_CHANGED',
                    'Появилась новая маска. Подготовьте новую редакцию QC.')
            continue
        proof=verify_commit(path,binding=dict(plan_id=plan['id'],unit_key=key),kind='UNIT')
        require(proof['id']==inventory['commits'][key],'DATASET_UNIT_CHANGED','Коммит маски не совпал с журналом.')
        unit_files[key]=dict(result_sha256=proof['files']['result.json'],commit_id=proof['id'])
        for name,b in [(k,u.get(k)) for k in ('labels','support','received_core_labels','received_core_support')]+[
                ('native',(u.get('native') or {}).get('file'))]:
            if not b:continue
            address=b['path']
            if address in input_files:
                require(input_files[address]['sha256']==b['sha256'],'DATASET_INPUT_CHANGED','Разные SHA одного источника.')
                continue
            try:
                check_binding(b);state='MATCHED'
            except FileNotFoundError:
                if name!='native':raise
                state='MISSING'
            input_files[address]=dict(sha256=b['sha256'],bytes=b['bytes'],state=state)
    for (group,scene),keys in groups.items():
        boundary()
        name=identity(dict(group=group,scene=scene));folder=source/'cross-channel'/name
        if (folder/'commit.json').is_file():
            proof=verify_commit(folder,binding=dict(plan_id=plan['id'],
                unit_commits={k:inventory['commits'][k] for k in keys}),kind='CROSS')
            cross_files[name]=proof['id']
    for entry in (plan['profiles'].get('tissue') or {}).get('scenes',{}).values():
        boundary();b=entry['mask'];check_binding(b)
        input_files[b['path']]=dict(sha256=b['sha256'],bytes=b['bytes'],state='MATCHED')
    return dict(units=unit_files,cross=cross_files,files=input_files,
                frozen_clusters=file_binding(source/'clusters.json') if (source/'clusters.json').is_file() else None)


def _spatial_pins(paths):
    pins=[]
    for root in sorted(set(map(str,paths))):
        folder=Path(root).resolve(strict=True)/'result'
        pin=file_binding(folder/'result.json')
        pins.append(dict(pin,commit=file_binding(folder/'commit.json')))
    return pins


def prepare(source,destination,*,cohort_id=None,spatial=(),abc_reports=(),supplements=(),seconds=7200):
    require(type(seconds) is int and 0<seconds<=604800,'DATASET_TIME','Задайте предел от 1 секунды до 7 суток.')
    source=Path(source).resolve(strict=True);parent=Path(destination).resolve()
    require(not parent.is_relative_to(source) and not source.is_relative_to(parent),
            'DATASET_OUTPUT_SCOPE','Выберите отдельный каталог сводок рядом с Analysis.')
    parent.mkdir(parents=True,exist_ok=True)
    deadline=time.time()+seconds
    def boundary():
        require(time.time()<deadline,'DATASET_TIME','Лимит исчерпан во время проверки входов.')
    plan,cohort,state,inventory=source_inventory(source,cohort_id)
    require(not inventory['missing'],'DATASET_UNITS_PENDING',
            f"Analysis ещё не принял {len(inventory['missing'])} единиц.",missing=inventory['missing'])
    pins=_input_pins(source,plan,inventory,boundary);boundary()
    unit_commits=inventory['commits']
    require(all(commit_id or key in inventory['declared_missing'] for key,commit_id in unit_commits.items()),
            'DATASET_UNIT_COMMIT','Нужны закреплённые коммиты принятых единиц.')
    groups=defaultdict(list)
    for u in plan['units']:groups[u['scene_id']].append(u['key'])
    runtime=_runtime()
    from .analysis_dataset_supplements import resolve
    supplement_files=[file_binding(path) for path in sorted(set(map(str,supplements)))]
    additions=resolve(plan,supplement_files,boundary=boundary)
    measure_id=identity(dict(plan_id=plan['id'],unit_commits=unit_commits,files=pins['files'],runtime=runtime,
                             supplements=additions))
    abc={b['sha256']:b for b in (file_binding(path) for path in sorted(set(map(str,abc_reports))))}
    for upstream in plan['upstream']:
        if upstream.get('xy_check_abc'):
            ref=upstream['xy_check_abc'];check_binding(ref);abc.setdefault(ref['sha256'],ref)
    binding=dict(schema=REQUEST,source=str(source),source_plan_id=plan['id'],
        source_plan_sha256=file_binding(source/'plan.json')['sha256'],project_id=plan['project_id'],
        generation_id=plan['units'][0]['generation_id'],baseline_cohort_id=state['baseline_cohort_id'],
        cohort_id=cohort['id'],unit_commits=unit_commits,inputs=pins,
        scene_units={s:sorted(v) for s,v in sorted(groups.items())},measurement_id=measure_id,
        spatial=_spatial_pins(spatial),abc_reports=[abc[h] for h in sorted(abc)],
        supplement_files=supplement_files,supplements=additions,
        runtime=runtime,environment='SYNTHETIC' if inventory['synthetic'] else 'REAL')
    if inventory['declared_missing']:
        binding['declared_missing']=inventory['declared_missing']
    from .analysis_dataset_abc import xy_evidence
    xy_evidence(plan,binding,boundary=boundary)
    request=sealed(binding,field='snapshot_id');root=parent/request['snapshot_id']
    with _writer(parent/'.intake.lock'):
        if (root/'request.json').is_file():
            require(read(root/'request.json')==request,'DATASET_INPUT_CHANGED','Изменилась квитанция расчёта.')
        else:
            estimate=max(256,18*len(inventory['scenes']))*2**20
            free=shutil.disk_usage(parent).free
            require(free>=estimate and estimate<=plan['resources']['disk_MiB']*2**20,
                    'DATASET_DISK_PREFLIGHT','Недостаточно места для измерений, снимка и двух форматов отчёта.',
                    expected_bytes=estimate,free_bytes=free)
            root.mkdir(exist_ok=True)
            atomic_json(root/'budget.json',dict(seconds=seconds,deadline_utc=deadline,started_utc=deadline-seconds))
            atomic_json(root/'control.json',dict(intent='RUN'))
            atomic_json(root/'state.json',dict(state='READY',phase='MEASURE',completed=0,
                expected=len(groups),snapshot_id=root.name,heartbeat_utc=time.time()))
            atomic_json(root/'request.json',request)
    return root


def status(root):
    root=Path(root);value=read(root/'state.json')
    if value['state']=='RUNNING':
        try:
            with _writer(root/'owner.lock'):pass
        except RouteError:pass
        else:value={**value,'state':'INTERRUPTED','reason':'PROCESS_EXIT_WITHOUT_TERMINAL'}
    return value


def control(root,intent,*,extend_seconds=None):
    root=Path(root);verify_sealed(read(root/'request.json'),REQUEST,field='snapshot_id')
    require(intent in ('RUN','PAUSE','CANCEL'),'DATASET_CONTROL','Неизвестное действие.')
    with _writer(root/'control.lock'):
        before=read(root/'control.json')['intent']
        require(before!='CANCEL' or intent=='CANCEL','DATASET_CANCELLED','Отменённый запуск закрыт.')
        if extend_seconds is not None:
            require(intent=='RUN' and type(extend_seconds) is int and 0<extend_seconds<=604800,
                    'DATASET_TIME','Некорректное продление.')
            budget=read(root/'budget.json');budget['seconds']+=extend_seconds
            budget['deadline_utc']=max(time.time(),budget['deadline_utc'])+extend_seconds
            atomic_json(root/'budget.json',budget)
        atomic_json(root/'control.json',dict(intent=intent))
        if intent=='CANCEL':
            try:
                with _writer(root/'owner.lock'):
                    state=read(root/'state.json')
                    if state['state']!='COMPLETE':
                        atomic_json(root/'state.json',dict(state,state='CANCELLED',reason='OWNER_CANCEL'))
            except RouteError as error:
                if error.code!='DATASET_RUNNING':raise


def _check_control(root):
    intent=read(root/'control.json')['intent']
    if intent!='RUN':
        raise A.Held('CANCELLED' if intent=='CANCEL' else 'PAUSED','OWNER_'+intent)
    if time.time()>=read(root/'budget.json')['deadline_utc']:
        raise A.Held('PAUSED','WALL_TIME_LIMIT')


class Progress:
    def __init__(self,root,request,additional_boundary=lambda:None):
        self.root=root;self.request=request;self.expected=len(request['scene_units'])
        self.units_per_scene=len(next(iter(request['scene_units'].values()), ()))
        self.phase='MEASURE';self.completed=0;self.last=0.;self.tick=time.monotonic();self.fresh=0
        self.additional_boundary=additional_boundary

    def save(self,state='RUNNING',reason=None,**extra):
        self.last=time.monotonic();budget=read(self.root/'budget.json')
        eta=(self.last-self.tick)*(self.expected-self.completed)/self.fresh if self.fresh and self.phase=='MEASURE' else None
        value=dict(snapshot_id=self.root.name,state=state,phase=self.phase,reason=reason,
            completed=self.completed,expected=self.expected,unit_completed=self.completed*self.units_per_scene,
            unit_expected=self.expected*self.units_per_scene,heartbeat_utc=time.time(),
            remaining_seconds=max(0.,budget['deadline_utc']-time.time()),phase_eta_seconds=eta,**extra)
        atomic_json(self.root/'state.json',value)
        return value

    def __call__(self):
        self.additional_boundary()
        _check_control(self.root)
        if time.monotonic()-self.last>=.75:
            if shutil.disk_usage(self.root).free<384*2**20:
                raise A.Held('PAUSED','DISK_FREE_BELOW_384_MIB')
            self.save()


def _checkpoint(cache, scene, binding, result=None):
    prefix=cache/identity(scene);payload=prefix.with_suffix('.json.gz');receipt=prefix.with_suffix('.receipt.json')
    if result is not None:
        atomic_bytes(payload,gzip.compress(canonical(result),compresslevel=3,mtime=0))
        proof=sealed(dict(binding=binding,sha256=file_hash(payload),bytes=payload.stat().st_size,
                          file=payload.name,scene_id=scene))
        atomic_json(receipt,proof)
    elif receipt.is_file():
        proof=verify_sealed(read(receipt))
        require(proof['binding']==binding and proof['scene_id']==scene and proof['file']==payload.name
                and file_binding(payload)['sha256']==proof['sha256'] and payload.stat().st_size==proof['bytes'],
                'DATASET_CHECKPOINT_CHANGED','Сохранённый расчёт сцены изменён.')
    else:return None
    return payload,proof


_WORKER=None


def _worker_init(source,root,plan_id):
    global _WORKER
    source=Path(source);root=Path(root);p=A.plan(source)
    require(p['id']==plan_id,'DATASET_INPUT_CHANGED','Исходный Analysis изменён.')
    additions=read(root/'request.json').get('supplements',{})
    _WORKER=source,root,p,{u['key']:u for u in p['units']},additions


def _measure(keys):
    from .analysis_dataset_units import measure_scene
    from .analysis_dataset_collect import unavailable_unit
    source,root,p,units,additions=_WORKER
    expected=[units[k] for k in keys]
    ready=[u for u in expected if u['state']=='READY']
    if ready:
        value=measure_scene(source,p,ready,supplements=additions,boundary=lambda:_check_control(root))
    else:
        value=dict(scene_id=expected[0]['scene_id'],units=[],cross=[],priority_p16_states=[])
    gaps=set(p.get('declared_missing_units',()))
    value['units'].extend(unavailable_unit(u) for u in expected if u['key'] in gaps)
    return value


def _measure_all(root,request,progress,workers):
    cache=root.parent/'.measurements'/request['measurement_id'];cache.mkdir(parents=True,exist_ok=True)
    binding=lambda keys:dict(measurement_id=request['measurement_id'],
                              commits={k:request['unit_commits'][k] for k in keys})
    ready={};pending=[]
    for scene,keys in request['scene_units'].items():
        progress()
        result=_checkpoint(cache,scene,binding(keys))
        if result:ready[scene]=result;progress.completed+=1
        else:pending.append((scene,keys))
    progress.save()
    if not pending:return ready
    if workers==1:
        _worker_init(request['source'],root,request['source_plan_id'])
        for scene,keys in pending:
            progress()
            value=_measure(keys)
            ready[scene]=_checkpoint(cache,scene,binding(keys),value)
            progress.completed+=1;progress.fresh+=1;progress.save()
        return ready
    iterator=iter(pending)
    # spawn keeps an independent CZI reader/cache in each worker and avoids
    # forking native libraries loaded by the parent.
    with ProcessPoolExecutor(max_workers=workers,mp_context=multiprocessing.get_context('spawn'),
            initializer=_worker_init,initargs=(request['source'],str(root),request['source_plan_id'])) as pool:
        active={}
        def submit():
            job=next(iterator,None)
            if job:
                scene,keys=job;active[pool.submit(_measure,keys)]=(scene,keys)
        for _ in range(workers):submit()
        while active:
            progress();completed,_=wait(active,timeout=.25,return_when=FIRST_COMPLETED)
            for future in completed:
                scene,keys=active.pop(future)
                value=future.result()
                ready[scene]=_checkpoint(cache,scene,binding(keys),value)
                progress.completed+=1;progress.fresh+=1;progress.save();submit()
    return ready


def _measure_rows(ready):
    for scene,(path,proof) in sorted(ready.items()):
        with gzip.open(path,'rt') as stream:value=json.load(stream)
        require(value['scene_id']==scene,'DATASET_CHECKPOINT_CHANGED','Коммит другого поля.')
        yield value,proof


def read_snapshot(folder,*,verify=True):
    folder=Path(folder)
    if (folder/'snapshot').is_dir():folder=folder/'snapshot'
    value=verify_sealed(read(folder/'snapshot.json'),SCHEMA)
    if verify:verify_commit(folder,binding=dict(snapshot_id=value['snapshot_id']),kind='DATASET_NUMERIC')
    return folder,value


def rows(folder, snapshot, name, *, offset=0, limit=None):
    table=snapshot['tables'].get(name)
    if not table:return iter(())
    return iter_rows(Path(folder)/'tables',table,offset=offset,limit=limit)


def _fresh(source,request,progress):
    p,c,state,inv=source_inventory(source,request['cohort_id'])
    require(p['id']==request['source_plan_id'] and inv['commits']==request['unit_commits']
        and inv['declared_missing']==request.get('declared_missing',{})
        and not inv['missing'] and file_binding(source/'plan.json')['sha256']==request['source_plan_sha256'],
        'DATASET_INPUT_CHANGED','Изменены закреплённые входы сводки.')
    require(_input_pins(source,p,inv,progress)==request['inputs'],
        'DATASET_INPUT_CHANGED','Изменились производные входы сводки.')
    from .analysis_dataset_supplements import resolve
    require(resolve(p,request.get('supplement_files',()),boundary=progress)==request.get('supplements',{}),
        'DATASET_INPUT_CHANGED','Изменились дополнения сводки.')
    for ref in request['abc_reports']:
        progress();check_binding(ref)
    return p,c


def _write_index(staging,tables,boundary):
    # JSONL offsets remain valid after moving the sealed package.
    index={}
    for name,keys in (('OBJECTS',('object_key','source_unit_key','scene_id')),
                      ('SUPPORTS',('support_key','unit_key','scene_id'))):
        lookups={key:defaultdict(list) for key in keys}
        for part in tables[name]['shards']:
            boundary()
            for offset,row in enumerate(iter_rows(staging/'tables',dict(rows=part['rows'],shards=[part]))):
                for key in keys:
                    value=row.get(key)
                    if value:lookups[key][value].append([part['file'],offset])
        index[name]=lookups
    path=staging/'lookup.json';atomic_json(path,sealed(dict(schema='compass.dataset-analysis-lookup/1',tables=index)))
    return dict(file=path.name,sha256=file_hash(path))


def _write_numeric(root,request,progress,plan,cohort,ready):
    from .analysis_dataset_collect import collect
    staging=root/'numeric.staging';staging.mkdir(exist_ok=True)
    data=collect(_measure_rows(ready),plan,cohort,request,staging,boundary=progress)
    _fresh(Path(request['source']),request,progress)
    lookup=_write_index(staging,data['tables'],progress)
    snapshot=sealed(dict(schema=SCHEMA,snapshot_id=root.name,source_plan_id=plan['id'],
        project_id=plan['project_id'],generation_id=request['generation_id'],cohort_id=cohort['id'],
        confirmed_QC=cohort['scene_review'],owner_acceptance=cohort.get('owner_acceptance',False),
        environment=request['environment'],biological_n=1,scientific_qualification=False,
        runtime=request['runtime'],input_sha256=identity(request['inputs']),measurement_id=request['measurement_id'],lookup=lookup,
        **data))
    atomic_json(staging/'snapshot.json',snapshot)
    used={'snapshot.json',lookup['file']}
    from .analysis_scene_review import read_review_state
    review=read_review_state(Path(request['source']),plan['id'])
    queue=(review or {}).get('queue')
    if queue and queue['id']==(snapshot.get('confirmed_QC') or {}).get('queue_id'):
        atomic_json(staging/'review-queue.json',queue)
        used.add('review-queue.json')
    used.update('tables/'+shard['file'] for t in data['tables'].values() for shard in t['shards'])
    for model_commit in (staging/'models').glob('*/commit.json'):
        model=verify_commit(model_commit.parent,kind='CLUSTER')
        used.update(str((model_commit.parent/name).relative_to(staging)) for name in (*model['files'],'commit.json'))
    commit(staging,used,binding=dict(snapshot_id=root.name),kind='DATASET_NUMERIC')
    # Uncommitted worker logs / requests stay out of the portable closure.
    for file in staging.rglob('*'):
        if file.is_file() and str(file.relative_to(staging)) not in used|{'commit.json'}:file.unlink()
    durable_rename(staging,root/'snapshot')
    return snapshot


def execute(root,*,workers=1,additional_boundary=lambda:None):
    root=Path(root).resolve(strict=True);request=verify_sealed(read(root/'request.json'),REQUEST,field='snapshot_id')
    require(request['snapshot_id']==root.name and type(workers) is int and 1<=workers<=4,
            'DATASET_SCOPE','Неверная квитанция запуска или число worker.')
    with _writer(root.parent/'.dataset-writer.lock'),_writer(root/'owner.lock'):
        progress=Progress(root,request,additional_boundary);source=Path(request['source'])
        try:
            progress()
            if (root/'publication/commit.json').is_file():
                from .analysis_dataset_report import read_publication, update_pointer
                bundle=read_publication(root)
                _fresh(source,request,progress)
                update_pointer(root,bundle);progress.phase='PUBLISHED';progress.completed=progress.expected
                return progress.save('COMPLETE',publication=bundle['id'])
            require(_runtime()==request['runtime'],'DATASET_RUNTIME_CHANGED',
                    'Для продолжения численного расчёта нужна та же неизменяемая сборка.')
            plan,cohort=_fresh(source,request,progress)
            if (root/'snapshot/snapshot.json').is_file():
                _,snapshot=read_snapshot(root);progress.completed=progress.expected
            else:
                ready=_measure_all(root,request,progress,workers)
                progress.phase='NUMERIC_COMMIT';progress.save()
                snapshot=_write_numeric(root,request,progress,plan,cohort,ready)
            progress.phase='HTML_PDF';progress.save()
            from .analysis_dataset_report import publish
            bundle=publish(root,snapshot,progress,before_commit=lambda:_fresh(source,request,progress))
            progress.phase='PUBLISHED'
            return progress.save('COMPLETE',publication=bundle['id'])
        except A.Held as held:
            return progress.save(held.state,held.reason)
        except BaseException as error:
            progress.save('FAILED',getattr(error,'code',type(error).__name__),error=str(error))
            raise


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--source',type=Path);p.add_argument('--destination',type=Path)
    p.add_argument('--resume',type=Path);p.add_argument('--cohort')
    p.add_argument('--spatial',action='append',default=[]);p.add_argument('--abc-report',action='append',default=[])
    p.add_argument('--supplement',action='append',default=[])
    p.add_argument('--seconds',type=int,default=7200)
    p.add_argument('--workers',type=int,default=1);p.add_argument('--prepared-path',type=Path)
    p.add_argument('--complete-source',action='store_true');p.add_argument('--launch-control',type=Path)
    args=p.parse_args()
    if args.resume:
        require(args.source is None and args.destination is None,'DATASET_SCOPE','Выберите запуск или продолжение.')
        root=args.resume
    else:
        require(args.source and args.destination,'DATASET_SCOPE','Укажите Analysis и отдельный каталог сводок.')
        start=time.monotonic()
        def launch_boundary():
            if args.launch_control:
                intent=read(args.launch_control)['intent']
                if intent!='RUN':raise A.Held('CANCELLED' if intent=='CANCEL' else 'PAUSED','OWNER_'+intent)
            if time.monotonic()-start>=args.seconds:raise A.Held('PAUSED','WALL_TIME_LIMIT')
        if args.complete_source:
            plan,cohort,state,inventory=source_inventory(args.source,args.cohort)
            if inventory['missing']:
                launch_boundary()
                result=A.execute_analysis(args.source,control=launch_boundary,
                    progress=lambda **v:print(json.dumps(dict(v,phase='SOURCE_ANALYSIS'),ensure_ascii=False),flush=True))
                if result['state'] in ('PAUSED','CANCELLED'):
                    print(json.dumps(dict(phase='SOURCE_ANALYSIS',**result),ensure_ascii=False),flush=True);return
                closed=result['state']=='COMPLETE' or (result['state']=='PARTIAL'
                       and result['reason']=='DECLARED_SOURCE_GAPS')
                require(closed,'DATASET_SOURCE_PAUSED',
                        'Основной Analysis не завершён. '+str(result.get('reason') or result['state']))
        launch_boundary()
        root=prepare(args.source,args.destination,cohort_id=args.cohort,spatial=args.spatial,abc_reports=args.abc_report,
                     supplements=args.supplement,seconds=max(1,args.seconds-int(time.monotonic()-start)))
    if args.prepared_path:atomic_json(args.prepared_path,dict(root=str(root)))
    if args.launch_control:
        intent=read(args.launch_control)['intent']
        if intent!='RUN':control(root,intent)
    print(json.dumps(dict(root=str(root)),ensure_ascii=False),flush=True)
    value=execute(root,workers=args.workers)
    print(json.dumps(value,ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
