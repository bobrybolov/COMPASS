"""Paired CHECK effects on exact stacks and one contribution per animal."""
from collections import defaultdict
import csv
from html import escape
from io import StringIO
from itertools import combinations
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from . import experiment_transfer as T
from .analysis_contracts import canonical, commit, read, require, sealed, verify_commit, verify_sealed
from .core import atomic_bytes, atomic_json
from .learning_check_metrics import number
from .learning_density_check import count_ready, density_error
from .xy_volume_acceptance import durable_json, sync

METRICS=('AP50','AP75')
PUBLICATION='compass.experiment-transfer-publication/1'


def mean(values):
    return math.fsum(values)/len(values) if values else None


def count_summary(rows):
    return dict(density_error(rows),N_GT=sum(r['N_GT'] for r in rows),N_pred=sum(r['N_pred'] for r in rows))


def _score(row,metric):
    return number(row['cell']['metrics'],metric) if row['cell'] else None


def _same(left,right):
    if not left['cell'] or not right['cell']:
        return 'CHECK_CELL_UNAVAILABLE'
    a=left['cell']['conditions']
    b=right['cell']['conditions']
    if (a['GT_sha256'],a['GT_file_sha256'])!=(b['GT_sha256'],b['GT_file_sha256']):
        return 'DIFFERENT_GT_REVISION'
    def basis(value):
        operator=value.get('operator') or {}
        return dict(value,operator={k:v for k,v in operator.items() if k!='capture_fields'}) if 'capture_fields' in operator else value
    if basis(a)!=basis(b):
        return 'DIFFERENT_CHECK_OPERATOR_OR_SUPPORT'
    return None


def paired(left,right,policy):
    """Pair by declared position, then verify all physical and numerical conditions."""
    arms=[{r['slot_id']:r for r in rows} for rows in (left,right)]
    require(all(len(index)==len(rows) for index,rows in zip(arms,(left,right))),
            'TRANSFER_PAIR_SCOPE','Один стек дважды в ветви CHECK.')
    pairs=[]
    by_n=defaultdict(list)
    for key in sorted(set(arms[0])|set(arms[1])):
        a,b=(index.get(key) for index in arms)
        row=a or b
        joint=not a or not b
        reason='CHECK_CELL_UNAVAILABLE' if joint else _same(a,b)
        metric={
            m:dict(before=_score(a,m) if a else None,after=_score(b,m) if b else None)
            for m in METRICS}
        for values in metric.values():
            l,r=values['before'],values['after']
            values['delta']=r-l if reason is None and l is not None and r is not None else None
            values['reason']=reason or ('UNDEFINED_EMPTY_MATCHING' if values['delta'] is None else None)
        counts=None
        if reason is None:
            u,v=a['cell'].get('density'),b['cell'].get('density')
            if u and v and count_ready(u) and count_ready(v) and (u['N_GT'],u['V_um3'])==(v['N_GT'],v['V_um3']):
                counts=dict(before=u,after=v)
        pair=dict(slot_id=key,project_id=row['project_id'],biological_unit_id=row['biological_unit_id'],
            scene_id=row['scene_id'],source_id=row.get('source_id'),metrics=metric,reason=reason,
            relation=('RETENTION' if a and a.get('relation')=='TRAIN_ANIMAL' else
                      'ADDED_TRAIN_ANIMAL' if b and b.get('relation')=='TRAIN_ANIMAL' else 'EXTERNAL'),
            check_look='HISTORICAL' if any(x and x.get('check_look')=='HISTORICAL' for x in (a,b)) else 'NO_RECORDED_LOOK',
            counts=counts)
        by_n[row['biological_unit_id']].append(pair)
        pairs.append(pair)
    animals=[]
    for bio,rows in sorted(by_n.items()):
        metrics={}
        for key in METRICS:
            values=[p['metrics'][key]['delta'] for p in rows if p['metrics'][key]['delta'] is not None]
            full=len(values)==len(rows)
            metrics[key]=dict(value=mean(values) if full or policy=='AVAILABLE_ONLY' else None,available=mean(values),
                expected_pairs=len(rows),numeric_pairs=len(values),
                minimum=min(values) if values else None,maximum=max(values) if values else None,
                reason=None if full else 'NO_COMPARABLE_PAIRS' if not values else 'INCOMPLETE_DECLARED_PAIRS')
        matched=[p['counts'] for p in rows if p['counts']]
        counts=dict(expected_pairs=len(rows),numeric_pairs=len(matched),before=None,after=None)
        if matched and (len(matched)==len(rows) or policy=='AVAILABLE_ONLY'):
            counts.update({arm:count_summary([p[arm] for p in matched]) for arm in ('before','after')})
        animals.append(dict(biological_unit_id=bio,project_id=rows[0]['project_id'],relation=rows[0]['relation'],
                            metrics=metrics,density=counts))
    aggregate={}
    for metric in METRICS:
        values=[r['metrics'][metric]['value'] for r in animals if r['metrics'][metric]['value'] is not None]
        available=[r['metrics'][metric]['available'] for r in animals if r['metrics'][metric]['available'] is not None]
        aggregate[metric]=dict(value=mean(values) if len(values)==len(animals) or policy=='AVAILABLE_ONLY' else None,
            available=mean(available),numeric_animals=len(values),expected_animals=len(animals),
            expected_pairs=len(pairs),numeric_pairs=sum(r['metrics'][metric]['numeric_pairs'] for r in animals),
            retained_animals=[r['biological_unit_id'] for r in animals if r['metrics'][metric]['value'] is not None],
            reason='NO_COMPARABLE_PAIRS' if not available else
                'INCOMPLETE_DECLARED_PAIRS' if any(r['metrics'][metric]['reason'] for r in animals) else None)
    return dict(pairs=pairs,animals=animals,aggregate=aggregate,policy=policy,
                averaging='PAIRED_STACKS_WITHIN_ANIMAL_THEN_EQUAL_N',biological_CI=None,p_value=None)


def _absolute(groups):
    ready=[]
    for k,rows in sorted(groups.items(),key=lambda item:str(item[0])):
        animals=defaultdict(list)
        for row in rows:
            animals[row['biological_unit_id']].append(row)
        for bio,units in sorted(animals.items()):
            metrics={}
            for m in METRICS:
                valid=[v for r in units if (v:=_score(r,m)) is not None]
                metrics[m]=dict(value=mean(valid) if len(valid)==len(units) else None,available=mean(valid),
                    expected=len(units),numeric=len(valid))
            counts=[u['cell']['density'] for u in units if u['cell'] and u['cell'].get('density')
                    and count_ready(u['cell']['density'])]
            ready.append(dict(check_revision=k[0],target=k[1],level=k[2],mode=k[3],model_id=k[4],
                project_id=units[0]['project_id'],biological_unit_id=bio,metrics=metrics,
                count_expected=len(units),count_numeric=len(counts),density=count_summary(counts) if counts else None))
    return ready


def summarize(plan,rows):
    groups=defaultdict(list)
    for r in rows:
        key=tuple(r[k] for k in ('check_revision','target','level','mode','model_id'))
        groups[key].append(r)
    comparisons=[]
    scopes=sorted(set(k[:4] for k in groups),key=str)
    for key in scopes:
        models=plan['models']
        selected=sorted(k[4] for k in groups if k[:4]==key)
        for a,b in combinations(selected,2):
            if models[a]['parent']==b or models[b]['kind']=='BASE':
                a,b=b,a
            info=dict(check_revision=key[0],target=key[1],level=key[2],mode=key[3],before=a,after=b,
                      direct_parent=models[b]['parent']==a)
            result=paired(groups[(*key,a)],groups[(*key,b)],plan['selection']['pair_policy'])
            comparisons.append(dict(info,**result))
    return dict(absolute=_absolute(groups),comparisons=comparisons)


def _snapshot(plan,rows,state):
    return sealed(dict(schema=T.REPORT,plan=plan,rows=rows,status=state,statistics=summarize(plan,rows),
        scientific_qualification=False,CHECK_used_to_select=False))


def validate(value):
    from .experiment_transfer_worker import specifications,CELL,matches
    verify_sealed(value,T.REPORT)
    plan=verify_sealed(value['plan'],T.PLAN)
    require(value['CHECK_used_to_select'] is False and value['scientific_qualification'] is False
            and plan['scientific_qualification'] is False and plan['CHECK_used_to_select'] is False,
            'TRANSFER_REPORT','Изменились границы проверки.')
    specs=list(specifications(plan))
    require(len(specs)==len(value['rows']),'TRANSFER_REPORT','Потеряны позиции контрольной матрицы.')
    for (_,spec,slot,model,reason),row in zip(specs,value['rows']):
        require(all(row.get(k)==v for k,v in spec.items()) and (not reason or reason==row['reason'])
                and (row['state']=='MEASURED')==(row['cell'] is not None)
                and (row['state']=='HELD')==bool(row['reason']),
                'TRANSFER_REPORT','Чужая или неполная позиция матрицы CHECK.')
        if row['cell']:
            cell=verify_sealed(row['cell'],CELL)
            require(matches(cell,slot,model,spec,plan),'TRANSFER_REPORT','Изменился оператор или источник ячейки.')
    require(summarize(plan,value['rows'])==value['statistics'],'TRANSFER_REPORT','Не воспроизводятся парные оценки.')
    return value


def publish(job,plan,rows,state):
    value=validate(_snapshot(plan,rows,state))
    path=Path(job)/'snapshots'/(value['id']+'.json')
    if path.is_file():
        require(read(path)==value,'TRANSFER_REPORT_CHANGED','Изменён закреплённый снимок.')
    else:
        durable_json(path,value)
    durable_json(Path(job)/'HEAD.json',dict(id=value['id']))
    return value


def read_snapshot(job,snapshot_id=None):
    job=Path(job)
    ident=T.sha(snapshot_id or read(job/'HEAD.json')['id'])
    value=validate(read(job/'snapshots'/(ident+'.json')))
    require(ident==value['id'] and value['plan']==T.read_plan(job),'TRANSFER_REPORT','Снимок другого запуска.')
    return value


def history(root):
    """List preserved revisions, including a plan saved before calculation."""
    result=[]
    for path in T.jobs(root):
        job=path.parent
        plan=T.read_plan(job)
        title=plan['selection']['title']
        current=read(job/'HEAD.json')['id'] if (job/'HEAD.json').is_file() else None
        revisions=sorted((job/'snapshots').glob('*.json'),key=lambda p:p.stat().st_mtime_ns,reverse=True)
        if not revisions:
            result.append(dict(title=title,path=str(job),snapshot=None,current=True))
        for revision in revisions:
            result.append(dict(title=title,path=str(job),snapshot=revision.stem,current=revision.stem==current))
    return result


def _wire(rows,fields):
    output=StringIO(newline='')
    writer=csv.DictWriter(output,fieldnames=fields,extrasaction='ignore')
    writer.writeheader()
    for r in rows:
        writer.writerow({k:canonical(x).decode() if isinstance(x,(dict,list)) else x for k,x in r.items()})
    return output.getvalue().encode('utf-8')


CELL_COLUMNS=('check_revision','project_id','biological_unit_id','scene_id','target','source_id','model_id',
    'weights_sha256','mode','level','state','reason','independence','TRAIN_overlap','p10_TRAIN_overlap','relation','check_look',
    'AP50','AP75','AP50_counts','AP75_counts','count_error','splits','merges','density','density_reason','conditions','cell_key')


def flat(row):
    cell=row['cell'] or {}
    m=cell.get('metrics',{})
    return dict(row,AP50=number(m,'AP50'),AP75=number(m,'AP75'),
        AP50_counts=m.get('metrics',{}).get('AP50'),AP75_counts=m.get('metrics',{}).get('AP75'),
        count_error=m.get('count_error'),splits=m.get('split_candidates'),merges=m.get('merge_candidates'),
        density=cell.get('density'),density_reason=cell.get('density_reason'),conditions=cell.get('conditions'),
        prediction_evidence=cell.get('prediction_evidence'),cell_key=cell.get('key'))


def tables(value):
    effects=[]
    for c in value['statistics']['comparisons']:
        for a in [*c['animals'],dict(biological_unit_id=None,metrics=c['aggregate'],relation='EQUAL_N')]:
            prefix={k:c[k] for k in ('check_revision','target','level','mode','before','after')}
            effects.extend(dict(prefix,biological_unit_id=a['biological_unit_id'],relation=a['relation'],metric=k,
                **v,p10=a.get('density')) for k,v in a['metrics'].items())
    animals=[dict(a,AP50=a['metrics']['AP50'],AP75=a['metrics']['AP75']) for a in value['statistics']['absolute']]
    columns=CELL_COLUMNS+('prediction_evidence',) if any((r['cell'] or {}).get('prediction_evidence') for r in value['rows']) else CELL_COLUMNS
    return {'CHECK.csv':_wire(map(flat,value['rows']),columns),
            'animals.csv':_wire(animals,('biological_unit_id','project_id','target','check_revision','mode','level',
                                        'model_id','AP50','AP75','count_expected','count_numeric','density')),
            'paired-effects.csv':_wire(effects,('check_revision','target','level','mode','before','after','biological_unit_id',
                'relation','metric','value','available','expected_pairs','numeric_pairs','expected_animals','numeric_animals',
                'retained_animals','reason','p10'))}


def _table(fields,rows):
    def cell(value):
        if isinstance(value,float):
            value=format(value,'.6g')
        return escape('—' if value is None else str(value))
    return '<table border="1" cellspacing="0" cellpadding="4"><thead><tr>'+''.join(
        '<th>'+escape(name)+'</th>' for name in fields
    )+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+cell(x)+'</td>' for x in row)+'</tr>' for row in rows)+'</tbody></table>'


def html(value):
    plan=value['plan']
    title=escape(plan['selection']['title'])
    names={k:dict(title=m['kind'],sha=(m['weights'] or {}).get('sha256')) for k,m in plan['models'].items()}
    model_rows=[]
    for k,m in plan['models'].items():
        train=m['training'] or {}
        model_rows.append((k,m['kind'],names[k]['sha'],m['route'],m['parent'],train.get('mode'),
            train.get('updates'),len(m['history']['TRAIN']),m.get('reason')))
    cells=[]
    for r in map(flat,value['rows']):
        counts=r['density'] or {}
        conditions=r['conditions'] or {}
        z=(conditions.get('geometry') or {}).get('source_z') or []
        cells.append((plan['projects'][r['project_id']]['title'],r['scene_id'],r['target'],
                      r['model_id'][:12],(r['check_revision'] or '')[:9],r['mode'],r['level'],
                      conditions.get('method'),f'{z[0]}–{z[-1]}' if z else None,(conditions.get('GT_sha256') or '')[:10],
                      r['AP50'],r['AP75'],counts.get('N_GT'),counts.get('N_pred'),counts.get('V_um3'),
                      r['reason'] or r['check_look'],r['density_reason']))
    animals=[]
    for a in value['statistics']['absolute']:
        d=a['density'] or {}
        animals.append((a['biological_unit_id'],a['target'],a['model_id'][:12],(a['check_revision'] or '')[:10],
            a['mode']+' / '+a['level'],a['metrics']['AP50']['value'],a['metrics']['AP75']['value'],d.get('N_GT'),d.get('N_pred'),
            d.get('V_um3'),d.get('bias_mm3'),d.get('absolute_error_mm3'),f'{a["count_numeric"]}/{a["count_expected"]}'))
    pairs=[]
    for c in value['statistics']['comparisons']:
        for animal in c['animals']:
            for name,metric in animal['metrics'].items():
                pairs.append((animal['biological_unit_id'],animal['relation'],c['target'],c['before'][:12],c['after'][:12],
                    c['mode'],c['level'],name,metric['value'],metric['available'],metric['numeric_pairs'],
                    metric['expected_pairs'],metric['reason']))
        for name,metric in c['aggregate'].items():
            pairs.append(('Равный вес n','',c['target'],c['before'][:12],c['after'][:12],c['mode'],c['level'],
                name,metric['value'],metric['available'],metric['numeric_pairs'],metric['expected_pairs'],metric['reason']))
    return '<html><head><meta charset="utf-8"></head><body><h1>'+title+'</h1><p>Снимок '+value['id']+'</p><p>'+escape(
        value['status']+' · '+plan['selection']['environment']+' · '+plan['selection']['pair_policy'])+'</p><h2>Версии моделей</h2>'+_table(
        ('Модель','Ветвь','SHA весов','Маршрут','Родитель','Режим','Обновления','TRAIN','Причина'),model_rows
    )+'<h2>Ячейки CHECK</h2>'+_table(
        ('Проект','Стек','Канал','Модель','CHECK','Вход','Уровень','Сшивка','Z','GT','AP50','AP75',
         'N GT','N прогноза','V, мкм³','Причина / история','P10'),cells
    )+'<h2>Оценки по животным</h2>'+_table(
        ('n','Канал','Модель','CHECK','Вход / уровень','AP50','AP75','N GT','N прогноза','V, мкм³',
         'B, мм⁻³','A, мм⁻³','Стеки P10'),animals
    )+'<h2>Попарные эффекты</h2><p>Δ = AP после − AP до. Стеки усредняются внутри животного. Животные получают равный вес.</p>'+_table(
        ('n','Сценарий','Канал','До','После','Вход','Уровень','Метрика','Δ','Доступные Δ','Пар','Ожидается','Причина'),pairs
    )+'</body></html>'


def export(value,destination):
    from PySide6.QtCore import QMarginsF
    from PySide6.QtGui import QGuiApplication,QPageLayout,QPageSize,QPdfWriter,QTextDocument
    validate(value)
    require(QGuiApplication.instance() is not None,'TRANSFER_EXPORT_QT','Откройте COMPASS для формирования PDF.')
    root=Path(destination).resolve()
    root.mkdir(parents=True,exist_ok=True)
    target=root/('CHECK-'+value['id'])
    if target.exists():
        require(read_export(target)==value,'TRANSFER_EXPORT','Уже сохранены другие числа.')
        return target
    document=html(value)
    with TemporaryDirectory(prefix='transfer-publication-',dir=root) as tmp:
        stage=Path(tmp)/'publication'
        stage.mkdir()
        atomic_json(stage/'matrix.json',value)
        atomic_bytes(stage/'report.html',document.encode())
        data=tables(value)
        for name,body in data.items():
            atomic_bytes(stage/name,body)
        writer=QPdfWriter(str(stage/'report.pdf'))
        writer.setTitle(value['plan']['selection']['title'])
        writer.setResolution(96)
        writer.setPageLayout(QPageLayout(QPageSize(QPageSize.A3),QPageLayout.Landscape,QMarginsF(12,12,12,12)))
        rendered=QTextDocument()
        rendered.setHtml(document)
        rendered.print_(writer)
        del writer
        require((stage/'report.pdf').stat().st_size>1000,'TRANSFER_EXPORT','PDF не сформирован.')
        manifest=sealed(dict(schema=PUBLICATION,snapshot_id=value['id'],views=['matrix.json','report.html','report.pdf',*data]))
        durable_json(stage/'publication.json',manifest)
        commit(stage,[*manifest['views'],'publication.json'],binding={'snapshot_id':value['id']},kind='TRANSFER_PUBLICATION')
        sync(stage)
        stage.rename(target)
        sync(root)
    return target


def read_export(path):
    path=Path(path)
    m=verify_sealed(read(path/'publication.json'),PUBLICATION)
    verify_commit(path,binding={'snapshot_id':m['snapshot_id']},kind='TRANSFER_PUBLICATION')
    value=validate(read(path/'matrix.json'))
    require(m['snapshot_id']==value['id'] and (path/'report.html').read_text()==html(value)
            and all((path/name).read_bytes()==raw for name,raw in tables(value).items()),
            'TRANSFER_EXPORT','HTML, CSV или JSON относятся к другому снимку.')
    return value
