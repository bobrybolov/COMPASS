"""Immutable T53 inventory/model evidence. Portable snapshots cannot resume."""
from __future__ import annotations

import csv
import html
import io
import json
import math
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
import uuid
import zipfile

from .core import RouteError, atomic_bytes, atomic_json, file_hash
from . import research_queue as api, grouped_run as group, generalization as p19

SCHEMA='czi-route.research-queue-freeze/1'
LIMIT=512*1024**2


def _sync_directory(path):
    fd=os.open(path,os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)


def _persist(root):
    for path in sorted(root.rglob('*')):
        if path.is_file():
            with path.open('rb') as stream:os.fsync(stream.fileno())
    directories=[root,*[p for p in root.rglob('*') if p.is_dir()]]
    for path in sorted(directories,key=lambda p:len(p.parts),reverse=True):_sync_directory(path)


def inventory(root):
    root=Path(root)
    plan, _, state=api.validate_study(root)
    rows=[]
    for cell in plan['cells']:
        saved=state['cells'][cell['key']]
        row=dict(cell,state=saved['state'],run_id=saved['run_id'],model=None,
            error=saved['error'],completed_trajectories=0,model_zip=None,
            observed_worker_seconds=saved['observed_worker_seconds'],child_evidence=None)
        child=api.child_root(root,cell)
        if child is not None:
            if not cell['selected'] or not cell['executable']:
                raise RouteError('RESEARCH_QUEUE_UNPLANNED_CHILD','Найден запуск вне выбранного допустимого пакета.')
            with api.owner(child):
                child_plan=api.validate_child(root,cell,child)
                if saved['run_id'] not in (None,child_plan['run_id']):
                    raise RouteError('RESEARCH_QUEUE_CHILD_BINDING','UUID в ledger не совпадает с child.')
                status=group.read(child/'run.json')
                row.update(run_id=child_plan['run_id'],state=status['state'])
                if (child/'result/manifest.json').exists():
                    if status['state']!='COMPLETE':
                        raise RouteError('RESEARCH_QUEUE_RECONCILE','Сначала продолжите ту же очередь для сверки готового child без повторного обучения.')
                    model=api.verified_model(root,cell,child)
                    if saved['model'] is not None and saved['model']!=model:
                        raise RouteError('RESEARCH_QUEUE_MODEL_CHANGED','Сохранённая модель не совпадает с ledger.')
                    row.update(model=model,state='ENGINEERING_MODEL_FROZEN',completed_trajectories=3)
                else:
                    row['completed_trajectories']=sum(status['updates'].get(k,0)>=child_plan['cycles'] for k in ('INNER_A_TO_B','INNER_B_TO_A'))
        elif saved['run_id'] is not None or saved['model'] is not None:
            raise RouteError('RESEARCH_QUEUE_CHILD_MISSING','Исчезновение старого child нельзя считать NOT_RUN.')
        rows.append(row)
    return dict(schema=SCHEMA,study_id=plan['id'],parent_plan_id=plan['parent_plan_id'],
        scope=api.PROFILE,state=state['state'],rows=rows,barrier=api.barrier(rows),
        expected_cells=42,expected_final_fits=42,expected_inner_fits=84,expected_trajectories=126,
        actual_completed_trajectories=sum(r['completed_trajectories'] for r in rows),
        selected_cells=sum(r['selected'] for r in rows),CHECK_released=False,scientific_model_C=False,
        human_GT_created=False,real_biological_n_added=0,ETA_seconds=None,
        ETA_reason='FULL_DESIGN_NOT_MEASURED',source_test_use_history=plan['source_test_use_history'],
        previous_revision=plan['previous_revision'],resumable=False)


def report_html(data):
    e=lambda x:html.escape(str(x))
    rows=''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in
        (r['scenario_id'],r['target'],'да' if r['selected'] else 'нет',r['state'],r['completed_trajectories'],
         (r['model'] or {}).get('selection_state','—'),'; '.join(r['reasons']) or r['error'] or '—'))+'</tr>' for r in data['rows'])
    return ('<!doctype html><html lang="ru"><meta charset="utf-8"><title>Очередь исследования</title>'
        '<style>body{font:16px sans-serif;margin:24px;color:#203347}td,th{border:1px solid #bbc;padding:8px}'
        'table{border-collapse:collapse}.note{background:#fff0c8;padding:14px}</style>'
        '<h1>Исследовательская очередь · снимок моделей и причин</h1>'
        '<p class="note">Только инженерная SYN-проверка маленькой сети. Научный Cellpose/P19 не квалифицирован. '
        'CHECK закрыт, O21 не принят; терминальное отсутствие модели не закрывает строгий барьер. '
        'Модель C не создаётся, человеческая GT0, новые реальные n0.</p>'
        f'<p>Study {e(data["study_id"])} · {e(data["state"])}. Выбрано {data["selected_cells"]}/42. '
        f'Фактически завершено траекторий {data["actual_completed_trajectories"]}/126. '
        f'Инженерных моделей {data["barrier"]["engineering_models_frozen"]}/42; научных0/42.</p>'
        '<p>План:42 final +84 inner. ETA всего дизайна: неизвестно; значения времени отдельного worker '
        'не экстраполируются на полный Cellpose. Снимок только для чтения, без resume.</p>'
        '<table><tr><th>Сценарий</th><th>Канал</th><th>Выбран</th><th>Состояние</th><th>Траекторий</th>'
        '<th>Выбор дозы</th><th>Причины</th></tr>'+rows+'</table></html>').encode()


def csv_bytes(data):
    stream=io.StringIO(newline='')
    writer=csv.writer(stream);writer.writerow(['scenario_id','target','selected','state','completed_trajectories','model_sha256','reason'])
    for r in data['rows']:
        writer.writerow([r['scenario_id'],r['target'],r['selected'],r['state'],r['completed_trajectories'],
            (r['model'] or {}).get('weights_sha256',''),';'.join(r['reasons']) or r['error'] or ''])
    return stream.getvalue().encode()


def freeze_study(root):
    root=Path(root).resolve()
    api.validate_study(root)
    with api.owner(root):
        data=inventory(root)
        destination=root/'freezes'/str(uuid.uuid4())
        building=destination.with_name('.building-'+destination.name)
        building.mkdir(parents=True)
        try:
            shutil.copy2(root/'study.json',building/'study.json')
            shutil.copytree(root/'bound_plan',building/'bound_plan')
            head=group.read(root/'head.json');atomic_json(building/'ledger_head.json',head)
            while head is not None:
                path=p19.p12.path_in(root,head['path'])
                target=building/path.relative_to(root);target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,target)
                head=group.read(path)['previous']
            for row in data['rows']:
                if row['model'] is not None:
                    name='models/'+str(row['index']).zfill(2)+'.zip'
                    child=api.child_root(root,row)
                    receipt=group.export_result(child,building/name)
                    row['model_zip']=dict(path=name,bytes=receipt['bytes'],sha256=receipt['sha256'])
                elif row['run_id'] is not None:
                    child=api.child_root(root,row)
                    name='partial/'+str(row['index']).zfill(2)
                    target=building/name;target.mkdir(parents=True)
                    shutil.copy2(child/'plan.json',target/'plan.json')
                    shutil.copy2(child/'run.json',target/'run.json')
                    shutil.copytree(child/'bound_plan',target/'bound_plan')
                    row['child_evidence']=name
            atomic_json(building/'inventory.json',data)
            atomic_bytes(building/'report.html',report_html(data));atomic_bytes(building/'coverage.csv',csv_bytes(data))
            files={str(p.relative_to(building)):dict(bytes=p.stat().st_size,sha256=file_hash(p)) for p in building.rglob('*') if p.is_file()}
            if sum(r['bytes'] for r in files.values())>LIMIT:raise RouteError('RESEARCH_QUEUE_FREEZE_BUDGET','Снимок превышает512MiB.')
            atomic_json(building/'manifest.json',dict(schema=SCHEMA,id=destination.name,study_id=data['study_id'],
                frozen_at=time.time(),immutable=True,resumable=False,CHECK_released=False,scientific_model_C=False,files=files))
            validate_freeze(building)
            _persist(building)
            building.rename(destination)
            _sync_directory(destination.parent)
            return destination
        finally:
            if building.exists():shutil.rmtree(building)


def validate_freeze(root):
    root=Path(root).resolve()
    try:
        m=group.read(root/'manifest.json');uuid.UUID(m['id'])
        if (m['schema']!=SCHEMA or m['immutable'] is not True or m['resumable'] is not False
                or m['CHECK_released'] is not False or m['scientific_model_C'] is not False
                or len(m['files'])>6000 or sum(r['bytes'] for r in m['files'].values())>LIMIT):raise ValueError('manifest')
        actual={str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()}
        if actual!=set(m['files'])|{'manifest.json'} or any(p.is_symlink() for p in root.rglob('*')):raise ValueError('file universe')
        if not {'inventory.json','study.json','coverage.csv','report.html','ledger_head.json'}.issubset(m['files']):raise ValueError('missing contract')
        for name,rec in m['files'].items():
            path=p19.p12.path_in(root,name)
            if type(rec['bytes']) is not int or not 0<=rec['bytes']<=LIMIT or path.stat().st_size!=rec['bytes'] or file_hash(path)!=rec['sha256']:raise ValueError('file '+name)
        data=group.read(root/'inventory.json');plan=group.read(root/'study.json');parent=p19.validate_plan(root/'bound_plan')
        api.validate_plan_fields(root,plan,parent)
        if (data['schema']!=SCHEMA or data['study_id']!=m['study_id'] or data['study_id']!=plan['id']
                or plan['schema']!=api.SCHEMA or plan['parent_manifest_sha256']!=file_hash(root/'bound_plan/manifest.json')
                or plan['cells']!=api.design(parent,plan['selected']) or len(data['rows'])!=42
                or plan['parent_plan_id']!=parent['id'] or data['parent_plan_id']!=parent['id']
                or data['scope']!=api.PROFILE or data['CHECK_released'] is not False
                or data['scientific_model_C'] is not False or data['resumable'] is not False
                or data['human_GT_created'] is not False or type(data['real_biological_n_added']) is not int or data['real_biological_n_added']!=0):raise ValueError('binding/scope')
        head=group.read(root/'ledger_head.json');latest=None;generation=None
        while head is not None:
            path=p19.p12.path_in(root,head['path'])
            if file_hash(path)!=head['sha256']:raise ValueError('ledger hash')
            state=group.read(path)
            if latest is None:latest=state;generation=state['generation']
            if (state['generation']!=generation or state['plan_sha256']!=file_hash(root/'study.json')
                    or state['id']!=plan['id'] or state['CHECK_released'] is not False):raise ValueError('ledger identity')
            generation-=1;head=state['previous']
        if generation!=-1 or latest['state']!=data['state']:raise ValueError('ledger gap/state')
        with tempfile.TemporaryDirectory(prefix='czi-research-readback-') as temporary:
            for row,expected in zip(data['rows'],plan['cells']):
                if any(type(row[k]) is not type(v) or row[k]!=v for k,v in expected.items()):raise ValueError('cell design')
                if (type(row['completed_trajectories']) is not int or type(row['observed_worker_seconds']) not in (int,float)
                        or not math.isfinite(row['observed_worker_seconds']) or row['observed_worker_seconds']<0):raise ValueError('duration/count')
                if row['model'] is None:
                    if row['model_zip'] is not None or row['state'] not in api.CELL_STATES-{'ENGINEERING_MODEL_FROZEN'} or row['completed_trajectories'] not in (0,1,2):raise ValueError('missing model')
                    if row['run_id'] is None:
                        if (row['child_evidence'] is not None or row['completed_trajectories']!=0
                                or row['state']!=latest['cells'][row['key']]['state']):raise ValueError('unstarted count/state')
                    else:
                        partial=p19.p12.path_in(root,row['child_evidence'])
                        child_plan=api.validate_child(root,row,partial)
                        status=group.read(partial/'run.json')
                        count=sum(status['updates'].get(k,0)>=child_plan['cycles'] for k in ('INNER_A_TO_B','INNER_B_TO_A'))
                        if row['state']!=status['state'] or row['run_id']!=child_plan['run_id'] or row['completed_trajectories']!=count:raise ValueError('partial trajectory evidence')
                else:
                    if row['child_evidence'] is not None or not row['selected'] or not row['executable']:raise ValueError('unplanned model')
                    rec=row['model_zip'];path=p19.p12.path_in(root,rec['path'])
                    if m['files'].get(rec['path'])!={k:rec[k] for k in ('bytes','sha256')}:raise ValueError('model ZIP binding')
                    imported=group.import_result(path,Path(temporary)/str(row['index']))
                    model=api.verified_model(root,row,imported)
                    if row['model']!=model or row['run_id']!=model['run_id'] or row['state']!='ENGINEERING_MODEL_FROZEN' or row['completed_trajectories']!=3:raise ValueError('model evidence')
        fixed=dict(expected_cells=42,expected_final_fits=42,expected_inner_fits=84,expected_trajectories=126,
            actual_completed_trajectories=sum(r['completed_trajectories'] for r in data['rows']),
            selected_cells=sum(r['selected'] for r in data['rows']),barrier=api.barrier(data['rows']),
            source_test_use_history=plan['source_test_use_history'],previous_revision=plan['previous_revision'],
            ETA_seconds=None,ETA_reason='FULL_DESIGN_NOT_MEASURED')
        if any(type(data.get(k)) is not type(v) or data[k]!=v for k,v in fixed.items()):raise ValueError('coverage/barrier')
        if (root/'report.html').read_bytes()!=report_html(data) or (root/'coverage.csv').read_bytes()!=csv_bytes(data):raise ValueError('trusted report/table')
        return data
    except (OSError,ValueError,KeyError,TypeError,zipfile.BadZipFile) as error:
        raise RouteError('RESEARCH_QUEUE_FREEZE_CHANGED','Снимок очереди не прошёл проверку.',detail=str(error)) from error


def export_freeze(root,target):
    root,target=Path(root).resolve(),Path(target).resolve();validate_freeze(root)
    from .artifact_paths import protect_destination
    protect_destination(target)
    if target.exists():raise RouteError('RESEARCH_QUEUE_EXPORT_EXISTS','Выберите новое имя ZIP; открытый снимок сохранён.')
    target.parent.mkdir(parents=True,exist_ok=True);temporary=target.with_name('.'+target.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with zipfile.ZipFile(temporary,'x',zipfile.ZIP_DEFLATED) as z:
            for p in sorted(root.rglob('*')):
                if p.is_file():z.write(p,str(p.relative_to(root)))
        with zipfile.ZipFile(temporary) as z:
            if z.testzip() is not None:raise ValueError('CRC')
        with temporary.open('rb') as stream:os.fsync(stream.fileno())
        os.link(temporary,target)
        _sync_directory(target.parent)
        return dict(path=str(target),bytes=target.stat().st_size,sha256=file_hash(target))
    finally:
        if temporary.exists():temporary.unlink()


def import_freeze(archive,cache):
    archive,cache=Path(archive).resolve(),Path(cache).resolve()
    if archive.stat().st_size>LIMIT:raise RouteError('RESEARCH_QUEUE_IMPORT_BUDGET','ZIP превышает512MiB.')
    if not zipfile.is_zipfile(archive):raise RouteError('RESEARCH_QUEUE_ZIP_INVALID','ZIP пуст или повреждён. Прежний снимок сохранён; выберите корректный архив T53.')
    from .artifact_paths import protect_destination
    protect_destination(cache/'new-import')
    if any(any((a/n).is_file() for n in ('study.json','experiment.json','project.sqlite3')) for a in (cache,*cache.parents)):
        raise RouteError('RESEARCH_QUEUE_IMPORT_CACHE','Кэш просмотра должен находиться вне проектов, очередей и immutable-снимков.')
    digest=file_hash(archive);cache.mkdir(parents=True,exist_ok=True);destination=cache/digest
    with p19.p12.writer(cache):
        if destination.exists():validate_freeze(destination);return destination
        temporary=cache/('.import-'+uuid.uuid4().hex);temporary.mkdir()
        try:
            with zipfile.ZipFile(archive) as z:
                entries=z.infolist()
                if len(entries)>6000 or len({v.filename for v in entries})!=len(entries) or sum(v.file_size for v in entries)>LIMIT:
                    raise RouteError('RESEARCH_QUEUE_IMPORT_BUDGET','Недопустимый состав или размер ZIP.')
                for v in entries:
                    if v.is_dir() or stat.S_ISLNK(v.external_attr>>16) or v.flag_bits&1:
                        raise RouteError('RESEARCH_QUEUE_IMPORT_PATH','Папки, ссылки и шифрование в ZIP запрещены.')
                    path=p19.p12.path_in(temporary,v.filename);path.parent.mkdir(parents=True,exist_ok=True)
                    with z.open(v) as source,path.open('xb') as out:shutil.copyfileobj(source,out,1024*1024)
            validate_freeze(temporary)
            if file_hash(archive)!=digest:raise RouteError('RESEARCH_QUEUE_IMPORT_CHANGED','ZIP изменился во время чтения.')
            _persist(temporary);temporary.rename(destination);_sync_directory(cache);return destination
        except zipfile.BadZipFile as error:
            raise RouteError('RESEARCH_QUEUE_ZIP_INVALID','ZIP повреждён; прежний снимок сохранён.') from error
        finally:
            if temporary.exists():shutil.rmtree(temporary)
