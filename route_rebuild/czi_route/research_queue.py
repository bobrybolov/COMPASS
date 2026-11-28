"""T53 study plans and durable ledgers. No scientific CHECK grant is issued."""
from __future__ import annotations

from contextlib import contextmanager
import copy
import fcntl
import math
import os
import re
from pathlib import Path
import shutil
import time
import uuid

from .core import RouteError, atomic_json, file_hash, identity
from . import generalization as p19, grouped_run as group

SCHEMA = 'czi-route.research-queue/1'
PROFILE = 'ENGINEERING_SYN_RESEARCH_QUEUE_V1'
STATES = {'PENDING', 'RUNNING', 'PAUSED', 'CANCELLED', 'TIME_LIMIT', 'FAILED', 'COMPLETE', 'PLANNING_ONLY', 'RECOVERY_REQUIRED'}
CELL_STATES = {'NOT_SELECTED', 'BLOCKED', 'PENDING', 'RUNNING', 'PAUSED', 'CANCELLED',
               'TIME_LIMIT', 'FAILED', 'ENGINEERING_MODEL_FROZEN'}
FILES = ('research_queue.py', 'research_queue_runtime.py', 'research_queue_artifacts.py', 'process.py', 'worker.py')
DISK_LIMIT = 1024**3


def code_hashes():
    return {**group.code_hashes(), **{n: file_hash(Path(__file__).with_name(n)) for n in FILES}}


def cell_key(cell):
    return cell['scenario_id']+'::'+cell['target']


def design(parent, selected):
    rows = []
    for index, cell in enumerate(parent['cells']):
        try:
            group.admitted(parent, cell['scenario_id'], cell['target'])
            eligible, reasons = True, []
        except RouteError as error:
            eligible, reasons = False, [error.code, *cell['reasons']]
        rows.append(dict(index=index, key=cell_key(cell), scenario_id=cell['scenario_id'],
            target=cell['target'], selected=cell_key(cell) in selected, executable=eligible,
            reasons=list(dict.fromkeys(reasons)), train_cells=cell['train_cells'], excluded_cells=cell['excluded_cells']))
    if len(rows) != 42 or len({r['key'] for r in rows}) != 42:
        raise RouteError('RESEARCH_QUEUE_DESIGN', 'Нужен полный неизменяемый дизайн42 комбинаций.')
    return rows


def _selection(selected, parent):
    keys = [cell_key(c) for c in parent['cells']]
    if (not isinstance(selected, list) or any(not isinstance(k, str) for k in selected)
            or len(set(selected)) != len(selected) or set(selected)-set(keys)):
        raise RouteError('RESEARCH_QUEUE_SELECTION', 'Выберите уникальные комбинации из полного дизайна42.')
    return [k for k in keys if k in selected]


def create_study(parent_root, output, selected, *, cycles=2, wall_seconds=1800, _previous=None):
    parent_root, output = Path(parent_root).resolve(), Path(output).resolve()
    parent = p19.validate_plan(parent_root)
    if parent['schema'] != p19.SCHEMA:
        raise RouteError('RESEARCH_QUEUE_PARENT', 'Для очереди сначала создайте новую версию P19V2.')
    selected = _selection(selected, parent)
    if type(cycles) is not int or not 1 <= cycles <= 4 or type(wall_seconds) is not int or not 1 <= wall_seconds <= 21600:
        raise RouteError('RESEARCH_QUEUE_BUDGET', 'Нужны1–4 SYN-прохода и конечный общий бюджет1–21600с.')
    from .artifact_paths import protect_destination
    protect_destination(output/'new-study')
    if any(any((a/n).is_file() for n in ('experiment.json','study.json','project.sqlite3')) for a in (output, *output.parents)):
        raise RouteError('RESEARCH_QUEUE_OUTPUT', 'Выберите отдельное пространство исследования вне проекта или другой очереди.')
    rows = design(parent, selected)
    now = time.time()
    study_id = str(uuid.uuid4())
    plan = dict(schema=SCHEMA, id=study_id, namespace='ISOLATED_RESEARCH', profile=PROFILE,
        parent_plan_id=parent['id'], parent_manifest_sha256=file_hash(parent_root/'manifest.json'),
        created_at=now, deadline_unix=now+wall_seconds, wall_seconds=wall_seconds, cycles=cycles,
        selected=selected, cells=rows, code=code_hashes(), previous_revision=_previous,
        resources=dict(CPU_threads=1, concurrency=1, nice=10, max_bytes=DISK_LIMIT,
            priority='BACKGROUND_RESEARCH', ETA_seconds=None, ETA_reason='FULL_DESIGN_NOT_MEASURED'),
        expected_outer_models=42, expected_inner_trajectories=84, expected_total_trajectories=126,
        scientific_model_C=False, actual_CPSAM_recipe_execution=False, human_GT_created=False,
        real_biological_n_added=0, CHECK_access='FORBIDDEN', O21='OPEN_STRICT_BARRIER',
        source_test_use_history={r['design_cell_id']: r['test_use_history'] for r in parent['catalog']['rows']})
    output.mkdir(parents=True, exist_ok=True)
    building = output/('.building-'+study_id)
    building.mkdir()
    try:
        shutil.copytree(parent_root, building/'bound_plan')
        if file_hash(building/'bound_plan/manifest.json') != plan['parent_manifest_sha256']:
            raise RouteError('RESEARCH_QUEUE_PARENT', 'Исходный P19 изменился во время копирования.')
        atomic_json(building/'study.json', plan)
        atomic_json(building/'control.json', dict(intent='RUN', sequence=0))
        states = {c['key']: dict(state='BLOCKED' if not c['executable'] else ('PENDING' if c['selected'] else 'NOT_SELECTED'),
            run_id=None, model=None, error=None, observed_worker_seconds=0.) for c in rows}
        publish(building, dict(id=study_id, state='PENDING', cells=states, active_cell=None,
            CHECK_released=False, scientific_model_C=False), 'CREATED')
        final = output/study_id
        building.rename(final)
        return final
    finally:
        if building.exists(): shutil.rmtree(building)


def read_state(root, head=None):
    root = Path(root)
    head = group.read(root/'head.json') if head is None else head
    path = p19.p12.path_in(root, head['path'])
    if file_hash(path) != head['sha256']:
        raise RouteError('RESEARCH_QUEUE_LEDGER_CHANGED', 'Повреждён последний durable снимок очереди.')
    value = group.read(path)
    if (value['schema'] != SCHEMA or value['state'] not in STATES
            or value['CHECK_released'] is not False or value['scientific_model_C'] is not False
            or any(c['state'] not in CELL_STATES for c in value['cells'].values())):
        raise RouteError('RESEARCH_QUEUE_LEDGER_CHANGED', 'Неверное состояние или scope очереди.')
    return value


def publish(root, state, event):
    """Only the owner writer calls this; controls use a separate small lock."""
    root = Path(root)
    head = group.read(root/'head.json') if (root/'head.json').exists() else None
    previous = read_state(root) if head else None
    value = copy.deepcopy(state)
    value.update(schema=SCHEMA, generation=previous['generation']+1 if previous else 0,
        previous=head, event=event, at=time.time(), plan_sha256=file_hash(root/'study.json'))
    name='ledger/'+str(value['generation']).zfill(6)+'-'+uuid.uuid4().hex+'.json'
    atomic_json(root/name, value)
    atomic_json(root/'head.json', dict(path=name, sha256=file_hash(root/name)))
    return value


@contextmanager
def owner(root, name='owner.lock'):
    path = Path(root)/name
    if path.is_symlink():
        raise RouteError('RESEARCH_QUEUE_CHANGED', 'Ссылки вместо lock-файла запрещены.')
    with path.open('a+b') as stream:
        try: fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RouteError('RESEARCH_QUEUE_OWNED', 'Этот запуск уже принадлежит другому процессу.') from error
        yield


def validate_plan_fields(root, plan, parent):
    root=Path(root)
    uuid.UUID(plan['id'])
    fixed = dict(schema=SCHEMA, namespace='ISOLATED_RESEARCH', profile=PROFILE,
        expected_outer_models=42, expected_inner_trajectories=84, expected_total_trajectories=126,
        scientific_model_C=False, actual_CPSAM_recipe_execution=False, human_GT_created=False,
        real_biological_n_added=0, CHECK_access='FORBIDDEN', O21='OPEN_STRICT_BARRIER')
    if any(type(plan.get(k)) is not type(v) or plan[k] != v for k,v in fixed.items()):raise ValueError('scope')
    selected = _selection(plan['selected'], parent)
    if (parent['schema'] != p19.SCHEMA or plan['parent_plan_id'] != parent['id']
            or plan['parent_manifest_sha256'] != file_hash(root/'bound_plan/manifest.json')
            or identity(plan['cells']) != identity(design(parent, selected)) or selected != plan['selected']
            or plan['source_test_use_history'] != {r['design_cell_id']:r['test_use_history'] for r in parent['catalog']['rows']}
            or type(plan['cycles']) is not int or not 1 <= plan['cycles'] <= 4
            or type(plan['wall_seconds']) is not int or not 1 <= plan['wall_seconds'] <= 21600
            or any(type(plan[k]) not in (int,float) or not math.isfinite(plan[k]) for k in ('created_at','deadline_unix'))
            or abs(plan['deadline_unix']-plan['created_at']-plan['wall_seconds']) > .001
            or identity(plan['resources']) != identity(dict(CPU_threads=1,concurrency=1,nice=10,max_bytes=DISK_LIMIT,
                priority='BACKGROUND_RESEARCH',ETA_seconds=None,ETA_reason='FULL_DESIGN_NOT_MEASURED'))
            or not isinstance(plan['code'],dict) or set(plan['code'])!=set(FILES)|set(group.FILES)
            or any(not isinstance(h,str) or not re.fullmatch('[0-9a-f]{64}',h) for h in plan['code'].values())):
        raise ValueError('plan binding/budget/resources')
    previous=plan['previous_revision'];depth=0
    while previous is not None:
        depth+=1
        if depth>64 or not isinstance(previous,dict):raise ValueError('revision history')
        uuid.UUID(previous['id'])
        if (not re.fullmatch('[0-9a-f]{64}',previous['plan_sha256']) or previous['CHECK_released'] is not False
                or previous['source_test_use_history']!=plan['source_test_use_history']
                or not re.fullmatch('[0-9a-f]{64}',previous['head']['sha256'])):raise ValueError('revision scope/history')
        previous=previous['previous_revision']


def validate_study(root, *, execution=False):
    root = Path(root).resolve()
    try:
        plan = group.read(root/'study.json')
        parent = p19.validate_plan(root/'bound_plan')
        validate_plan_fields(root,plan,parent)
        pointer = group.read(root/'head.json')
        state = read_state(root, pointer)
        if (state['id'] != plan['id'] or state['plan_sha256'] != file_hash(root/'study.json')
                or set(state['cells']) != {c['key'] for c in plan['cells']}):raise ValueError('ledger identity')
        generation = state['generation']
        while pointer is not None:
            path = p19.p12.path_in(root, pointer['path'])
            if file_hash(path) != pointer['sha256']:raise ValueError('history hash')
            old = group.read(path)
            if old['generation'] != generation or old['id'] != plan['id'] or old['plan_sha256'] != state['plan_sha256']:
                raise ValueError('history chain')
            generation -= 1;pointer=old['previous']
        if generation != -1:raise ValueError('history gap')
        control = group.read(root/'control.json')
        if control['intent'] not in ('RUN','PAUSE','CANCEL') or type(control['sequence']) is not int or control['sequence'] < 0:
            raise ValueError('control')
        if execution:
            if plan['code'] != code_hashes():raise RouteError('RESEARCH_QUEUE_CODE_CHANGED','Код изменился; прежняя очередь доступна только для чтения.')
            if plan['created_at'] > time.time()+1:raise RouteError('RESEARCH_QUEUE_CLOCK','Время создания находится в будущем.')
        return plan, parent, state
    except (OSError,ValueError,TypeError,KeyError,RecursionError) as error:
        raise RouteError('RESEARCH_QUEUE_CHANGED','Очередь не прошла проверку; старые результаты сохраняются.',detail=str(error)) from error


def control(root, intent):
    if intent not in ('RUN','PAUSE','CANCEL'):raise ValueError(intent)
    root = Path(root)
    if intent=='RUN':
        plan, _, state = validate_study(root)
    else:
        plan=group.read(root/'study.json');state=read_state(root)
        if state['id']!=plan['id'] or state['plan_sha256']!=file_hash(root/'study.json'):
            raise RouteError('RESEARCH_QUEUE_CHANGED','Неверная привязка управления к очереди.')
    with owner(root,'control.lock'):
        old = group.read(root/'control.json')
        if old['intent']=='CANCEL' and intent!='CANCEL':raise RouteError('RESEARCH_QUEUE_CANCELLED','Отмена необратима; создайте новую версию исследования.')
        if intent=='RUN' and old['intent']=='PAUSE' and state['state']=='RUNNING':
            raise RouteError('RESEARCH_QUEUE_WAIT_FOR_PAUSE','Сначала дождитесь подтверждённой паузы worker.')
        if intent=='RUN' and (state['state'] in ('COMPLETE','CANCELLED','TIME_LIMIT','FAILED') or time.time() >= plan['deadline_unix']):
            raise RouteError('RESEARCH_QUEUE_TERMINAL','Срок/терминальный исход не снимается; создайте новую версию.')
        atomic_json(root/'control.json',dict(intent=intent,sequence=old['sequence']+1))


def new_revision(root, output, selected, *, cycles=2, wall_seconds=1800):
    root = Path(root)
    plan, _, state = validate_study(root)
    with owner(root):
        if state['state']=='RUNNING':raise RouteError('RESEARCH_QUEUE_BUSY','Сначала подтвердите паузу или завершение прежней очереди.')
        for cell in plan['cells']:
            child=child_root(root,cell)
            if child is not None:
                with owner(child):pass
        previous=dict(id=plan['id'],plan_sha256=file_hash(root/'study.json'),head=group.read(root/'head.json'),
            source_test_use_history=plan['source_test_use_history'],CHECK_released=False,
            previous_revision=plan['previous_revision'])
        return create_study(root/'bound_plan',output,selected,cycles=cycles,wall_seconds=wall_seconds,_previous=previous)


def child_root(root, cell):
    slot = Path(root)/'jobs'/str(cell['index']).zfill(2)
    children = [p for p in slot.iterdir() if p.is_dir() and not p.name.startswith('.building-')] if slot.exists() else []
    if len(children)>1:raise RouteError('RESEARCH_QUEUE_CHILD_AMBIGUOUS','В ячейке больше одного UUID; автоматический повтор запрещён.')
    if children and children[0].is_symlink():raise RouteError('RESEARCH_QUEUE_CHANGED','Ссылка вместо child-запуска запрещена.')
    return children[0] if children else None


def validate_child(root, cell, child, *, execution=False):
    plan, _, _ = group.validate_run(child,execution=execution)
    study = group.read(Path(root)/'study.json')
    if (plan['parent_manifest_sha256'] != study['parent_manifest_sha256'] or plan['parent_plan_id'] != study['parent_plan_id']
            or plan['scenario_id'] != cell['scenario_id'] or plan['target'] != cell['target'] or plan['cycles'] != study['cycles']
            or plan['deadline_unix'] > study['deadline_unix']+.001 or plan['created_at'] < study['created_at']):
        raise RouteError('RESEARCH_QUEUE_CHILD_BINDING','Child связан с другим сценарием, каналом или дизайном.')
    return plan


def verified_model(root, cell, child):
    plan = validate_child(root, cell, child)
    result = group.validate_result(child)
    return dict(run_id=plan['run_id'],state='ENGINEERING_MODEL_FROZEN',scientific_qualified=False,
        selection_state=result['selection_state'],weights_sha256=result['final_weights_file_sha256'],
        result_manifest_sha256=file_hash(Path(child)/'result/manifest.json'),
        run_plan_sha256=file_hash(Path(child)/'plan.json'),actual_trajectories=3,
        selected_cycles=result['selected_cycles'],CHECK_released=False,scientific_model_C=False)


def barrier(rows):
    """Strict scientific barrier: a rehearsal cannot create a qualified model."""
    models = sum(r['state']=='ENGINEERING_MODEL_FROZEN' for r in rows)
    return dict(expected_outer_models=42,engineering_models_frozen=models,
        strict_scientific_models_frozen=0,strict_scientific_barrier='BLOCKED',
        all42_engineering_models_frozen=len(rows)==42 and models==42,
        CHECK_released=False,O21='OPEN_STRICT_BARRIER',
        reasons=['EXECUTOR_NOT_SCIENTIFICALLY_QUALIFIED']+(['EXPECTED_MODELS_MISSING'] if models<42 else []),
        terminal_absence_closes_barrier=False,common_C_unchanged=True)
