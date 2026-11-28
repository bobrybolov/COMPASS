"""Versioned T54 SYN plans/results; scientific CHECK never becomes runnable."""
from __future__ import annotations
import math,os,re,shutil,stat,time,uuid,zipfile
from pathlib import Path
from .core import RouteError,atomic_json,atomic_bytes,file_hash,identity,read_specification
from . import grouped_run as group,research_queue_artifacts as queue_artifacts,generalization as p19

SCHEMA='czi-route.transfer-evaluation/1'
RELEASE='czi-route.transfer-evaluation-release/1'
PROFILE='ENGINEERING_SYN_TRANSFER_V1'
KINDS=('PIPELINE_PROCEDURE_TRANSFER','EXACT_CHECKPOINT_TEST')
LIMIT=256*1024**2
FILES=('transfer_evaluation.py','transfer_runtime.py','transfer_metrics.py','transfer_history.py','transfer_report.py',
       'synthetic_route.py','synthetic_3d.py','sections.py','training_plan.py','training_math.py','training_runtime.py')
P14=Path(__file__).parent/'spec/documents/docs/design/sources/CZI63x_protocols_2026-10-21_v6/10_Measurements_v0.7/model_evaluation_contract_v0_7.json'
ROUTE=dict(id='ENGINEERING_ORTHOGONAL_LOGIT_MEAN_CC6',threshold_logit=0.,min_size_voxels=8,
    spacing_zyx_um=[2.,1.,1.],source_z=list(range(2,11)),normalization='FIXED_STACK_P1_P99_8_OBSERVED_HALO_2_CLIPPED',
    shared_input_and_plan=True,fit_on_test=False,route_method_comparison=False)


def code_hashes():
    read_specification(P14.name)
    return {**{n:file_hash(Path(__file__).with_name(n)) for n in FILES},'P14_0.7':file_hash(P14)}


def lineage_class(model,project_id,history):
    fields=('gradient_project_ids','inner_validation_project_ids','policy_development_project_ids','preparation_reference_fitting_project_ids')
    if not project_id or any(model.get(k) is None for k in fields):return 'UNKNOWN_OR_CONTAMINATED'
    if any(project_id in model[k] for k in fields[:3]):return 'SEEN_LOCAL'
    if project_id in model[fields[3]]:return 'REFERENCE_CONTAMINATED'
    if history in ('UNKNOWN',None):return 'UNKNOWN_OR_CONTAMINATED'
    if history in ('REUSED_DEVELOPMENT_TEST','SYN_REUSED_TEST_DATA'):return 'REUSED_DEVELOPMENT_TEST'
    return 'UNSEEN_LOCAL' if history in ('SEALED_UNUSED','SYN_FIRST_EXPOSURE') else 'UNKNOWN_OR_CONTAMINATED'


def tasks_for(snapshot,parent,kind,exact_cell_index=None):
    if kind not in KINDS:raise RouteError('TRANSFER_KIND','Выберите процедуру либо точный checkpoint.')
    if parent['catalog']['data_origin']!='SYNTHETIC_PLANNING_METADATA':
        raise RouteError('TRANSFER_SYN_ONLY','Исполнитель работает только с SYN; реальный CHECK остаётся закрыт.')
    if exact_cell_index is not None and (kind!=KINDS[1] or type(exact_cell_index)is not int or not any(
            c['index']==exact_cell_index and c['model'] is not None for c in snapshot['rows'])):
        raise RouteError('TRANSFER_CHECKPOINT_SELECTION','Выберите существующий замороженный checkpoint; обучение для матрицы не создаётся.')
    catalog={r['design_cell_id']:r for r in parent['catalog']['rows']};tasks=[]
    for cell in snapshot['rows']:
        if kind=='EXACT_CHECKPOINT_TEST' and cell['model'] is None:continue
        if exact_cell_index is not None and cell['index']!=exact_cell_index:continue
        keys=cell['excluded_cells'] if kind=='PIPELINE_PROCEDURE_TRANSFER' else list(catalog)
        for key in keys:
            row=catalog[key];sources=row['targets'][cell['target']]['CHECK']
            reason='OUTER_MODEL_UNAVAILABLE' if cell['model'] is None else 'NO_CHECK_GT' if not sources else None
            if sources and any(s['GT_state']!='SYNTHETIC_METADATA_ONLY' or not s['GT_release_id'] for s in sources):reason='NO_QUALIFIED_SYN_REFERENCE'
            tasks.append(dict(id=str(len(tasks)).zfill(3),cell_index=cell['index'],scenario_id=cell['scenario_id'],
                scenario_kind=next(c['scenario_kind'] for c in parent['cells'] if c['scenario_id']==cell['scenario_id']),
                target=cell['target'],test_design_cell=key,test_project_id=row['project_id'],
                synthetic_case='NEGATIVE_WITH_BRIGHT_ARTIFACT' if key==next(iter(catalog)) else 'POSITIVE_TWO_OBJECTS',
                biological_unit_id=row['biological_unit_id'],sources=sources or [],
                expected_sources=None if sources is None else len(sources),model=cell['model'],model_zip=cell['model_zip'],
                train_cells=cell['train_cells'],excluded_cells=cell['excluded_cells'],
                state='UNAVAILABLE' if reason else 'PENDING',reason=reason,
                source_test_use_history=row['test_use_history']))
    return tasks


def create_run(snapshot_root,output,kind,*,wall_seconds=1800,history_directory=None,exact_cell_index=None):
    source=Path(snapshot_root).resolve();output=Path(output).resolve();data=queue_artifacts.validate_freeze(source)
    parent=p19.validate_plan(source/'bound_plan')
    tasks=tasks_for(data,parent,kind,exact_cell_index)
    if type(wall_seconds)is not int or not 1<=wall_seconds<=21600:raise RouteError('TRANSFER_BUDGET','Нужен конечный бюджет1–21600с.')
    from .artifact_paths import protect_destination
    protect_destination(output/'new-evaluation')
    if any((p/'project.sqlite3').exists() for p in (output,*output.parents)):
        raise RouteError('TRANSFER_OUTPUT','Оценка сохраняется отдельно от проекта и исходного исследования.')
    now=time.time();eid=str(uuid.uuid4());plan=dict(schema=SCHEMA,id=eid,profile=PROFILE,kind=kind,
        created_at=now,deadline_unix=now+wall_seconds,wall_seconds=wall_seconds,
        snapshot_sha256=file_hash(source/'manifest.json'),source_study_id=data['study_id'],
        experiment_fingerprint=parent['catalog']['experiment_source_fingerprint'],seed=parent['seed'],
        history_directory=str(Path(history_directory or Path.home()/'.local/share/czi-route-rebuild/SYN-transfer-history-v1').resolve()),
        tasks=tasks,route=ROUTE,code=code_hashes(),CHECK_released=False,scientific_model_C=False,
        human_GT_created=False,real_biological_n_added=0,scientific_qualification='NOT_QUALIFIED',
        source_barrier=data['barrier'],scientific_procedure_state='BLOCKED_STRICT_SCIENTIFIC_FREEZE_BARRIER',
        scientific_exact_state='BLOCKED_NO_QUALIFIED_CHECK_GT_AND_RUNTIME',
        model_selection_from_results=False,training_jobs_created=0)
    if exact_cell_index is not None:plan['exact_cell_index']=exact_cell_index
    output.mkdir(parents=True,exist_ok=True);building=output/('.building-'+eid);building.mkdir()
    try:
        shutil.copytree(source,building/'bound_snapshot')
        atomic_json(building/'eval_plan.json',plan)
        atomic_json(building/'control.json',dict(intent='RUN'))
        atomic_json(building/'run.json',dict(id=eid,state='PENDING',completed_projects=0,
            expected_projects=len(tasks),plan_sha256=file_hash(building/'eval_plan.json'),CHECK_released=False))
        final=output/eid;building.rename(final);return final
    finally:
        if building.exists():shutil.rmtree(building)


def validate_plan(root,execution=False):
    root=Path(root)
    try:
        plan=group.read(root/'eval_plan.json');uuid.UUID(plan['id'])
        data=queue_artifacts.validate_freeze(root/'bound_snapshot');parent=p19.validate_plan(root/'bound_snapshot/bound_plan')
        if (plan['schema']!=SCHEMA or plan['profile']!=PROFILE or plan['kind'] not in KINDS
                or plan['snapshot_sha256']!=file_hash(root/'bound_snapshot/manifest.json')
                or plan['source_study_id']!=data['study_id'] or plan['tasks']!=tasks_for(data,parent,plan['kind'],plan.get('exact_cell_index'))
                or identity(plan['route'])!=identity(ROUTE) or plan['seed']!=parent['seed']
                or plan['experiment_fingerprint']!=parent['catalog']['experiment_source_fingerprint']
                or plan['source_barrier']!=data['barrier'] or plan['source_barrier']['CHECK_released'] is not False
                or any(plan[k] is not False for k in ('CHECK_released','scientific_model_C','human_GT_created','model_selection_from_results'))
                or type(plan['real_biological_n_added'])is not int or plan['real_biological_n_added']!=0
                or type(plan['training_jobs_created'])is not int or plan['training_jobs_created']!=0
                or plan['scientific_qualification']!='NOT_QUALIFIED'
                or plan['scientific_procedure_state']!='BLOCKED_STRICT_SCIENTIFIC_FREEZE_BARRIER'
                or plan['scientific_exact_state']!='BLOCKED_NO_QUALIFIED_CHECK_GT_AND_RUNTIME'
                or set(plan['code'])!=set(FILES)|{'P14_0.7'}
                or any(not isinstance(h,str) or not re.fullmatch('[0-9a-f]{64}',h) for h in plan['code'].values())
                or type(plan['wall_seconds'])is not int or not 1<=plan['wall_seconds']<=21600
                or any(type(plan[k])not in (int,float) or not math.isfinite(plan[k]) for k in ('created_at','deadline_unix'))
                or abs(plan['deadline_unix']-plan['created_at']-plan['wall_seconds'])>.001):raise ValueError('scope/binding')
        if execution:
            if plan['code']!=code_hashes():raise RouteError('TRANSFER_CODE_CHANGED','Прежнее поколение доступно для чтения; код/контракт изменились.')
            state=group.read(root/'run.json')
            if (state['id']!=plan['id'] or state['plan_sha256']!=file_hash(root/'eval_plan.json') or state['CHECK_released'] is not False
                    or state['state'] not in ('PENDING','RUNNING','PAUSED','CANCELLED','TIME_LIMIT','FAILED','COMPLETE')):raise ValueError('run binding')
            if plan['created_at']>time.time()+1:raise RouteError('TRANSFER_CLOCK','Время создания находится в будущем.')
        return plan,data,parent
    except (OSError,ValueError,KeyError,TypeError) as e:raise RouteError('TRANSFER_PLAN_CHANGED','План оценки не прошёл проверку.',detail=str(e)) from e


def control(root,intent):
    if intent not in ('RUN','PAUSE','CANCEL'):raise ValueError(intent)
    root=Path(root);plan=group.read(root/'eval_plan.json');state=group.read(root/'run.json');old=group.read(root/'control.json')
    if state['id']!=plan['id'] or state['plan_sha256']!=file_hash(root/'eval_plan.json'):raise RouteError('TRANSFER_PLAN_CHANGED','Управление не связано с исходным планом.')
    if intent=='RUN' and (old['intent']=='CANCEL' or state['state'] in ('COMPLETE','CANCELLED','TIME_LIMIT','FAILED') or time.time()>=plan['deadline_unix']):
        raise RouteError('TRANSFER_TERMINAL','Отмена и срок не снимаются; создайте новое поколение.')
    if intent=='RUN' and old['intent']=='PAUSE' and state['state']=='RUNNING':raise RouteError('TRANSFER_WAIT_FOR_PAUSE','Дождитесь подтверждённой паузы.')
    if intent!='RUN' and state['state'] in ('COMPLETE','CANCELLED','TIME_LIMIT','FAILED'):return
    atomic_json(root/'control.json',dict(intent=intent))


def validate_commit(root,task,*,expected_train_projects=None,expected_plan=None,expected_plan_sha256=None,expected_runtime=None):
    root=Path(root);m=group.read(root/'manifest.json')
    if m['task_id']!=task['id'] or m['task_sha256']!=identity(task):raise RouteError('TRANSFER_COMMIT','Заменён проект/вход оценки.')
    actual={p.name for p in root.iterdir() if p.is_file()}
    if actual!=set(m['files'])|{'manifest.json'}:raise RouteError('TRANSFER_COMMIT','Изменён состав сохранённого проекта.')
    for name,rec in m['files'].items():
        p=p19.p12.path_in(root,name)
        if p.is_symlink() or p.stat().st_size!=rec['bytes'] or file_hash(p)!=rec['sha256']:raise RouteError('TRANSFER_COMMIT','Изменён файл оценки.')
    row=group.read(root/'project.json')
    from .transfer_history import validate_exposure
    keys=None if expected_plan is None else [identity([expected_plan['experiment_fingerprint'],task['target'],s['source_id']]) for s in task['sources']]
    use=validate_exposure(row['exposure'],evaluation_id=None if expected_plan is None else expected_plan['id'],
        task_id=task['id'],plan_sha256=expected_plan_sha256,source_keys=keys)
    if row['test_use_history']!=use:
        raise RouteError('TRANSFER_HISTORY','Метка первого/повторного теста противоречит reservation.')
    from .transfer_metrics import volume_metrics,aggregate_sources,array_hash
    from .synthetic_3d import normalized_core
    import numpy as np
    if [s['source_id'] for s in row['source_rows']]!=[s['source_id'] for s in task['sources']]:raise RouteError('TRANSFER_SOURCE_COVERAGE','Изменён состав источников проекта.')
    for s,declared in zip(row['source_rows'],task['sources']):
        if (s['truth_class']!='SYNTHETIC_NOT_HUMAN_GT' or s['declared_metadata_GT_id']!=declared['GT_release_id']
                or s['route_plan_sha256']!=identity(ROUTE)):
            raise RouteError('TRANSFER_INPUT_CHANGED','Происхождение GT или план предсказания изменены.')
        if expected_plan is not None and s['synthetic_seed']!=int(identity([expected_plan['seed'],s['source_id'],task['target'],'T54_HELDOUT_V1'])[:8],16):
            raise RouteError('TRANSFER_INPUT_CHANGED','Изменена исходная SYN-идентичность.')
        p=p19.p12.path_in(root,s['arrays'])
        with np.load(p,allow_pickle=False) as a:
            image,norm=normalized_core(dict(W=a['W'],support=np.ones(a['W'].shape,np.uint8)),True)
            if (not np.array_equal(a['image'],image) or norm!=s['normalization'] or array_hash(a['image'])!=s['normalized_input_sha256']
                    or array_hash(a['truth'])!=s['actual_GT_array_sha256']):raise RouteError('TRANSFER_INPUT_CHANGED','Изменены байты входа/GT либо нормализация.')
            for arm in ('base','frozen'):
                if s[arm]!=volume_metrics(a['truth'],a[arm],a['support']):raise RouteError('TRANSFER_METRICS_CHANGED','Метрики не совпадают с сохранёнными3D-масками.')
    for arm in ('base','frozen'):
        aggregate=aggregate_sources([dict(source_id=s['source_id'],state='COMPLETE',metrics=s[arm]) for s in row['source_rows']], [s['source_id'] for s in task['sources']])
        if row[arm]!=aggregate:raise RouteError('TRANSFER_METRICS_CHANGED','Неполная либо изменённая micro-оценка проекта.')
    if row['task']!=task or row['CHECK_released'] is not False:raise RouteError('TRANSFER_COMMIT','Неверный provenance оценки.')
    if (row['novelty_class']!=lineage_class(row['lineage'],task['test_project_id'],row['test_use_history'])
            or row['lineage']['checkpoint_sha256']!=task['model']['weights_sha256'] or row['scientific_qualified'] is not False
            or row['lineage']['training_recipe_sha256']!=task['model']['run_plan_sha256']):
        raise RouteError('TRANSFER_LINEAGE_CHANGED','Происхождение или scope модели изменены.')
    seen=any(task['test_project_id'] in row['lineage'][k] for k in ('gradient_project_ids','inner_validation_project_ids','policy_development_project_ids'))
    if row['local_fit_class']!=('SEEN_LOCAL' if seen else 'EXCLUDED_FROM_LOCAL_FIT'):
        raise RouteError('TRANSFER_LINEAGE_CHANGED','Метка участия в обучении не соответствует полному fit lineage.')
    runtime=row['runtime']
    if (runtime['training'] is not False or type(runtime['concurrency'])is not int or runtime['concurrency']!=1
            or type(runtime['nice'])is not int or runtime['nice']<10 or expected_runtime is not None and runtime!=expected_runtime):
        raise RouteError('TRANSFER_RUNTIME_CHANGED','Неодинаковая либо неподдерживаемая среда сохранённых предсказаний.')
    if expected_train_projects is not None:
        for field in ('gradient_project_ids','inner_validation_project_ids','policy_development_project_ids'):
            if row['lineage'][field]!=expected_train_projects:raise RouteError('TRANSFER_LINEAGE_CHANGED','Fit lineage не соответствует frozen outer TRAIN.')
        if row['lineage']['preparation_reference_fitting_project_ids']!=[]:
            raise RouteError('TRANSFER_LINEAGE_CHANGED','SYN-профиль использует фиксированную внешнюю функцию, а не fitted reference.')
    return row


def validate_result(root):
    root=Path(root)
    try:
        m=group.read(root/'manifest.json')
        if m['schema']!=RELEASE or m['CHECK_released'] is not False:raise ValueError('scope')
        actual={str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()}
        if actual!=set(m['files'])|{'manifest.json'} or any(p.is_symlink() for p in root.rglob('*')):raise ValueError('file universe')
        for n,rec in m['files'].items():
            p=p19.p12.path_in(root,n)
            if p.stat().st_size!=rec['bytes'] or file_hash(p)!=rec['sha256']:raise ValueError('hash '+n)
        plan,_,parent=validate_plan(root);rows=[]
        project_ids={r['design_cell_id']:r['project_id'] for r in parent['catalog']['rows']}
        for task in plan['tasks']:
            p=root/'projects'/task['id']
            if p.exists():rows.append(validate_commit(p,task,expected_train_projects=[project_ids[k] for k in task['train_cells']],
                expected_plan=plan,expected_plan_sha256=file_hash(root/'eval_plan.json'),expected_runtime=rows[0]['runtime'] if rows else None))
        from .transfer_report import summarize,report_files
        data=group.read(root/'evaluation.json');expected=summarize(plan,rows)
        if data!=expected:raise ValueError('derived summary')
        for n,b in report_files(expected).items():
            if (root/n).read_bytes()!=b:raise ValueError('trusted report '+n)
        return data
    except (OSError,ValueError,KeyError,TypeError,zipfile.BadZipFile) as e:raise RouteError('TRANSFER_RESULT_CHANGED','Снимок оценки повреждён либо неполон.',detail=str(e)) from e


def export_result(root,target):
    root,target=Path(root).resolve(),Path(target).resolve();validate_result(root)
    from .artifact_paths import protect_destination
    protect_destination(target)
    if target.exists():raise RouteError('TRANSFER_EXPORT_EXISTS','Выберите новое имя; прежний ZIP сохраняется.')
    target.parent.mkdir(parents=True,exist_ok=True);temporary=target.with_name('.'+target.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with zipfile.ZipFile(temporary,'x',zipfile.ZIP_DEFLATED) as z:
            for p in sorted(root.rglob('*')):
                if p.is_file():z.write(p,str(p.relative_to(root)))
        with zipfile.ZipFile(temporary) as z:
            if z.testzip() is not None:raise RouteError('TRANSFER_ZIP','Ошибка CRC.')
        # Close/CRC alone only proves page-cache contents. Persist the bytes
        # before publishing a name and persist that directory before success.
        with temporary.open('rb') as stream:os.fsync(stream.fileno())
        os.link(temporary,target)
        directory=os.open(target.parent,os.O_RDONLY)
        try:os.fsync(directory)
        finally:os.close(directory)
        return dict(path=str(target),bytes=target.stat().st_size,sha256=file_hash(target))
    finally:
        if temporary.exists():temporary.unlink()


def import_result(archive,cache):
    archive,cache=Path(archive).resolve(),Path(cache).resolve()
    if archive.stat().st_size>LIMIT:raise RouteError('TRANSFER_ZIP_BUDGET','ZIP превышает256MiB.')
    if not zipfile.is_zipfile(archive):
        raise RouteError('TRANSFER_ZIP_INVALID','ZIP пуст или повреждён. Откройте исходный eval_plan.json/manifest.json и сохраните новый экспорт.')
    from .artifact_paths import protect_destination
    protect_destination(cache/'new-import');digest=file_hash(archive);cache.mkdir(parents=True,exist_ok=True);final=cache/digest
    if final.exists():validate_result(final);return final
    building=cache/('.building-'+uuid.uuid4().hex);building.mkdir()
    try:
        with zipfile.ZipFile(archive) as z:
            entries=z.infolist();names=[v.filename for v in entries]
            if len(entries)>10000 or len(names)!=len(set(names)) or sum(v.file_size for v in entries)>LIMIT:raise RouteError('TRANSFER_ZIP_BUDGET','Неверный состав ZIP.')
            for v in entries:
                if v.is_dir() or stat.S_ISLNK(v.external_attr>>16) or v.flag_bits&1:raise RouteError('TRANSFER_ZIP_PATH','Ссылки/папки/шифрование запрещены.')
                p=p19.p12.path_in(building,v.filename);p.parent.mkdir(parents=True,exist_ok=True)
                with z.open(v) as src,p.open('xb') as dst:shutil.copyfileobj(src,dst,1024*1024)
        validate_result(building)
        if file_hash(archive)!=digest:raise RouteError('TRANSFER_ZIP_CHANGED','ZIP изменился при чтении.')
        building.rename(final);return final
    finally:
        if building.exists():shutil.rmtree(building)
