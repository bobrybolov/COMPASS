"""Additive T56 snapshots and human-reviewable recomputation plans."""
from __future__ import annotations
import csv,fcntl,html,io,json,os,shutil,tempfile,uuid,zipfile
from pathlib import Path
from .core import RouteError,atomic_json,canonical,file_hash
from .dependency_graph import validate,assess
from .artifact_paths import protect_destination


def read_snapshot(path):
    p=Path(path)
    try:
        if p.stat().st_size>16*1024**2:raise ValueError('16MiB snapshot limit')
        return validate(json.loads(p.read_text()))
    except (OSError,ValueError,TypeError) as error:raise RouteError('DEPENDENCY_SNAPSHOT_UNREADABLE','Не удалось прочитать поддерживаемый снимок зависимостей.',detail=str(error)) from error


def publish(directory,snapshot):
    validate(snapshot)
    if len(canonical(snapshot))>16*1024**2:raise RouteError('DEPENDENCY_SNAPSHOT_BUDGET','Снимок превышает16МиБ; предыдущие версии сохраняются.')
    root=Path(directory)/'dependency_snapshots';protect_destination(root/'new-snapshot');root.mkdir(exist_ok=True)
    with (root/'.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        target=root/snapshot['id']
        if target.exists():
            if read_snapshot(target/'snapshot.json')!=snapshot:raise RouteError('DEPENDENCY_SNAPSHOT_CHANGED','Прежний снимок изменён; он не перезаписывается.')
            return target
        staging=root/('.writing-'+str(uuid.uuid4()));staging.mkdir()
        try:
            atomic_json(staging/'snapshot.json',snapshot)
            with (staging/'snapshot.json').open('rb') as stream:os.fsync(stream.fileno())
            fd=os.open(staging,os.O_RDONLY)
            try:os.fsync(fd)
            finally:os.close(fd)
            os.rename(staging,target);fd=os.open(root,os.O_RDONLY)
            try:os.fsync(fd)
            finally:os.close(fd)
        finally:
            if staging.exists():shutil.rmtree(staging)
    return target


def history(directory):
    root=Path(directory)/'dependency_snapshots'
    return sorted(root.glob('*/snapshot.json'),key=lambda p:p.stat().st_mtime_ns,reverse=True)


def csv_bytes(assessment):
    stream=io.StringIO(newline='');writer=csv.writer(stream);writer.writerow(['key','stage','state','reuse_verified','action','reasons'])
    for row in assessment['rows']:
        values=[row['key'],row['stage'],row['state'],row['reuse_allowed'],row['action'],'; '.join(c['origin']+':'+c['reason']+' '+c['path'] for c in row['causes'])]
        writer.writerow(["'"+str(v) if str(v).lstrip().startswith(('=','+','-','@')) else v for v in values])
    return ('\ufeff'+stream.getvalue()).encode()


def report_html(assessment):
    e=lambda value:html.escape(str(value));rows=''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in (r['label'],r['stage'],r['state'],r['action'],'; '.join(c['origin']+' → '+c['reason'] for c in r['causes'])))+'</tr>' for r in assessment['rows'])
    return ('<!doctype html><html lang="ru"><meta charset="utf-8"><title>Актуальность результатов</title><style>body{font:16px sans-serif;margin:24px;color:#24364b}table{border-collapse:collapse}td,th{border:1px solid #bbc;padding:7px}.note{background:#fff0ca;padding:14px}</style>'
        '<h1>Актуальность и план новых поколений · T56</h1><p class="note">Повторное использование означает совпадение проверенных зависимостей и целостность артефакта. Это не научная квалификация и не допуск к CHECK. Проверка не запускает расчёт. Старые поколения сохраняются.</p>'
        '<p>Подтверждено '+e(assessment['verified_reusable'])+' из '+e(assessment['expected'])+' текущих узлов.</p><table><tr><th>Результат</th><th>Этап</th><th>Состояние</th><th>Действие</th><th>Причины</th></tr>'+rows+'</table><h2>Порядок новых поколений</h2><pre>'+e(json.dumps(assessment['recompute_plan'],ensure_ascii=False,indent=2))+'</pre></html>').encode()


def export_assessment(previous,current,target):
    result=assess(previous,current);target=Path(target).resolve();protect_destination(target)
    if target.exists():raise RouteError('DEPENDENCY_EXPORT_EXISTS','Выберите новое имя; прежний пакет сохраняется.')
    contents={'previous.json':canonical(previous),'current.json':canonical(current),'assessment.json':canonical(result),'results.csv':csv_bytes(result),'report.html':report_html(result)}
    import hashlib
    manifest=dict(schema='czi-route.dependency-export/1',files={n:dict(bytes=len(b),sha256=hashlib.sha256(b).hexdigest()) for n,b in contents.items()},raw_or_weights_included=False,new_computation=False)
    contents['manifest.json']=canonical(manifest);target.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.dependency-',suffix='.tmp',dir=target.parent);os.close(fd);temporary=Path(name)
    try:
        with zipfile.ZipFile(temporary,'w',zipfile.ZIP_DEFLATED) as z:
            for n,b in contents.items():z.writestr(n,b)
        with zipfile.ZipFile(temporary) as z:
            if z.testzip() is not None or any(z.read(n)!=b for n,b in contents.items()):raise RouteError('DEPENDENCY_EXPORT_CHANGED','Проверка записанного пакета не прошла.')
        with temporary.open('rb') as stream:os.fsync(stream.fileno())
        os.link(temporary,target);fd=os.open(target.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:temporary.unlink(missing_ok=True)
    return dict(path=str(target),sha256=file_hash(target),members=len(contents))
