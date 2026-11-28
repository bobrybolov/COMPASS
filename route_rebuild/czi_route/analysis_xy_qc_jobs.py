"""Explicit XY QC jobs on the existing one-writer foreground transport."""
import ast,copy,fcntl,inspect,math,os,shutil,time,uuid
from pathlib import Path
from .analysis_contracts import *
from .analysis_xy_qc_contracts import (PROFILE,EVIDENCE,VARIANT_FIELDS,variant,diagnostics,
    compatible,validate_profile,freeze_profile,profile_for,set_profile,PRIORITY_TARGET,ROUTE)

READERS={'analysis_sources.py':('load_unit',),
    'analysis_received.py':('recover_support','_stack','load_arrays'),
    'xy_volume_runtime.py':('_read',),
    'xy_volume_input.py':('read','_read','stack','grid','image_hash')}


def preflight(root,profile=None,diagnostic_refs=None,*,target=PRIORITY_TARGET,boundary=lambda:None):
    from .analysis import plan,read_unit
    p=plan(root);ledger=read(Path(root)/'ledger.json')
    require(target in TARGETS,'QC_TARGET','Неизвестный канал QC.')
    profile=profile or profile_for(p['profiles'],dict(target=target,logit_basis='YX_SINGLE'))
    refs=diagnostic_refs or p['profiles'].get('xy_qc_diagnostics',{});rows=[]
    for u in p['units']:
        boundary()
        if u['target']!=target:continue
        item=dict(unit_key=u['key'],scene_id=u['scene_id'],variant=u['variant'],role=u['role'],components={},blockers=[])
        def state(name,ready,reason=None):
            item['components'][name]=dict(state='READY' if ready else 'MISSING',reason=None if ready else reason)
            if not ready:item['blockers'].append(reason)
        state('geometry',u['state']=='READY' and ledger['units'][u['key']]['state']=='DONE','QC_GEOMETRY_NOT_READY')
        try:check_binding(u['labels']);geometry=True
        except (OSError,RouteError,KeyError):geometry=False
        if not geometry:state('geometry',False,'QC_LABELS_UNAVAILABLE_OR_CHANGED')
        actual={**u,**({'qc_diagnostics':refs[u['key']]} if u['key'] in refs else {})}
        try:
            require(profile,'QC_PROFILE_UNRESOLVED','Нет профиля.');compatible(profile,actual);state('profile',True)
        except (OSError,RouteError,KeyError,ValueError) as error:state('profile',False,getattr(error,'code','QC_PROFILE_INVALID'))
        try:
            d=diagnostics(actual,arrays=False);state('diagnostics',True);item['diagnostics_origin']=d['origin'];item['diagnostic_bytes']=(Path(actual['qc_diagnostics']['path']).parent/'cellprob.npy').stat().st_size
        except (OSError,RouteError,KeyError,ValueError) as error:state('diagnostics',False,getattr(error,'code','QC_DIAGNOSTICS_INVALID'))
        try:
            v=variant(u);state('model_W',all(v.values()) and bool(u.get('prepared_input_sha256')),'QC_MODEL_W_LINEAGE_INCOMPLETE')
        except (OSError,RouteError,KeyError,ValueError) as error:state('model_W',False,getattr(error,'code','QC_MODEL_W_LINEAGE_INCOMPLETE'))
        native=u.get('native') or {};raw=native.get('file')
        try:require(raw,'NATIVE_RAW_NOT_AVAILABLE','Нет native RAW.');check_binding(raw);state('RAW',True)
        except (OSError,RouteError) as error:state('RAW',False,getattr(error,'code','NATIVE_RAW_NOT_AVAILABLE'))
        # Background suitability is object-specific, never guessed from brightness.
        if ledger['units'][u['key']]['state']=='DONE':
            try:
                result,objects=read_unit(root,u,objects=True)
                observed=sum((o.get('fluorescence',{}).get('background') or {}).get('state')=='OBSERVED' for o in objects)
                item['components']['background']=dict(state='READY' if observed else 'UNKNOWN',observed_objects=observed,total_objects=len(objects),reason=None if observed else 'BACKGROUND_UNSUPPORTED_OR_NOT_OBSERVED')
                item['saved_QC']=result['QC']
            except (OSError,RouteError,KeyError,ValueError) as error:
                item['components']['background']=dict(state='UNKNOWN',reason=getattr(error,'code','SAVED_MEASUREMENTS_DAMAGED'));state('geometry',False,'QC_GEOMETRY_RESULT_DAMAGED')
        else:item['components']['background']=dict(state='UNKNOWN',reason='QC_GEOMETRY_NOT_READY')
        item['blockers']=sorted(set(item['blockers']));rows.append(item)
    names=('profile','diagnostics','model_W','geometry','RAW','background')
    return dict(schema='compass.xy-qc-readiness/1',plan_id=p['id'],project_id=p['project_id'],expected_AF488=len(rows) if target==PRIORITY_TARGET else 0,expected=len(rows),target=target,
        profile=profile,
        registered_TRAIN=sorted({u['scene_id'] for u in _train_units(p,target)[0]}),
        diagnostic_bytes=sum(r.get('diagnostic_bytes',0) for r in rows),
        rows=rows,components={name:{s:sum(r['components'][name]['state']==s for r in rows) for s in ('READY','MISSING','UNKNOWN')} for name in names},
        ready=sum(not r['blockers'] for r in rows),inference_started=False,automatic_exclusion=False)


def _train_units(plan,target):
    explicit=[u for u in plan['units'] if u['target']==target and u['role']=='TRAIN']
    if explicit:return explicit,None
    # The verified automatic selection carries the two frozen TRAIN IDs.
    # The current adaptive masks on these same fields are already in PROJECT.
    selections=[(source,report) for source,upstream in zip(plan['sources'],plan['upstream'],strict=True)
                for report in upstream.get('method_selection',[])
                if report['binding']['target']==target and report['binding']['project_id']==plan['project_id']
                and report.get('CHECK_used') is False and report.get('winner')]
    if len(selections)!=1:return [],None
    source,report=selections[0]
    chosen=report['methods'][report['winner']]['profile']
    roster=set(report['binding']['sources'])
    units=[u for u in plan['units'] if u['generation_id']==source['id'] and u['target']==target
           and u['role']=='PROJECT' and u['scene_id'] in roster and u['profile_sha256']==identity(chosen)]
    return units,dict(kind='FROZEN_TRAIN_ROSTER_PROJECT_MASKS',selection_sha256=identity(report),
                      TRAIN=list(report['binding']['sources']),GT=report['binding']['GT'])


def train_evidence(root,destination,*,target=PRIORITY_TARGET,boundary=lambda:None):
    """Registered results only. Validate the existing operator, never optimize thresholds."""
    from .analysis import plan,read_unit
    from .analysis_qc import P16
    from .analysis_xy_qc import support,raw_contrast
    from .analysis_sources import load_unit
    require(target in TARGETS,'QC_TARGET','Неизвестный канал QC.')
    p=plan(root);units,registered=_train_units(p,target)
    ledger=read(Path(root)/'ledger.json')
    scenes=sorted({u['scene_id'] for u in units})
    require(len(scenes)==2,'QC_TWO_TRAIN_REQUIRED','Выберите Analysis с двумя зарегистрированными TRAIN выбранного канала; CHECK не читается.')
    groups={}
    for u in units:
        boundary();require(u.get('route')==ROUTE,'QC_TRAIN_ROUTE','Нужен XY TRAIN.')
        # Same execution variant must be represented on both TRAIN. Per-scene
        # preparation pins are retained; no unrelated PROJECT variant is added.
        v=variant(u);key=identity({k:v[k] for k in VARIANT_FIELDS if k!='preparation_sha256'})
        groups.setdefault(key,[]).append(u)
    receipts=[];matrix=[];sources=[file_binding(Path(root)/'plan.json')]
    for group in groups.values():
        require({u['scene_id'] for u in group}==set(scenes),'QC_TRAIN_VARIANT_SUPPORT','Вариант должен быть представлен на обоих TRAIN.')
        for u in group:
            boundary();effective={**u,**({'qc_diagnostics':p['profiles']['xy_qc_diagnostics'][u['key']]} if u['key'] in p['profiles'].get('xy_qc_diagnostics',{}) else {})}
            manifest,field=diagnostics(effective);labels,observed=load_unit(u)
            if ledger['units'][u['key']]['state']=='DONE':
                result,objects=read_unit(root,u,objects=True)
                require(result.get('source_unit')==u,'QC_TRAIN_BINDING','Чужой результат TRAIN.')
                sources.append(file_binding(Path(root)/'units'/u['key']/'commit.json'))
                geometry_origin='COMMITTED_TRAIN_MEASUREMENT'
            else:
                from .analysis_geometry import measure
                objects,_=measure(labels,observed,u['grid'],max_mesh_voxels=0)
                geometry_origin='TWO_TRAIN_ONLY_ENGINEERING_PREVIEW'
            numeric=0
            for o in objects:
                cp,values=support({**o,'_qc_pitch':float(__import__('numpy').prod(u['grid']['spacing_zyx_um']))},labels,field,manifest['cellprob_threshold'])
                if values['cp_fg_support'] is not None:
                    require(values['cp_supported_voxels']/values['cp_voxels']==values['cp_fg_support'],'QC_NUMERICAL_CHECK','Не воспроизведён числитель/знаменатель поддержки.');numeric+=1
                raw_contrast(o)
            require(numeric>0,'QC_TRAIN_NO_COMPLETE_OBJECTS','Нет полного объекта для инженерной проверки XY.')
            matrix.append(variant(u));sources.extend([u['labels'],effective['qc_diagnostics']])
            if u.get('support'):sources.append(u['support'])
            receipts.append(dict(scene_id=u['scene_id'],unit_key=u['key'],objects=len(objects),numeric_support_objects=numeric,
                                 diagnostics_id=manifest['id'],geometry_origin=geometry_origin))
    value=sealed(dict(schema=EVIDENCE,state='VERIFIED',project_id=p['project_id'],role='TRAIN',target=target,scenes=scenes,
        compatibility=[v for _,v in sorted({identity(v):v for v in matrix}.items())],source_bindings=sources,
        checks=receipts,thresholds=P16,CHECK_arrays_read=0,threshold_optimization=False,
        TRAIN_authority=registered or dict(kind='EXPLICIT_TRAIN_ANALYSIS'),
        feature_operator_pins={n:file_hash(Path(__file__).with_name(n)) for n in ('analysis_xy_qc.py','analysis_qc.py')},
        qualification='ENGINEERING_NOT_ACCURACY',scope='OPERATOR_AND_LINEAGE_APPLICABILITY_NOT_SEGMENTATION_ACCURACY'))
    destination=Path(destination);require(not destination.exists(),'QC_EVIDENCE_EXISTS','TRAIN receipt уже существует.')
    atomic_json(destination,value);profile=freeze_profile(p['project_id'],[file_binding(destination)],target=target)
    atomic_json(destination.with_name('profile.json'),profile)
    return dict(profile=profile,evidence=file_binding(destination))


def normalized_compute(source):
    """QC-only substitution proof; all other measurement statements must match."""
    tree=ast.parse(source);functions=[]
    for node in tree.body:
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name in ('_compute_unit','_domains','_siblings'):
            node=copy.deepcopy(node)
            if node.name=='_compute_unit':
                node.body=[ast.Pass() if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='qc' for t in n.targets) else n for n in node.body]
            functions.append(ast.dump(node,include_attributes=False))
    require(len(functions)==3,'QC_REUSE_KERNEL_PROOF','Нет полного измерительного ядра.')
    return identity(functions)


def discover_code(old,*,base=None):
    candidates=[Path(__file__).with_name('analysis.py')]
    base=Path(base) if base else Path('/home/ivan/Projects/czi-route-rebuild-20261028')
    candidates.extend(sorted((base/'releases').glob('compass-*/app/czi_route/analysis.py')))
    candidates.extend(sorted((base/'builds').glob('*/source/czi_route/analysis.py')))
    candidates.extend(sorted((base/'qc-volume-development-20261108').glob('*/czi_route/analysis.py')))
    for path in candidates:
        readers=READERS
        if path.is_file() and file_hash(path)==old['code']['analysis.py'] and all(
                (path.parent/n).is_file() and file_hash(path.parent/n)==old['code'].get(n) for n in readers):
            return file_binding(path)
    require(False,'QC_REUSE_BUILD_MISSING','Не найдена immutable-сборка исходного Analysis; измерения не пересчитываются скрыто.')


def reader_proof(old,baseline_code):
    directory=check_binding(baseline_code).parent;proof={}
    for name,functions in READERS.items():
        source=directory/name;current=Path(__file__).with_name(name)
        require(file_hash(source)==old['code'][name],'QC_REUSE_KERNEL_PROOF','Нет исходной версии reader.')
        def selected(path):
            tree=ast.parse(path.read_text())
            nodes=[ast.dump(n,include_attributes=False) for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in functions]
            require(len(nodes)==len(functions),'QC_REUSE_KERNEL_PROOF','Не найден reader.')
            if name=='xy_volume_input.py':
                constants=[ast.dump(n,include_attributes=False) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='SCHEMA' for t in n.targets)]
                require(len(constants)==1,'QC_REUSE_KERNEL_PROOF','Не найден контракт reader.');nodes+=constants
            return identity(nodes)
        require(selected(source)==selected(current),'QC_REUSE_KERNEL_PROOF','Изменён численный reader масок.')
        proof[name]=dict(source=file_binding(source),functions=list(functions),sha256=selected(current))
    return proof


def successor(workspace,previous,profile,refs,*,baseline_code=None,cohort=None,resources=None,progress=lambda **kw:None):
    from .analysis import create_analysis,plan
    from .analysis_reuse import restore_inputs
    from .analysis_cohorts import create_cohort,read_cohort
    previous=Path(previous);workspace.guard();old=plan(previous)
    if profile:validate_profile(profile)
    baseline_code=baseline_code or discover_code(old);old_source=check_binding(baseline_code);current=Path(__file__).with_name('analysis.py')
    require(file_hash(old_source)==old['code']['analysis.py'] and normalized_compute(old_source.read_text())==normalized_compute(current.read_text()),
            'QC_REUSE_KERNEL_PROOF','Не доказана неизменность geometry/RAW оператора; нужен исходный analysis.py этой сборки.')
    restored=restore_inputs(previous);profiles=restored['profiles']
    if profile:set_profile(profiles,profile)
    profiles['xy_qc_diagnostics']={**profiles.get('xy_qc_diagnostics',{}),**refs};profiles['cluster_fit_policy']='FROZEN_ONLY'
    models=dict(profiles.get('cluster_models',{}))
    if (previous/'clusters.json').exists():
        for r in read(previous/'clusters.json').get('rows',[]):
            if r.get('model') and r.get('state')=='FITTED':models[r['target']+':'+r['mode']]=file_binding(r['model'])
    profiles['cluster_models']=models
    profiles['xy_qc_refresh']=dict(source_plan=file_binding(previous/'plan.json'),source_root=str(previous),
        baseline_code=baseline_code,reader_proof=reader_proof(old,baseline_code),compute_sha256=normalized_compute(current.read_text()))
    root=create_analysis(workspace,restored['descriptors'],profiles,{**old['resources'],**(resources or {})},supersedes=str(previous))
    if cohort:
        original=read_cohort(previous,cohort);new=create_cohort(root,{r['scene_id']:r for r in original['scene_rows']},kind='QC_SELECTED')
        atomic_json(root/'active-cohort.json',dict(cohort_id=new['id']))
    progress(stage='SELECTION_CREATED',root=str(root),unit_count=len(old['units']),scene_count=len({(u['scene_id'],u['analysis_group']) for u in old['units']}))
    return root


def reuse_qc(root,plan,unit,staging,boundary):
    """Recalculate QC alone; verify all native/geometry dependencies and kernel pins."""
    from .analysis import read_unit,assert_idle
    from .analysis_reuse import measurement_code,measurement_profiles
    refresh=plan['profiles'].get('xy_qc_refresh')
    if not refresh:return None
    previous=Path(refresh['source_root']);assert_idle(previous);old=verify_sealed(read(check_binding(refresh['source_plan'])),SCHEMAS['plan'])
    source=check_binding(refresh['baseline_code'])
    require(file_hash(source)==old['code']['analysis.py'] and normalized_compute(source.read_text())==refresh['compute_sha256']==normalized_compute(Path(__file__).with_name('analysis.py').read_text()),'QC_REUSE_KERNEL_PROOF','Изменён численный оператор.')
    require(refresh.get('reader_proof')==reader_proof(old,refresh['baseline_code']),'QC_REUSE_KERNEL_PROOF','Изменён reader proof.')
    def kernels(pins):return {k:v for k,v in measurement_code(pins).items() if k!='analysis.py' and k not in READERS and not k.startswith('analysis_xy_qc') and k!='analysis_qc.py'}
    def profiles(p):return {k:v for k,v in measurement_profiles(p).items() if k not in ('route_qc','xy_qc_profiles','xy_qc_diagnostics','xy_qc_refresh')}
    require(old['project_id']==plan['project_id'] and old['runtime']==plan['runtime'] and old['source_pins']==plan['source_pins']
        and old['recipe']==plan['recipe'] and kernels(old['code'])==kernels(plan['code']) and profiles(old['profiles'])==profiles(plan['profiles']),
        'QC_REUSE_KERNEL_PROOF','Изменились зависимости измерений; QC-only reuse запрещён.')
    original=next((u for u in old['units'] if u==unit),None)
    require(original is not None,'QC_REUSE_SOURCE','Изменены исходные labels/grid/W/RAW.')
    folder=previous/'units'/unit['key'];proof=verify_commit(folder,kind='UNIT');result,rows=read_unit(previous,unit,objects=True)
    require(snapshot_freshness(dict(units=[unit],sources=[],profiles=profiles(plan['profiles'])))['state']=='MATCHED',
            'QC_REUSE_SOURCE','Недоступны или изменены исходники.')
    from .analysis_sources import load_unit
    from .analysis_qc import evaluate
    labels,support=load_unit(unit);u={**unit};ref=plan['profiles'].get('xy_qc_diagnostics',{}).get(unit['key'])
    if ref:u['qc_diagnostics']=ref
    result=copy.deepcopy(result);result['QC']=evaluate(rows,labels,u,profile_for(plan['profiles'],u))
    result['plan_id']=plan['id'];result['source_unit']=unit
    result['reused_from']=dict(root=str(previous),run_id=old['run_id'],plan_id=old['id'],commit_id=proof['id'],scope='QC_REFRESH_ONLY_GEOMETRY_RAW_EXACT')
    # Keep original object IDs and keys. Only the run-address and QC change.
    for row in rows:row['analysis_object_key']=identity(dict(run=plan['run_id'],unit=unit['key'],global_id=row['id']))
    result['objects']=write_rows(staging,'objects',rows,max_rows=plan['resources']['shard_rows'],max_bytes=int(plan['resources']['export_file_MiB']*1024**2))
    skip={s['file'] for s in read(folder/'result.json')['objects']['shards']}|{'result.json'}
    files=[s['file'] for s in result['objects']['shards']]
    for name in proof['files']:
        boundary()
        if name in skip:continue
        dest=inside(staging,name);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(inside(folder,name),dest);files.append(name)
    require(verify_commit(folder,kind='UNIT')['id']==proof['id'],'QC_REUSE_SOURCE','Изменён источник при переносе.')
    atomic_json(staging/'result.json',result);files.append('result.json')
    return commit(staging,files,binding=dict(plan_id=plan['id'],unit_key=unit['key']),kind='UNIT')


def execute(workspace,root,action,args,*,progress=lambda **kw:None):
    """Called by analysis_selection_worker with its inherited project flock."""
    with (workspace.directory/'.xy-qc-engine.lock').open('a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RouteError('QC_JOB_RUNNING','В этом проекте уже выполняется тяжёлая операция P16.')
        return _execute(workspace,root,action,args,progress=progress)


def _execute(workspace,root,action,args,*,progress):
    workspace.guard();root=Path(root)
    if action=='TRAIN':
        destination=workspace.directory/'qc_profiles'/uuid.uuid4().hex/'train-evidence.json';destination.parent.mkdir(parents=True)
        return train_evidence(args['TRAIN_root'],destination,target=args.get('target',PRIORITY_TARGET),boundary=workspace.guard)
    if action=='SUCCESSOR':
        new=successor(workspace,root,args.get('profile'),args.get('diagnostics',{}),baseline_code=args.get('baseline_code'),cohort=args.get('cohort'),resources=args.get('resources'),progress=progress)
        from .analysis import execute_analysis
        result=execute_analysis(new,control=workspace.guard,progress=progress)
        return dict(root=str(new),state=result['state'],cluster_refit=False)
    if action=='DIAGNOSTICS':return backfill(workspace,root,args,progress=progress)
    if action=='CONTINUE':
        from .analysis import control,execute_analysis
        control(root,'RUN');result=execute_analysis(root,control=workspace.guard,progress=progress)
        return dict(root=str(root),state=result['state'],cluster_refit=False)
    require(False,'QC_JOB_ACTION','Неизвестная операция AF488-QC.')


def reconcile_job(job,ledger):
    """Reconcile a dead attempt, charge its elapsed budget, never replay accepted units."""
    if ledger.get('state')!='RUNNING':return ledger
    attempt=ledger.get('attempt');require(attempt,'QC_JOB_RECONCILIATION_REQUIRED','Нет identity прежней попытки.')
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    require(boot==attempt['boot_id'],'QC_JOB_BOOT_CHANGED','После смены boot нужна отдельная сверка бюджета прежней попытки.')
    proc=Path('/proc')/str(attempt['pid'])/'stat'
    if proc.exists():
        ticks=proc.read_text().rsplit(')',1)[1].split()[19]
        require(ticks!=attempt['start_ticks'],'QC_JOB_RUNNING','Прежняя попытка ещё жива; повтор не отправлен.')
    require(time.monotonic()>=attempt['monotonic_start'],'QC_JOB_CLOCK_UNCERTAIN','Не подтверждены часы попытки.')
    ledger={**ledger,'state':'PAUSED','reason':'INTERRUPTED_CONFIRMED',
        'spent_seconds':max(ledger.get('spent_seconds',0),attempt['spent_before']+time.monotonic()-attempt['monotonic_start'])}
    atomic_json(Path(job)/'ledger.json',ledger);return ledger


def budget_seconds(job,request):
    seconds=request['maximum_seconds']
    for file in sorted((Path(job)/'budget-grants').glob('*.json')):
        value=verify_sealed(read(file),'compass.xy-qc-budget-grant/1')
        require(value['request_id']==request['id'] and value['authority']=='EXPLICIT_GUI_ACTION' and type(value['seconds']) is int and 0<value['seconds']<=604800,'QC_JOB_BUDGET','Чужое продление бюджета.')
        seconds+=value['seconds']
    return seconds


def extend_budget(job,seconds):
    job=Path(job);request=verify_sealed(read(job/'request.json'),'compass.xy-qc-replay-request/1')
    require(type(seconds) is int and 0<seconds<=604800,'QC_JOB_BUDGET','Нужно явное положительное продление.')
    require(read(job/'ledger.json')['state'] not in ('CANCELLED','RUNNING'),'QC_JOB_BUDGET','Продление доступно на сохранённой паузе.')
    value=sealed(dict(schema='compass.xy-qc-budget-grant/1',request_id=request['id'],seconds=seconds,authority='EXPLICIT_GUI_ACTION',at=time.time()))
    atomic_json(job/'budget-grants'/(value['id']+'.json'),value)
    return budget_seconds(job,request)


def backfill(workspace,root,args,*,progress=lambda **kw:None):
    """Explicit replay only. Accepted final masks are never regenerated."""
    from .analysis import plan,Held
    from .xy_qc_diagnostics import publish
    job=Path(args['job']);require(job.resolve().parent==workspace.directory/'.xy-qc-jobs','QC_JOB_SCOPE','Чужой job.')
    request=verify_sealed(read(job/'request.json'),'compass.xy-qc-replay-request/1');p=plan(root)
    target=request.get('target',PRIORITY_TARGET)
    require(request['plan_id']==p['id'] and target in TARGETS,'QC_JOB_SCOPE','Изменён исходный план или канал.')
    units=[u for u in p['units'] if u['target']==target]
    require(units,'QC_TARGET','Нет единиц выбранного канала.')
    ledger=read(job/'ledger.json')
    with (job/'owner.lock').open('a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RouteError('QC_JOB_RUNNING','Диагностика уже выполняется.')
        ledger=reconcile_job(job,ledger);start=time.monotonic();base=ledger.get('spent_seconds',0);deadline=budget_seconds(job,request);refs={**p['profiles'].get('xy_qc_diagnostics',{}),**ledger.get('diagnostics',{})}
        require(ledger.get('state')!='CANCELLED','QC_JOB_CANCELLED','Отменённый запрос не возобновляется.')
        require(type(deadline) in (int,float) and math.isfinite(deadline) and 0<deadline and type(base) in (int,float) and math.isfinite(base) and base>=0,
            'QC_JOB_BUDGET','Неверный сохранённый бюджет.')
        attempt=dict(pid=os.getpid(),boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            start_ticks=Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19],monotonic_start=start,spent_before=base)
        ledger.update(state='RUNNING',pid=os.getpid(),attempt=attempt);atomic_json(job/'ledger.json',ledger)
        last_resources=[0.]
        def boundary():
            workspace.guard();intent=read(job/'control.json')['intent']
            if intent!='RUN':raise Held('CANCELLED' if intent=='CANCEL' else 'PAUSED','OWNER_'+intent)
            if base+time.monotonic()-start>=deadline:raise Held('PAUSED','WALL_TIME_LIMIT')
            if time.monotonic()-last_resources[0]>=1:
                last_resources[0]=time.monotonic()
                used=sum(p.stat().st_size for p in job.rglob('*') if p.is_file())
                if used>request['disk_MiB']*1024**2:raise Held('PAUSED','DISK_BUDGET')
                if shutil.disk_usage(job).free<64*1024**2:raise Held('PAUSED','DISK_RESERVE')
                from .analysis import process_resources
                if (process_resources()['RSS_bytes'] or 0)>request['RAM_MiB']*1024**2:raise Held('PAUSED','RAM_BUDGET')
        try:
            for u in units:
                boundary()
                candidate=job/'units'/u['key']/'diagnostics/manifest.json'
                if u['key'] not in refs and candidate.is_file():
                    ref=file_binding(candidate);diagnostics({**u,'qc_diagnostics':ref},arrays=False);refs[u['key']]=ref
                if u['key'] in refs:
                    diagnostics({**u,'qc_diagnostics':refs[u['key']]},arrays=False);ledger['units'][u['key']]=dict(state='READY',reused=True);continue
                try:
                    d=diagnostics(u,arrays=False);refs[u['key']]=u['qc_diagnostics'];ledger['units'][u['key']]=dict(state='READY',reused=True);continue
                except (OSError,RouteError,KeyError):pass
                if u.get('role')=='CHECK':
                    try:
                        require(request.get('profile'),'QC_CHECK_REQUIRES_FROZEN_PROFILE','Сначала заморозьте TRAIN-профиль.');compatible(request['profile'],u)
                    except (RouteError,OSError,KeyError) as error:
                        ledger['units'][u['key']]=dict(state='BLOCKED',reason=getattr(error,'code','QC_CHECK_REQUIRES_FROZEN_PROFILE'));continue
                source=request['sources'].get(u['key'])
                if not source:source=automatic_source(u,request)
                if not source:ledger['units'][u['key']]=dict(state='BLOCKED',reason='QC_REPLAY_W_WEIGHTS_RUNTIME_UNAVAILABLE');continue
                try:
                    ref=replay(u,source,job/'units'/u['key'],job=job,boundary=boundary,progress=progress)
                    refs[u['key']]=ref;ledger['units'][u['key']]=dict(state='READY')
                except (OSError,RouteError) as error:ledger['units'][u['key']]=dict(state='BLOCKED',reason=getattr(error,'code',type(error).__name__))
                ledger.update(diagnostics=refs,spent_seconds=base+time.monotonic()-start);atomic_json(job/'ledger.json',ledger)
                progress(stage='QC_DIAGNOSTICS',completed=len(ledger['units']),total=len(units))
            ledger.update(state='COMPLETE_WITH_BLOCKERS' if any(v['state']=='BLOCKED' for v in ledger['units'].values()) else 'COMPLETE',reason=None)
        except Held as held:ledger.update(state=held.state,reason=held.reason)
        finally:
            ledger.update(diagnostics=refs,spent_seconds=base+time.monotonic()-start);atomic_json(job/'ledger.json',ledger)
        return dict(job=str(job),**ledger)


def automatic_source(unit,request):
    """Reuse explicit weights across units; discover only SHA-bound local input paths."""
    pool={v['weights']['sha256']:v['weights'] for v in request['sources'].values()}
    weights=pool.get(unit.get('model_sha256'));upstream=unit.get('upstream')
    if not weights or not upstream:return None
    try:
        manifest=check_binding(upstream);native=read(manifest)
        require(native.get('schema')=='compass.xy-volume-unit/1','QC_REPLAY_BINDING','Не XY unit.')
        neutral=manifest.parent/'input/input.json'
        require(file_hash(neutral)==native['binding']['input_sha256'],'QC_REPLAY_BINDING','Чужой input.')
        return dict(neutral=file_binding(neutral),weights=weights,python=request.get('python') or next(iter(request['sources'].values()))['python'])
    except (OSError,RouteError,KeyError):return None


def replay(unit,source,folder,*,job,boundary,progress):
    import subprocess
    from .xy_volume_input import read as read_input
    neutral=check_binding(source['neutral']);weights=check_binding(source['weights']);v=read_input(neutral,False);provenance=v['provenance']
    require(v['target']==unit['target'] and v['project_id']==unit['project_id'] and v['scene_id']==unit['scene_id']
        and provenance['weights_sha256']==unit['model_sha256']==file_hash(weights)
        and provenance['model_input_sha256']==unit['prepared_input_sha256']
        and provenance['preparation_sha256']==unit['preparation_sha256']
        and provenance['model_runtime']==unit['runtime'],'QC_REPLAY_BINDING','Не совпали исходные W/weights/runtime.')
    from .analysis_sources import _xy_grid
    require(_xy_grid(v['grid'])==unit['grid'],'QC_REPLAY_BINDING','Не совпали acquired Z/grid.')
    rt=provenance['model_runtime'];require(rt.get('state')=='KNOWN' and rt.get('runtime',{}).get('device')=='cpu',
        'QC_REPLAY_RUNTIME_UNAVAILABLE','Для этого результата нужен его исходный runtime; CPU не подменяет GPU.')
    limits=read(job/'request.json');shape=unit['grid'];voxels=len(shape['context_source_z'])*int(__import__('numpy').prod(shape['shape_yx']))
    required_RAM=source['weights']['bytes']*2+voxels*24+512*1024**2;required_disk=voxels*16+64*1024**2
    require(required_RAM<=limits['RAM_MiB']*1024**2 and required_disk<=limits['disk_MiB']*1024**2,
        'QC_REPLAY_RESOURCE_BUDGET','Диагностический inference превышает объявленные RAM/disk budgets.')
    require(shutil.disk_usage(job).free>required_disk,'QC_REPLAY_DISK','Недостаточно свободного диска.')
    if Path('/proc/meminfo').exists():
        available=next(int(s.split()[1])*1024 for s in Path('/proc/meminfo').read_text().splitlines() if s.startswith('MemAvailable:'))
        require(available>required_RAM,'QC_REPLAY_RAM','Недостаточно доступной RAM для одного worker.')
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    request=dict(operation='QC_REPLAY',neutral=str(neutral),weights=str(weights),expected=file_hash(weights),
        parent_pid=os.getpid(),
        maximum_seconds=read(job/'request.json')['maximum_seconds'],control=str(job/'control.json'),
        expected_runtime=rt['runtime'])
    atomic_json(folder/'request.json',request)
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),PYTHONNOUSERSITE='1',CUDA_VISIBLE_DEVICES='',OMP_NUM_THREADS='2')
    with (folder/'replay.log').open('ab') as log:
        child=subprocess.Popen([source['python'],'-B','-m','czi_route.xy_volume_predict_worker',str(folder/'request.json')],stdout=log,stderr=log,env=env)
        try:
            while child.poll() is None:
                status=Path('/proc')/str(child.pid)/'status'
                if status.is_file():
                    from .analysis import Held,process_resources
                    try:child_RSS=next((int(s.split()[1])*1024 for s in status.read_text().splitlines() if s.startswith('VmRSS:')),0)
                    except FileNotFoundError:child_RSS=0
                    if child_RSS+(process_resources()['RSS_bytes'] or 0)>limits['RAM_MiB']*1024**2:raise Held('PAUSED','RAM_BUDGET')
                boundary();progress(stage='QC_REPLAY',scene=unit['scene_id'],elapsed_seconds=None);time.sleep(.2)
            require(child.returncode==0,'QC_REPLAY_FAILED','Диагностический inference не завершён; см. replay.log.')
        finally:
            if child.poll() is None:
                child.terminate()
                try:child.wait(timeout=10)
                except subprocess.TimeoutExpired:child.kill();child.wait()
    # capture() compares every XY plane exactly to the old input, before commit.
    from .xy_qc_diagnostics import capture
    require(capture(neutral,folder/'planes',origin='VERIFIED_LATE_REPLAY',destination=folder/'qc-source'),'QC_DIAGNOSTICS_MISSING','Не получены logits.')
    return file_binding(publish(neutral,folder/'diagnostics',unit,source_directory=folder/'qc-source'))
