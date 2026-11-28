"""One immutable numerical source for offline HTML, PDF and exact tables."""
from __future__ import annotations

from html import escape
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from . import experiment_comparison as E, experiment_comparison_metrics as M
from .analysis_contracts import atomic_bytes, commit, read, require, sealed, verify_commit, verify_sealed
from .experiment_report import csv_bytes
from .xy_volume_acceptance import durable_json, sync

SCHEMA = 'compass.experiment-comparison-publication/1'
FILES = ('snapshot.json','observations.csv','groups.csv','report.html','report.pdf','publication.json')
OBSERVATION_COLUMNS = ('project_id','binding_id','biological_unit_id','observed_value','observed_unit',
                       'unnormalized_value','value','numerator','denominator','V','unit','value_kind',
                       'state','reason','limitations','coverage','strata','raw_by_family','p16','physical_support_sha256')


def validate_snapshot(value):
    from .experiment_question import Prepared,validate
    if isinstance(value,Prepared):return validate(value)
    verify_sealed(value,E.SNAPSHOT)
    plan=verify_sealed(value['plan'],E.PLAN)
    require(plan['normalization']==M.normalization(plan['normalization']) and value['p_value'] is None
            and value['biological_CI'] is None and value['claim_scope']=='DESCRIPTIVE',
            'COMPARISON_RESULT', 'Неверный описательный численный снимок.')
    require(set(value['observations'])==set(plan['inputs'])==set(plan['bindings'])
            and set(plan['source_proofs'])=={pid for pid,ref in plan['bindings'].items() if ref}
            and all(r['binding_id']==plan['bindings'][pid] and r['biological_unit_id']==plan['inputs'][pid]['biological_unit_id']
                    for pid,r in value['observations'].items())
            and [g['term_id'] for g in value['groups']]==[t['term_id'] for t in plan['terms']],
            'COMPARISON_RESULT', 'Изменён состав результатов.')
    for g,t in zip(value['groups'],plan['terms'],strict=True):
        selected=[pid for pid,m in sorted(plan['inputs'].items()) if M.matches(t,m['values'])]
        usable=[pid for pid in selected if value['observations'][pid]['eligible']]
        require(g['projects']==selected and g['eligible']==usable and g['coefficient']==t['coefficient'],
                'COMPARISON_RESULT', 'Подменён состав терма.')
        if g['value'] is not None:
            vals=[value['observations'][pid]['value'] for pid in usable]
            require(vals and all(map(E.finite,vals)) and math.fsum(vals)/len(vals)==g['value'],
                    'COMPARISON_RESULT', 'Среднее терма расходится с наблюдениями.')
    if value['estimate_status']=='AVAILABLE':
        q=plan['query']
        ratio_ok=not (q['metric'].startswith('NET') or q['metric'] in ('DELTA_N','Z_DELTA_PP'))
        calculated=M.contrasts(value['groups'],plan['operation'] if ratio_ok else 'CONTRAST',plan['reference'])
        require(value['comparability_status'] in ('COMPARABLE','DESCRIPTIVE_WITH_LIMITATIONS')
                and calculated['estimate'] is not None and all(value[k]==v for k,v in calculated.items()),
                'COMPARISON_RESULT','Контраст расходится с закреплёнными наблюдениями.')
    else:
        require(all(value[k] is None for k in ('estimate','fold','percent','log2fold')),
                'COMPARISON_RESULT','У недоступного контраста присутствует число.')
    return value


def _format(value):
    if value is None:
        return '—'
    if isinstance(value,float):
        return f'{value:.7g}'
    if isinstance(value,(list,dict)):
        return json.dumps(value,ensure_ascii=False,sort_keys=True)
    return str(value)


def _csv(fields, rows):
    return csv_bytes([{k:r.get(k) for k in fields} for r in rows],fields=fields)


def _table(fields, rows):
    tags='<tr>'+''.join('<th>'+escape(label)+'</th>' for _,label in fields)+'</tr>'
    for row in rows:
        tags+='<tr>'+''.join('<td>'+escape(_format(row.get(k)))+'</td>' for k,_ in fields)+'</tr>'
    return '<table>'+tags+'</table>'


def _plot(value, labels):
    """SVG uses a single numerical axis only when the observations share a scale."""
    if value['comparability_status'] not in ('COMPARABLE','DESCRIPTIVE_WITH_LIMITATIONS'):
        return None
    points=[(pid,r['value']) for pid,r in sorted(value['observations'].items()) if r['eligible']]
    if not points:
        return None
    nums=[v for _,v in points]
    lo,hi=min(nums),max(nums)
    if hi==lo:
        delta=max(1.,abs(lo)*.05)
        lo,hi=lo-delta,hi+delta
    h=50+25*len(points)
    parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="820" height="{h}" viewBox="0 0 820 {h}">',
           f'<rect width="820" height="{h}" fill="white"/>',
           f'<path d="M 280 20 V {h-22} H 790" fill="none" stroke="#66849c"/>']
    for i,(pid,v) in enumerate(points):
        y=25+25*i
        x=280+510*(v-lo)/(hi-lo)
        label=labels.get(pid,pid)
        volume=value['observations'][pid].get('V')
        if volume is not None:
            label+=f' · {volume:.3g} мкм³'
        parts.extend([f'<text x="12" y="{y+4}" font-size="13" fill="#183348">{escape(label[:39])}</text>',
                      f'<circle cx="{x}" cy="{y}" r="4.5" fill="#096f9c"/>'])
    parts.append(f'<text x="280" y="{h-5}" font-size="12">{_format(lo)}</text>')
    parts.append(f'<text x="790" y="{h-5}" text-anchor="end" font-size="12">{_format(hi)}</text></svg>')
    return ''.join(parts)


def presentation(value, labels=None, *, plot_reference=None):
    labels=labels or {}
    plan=value['plan']
    q=plan['query']
    observations=[dict(r,project_id=pid,label=labels.get(pid,pid),
                       seen=f"{r['coverage']['numeric']}/{r['coverage']['expected']}",
                       explanation=', '.join(x for x in (r.get('reason'),*r['limitations']) if x))
                  for pid,r in sorted(value['observations'].items())]
    samples=_table((('label','Проект'),('observed_value','Наблюдаемое'),('observed_unit','Ед.'),
                    ('value','По профилю'),('unit','Ед.'),('seen','Покрытие'),('explanation','Причина')),observations)
    support=_table((('label','Проект'),('value_kind','Вид'),('numerator','Числитель'),('denominator','Знаменатель'),
                    ('V','Объём, мкм³'),('state','Статус')),observations)
    families=[dict(data,project=r['label'],family=family) for r in observations
              for family,data in r.get('raw_by_family',{}).items()]
    native=('<h3>Наблюдаемый RAW по семьям съёмки</h3>'+_table(
        (('project','Проект'),('family','Семья'),('value','Значение'),('unit','Ед.'),('state','Статус')),families)) if families else ''
    groups=_table((('term_id','Терм'),('expected','Ожидается'),('observations','Проекты'),('biological_n','Biological n'),
                   ('experimental_n','Независимые n'),('value','Оценка'),('reason','Причина')),value['groups'])
    title=f"{q['metric']} · {q['target']} · {q['domain']} · {q['count_rule']} · {q['depth']}"
    plot=(f'<img src="{escape(plot_reference,quote=True)}" width="680" alt="Наблюдения">' if plot_reference
          else _plot(value,labels) or '')
    reasons=escape(', '.join(value['reasons']) or '—')
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>COMPASS · сравнение</title>
<style>
body {{ font-family: sans-serif; color: #183348; margin: 24px; }}
table {{ border-collapse: collapse; width: 100%; }}
td, th {{ border: 1px solid #c6d4df; padding: 6px; text-align: left; }}
th {{ background: #ecf4fa; }} svg {{ max-width: 820px; }}
pre {{ white-space: pre-wrap; }} .notice {{ background:#edf5f9; padding: 10px; }}
</style></head><body><h1>Сравнение проектов COMPASS</h1>
<h2>{escape(title)}</h2><p class="notice">{escape(value['comparability_status'])} · {escape(plan['environment'])} · {reasons}</p>
<p>Оценка {_format(value['estimate'])} · отношение {_format(value['fold'])} · изменение {_format(value['percent'])} %</p>
<p>Статистика {escape(value['inference_status'])}. Снимок {escape(value['id'])}.</p>
<h3>Состав контраста</h3>{groups}<h3>Измерения по наблюдениям</h3>{samples}{plot}
<h3>Физическая опора</h3>{support}
{native}
<h3>Профиль нормализации и условия</h3>
<pre>{escape(json.dumps(plan['normalization'],ensure_ascii=False,indent=2))}</pre>
<pre>{escape(json.dumps(plan['terms'],ensure_ascii=False,indent=2))}</pre>
<p>Точные строки и источники сохранены в snapshot.json, observations.csv и groups.csv.</p></body></html>"""


def qt_plot(value, labels):
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    plot=_plot(value,labels)
    if not plot:
        return None
    renderer=QSvgRenderer(plot.encode('utf-8'))
    image=QImage(renderer.defaultSize(),QImage.Format_RGB32)
    image.fill(0xffffffff)
    painter=QPainter(image)
    try:
        renderer.render(painter)
    finally:
        painter.end()
    return image


def _pdf(path, value, labels):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QGuiApplication, QPageSize, QPdfWriter, QTextDocument
    require(QGuiApplication.instance(), 'COMPARISON_PDF_ENV', 'Публикация PDF требует среду Qt.')
    document=QTextDocument()
    image=qt_plot(value,labels)
    if image is not None:
        document.addResource(QTextDocument.ImageResource,QUrl('points.png'),image)
    document.setHtml(presentation(value,labels,plot_reference='points.png' if image is not None else None))
    writer=QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.A4))
    writer.setResolution(96)
    document.print_(writer)
    require(path.is_file() and path.stat().st_size>1000, 'COMPARISON_PDF', 'PDF не опубликован.')


def publish(destination, snapshot, *, labels=None):
    from .experiment_question import Prepared
    if isinstance(snapshot,Prepared):
        from .experiment_question_report import publish as current
        return current(destination,snapshot,labels=labels)
    value=validate_snapshot(snapshot)
    labels=dict(labels or {})
    root=Path(destination).resolve(strict=True)
    revision=sealed(dict(schema=SCHEMA,numeric_id=value['id'],labels=labels,files=list(FILES[:-1])))
    target=root/('compass-comparison-'+revision['id'][:24])
    def check_existing():
        require(read_publication(target)[1]==revision, 'COMPARISON_PUBLICATION',
                'По адресу вывода сохранена другая редакция.')
    if target.exists():
        check_existing()
        return target
    with TemporaryDirectory(prefix='.compass-comparison-',dir=root) as temp:
        stage=Path(temp)/'publication'
        stage.mkdir()
        durable_json(stage/'snapshot.json',value)
        rows=[dict(r,project_id=pid) for pid,r in sorted(value['observations'].items())]
        atomic_bytes(stage/'observations.csv',_csv(OBSERVATION_COLUMNS,rows))
        atomic_bytes(stage/'groups.csv',_csv(('term_id','coefficient','projects','eligible','expected','observations',
                    'biological_n','experimental_n','value','reason'),value['groups']))
        atomic_bytes(stage/'report.html',presentation(value,labels).encode())
        _pdf(stage/'report.pdf',value,labels)
        durable_json(stage/'publication.json',revision)
        commit(stage,FILES,binding=dict(numeric_id=value['id'],publication_id=revision['id']),kind='EXPERIMENT_COMPARISON')
        for name in (*FILES,'commit.json'):
            sync(stage/name)
        sync(stage)
        read_publication(stage)
        try:
            stage.rename(target)
        except OSError:
            if not target.is_dir():
                raise
            check_existing()
        sync(root)
    return target


def read_publication(path):
    p=Path(path)
    root=p.parent if p.is_file() else p
    if ((root/'publication.json').is_file() and read(root/'publication.json').get('schema')=='compass.experiment-comparison-publication/2'
        or p.is_file() and p.suffix.lower() in ('.pdf','.zip') and not (root/'publication.json').is_file()):
        from .experiment_question_report import read_publication as current
        return current(path)
    require(not root.is_symlink(), 'COMPARISON_PATH', 'Ссылка вместо пакета сравнения.')
    manifest=verify_sealed(read(root/'publication.json'),SCHEMA)
    proof=verify_commit(root,binding=dict(numeric_id=manifest['numeric_id'],publication_id=manifest['id']),
                        kind='EXPERIMENT_COMPARISON')
    require(set(proof['files'])==set(FILES), 'COMPARISON_PUBLICATION', 'Неполное замыкание публикации.')
    value=validate_snapshot(read(root/'snapshot.json'))
    require(value['id']==manifest['numeric_id'], 'COMPARISON_PUBLICATION', 'Отчёт другой численной редакции.')
    return value,manifest
