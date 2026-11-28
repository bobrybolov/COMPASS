"""Disposable, source-bound monitor metadata; no arrays or execution commands."""
from pathlib import Path
from .analysis_contracts import sealed,require
from .core import file_hash
from .remote_contracts import read_json

SCHEMA='compass.learning-monitor-snapshot/1'
HEADS=('CHECK_HEAD.json','CHECK3D_HEAD.json','APPLICATION_HEAD.json','report.html')
JSON_FILES=('status.json','model-collection.json','remote-receive.json','registered-models.json',
    'receiving-intent.json','check-plan.json','application-plan.json','application-progress.json')
FLAGS=('origin.json','active-operation.json','remote-launch.json','report.json','report.html')


def collect(root,index,previous,source,progress=lambda _:None):
    from . import learning_run as R
    root=Path(root).resolve();require(isinstance(previous,dict) and set(previous)<=set(HEADS),
        'LEARNING_MONITOR_REQUEST','Неверный набор сохранённых редакций монитора.')
    cache=getattr(index,'learning_plans',{})
    pin=file_hash(root/'plan.json');key=(str(root),pin)
    if key not in cache:
        cache={key:R.plan(root)};index.learning_plans=cache
    plan=cache[key];progress('Проверяется состояние процесса')
    active=R.alive(root) if (root/'origin.json').is_file() else False
    files={name:read_json(root/name) for name in JSON_FILES if (root/name).is_file()}
    require('status.json' in files,'LEARNING_MONITOR_STATUS','Нет сохранённого состояния запуска.')
    flags={name:(root/name).is_file() for name in (*JSON_FILES,*FLAGS)}
    stamps={name:(root/name).stat().st_mtime_ns if (root/name).is_file() else None for name in HEADS}
    results={}
    for head,name in zip(HEADS[:3],('CHECK','CHECK 3D','APPLICATION')):
        if stamps[head] is None or stamps[head]==previous.get(head):continue
        progress('Проверяется '+name)
        if name=='CHECK':
            from .learning_results import latest_check
            value=latest_check(root,metadata_only=True)
        elif name=='CHECK 3D':
            from .learning_check3d import latest
            value=latest(root,metadata_only=True)
        else:
            from .learning_apply import latest
            value=latest(root,metadata_only=True)
        # Bind the displayed revision to the exact head used for the read.
        require((root/head).stat().st_mtime_ns==stamps[head],
            'LEARNING_MONITOR_STALE','Результат обновился во время чтения; повторяем проверку.')
        results[name]=value or {}
    html=None
    if stamps['report.html'] is not None and stamps['report.html']!=previous.get('report.html'):
        require((root/'report.html').stat().st_size<=8*1024**2,'LEARNING_MONITOR_BUDGET','Отчёт превышает лимит монитора.')
        html=(root/'report.html').read_text()
    require(file_hash(root/'plan.json')==pin,'LEARNING_MONITOR_STALE','План запуска изменился во время чтения.')
    from .learning_jobs import python_for
    try:python=str(python_for(root))
    except Exception:python=''
    return sealed(dict(schema=SCHEMA,root=str(root),source=source,plan=plan,plan_sha256=pin,
        active=active,files=files,flags=flags,stamps=stamps,results=results,report_html=html,python=python,
        progress={t:read_json(root/'progress'/(t+'.json')) if (root/'progress'/(t+'.json')).is_file() else {} for t in plan['targets']},
        received={t:(root/'targets'/t/'model-commit.json').is_file() for t in plan['targets']},
        cards={t:read_json(root/'targets'/t/'model-card.json') if (root/'targets'/t/'model-commit.json').is_file() else {} for t in plan['targets']},
        target_states={t:read_json(root/'targets'/t/'state.json') if (root/'targets'/t/'state.json').is_file() else {} for t in plan['targets']}))
