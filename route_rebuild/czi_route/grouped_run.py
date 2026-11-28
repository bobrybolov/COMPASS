"""Separate T52 engineering runs. Parent P19/P12 are immutable documentary inputs."""
from __future__ import annotations

import html
import json
import math
import os
from pathlib import Path
import shutil
import re
import stat
import time
import uuid
import zipfile

from .core import RouteError, atomic_bytes, atomic_json, file_hash, identity
from . import generalization as p19

SCHEMA = 'czi-route.grouped-training/1'
PROFILE = 'ENGINEERING_SYN_GROUPED_V1'
FILES = ('grouped_run.py', 'grouped_runtime.py', 'grouped_data.py', 'synthetic_route.py',
         'synthetic_3d.py', 'sections.py', 'training_runtime.py', 'training_math.py',
         'training_plan.py', 'flow_targets.py', 'research_checks.py', 'generalization_plan.py', 'core.py')


def read(path):
    path = Path(path)
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key: '+key)
            result[key] = value
        return result
    def constant(value):
        raise ValueError('non-finite JSON constant: '+value)
    try:
        if path.stat().st_size > 16*1024**2:
            raise ValueError('JSON exceeds16MiB')
        result = json.loads(path.read_text(), object_pairs_hook=pairs, parse_constant=constant)
        if not isinstance(result, dict): raise ValueError('expected JSON object')
        identity(result)
        return result
    except (ValueError, TypeError, UnicodeError) as error:
        raise RouteError('GROUP_JSON_INVALID', 'Не удалось прочитать согласованный JSON запуска.', file=path.name, detail=str(error)) from error


def code_hashes():
    return {n: file_hash(Path(__file__).with_name(n)) for n in FILES}


def admitted(parent, scenario, target):
    if (parent['schema'] != p19.SCHEMA or parent['experiment_scope'] != 'SYNTHETIC_DEMONSTRATION'
            or parent['catalog']['data_origin'] != 'SYNTHETIC_PLANNING_METADATA'):
        raise RouteError('GROUP_SYN_ONLY', 'Исполнитель T52 доступен только для frozen SYN-плана V2. Реальный Cellpose остаётся закрыт O06/T34/O15.')
    cell = next((c for c in parent['cells'] if (c['scenario_id'], c['target']) == (scenario, target)), None)
    if cell is None or cell['metadata_status'] != 'SYN_PLAN_CHECKED' or cell['reasons']:
        raise RouteError('GROUP_CELL_BLOCKED', 'Выбранная ячейка имеет ограничения; исправьте входы в новой версии плана.')
    if parent['catalog']['model_registrations'] or parent['catalog']['reference_fitting_project_ids'] is not None:
        raise RouteError('GROUP_SYN_ONLY', 'Этот профиль использует только свою SYN-базу и фиксированную функцию без fit.')
    if not 1 <= cell['M'] <= 7:
        raise RouteError('GROUP_SYN_POOL', 'Нужен ограниченный SYN tile manifest из materializable-плана.')
    return cell


def create_run(parent_root, output, scenario, target, *, cycles=2, wall_seconds=1800):
    parent_root, output = Path(parent_root).resolve(), Path(output).resolve()
    parent = p19.validate_plan(parent_root)
    cell = admitted(parent, scenario, target)
    if type(cycles) is not int or not 1 <= cycles <= 4 or type(wall_seconds) is not int or not 1 <= wall_seconds <= 21600:
        raise RouteError('GROUP_BUDGET', 'Нужны1–4 SYN-экспозиции и явный конечный срок.')
    # Never insert a mutable job into an immutable parent, P12 or workspace.
    for ancestor in (parent_root, *parent_root.parents):
        if (ancestor/'manifest.json').is_file() or (ancestor/'experiment.json').is_file():
            if output == ancestor or output.is_relative_to(ancestor):
                raise RouteError('GROUP_OUTPUT', 'Создайте отдельный каталог research jobs вне P12/P19/workspace.')
    # Also protect a different P12/P19 tree selected as destination. Checking
    # only ancestors of the bound input misses unrelated immutable releases.
    for ancestor in (output, *output.parents):
        if (ancestor/'manifest.json').is_file() or (ancestor/'experiment.json').is_file():
            raise RouteError('GROUP_OUTPUT', 'Каталог назначения находится внутри другого immutable-снимка или P12-workspace.')
    from .artifact_paths import protect_destination
    protect_destination(output/'new-run')
    rid = str(uuid.uuid4())
    plan = dict(schema=SCHEMA, profile=PROFILE, run_id=rid, created_at=time.time(),
        deadline_unix=time.time()+wall_seconds, wall_seconds=wall_seconds, cycles=cycles,
        parent_plan_id=parent['id'], parent_manifest_sha256=file_hash(parent_root/'manifest.json'),
        scenario_id=scenario, target=target, seed=parent['seed'], M=cell['M'], code=code_hashes(),
        model_kind='MINIATURE_CONV1X1_NOT_CELLPOSE', actual_CPSAM_recipe_execution=False,
        dose_unit='FULL_WEIGHTED_VALID_TILE_MANIFEST_SWEEP', learning_rates=[.001, .003, .006, .01][:cycles],
        stock_compatible_loss='FLOW_MSE_DIV2_PLUS_FOREGROUND_BCE_VALID_PIXELS',
        inference='ENGINEERING_ORTHOGONAL_LOGIT_MEAN_CC6',
        scientific_model_C=False, human_GT_created=False, real_biological_n_added=0,
        CHECK_access='FORBIDDEN', remaining_41_cells='NOT_RUN', full_design_cells=42,
        scientific_qualification='NOT_RUN', O06='UNRESOLVED', O15='NOT_QUALIFIED')
    output.mkdir(parents=True, exist_ok=True)
    building = output/('.building-'+rid)
    building.mkdir()
    try:
        shutil.copytree(parent_root, building/'bound_plan')
        if file_hash(building/'bound_plan/manifest.json') != plan['parent_manifest_sha256']:
            raise RouteError('GROUP_PARENT_CHANGED', 'Родительский план изменился при копировании.')
        atomic_json(building/'plan.json', plan)
        atomic_json(building/'control.json', dict(intent='RUN', sequence=0))
        atomic_json(building/'run.json', dict(schema=SCHEMA, run_id=rid, state='PENDING', phase='PREPARE',
            updates={}, plan_sha256=file_hash(building/'plan.json'), CHECK_released=False,
            scientific_model_C=False, profile=PROFILE))
        final = output/rid
        building.rename(final)
        return final
    finally:
        if building.exists(): shutil.rmtree(building)


def _validate_run(root, *, execution=False):
    root = Path(root).resolve()
    if any(f.is_symlink() for f in root.rglob('*')):
        raise RouteError('GROUP_CHANGED', 'Символические ссылки внутри запуска не допускаются.')
    plan, status = read(root/'plan.json'), read(root/'run.json')
    imported = root/'grouped_import.json'
    if imported.exists():
        marker = read(imported)
        if (marker['schema'] != 'czi-route.grouped-result-import/1' or marker['immutable'] is not True
                or marker['resumable'] is not False or marker['run_id'] != plan['run_id']
                or (root/'control.json').exists() or (root/'latest.json').exists()
                or (root/'checkpoints').exists()):
            raise RouteError('GROUP_IMPORT_CHANGED', 'Переносимый результат должен оставаться только для чтения.')
        if execution:
            raise RouteError('GROUP_IMPORT_READ_ONLY', 'Импортированный ZIP не является resume checkpoint.')
    fixed = dict(profile=PROFILE, model_kind='MINIATURE_CONV1X1_NOT_CELLPOSE', actual_CPSAM_recipe_execution=False,
        dose_unit='FULL_WEIGHTED_VALID_TILE_MANIFEST_SWEEP',
        stock_compatible_loss='FLOW_MSE_DIV2_PLUS_FOREGROUND_BCE_VALID_PIXELS',
        inference='ENGINEERING_ORTHOGONAL_LOGIT_MEAN_CC6', scientific_model_C=False,
        human_GT_created=False, real_biological_n_added=0, CHECK_access='FORBIDDEN',
        remaining_41_cells='NOT_RUN', full_design_cells=42, scientific_qualification='NOT_RUN',
        O06='UNRESOLVED', O15='NOT_QUALIFIED')
    if any(type(plan.get(k)) is not type(v) or plan[k] != v for k,v in fixed.items()):
        raise RouteError('GROUP_CHANGED', 'Изменён model/GT/science scope инженерного профиля.')
    uuid.UUID(plan['run_id'])
    if (type(plan['wall_seconds']) is not int or not 1 <= plan['wall_seconds'] <= 21600
            or any(type(plan[n]) not in (int,float) or not math.isfinite(plan[n]) or plan[n] <= 0
                   for n in ('created_at','deadline_unix'))
            or not 0 < plan['deadline_unix']-plan['created_at'] <= plan['wall_seconds']+1
            or abs(plan['deadline_unix']-plan['created_at']-plan['wall_seconds']) > 1
            or set(plan['code']) != set(FILES)
            or any(not isinstance(h,str) or not re.fullmatch('[a-f0-9]{64}',h) for h in plan['code'].values())
            or status['schema'] != SCHEMA or status['profile'] != PROFILE
            or status['CHECK_released'] is not False or status['scientific_model_C'] is not False
            or status['state'] not in ('PENDING','RUNNING','PAUSED','CANCELLED','TIME_LIMIT','FAILED','COMPLETE')
            or status['phase'] not in ('PREPARE','BASELINE','INNER','FINAL','COMPLETE')
            or not isinstance(status['updates'],dict)
            or set(status['updates']) - {'INNER_A_TO_B','INNER_B_TO_A','FINAL_OUTER'}
            or any(type(v) is not int or v < 0 for v in status['updates'].values())):
        raise RouteError('GROUP_CHANGED', 'Изменён срок, scope или состояние запуска.')
    if (plan['schema'] != SCHEMA or plan['profile'] != PROFILE or plan['scientific_model_C'] is not False
            or plan['actual_CPSAM_recipe_execution'] is not False or plan['CHECK_access'] != 'FORBIDDEN'
            or status['plan_sha256'] != file_hash(root/'plan.json') or status['run_id'] != plan['run_id']):
        raise RouteError('GROUP_CHANGED', 'Изменён инженерный профиль или план запуска.')
    parent = p19.validate_plan(root/'bound_plan')
    if file_hash(root/'bound_plan/manifest.json') != plan['parent_manifest_sha256'] or parent['id'] != plan['parent_plan_id']:
        raise RouteError('GROUP_CHANGED', 'Родительский снимок не совпадает.')
    cell = admitted(parent, plan['scenario_id'], plan['target'])
    if (plan['M'] != cell['M'] or plan['seed'] != parent['seed'] or type(plan['cycles']) is not int
            or not 1 <= plan['cycles'] <= 4 or plan['learning_rates'] != [.001, .003, .006, .01][:plan['cycles']]):
        raise RouteError('GROUP_CHANGED', 'Изменены M, seed или frozen dose/LR prefix.')
    if execution and plan['code'] != code_hashes():
        raise RouteError('GROUP_RECOVERY_BLOCKED', 'Код изменился; прежний запуск можно читать, resume запрещён.')
    if execution and plan['created_at'] > time.time()+1:
        raise RouteError('GROUP_CLOCK_INVALID', 'Время создания запуска находится в будущем; выполнение запрещено.')
    return plan, parent, cell


def validate_run(root, *, execution=False):
    try:
        return _validate_run(root, execution=execution)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RouteError('GROUP_CHANGED', 'Исследовательский запуск не прошёл проверку.', detail=str(error)) from error


def control(root, intent):
    if intent not in ('RUN', 'PAUSE', 'CANCEL'):
        raise ValueError(intent)
    root = Path(root)
    previous = read(root/'control.json')
    if previous['intent'] == 'CANCEL' and intent != 'CANCEL':
        raise RouteError('GROUP_CANCELLED', 'Отмена необратима для этого UUID; создайте новый запуск.')
    atomic_json(root/'control.json', dict(intent=intent, sequence=previous['sequence']+1))


def report_html(data):
    e = lambda value: html.escape(str(value))
    rows = ''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in
        (r['design_cell_id'], r['project_id'], r['AP50'], r['AP75'], r['expected_sources']))+'</tr>'
        for r in data['selected_inner_projects'])
    return ('<!doctype html><html lang="ru"><meta charset="utf-8"><title>Групповое SYN-обучение</title>'
        '<style>body{font:16px sans-serif;color:#172c3e;margin:30px;max-width:1200px} '
        'td,th{padding:10px;border:1px solid #ccd5df}table{border-collapse:collapse}.note{background:#fff0c8;padding:18px}</style>'
        '<h1>Групповое обучение · фактический SYN-цикл</h1><p class="note">ENGINEERING_SYN_GROUPED_V1. '
        'Маленькая тестовая сеть; полный Cellpose и научный рецепт P19 не квалифицированы. '
        'Человеческая GT0; реальные n0; модель C не создаётся.</p>'
        f'<p>{e(data["scenario_id"])} · {e(data["target"])} · {e(data["run_id"])}</p>'
        f'<p>Завершены две inner-траектории и новый final-fit. Выбрано проходов: {data["selected_cycles"]}; '
        f'M outer TRAIN: {data["M"]}; исход: {e(data["selection_state"])}.</p>'
        '<p>CHECK ЗАКРЫТ. Остальные41/42ячейки NOT_RUN. Барьер всего исследования и T54 не реализованы; '
        'результаты ниже — только TRAIN inner validation, не перенос на CHECK.</p>'
        '<h2>Полная покроектная внутренняя 3D-проверка</h2><table><tr><th>Design cell</th><th>SYN project</th>'
        '<th>AP50</th><th>AP75</th><th>Источников</th></tr>'+rows+'</table>'
        f'<p>Равный проектный AP50: {e(data["selected_score"])}. Доза и LR prefix определены только по TRAIN.</p>'
        '<h2>Фактические веса и происхождение</h2>'
        f'<p>Base tensor SHA256: {e(data["base_tensor_sha256"])}</p>'
        f'<p>Final tensor SHA256: {e(data["final_tensor_sha256"])}</p>'
        f'<p>Dataset SHA256: {e(data["dataset_sha256"])}</p>'
        '<p>Каждая из трёх моделей начинает от одной SYN-базы с новым optimizer. '
        'В loss точные веса project→source→YX/ZX/ZY→valid tiles; размер проекта не увеличивает его вклад. '
        'Support=1 только на acquired synthetic объёме; неизвестная поддержка не имитируется фоном. '
        'O06/T34/O07/O13/O15/O21 сохранены. Предобучение и реальные биологические утверждения UNKNOWN.</p></html>').encode()


def validate_result(root):
    root = Path(root)
    plan, parent, cell = validate_run(root)
    from .grouped_data import validate
    validate(root, parent, cell)
    release = read(root/'result/manifest.json')
    if release['schema'] != 'czi-route.grouped-result/1' or release['run_plan_sha256'] != file_hash(root/'plan.json'):
        raise RouteError('GROUP_RESULT_CHANGED', 'Неверная привязка результата.')
    if {f.name for f in (root/'result').iterdir()} != set(release['files']) | {'manifest.json'}:
        raise RouteError('GROUP_RESULT_CHANGED', 'Изменён состав результата.')
    for name, rec in release['files'].items():
        f = root/'result'/name
        if f.parent != root/'result' or f.stat().st_size != rec['bytes'] or file_hash(f) != rec['sha256']:
            raise RouteError('GROUP_RESULT_CHANGED', 'Изменён результат.', file=name)
    data = read(root/'result/report.json')
    projects = data['selected_inner_projects']
    expected_projects = {r['design_cell_id']: r['project_id'] for r in parent['catalog']['rows']
                         if r['design_cell_id'] in cell['train_cells']}
    valid_projects = (len(projects) == len(expected_projects)
        and {r['design_cell_id'] for r in projects} == set(expected_projects)
        and all(r['project_id'] == expected_projects[r['design_cell_id']]
                and all(type(r[m]) in (int, float) and 0 <= r[m] <= 1 for m in ('AP50', 'AP75'))
                and r['expected_sources'] == len(next(row for row in parent['catalog']['rows']
                    if row['design_cell_id'] == r['design_cell_id'])['targets'][cell['target']]['TRAIN'])
                for r in projects))
    if (data['run_id'] != plan['run_id'] or data['dataset_sha256'] != file_hash(root/'data/manifest.json')
            or data['CHECK_released'] is not False or data['scientific_model_C'] is not False
            or data['actual_CPSAM_recipe_execution'] is not False
            or not valid_projects or type(data['selected_score']) not in (int, float)
            or not 0 <= data['selected_score'] <= 1
            or abs(data['selected_score']-sum(r['AP50'] for r in projects)/len(projects)) > 1e-12
            or data['final_weights_file_sha256'] != release['files']['model.pt']['sha256']
            or data['gradient_cells'] != cell['train_cells'] or data['excluded_cells'] != cell['excluded_cells']
            or data['M'] != cell['M'] or data['actual_training_trajectories'] != 3
            or type(data['selected_cycles']) is not int or not 1 <= data['selected_cycles'] <= plan['cycles']
            or data['updates'] != dict(INNER_A_TO_B=plan['cycles'], INNER_B_TO_A=plan['cycles'], FINAL_OUTER=data['selected_cycles'])
            or any(type(v) is not int for v in data['updates'].values())
            or data['lr_prefix'] != plan['learning_rates'][:data['selected_cycles']]
            or data['source_GT_array_hashes'] != {sid: s['actual_SYN_array_release_sha256']
                for sid, s in read(root/'data/manifest.json')['sources'].items()}
            or set(data['initialization']) != {'INNER_A_TO_B', 'INNER_B_TO_A', 'FINAL_OUTER'}
            or any(v != dict(base_tensor_sha256=data['base_tensor_sha256'], fresh_optimizer=True,
                            initial_optimizer_state_entries=0) for v in data['initialization'].values())
            or (root/'result/report.html').read_bytes() != report_html(data)):
        raise RouteError('GROUP_RESULT_CHANGED', 'Отчёт потерял привязку или границы.')
    if (root/'grouped_import.json').exists():
        marker = read(root/'grouped_import.json')
        actual = {str(f.relative_to(root)) for f in root.rglob('*') if f.is_file()}
        if actual != set(marker['files']) | {'grouped_import.json'}:
            raise RouteError('GROUP_IMPORT_CHANGED', 'Изменён состав read-only результата.')
        for name, record in marker['files'].items():
            f = p19.p12.path_in(root,name)
            if f.stat().st_size != record['bytes'] or file_hash(f) != record['sha256']:
                raise RouteError('GROUP_IMPORT_CHANGED', 'Изменён импортированный файл.', file=name)
    return data


def export_result(root, target):
    root, target = Path(root).resolve(), Path(target).resolve()
    validate_result(root)
    if target.exists() or target.is_relative_to(root):
        raise RouteError('GROUP_EXPORT_EXISTS', 'Выберите новое имя ZIP вне запуска.')
    from .artifact_paths import protect_destination
    protect_destination(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name('.'+target.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        # A portable, frozen result is intentionally not a resume checkpoint.
        names = [root/'plan.json', root/'run.json']
        names += [f for folder in ('bound_plan', 'data', 'result') for f in sorted((root/folder).rglob('*')) if f.is_file()]
        if sum(f.stat().st_size for f in names) > 256*1024**2:
            raise RouteError('GROUP_EXPORT_BUDGET', 'Результат превышает256MiB.')
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as z:
            for f in names: z.write(f, str(f.relative_to(root)))
        with zipfile.ZipFile(temporary) as z:
            if z.testzip() is not None: raise RouteError('GROUP_EXPORT_CRC', 'ZIP не прошёл CRC.')
        os.link(temporary, target)
    finally:
        if temporary.exists(): temporary.unlink()
    return dict(path=str(target), bytes=target.stat().st_size, sha256=file_hash(target))


def import_result(archive, cache):
    """Read-only cache of old/current portable results; never a resumable job."""
    archive, cache = Path(archive).resolve(), Path(cache).resolve()
    limit = 256*1024**2
    if archive.stat().st_size > limit:
        raise RouteError('GROUP_IMPORT_BUDGET', 'ZIP результата превышает256MiB.')
    digest = file_hash(archive)
    cache.mkdir(parents=True,exist_ok=True)
    final = cache/digest
    with p19.p12.writer(cache):
        if final.exists():
            validate_result(final)
            marker = read(final/'grouped_import.json')
            if marker['archive_sha256'] != digest:
                raise RouteError('GROUP_IMPORT_CHANGED', 'Изменён импортированный результат.')
            return final
        building = cache/('.import-'+uuid.uuid4().hex)
        building.mkdir()
        try:
            with zipfile.ZipFile(archive) as z:
                entries = z.infolist()
                if (len(entries)>6000 or len({i.filename for i in entries}) != len(entries)
                        or sum(i.file_size for i in entries)>limit):
                    raise RouteError('GROUP_IMPORT_BUDGET', 'Недопустимый состав или размер T52 ZIP.')
                for item in entries:
                    name = item.filename
                    allowed = name in ('plan.json','run.json') or name.startswith(('bound_plan/','data/','result/'))
                    if (not allowed or item.is_dir() or stat.S_ISLNK(item.external_attr>>16) or item.flag_bits&1):
                        raise RouteError('GROUP_IMPORT_PATH', 'Выберите экспорт результата T52; ссылки, control/checkpoints и другие пакеты не допускаются.')
                    path = p19.p12.path_in(building, name)
                    path.parent.mkdir(parents=True,exist_ok=True)
                    with z.open(item) as src,path.open('xb') as dst:
                        shutil.copyfileobj(src,dst,1024*1024)
            data = validate_result(building)
            if read(building/'run.json')['state'] != 'COMPLETE' or file_hash(archive) != digest:
                raise RouteError('GROUP_IMPORT_CHANGED', 'Нужен неизменный завершённый результат T52.')
            atomic_json(building/'grouped_import.json', dict(schema='czi-route.grouped-result-import/1',
                archive_sha256=digest, immutable=True, run_id=data['run_id'], resumable=False,
                files={str(f.relative_to(building)):dict(bytes=f.stat().st_size,sha256=file_hash(f))
                       for f in building.rglob('*') if f.is_file()}))
            building.rename(final)
            return final
        except (zipfile.BadZipFile,OSError,ValueError,KeyError,TypeError) as error:
            raise RouteError('GROUP_IMPORT_INVALID', 'ZIP результата T52 не прошёл проверку.', detail=str(error)) from error
        finally:
            if building.exists(): shutil.rmtree(building)
