"""D08: identical panel/case rows in GUI, HTML, PDF and portable exact tables."""
from collections import defaultdict
from contextlib import contextmanager
from html import escape
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import signal
import time
from tempfile import TemporaryDirectory
import unicodedata
from zipfile import ZipFile,ZIP_DEFLATED

from . import experiment_question as Q
from .analysis_contracts import (atomic_bytes,atomic_json,canonical,commit,file_hash,identity,inside,read,
    require,sealed,verify_commit,verify_sealed)
from .analysis_dataset_report import ATTACHMENT,_verify_attachment
from .experiment_report import csv_bytes
from .xy_volume_acceptance import sync

SCHEMA='compass.experiment-comparison-publication/2'
ATTACHMENT_SCHEMA='compass.experiment-question-attachment/1'
RENDERER='compass.experiment-question-report/1'
COHORTS={'ALL_EXPECTED':'Все сцены','QC_SELECTED':'QC','EXPLICIT_INCLUDE':'Явно оставлены','EXPLICIT_EXCLUDE':'Явно исключены'}
FILTERS={'ALL_IDS':'Все ID','WITHOUT_BAD':'Без BAD','WITHOUT_BAD_OR_CENSORED':'Без BAD и усеч.'}


def panel_order(prepared):
    families=list(Q.P.FAMILIES);targets=list(Q.M.L.TARGETS)
    def key(panel):
        axes=panel['axes'];target=axes['target'].split('/')[0]
        return (families.index(panel['family']),targets.index(target),axes['metric'],panel['id'])
    return sorted(prepared.snapshot['panels'],key=key)


def case_order(prepared,panel):
    def key(cid):
        q=prepared.cases[cid]['source']['plan']['query']
        return (list(COHORTS).index(q['cohort']),list(FILTERS).index(q['filter']),
            list(Q.M.L.DEPTHS).index(q['depth']),cid)
    return sorted(panel['case_ids'],key=key)


def fmt(value):
    if value is None:return 'н/д'
    if isinstance(value,(dict,list)):return json.dumps(value,ensure_ascii=False,sort_keys=True)
    return str(value)


def view(q):
    return COHORTS[q['cohort']]+' / '+FILTERS[q['filter']]+' / '+('наблюдение' if q['depth']=='OBSERVED_CORE' else 'модель40мкм')


def plot_number(value):
    return format(value,'.6g') if isinstance(value,(int,float)) and math.isfinite(value) else fmt(value)


def full_headline(prepared):
    snapshot=prepared.snapshot
    query=snapshot['plan']['question']['query']
    primary=prepared.cases[snapshot['primary_case_id']]['source']['observations']
    units={r.get('unit') for r in primary.values() if r.get('value') is not None}
    unit=next(iter(units)) if len(units)==1 else None
    from .experiment_measurement_registry import METRIC_NAMES

    measure=METRIC_NAMES.get(query['metric'],query['metric'])
    names=dict(zip(Q.M.L.TARGETS,('AF488','AF647','DAPI')))
    channels='/'.join(names[t] for t in query['target'].split('/'))
    scope=f"{measure} · {channels} · {query['domain']} · {view(query)}"
    if snapshot['estimate'] is None:
        return scope,'Межпроектная оценка недоступна. Локальные значения и причины приведены в панелях.'
    value=plot_number(snapshot['estimate'])
    heading='Взвешенное среднее' if snapshot['plan']['operation']=='WEIGHTED_MEAN' else 'Разность / контраст'
    effect=f'{heading} · {value}'+(f' {unit}' if unit else '')
    if snapshot['fold'] is not None:
        effect+=f" · {plot_number(snapshot['fold'])}× ({plot_number(snapshot['percent'])}%)"
    return scope,effect


def report_title(snapshot):
    title=snapshot['plan']['question'].get('evidence',{}).get('title','Сравнение проектов COMPASS')
    if 'full_dataset' in snapshot and title in ('Сравнение проектов','Сравнение проектов COMPASS'):
        return 'Сравнение полных датасетов'
    return title


def rows(prepared,panel):
    out=[]
    for cid in case_order(prepared,panel):
        c=prepared.cases[cid];q=c['source']['plan']['query']
        for pid,r in sorted(c['source']['observations'].items()):
            coverage=r['coverage'];observed_coverage=r.get('observed_coverage')
            kind=('Наблюдение доступно; запрос по профилю недоступен' if r.get('value') is None and r.get('observed_value') is not None
                else 'Недоступно' if r.get('value') is None else 'Условная модель40' if q['depth']!='OBSERVED_CORE'
                else 'Калибровано' if r.get('calibration_id') else 'Измерено RAW / вычислено' if q['metric'].startswith(('RAW','NET','OBJECT_RAW')) else 'Вычислено по принятым данным')
            out.append(dict(case_id=cid,project_id=pid,biological_unit_id=r['biological_unit_id'],query=q,classification=kind,
                scope=view(q),value=r.get('value'),unit=r.get('unit'),observed_value=r.get('observed_value'),observed_unit=r.get('observed_unit'),
                value_kind=r.get('value_kind'),state=r.get('state'),eligible=r.get('eligible'),
                coverage=f"{coverage['numeric']}/{coverage['expected']}",observed_coverage=(f"{observed_coverage['numeric']}/{observed_coverage['expected']}" if observed_coverage else 'UNKNOWN_SOURCE_NOT_SAVED'),
                reason='; '.join(sorted(set([*(r.get('limitations') or []),*(r.get('reasons') or []),*([r['reason']] if r.get('reason') else [])]))),
                local_families=r.get('native_RAW_by_family'),row=r))
    return out


def svg(prepared,panel,labels=None):
    labels=labels or {};data=rows(prepared,panel);cases=[prepared.cases[c] for c in panel['case_ids']]
    # A common axis is permitted only for the declared comparable scale. Unknown
    # RAW/cluster/spatial scales remain local numeric cards, never pooled points.
    common=all(c['result']['comparability_status'] in ('COMPARABLE','DESCRIPTIVE_WITH_LIMITATIONS') for c in cases)
    units={r['unit'] for r in data if r['value'] is not None};common=common and len(units)==1
    values=[r['value'] for r in data if r['eligible'] and r['value'] is not None]
    quantiles=[r['row'].get('distribution') or {} for r in data if r['eligible']]
    ranges=[d[k] for d in quantiles for k in ('P10','P90') if isinstance(d.get(k),(int,float))]
    pids=sorted({r['project_id'] for r in data});row_height=25*(1 if common else max(1,math.ceil(len(pids)/2)))
    height=max(240,180+row_height*len(cases));width=1050;parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect width="1050" height="{height}" fill="#f8fbfc"/>',
        '<style>text{font-family:DejaVu Sans,sans-serif;fill:#183348;font-size:12px}</style>']
    colors=['#197f88','#ac5f25','#526db7','#8e4f98','#557d2a','#ab3b46','#376eaa','#815e31']
    for i,pid in enumerate(pids):parts.append(f'<text x="{15+i%4*255}" y="{20+i//4*18}" style="fill:{colors[i%8]}">{escape(labels.get(pid,pid)[:32])}</text>')
    origin=80+18*((len(pids)-1)//4)
    if common and values:
        lo,hi=min([*values,*ranges]),max([*values,*ranges])
        if lo==hi:delta=max(1.,abs(lo)*.05);lo-=delta;hi+=delta
        x0,x1=410,1000
        parts.append(f'<path d="M{x0},{origin-5} V{height-95} H{x1}" fill="none" stroke="#a3b7be"/>')
        for i,cid in enumerate(case_order(prepared,panel)):
            case=prepared.cases[cid];y=origin+25*i;q=case['source']['plan']['query']
            parts.append(f'<text x="12" y="{y+4}">{escape(view(q))}</text>')
            points={}
            for pid,r in case['source']['observations'].items():
                if not r.get('eligible') or r.get('value') is None:continue
                x=x0+(r['value']-lo)/(hi-lo)*(x1-x0);points[pid]=x
                color=colors[pids.index(pid)%8]
                distribution=r.get('distribution') or {}
                if all(isinstance(distribution.get(k),(int,float)) for k in ('P10','P25','P75','P90')):
                    xx=lambda k:x0+(distribution[k]-lo)/(hi-lo)*(x1-x0)
                    parts.append(f'<path d="M{xx("P10")},{y} H{xx("P90")}" stroke="{color}" opacity="0.45"/>')
                    parts.append(f'<rect x="{xx("P25")}" y="{y-4}" width="{max(0.,xx("P75")-xx("P25"))}" height="8" fill="{color}" opacity="0.25"/>')
                parts.append(f'<circle cx="{x}" cy="{y}" r="5" fill="{color}"><title>{escape(labels.get(pid,pid)+": "+fmt(r["value"])+" "+fmt(r.get("unit")))}</title></circle>')
            for pair in case['result']['paired_differences']:
                a,b=pair['reference_project'],pair['target_project']
                if a in points and b in points:parts.append(f'<path d="M{points[a]},{y} H{points[b]}" stroke="#78909c" fill="none"><title>{escape(pair["pair_id"])}</title></path>')
            if not points:parts.append(f'<text x="{x0+20}" y="{y+4}">н/д - см. причины конфигурации</text>')
        parts.extend([f'<text x="{x0}" y="{height-78}">{lo:.6g}</text>',f'<text x="{x1}" y="{height-78}" text-anchor="end">{hi:.6g} {escape(str(next(iter(units))))}</text>'])
    else:
        parts.append(f'<text x="12" y="{origin-25}">Локальные числа; общая шкала/сравнение не допущены. Точные причины и значения - в таблице.</text>')
        for i,cid in enumerate(case_order(prepared,panel)):
            case=prepared.cases[cid];y=origin+row_height*i
            parts.append(f'<text x="12" y="{y+4}">{escape(view(case["source"]["plan"]["query"]))}</text>')
            observations=sorted(case['source']['observations'].items())
            for at in range(0,len(observations),2):
                text=' | '.join(labels.get(pid,pid)[:16]+': '+plot_number(r.get('value') if r.get('value') is not None else r.get('observed_value'))+' '+fmt(r.get('unit') or r.get('observed_unit')) for pid,r in observations[at:at+2])
                parts.append(f'<text x="410" y="{y+4+25*(at//2)}">{escape(text)}</text>')
    coverage=', '.join(sorted({r['coverage'] for r in data}))
    observed_coverage=', '.join(sorted({r['observed_coverage'] for r in data}))
    parts.append(f'<text x="12" y="{height-50}">Охват наблюдения: {escape(observed_coverage[:110])}; охват значений по профилю: {escape(coverage[:110])}</text>')
    parts.append(f'<text x="12" y="{height-25}">Сводок: {len(pids)}; {escape(prepared.snapshot["environment"])}; профиль {prepared.snapshot["plan"]["normalization"]["id"][:12]}</text>')
    parts.append(f'<text x="12" y="{height-8}">{"P10-P90 / P25-P75 объектов внутри n; не biological CI." if ranges else "Разные животные не соединяются; наблюдение и модель40 показаны раздельно."}</text>')
    parts.append('</svg>');return ''.join(parts)


def _table(columns,data):
    body='<tr>'+''.join('<th>'+escape(label)+'</th>' for key,label in columns)+'</tr>'
    for row in data:
        case_id = escape(row.get('case_id') or '',quote=True)
        body += f'<tr data-case-id="{case_id}">' if case_id else '<tr>'
        for key, _ in columns:
            value = escape(fmt(row.get(key)))
            if key=='case' and case_id:
                value = f'<abbr title="{case_id}">{value}</abbr>'
            body += '<td>'+value+'</td>'
        body += '</tr>'
    return '<table>'+body+'</table>'


def panel_html(prepared,panel,labels=None,*,image=None):
    labels=labels or {};data=rows(prepared,panel)
    for r in data:r['project']=labels.get(r['project_id'],r['project_id']);r['case']=r['case_id'][:12]
    picture=(f'<img width="1000" src="{escape(image,quote=True)}" alt="Точки n по точным конфигурациям">' if image else svg(prepared,panel,labels)) if panel['state']=='NUMERIC' else ''
    effects=[dict(case=cid[:12],case_id=cid,scope=view(prepared.cases[cid]['source']['plan']['query']),**prepared.cases[cid]['result']) for cid in case_order(prepared,panel)]
    groups=[dict(case=cid[:12],case_id=cid,scope=view(prepared.cases[cid]['source']['plan']['query']),**g)
        for cid in case_order(prepared,panel) for g in prepared.cases[cid]['result']['groups']]
    return (f'<section id="{panel["id"]}" data-panel-id="{panel["id"]}"><h2>{escape(panel["title"])}</h2>'
        f'<p class="meta">Панель {panel["id"]} · {panel["state"]} · точные параметры: {escape(fmt(panel["axes"]))}</p>'
        +picture+_table((('case','Case'),('scope','Конфигурация'),('classification','Вид результата'),('project','Единица'),('observed_value','Наблюдаемое'),('observed_unit','Ед.набл.'),
            ('value','По профилю'),('unit','Единицы'),('observed_coverage','Охват наблюдения'),('coverage','Охват профиля'),('reason','Причины')),data)
        +_table((('case','Case'),('scope','Конфигурация'),('estimate','Контраст'),('fold','FC'),('percent','%'),('log2fold','log2FC'),
            ('estimate_status','Допуск'),('reasons','Все причины')),effects)
        +_table((('case','Case'),('scope','Конфигурация'),('term_id','Терм'),('value','Equal-n mean'),('SD','SD при n≥2'),
            ('eligible_biological_n','REAL n'),('virtual_n','SYN n'),('experimental_n','Независимые n'),('reason','Причина')),groups)+'</section>')


def fluorometry_svg(value,labels=None):
    labels=labels or {}
    data=[(labels.get(p,r['biological_unit_id']),r['value']) for p,r in value['observations'].items() if r['value'] is not None]
    if not data:return ''
    low,high=min(x for _,x in data),max(x for _,x in data)
    if low==high:
        delta=max(.01,.05*abs(low))
        low,high=low-delta,high+delta
    width,height=930,65+30*len(data)
    end=height-30
    parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
           f'<rect width="{width}" height="{height}" fill="white"/><path d="M 235 20 V {end} H 796" fill="none" stroke="#69838e"/>']
    for i,(label,x) in enumerate(data):
        y=30+30*i
        dot=235+560*(x-low)/(high-low)
        parts.extend([f'<text x="10" y="{y+4}" font-size="13">{escape(label[:29])}</text>',
                      f'<circle cx="{dot}" cy="{y}" r="5" fill="#137f77"/>',
                      f'<text x="805" y="{y+4}" font-size="13">{escape(fmt(x))}</text>'])
    parts.extend([f'<text x="235" y="{height-7}" font-size="12">{escape(fmt(low))}</text>',
                  f'<text x="796" y="{height-7}" text-anchor="end" font-size="12">{escape(fmt(high)+" "+value["unit"])}</text>','</svg>'])
    return ''.join(parts)


def fluorometry_technical_rows(value):
    if value['scale']!='TECHNICAL':
        return []
    return [dict(r,project_id=p,biological_unit_id=a['biological_unit_id'])
            for p,a in value['observations'].items() for r in (a['details'] or [])]


def fluorometry_html(value,labels=None,*,image=None):
    labels=labels or {}
    animals=[dict(r,project=labels.get(p,r['biological_unit_id'])) for p,r in value['observations'].items()]
    points=[dict(f,project=labels.get(f['project_id'],f['project_id']),
                 coverage=f['V_raw']/f['expected_volume_um3'] if f['V_raw'] is not None and f['expected_volume_um3'] else None)
            for f in value['selected_fields']]
    native=[dict(r,project=a['project']) for a in animals for r in a['native']]
    technical=fluorometry_technical_rows(value)
    diagnostics=('<h3>Контраст объектов по режимам</h3>'+_table(
        (('biological_unit_id','n'),('mode','Режим'),('depth_um','Z, мкм'),('numeric','С числом'),('total','Всего'),
         ('object_coverage','Охват'),('distribution','P05 · P25 · P50 · P75 · P95')),technical)) if technical else ''
    picture=f'<img width="900" src="{escape(image,quote=True)}" alt="Значения на животное">' if image else fluorometry_svg(value,labels)
    return '<h2>Сопоставимая флуориметрия</h2><p>'+escape(
        f"{value['estimand']} · {value['scale']} · {value['unit']} · Δ {fmt(value['contrast'])} · {fmt(value['reason'])}"
    )+'</p><p class="meta">Снимок RAW и шкалы '+value['source']['report_id']+'</p>'+picture+_table(
        (('project','n'),('value','Результат'),('unit','Ед.'),('numeric_fields','Полей с числом'),
         ('expected_fields','Полей всего'),('scale_profile','Профиль'),('reason','Причина')),animals
    )+_table((('term_id','Терм'),('coefficient','Вес'),('value','Среднее n'),('SD','SD'),('retained_projects','Состав'),
             ('reason','Причина')),value['groups']
    )+diagnostics+'<h3>Нативные измерения по режимам</h3>'+_table(
        (('project','n'),('mode','Режим'),('depth_um','Z, мкм'),('fields','Полей'),('J','J'),
         ('V_raw','V RAW, мкм³'),('V_expected','V наблюдаемое, мкм³'),('mean','RAW, ADU'),('metadata','Метаданные')),native
    )+'<h3>Поля, опора и профиль</h3>'+_table(
        (('project','n'),('scene_id','Поле'),('mode','Режим'),('stain_batch','Партия'),('depth_um','Z, мкм'),
         ('J_raw','J RAW'),('V_raw','V RAW'),('V_net','V с фоном'),('coverage','Охват RAW'),('scale_profile','Профиль'),
         ('value','По профилю'),('reason','Причина'),('native_address','Адрес RAW')),points)


STYLE='''body{font:14px DejaVu Sans,sans-serif;color:#183348;max-width:1300px;margin:24px auto;padding:0 20px}h1{font-size:30px}h2{font-size:21px}table{border-collapse:collapse;width:100%;margin:14px 0}td,th{border:1px solid #cad9de;padding:6px;text-align:left;vertical-align:top;overflow-wrap:anywhere}th{background:#eaf3f5}.meta{color:#526975;font-size:12px;overflow-wrap:anywhere}.notice{padding:14px;background:#e7f3f0;border-left:5px solid #18817a}section{margin:32px 0}svg,img{max-width:100%;height:auto}code,pre{white-space:pre-wrap;overflow-wrap:anywhere}a{color:#147481}'''


def html(prepared,labels=None,*,external_images=False):
    snapshot=prepared.snapshot;plan=snapshot['plan'];labels=labels or {};question=plan['question']
    title=escape(report_title(snapshot))
    index=[dict(id=p['id'],title=p['title'],state=p['state'],reasons=p['reasons']) for p in panel_order(prepared)]
    if 'full_dataset' in snapshot:
        scope,effect=map(escape,full_headline(prepared))
        result_caption=f'<h2>{scope}</h2><p><strong>{effect}</strong></p>'
    else:
        result_caption=f"<p>Δ {fmt(snapshot['estimate'])} · FC {fmt(snapshot['fold'])} · {fmt(snapshot['percent'])}% · log2FC {fmt(snapshot['log2fold'])}</p>"
    content=f'''<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>COMPASS - вопрос эксперимента</title><style>{STYLE}</style></head><body>
<h1>{title}</h1><p class="notice">{escape(snapshot['environment'])} · только описательное сравнение.
Метод не генерирует biological CI/SEM/p. Точки животных/виртуальных единиц; сцены не увеличивают n.
{escape(question['data_policy'])} · {escape(snapshot['comparability_status'])}</p>
<p>Снимок {snapshot['id']}<br>Data cut {plan['data_cut']}<br>Профиль {plan['normalization']['id']} · {plan['normalization']['mode']}</p>
{result_caption}
<h2>Единицы и готовность</h2>'''+_table((('term_id','Терм'),('expected','Ожидается'),('observations','Наблюдения'),('biological_n','Biological n'),
    ('virtual_n','Виртуальные n'),('experimental_n','Независимые n'),('value','Equal-n mean'),('SD','SD при n≥2'),('reason','Причина')),snapshot['groups'])
    content+='<h2>Допуск и дизайн</h2><pre>'+escape(fmt(dict(axes=snapshot['eligibility_axes'],reasons=snapshot['reasons'],design=plan['design_audit'])))+'</pre>'
    if 'fluorometry' in snapshot:content+=fluorometry_html(snapshot['fluorometry'],labels)
    if data:=snapshot.get('full_dataset'):
        from .experiment_full_report import html as full_html
        content+=full_html(data,labels)
    content+='<h2>Каталог всех панелей</h2><ul>'+''.join(f'<li><a href="#{p["id"]}">{escape(p["title"])}</a> - {p["state"]} - {escape("; ".join(p["reasons"]))}</li>' for p in index)+'</ul>'
    for panel in panel_order(prepared):content+=panel_html(prepared,panel,labels,image='panels/'+panel['id']+'.svg' if external_images and panel['state']=='NUMERIC' else None)
    content+='<h2>Контракт и происхождение</h2><pre>'+escape(fmt(dict(question=question,source_proofs=plan['source_proofs'],data_cut=plan['data_cut'],
        origins='Измерено native RAW / вычислено по маскам / условная модель40 / недоступно с причиной',look_history='Зафиксированные просмотры; внешняя история UNKNOWN',
        numeric_scope=snapshot['numerical_scope'],p_value=None,biological_CI=None)))+'</pre></body></html>'
    return content


def exact_tables(prepared):
    case_rows=[];observation_rows=[];group_rows=[]
    for cid,case in sorted(prepared.cases.items()):
        q=case['source']['plan']['query'];result=case['result']
        case_rows.append(dict(case_id=cid,**q,**{k:result[k] for k in ('estimate','fold','percent','log2fold','estimate_status','comparability_status','eligibility_axes','reasons')},case_json=canonical(case).decode()))
        for pid,row in sorted(case['source']['observations'].items()):observation_rows.append({**q,**row,'case_id':cid,'project_id':pid,'row_json':canonical(row).decode()})
        for row in result['groups']:group_rows.append({**q,**row,'case_id':cid,'row_json':canonical(row).decode()})
    def csv(data,required=()):
        fields=sorted({k for r in data for k in r}|set(required));return csv_bytes(data,fields=fields)
    result={'cases.csv':csv(case_rows),'observations.csv':csv(observation_rows,('case_id','project_id','value','unit','state','coverage','row_json','native_RAW_by_family','distribution','per_scene','P16')),
        'groups.csv':csv(group_rows)}
    if f:=prepared.snapshot.get('fluorometry'):
        result.update({'fluorometry-fields.csv':csv(f['selected_fields']),
                       'fluorometry-animals.csv':csv(list(f['observations'].values())),
                       'fluorometry-groups.csv':csv(f['groups'])})
        if f['scale']=='TECHNICAL':
            result['fluorometry-technical.csv']=csv(fluorometry_technical_rows(f),('project_id','mode','numeric','total','distribution'))
    if data:=prepared.snapshot.get('full_dataset'):
        from .experiment_full_report import tables
        result.update({name:csv(rows) for name,rows in tables(data).items()})
    return result


def full_pages(prepared,index):
    data=prepared.snapshot.get('full_dataset')
    if data is None:
        return []
    from .experiment_full_report import sections

    start=max(fluorometry_pages(prepared,index) or [p for item in index.values() for p in item['pages']])+1
    count=sum(math.ceil(len(rows)/15) for _,rows in sections(data,{}))
    require(start+count<=2001,'D08_PRINT_BUDGET','Техническое приложение превышает предел страниц.')
    return list(range(start,start+count))


def fluorometry_pages(prepared,index):
    value=prepared.snapshot.get('fluorometry')
    if value is None:return []
    boundary=max(p for row in index.values() for p in row['pages'])
    native=sum(len(r['native']) for r in value['observations'].values())
    technical=len(fluorometry_technical_rows(value))
    count=(1+math.ceil((len(value['observations'])+len(value['groups']))/15)+math.ceil(native/15)
           +math.ceil(technical/15)+math.ceil(len(value['selected_fields'])/15))
    require(boundary+count<=2000,'D08_PRINT_BUDGET','PDF флуориметрии превышает общий предел страниц.')
    return list(range(boundary+1,boundary+count+1))


def print_index(prepared):
    panels=panel_order(prepared);page=2+math.ceil(len(panels)/12);index={}
    for panel in panels:
        if panel['state']=='NUMERIC':
            count=1+math.ceil(len(rows(prepared,panel))/18);index[panel['id']]=dict(mode='PRINTED',pages=list(range(page,page+count)));page+=count
        else:index[panel['id']]=dict(mode='INDEXED_REASON',pages=[2+list(panels).index(panel)//12],reason='; '.join(panel['reasons']) or 'Нет доступных чисел')
    require(page<=2000,'D08_PRINT_BUDGET','Более2000 страниц: уменьшите явный запрос; публикация не усечена.')
    return index


def validate_print_index(prepared,index):
    panels=prepared.snapshot['panels'];require(set(index)=={p['id'] for p in panels},'D08_PRINT_COVERAGE','PDF индекс неполон.')
    used=set()
    for panel in panels:
        item=index[panel['id']];pages=item['pages']
        require(pages and pages==sorted(set(pages)) and all(type(p) is int and 0<p<=2000 for p in pages),
            'D08_PRINT_COVERAGE','Некорректные страницы индекса.')
        if panel['state']=='NUMERIC':
            require(item['mode']=='PRINTED' and len(pages)==1+math.ceil(len(rows(prepared,panel))/18) and not used.intersection(pages),
                'D08_PRINT_COVERAGE','Численная панель не имеет полного печатного представления.')
            used.update(pages)
        else:require(item['mode']=='INDEXED_REASON' and item.get('reason'),'D08_PRINT_COVERAGE','Нет причины отсутствия панели.')


def _pdf(path,attachment,prepared,labels,index,boundary,progress):
    from PySide6.QtCore import QByteArray,QRectF,Qt
    from PySide6.QtGui import QGuiApplication,QPdfWriter,QPageSize,QPageLayout,QPainter,QColor,QFont,QFontMetricsF
    from PySide6.QtSvg import QSvgRenderer
    app=QGuiApplication.instance() or QGuiApplication(['compass-question-report','-platform','offscreen'])
    writer=QPdfWriter(str(path));writer.setPageSize(QPageSize(QPageSize.A4));writer.setPageOrientation(QPageLayout.Landscape);writer.setResolution(96)
    writer.setTitle('COMPASS - вопрос эксперимента');writer.setCreator(RENDERER);writer.addFileAttachment(ATTACHMENT,QByteArray(attachment.read_bytes()),'application/zip')
    painter=QPainter(writer);require(painter.isActive(),'D08_PDF','Не удалось создать PDF.')
    width,height=writer.width(),writer.height();page=0
    extra_pages=full_pages(prepared,index) or fluorometry_pages(prepared,index)
    expected_pages=extra_pages[-1] if extra_pages else max(p for item in index.values() for p in item['pages'])
    def text(x,y,w,h,value,size=10,bold=False,fit=None):
        font=QFont('DejaVu Sans',size);font.setBold(bold);flags=Qt.AlignLeft|Qt.AlignTop|Qt.TextWordWrap;value=str(value)
        if fit:
            while True:
                metrics=QFontMetricsF(font)
                fits=(max(metrics.horizontalAdvance(line) for line in value.split('\n'))<=w if fit=='line'
                    else metrics.boundingRect(QRectF(0,0,w,h),flags,value).height()<=h)
                if fits:break
                require(font.pointSizeF()>6,'D08_PRINT_FIT','Текст не помещается; публикация не усечена.')
                font.setPointSizeF(font.pointSizeF()-.25)
        painter.setFont(font);painter.setPen(QColor('#183348'));painter.drawText(QRectF(x,y,w,h),flags,value)
    def start(title,subtitle=''):
        nonlocal page
        boundary()
        if page:require(writer.newPage(),'D08_PDF','Ошибка новой страницы.')
        page+=1;painter.fillRect(QRectF(0,0,width,8),QColor('#18817a'));text(30,20,width-60,60,title,21,True,fit='box');text(30,85,width-60,35,subtitle,9)
        text(30,height-30,width-60,20,prepared.snapshot['id'][:24]+' - '+str(page)+' - '+RENDERER,8)
        progress(page,expected_pages,'PDF · '+title)
    try:
        s=prepared.snapshot;p=s['plan'];title=report_title(s)
        start(title,s['environment']+' - DESCRIPTIVE - '+p['question']['data_policy'])
        if 'full_dataset' in s:
            scope,effect=full_headline(prepared)
            text(35,120,width-70,40,scope,13,fit='box')
            text(35,178,width-70,65,effect,18,True,fit='box')
            first=[]
            for group in s['groups']:
                used=len(group['retained_projects'])
                present=len(group['declared_projects'])
                label=group['term_id']+' · '+str(used)+'/'+str(present)+' животных'
                first.append(label+' · '+plot_number(group['value']))
            text(35,267,width-70,90,'\n'.join(first[:5]),11,fit='box')
            text(35,370,width-70,78,'Среднее по животным с равным весом. Поля определяют охват.\n'
                 'Наблюдаемая опора и условный расчёт на 40 мкм подписаны отдельно.\n'
                 'Точные значения, формулы, причины и адреса источников приведены в таблицах.',11)
            text(35,500,width-70,130,'Снимок '+s['id']+'\nНабор данных '+p['data_cut']+
                '\nНормализация '+p['normalization']['id']+'\nАвтономное приложение '+ATTACHMENT,9,fit='box')
        else:
            text(35,125,width-70,95,'Δ '+fmt(s['estimate'])+'; FC '+fmt(s['fold'])+'; изменение '+fmt(s['percent'])+'%; log2FC '+fmt(s['log2fold']),18,True)
            text(35,220,width-70,140,'Единица = biological n; SYN не увеличивает реальное n. Equal-n mean не является pooled ΣN/ΣV.\nНаблюдение и условная модель40 различаются. Biological CI/SEM/p не рассчитываются.\n'+fmt(s['eligibility_axes'])+'\n'+fmt(s['reasons']),13)
            text(35,370,width-70,180,'Снимок: '+s['id']+'\nData cut: '+p['data_cut']+'\nНормализация: '+p['normalization']['id']+'\nДизайн: '+fmt(p['design_audit'])+'\nЧисленное приложение: '+ATTACHMENT+'; все case IDs, числа, units, статусы и source refs.',10)
        panels=panel_order(prepared)
        for start_i in range(0,len(panels),12):
            start('Индекс всех HTML/PDF панелей','Каждая численная панель напечатана; недоступные перечислены с причиной. Полные ID - во вложении.')
            y=125
            for panel in panels[start_i:start_i+12]:
                item=index[panel['id']];where=','.join(map(str,item['pages']));why=item.get('reason','')
                text(32,y,width-64,38,panel['id'][:12]+' | '+panel['title']+' | стр.'+where+' | '+why,9);y+=43
        for panel in panels:
            boundary()
            if panel['state']!='NUMERIC':continue
            start(panel['title'],panel['id']+' - '+fmt(panel['axes']))
            renderer=QSvgRenderer(svg(prepared,panel,labels).encode());require(renderer.isValid(),'D08_PDF_SVG','Неверная панель SVG.')
            size=renderer.defaultSize();scale=min((width-60)/size.width(),(height-245)/size.height())
            renderer.render(painter,QRectF(30,125,size.width()*scale,size.height()*scale))
            text(30,height-105,width-60,65,'Точки n, без связей между независимыми животными. Линии - только подтверждённые pair IDs.\nНормализация '+p['normalization']['id'][:16]+'; все точные значения - на следующих страницах и во вложении.',9)
            values=rows(prepared,panel)
            for offset in range(0,len(values),18):
                start(panel['title']+' - точные значения','Case / конфигурация / biological ID / observed / результат / units / статус. Охват O - наблюдение; P - по профилю. Полные строки - CSV/JSON.')
                y=125
                for row in values[offset:offset+18]:
                    line=row['case_id'][:10]+' | '+row['scope']+' | '+labels.get(row['project_id'],row['biological_unit_id'])[:27]
                    text(30,y,400,27,line,8)
                    text(435,y,150,27,fmt(row['observed_value']),8,fit='line');text(590,y,150,27,fmt(row['value']),8,fit='line')
                    text(745,y,100,27,fmt(row['unit'] or row['observed_unit']),8);text(850,y,width-880,27,fmt(row['state'])+'\nO '+row['observed_coverage']+'; P '+row['coverage'],8);y+=29
                if 'full_dataset' in s:
                    from .experiment_measurement_registry import endpoint
                    q=prepared.cases[panel['case_ids'][0]]['source']['plan']['query']
                    formula=endpoint(q['metric'],q)['formula']
                    text(30,height-96,width-60,48,formula+'\nПричины: '+'; '.join(panel['reasons'])[:340],8)
                else:
                    text(30,height-90,width-60,45,'Причины: '+'; '.join(panel['reasons'])[:450],8)
        if f:=s.get('fluorometry'):
            start('Сопоставимая флуориметрия',f['source']['report_id'])
            text(30,120,width-60,75,f"{f['estimand']} · {f['scale']} · {f['unit']}\nΔ {fmt(f['contrast'])} · {fmt(f['reason'])}",14)
            if points:=fluorometry_svg(f,labels):
                renderer=QSvgRenderer(points.encode())
                require(renderer.isValid(),'D08_PDF_SVG','Неверное представление флуориметрии.')
                size=renderer.defaultSize()
                k=min((width-60)/size.width(),(height-250)/size.height())
                renderer.render(painter,QRectF(30,200,k*size.width(),k*size.height()))
            rows_n=[(labels.get(pid,r['biological_unit_id']),
                     f"{fmt(r['value'])} {f['unit']} · поля {fmt(r['numeric_fields'])}/{fmt(r['expected_fields'])} · "
                     f"{fmt(r['scale_profile'])} · {fmt(r['reason'])}") for pid,r in f['observations'].items()]
            rows_n.extend((g['term_id'],f"вес {g['coefficient']} · среднее {fmt(g['value'])} · SD {fmt(g['SD'])} · "
                            f"{len(g['retained_projects'])}/{len(g['declared_projects'])} n · {fmt(g['reason'])}") for g in f['groups'])
            native=[(labels.get(pid,r['biological_unit_id']),
                     ' / '.join(fmt(n[k]) for k in ('mode','depth_um','fields','J','V_raw','V_expected','mean','metadata')))
                    for pid,r in f['observations'].items() for n in r['native']]
            technical=[(labels.get(r['project_id'],r['biological_unit_id']),
                        ' / '.join(fmt(r[k]) for k in ('mode','depth_um','numeric','total','object_coverage','distribution')))
                       for r in fluorometry_technical_rows(f)]
            for title,columns,items in (
                ('Флуориметрия · животные и группы','Оценка, охват, профиль и причина.',rows_n),
                ('Флуориметрия · нативный RAW по режимам','Режим · Z · поля · J · V RAW · V наблюдаемое · ADU · метаданные.',native),
                ('Контраст объектов по режимам','Режим · Z · измерено / всего · охват · P05 / P25 / P50 / P75 / P95.',technical),
            ):
                for at in range(0,len(items),15):
                    start(title,columns)
                    for n,(label,row) in enumerate(items[at:at+15]):
                        y=126+36*n
                        text(30,y,280,34,label,9)
                        text(315,y,width-345,34,row,9)
            values=f['selected_fields']
            for at in range(0,len(values),15):
                start('Флуориметрия · поля','Стек · режим · партия · глубина · J RAW · V RAW · результат · причина. Полные адреса во вложении.')
                for n,row in enumerate(values[at:at+15]):
                    y=126+36*n
                    text(30,y,280,34,labels.get(row['project_id'],row['project_id'][:14])+' / '+row['scene_id'],9)
                    values_shown=' / '.join(fmt(row[k]) for k in ('mode','stain_batch','depth_um','J_raw','V_raw','value','reason'))
                    text(315,y,width-345,34,values_shown,8)
        if data:=s.get('full_dataset'):
            from .experiment_full_report import sections

            for title,items in sections(data,labels):
                for offset in range(0,len(items),15):
                    start(title,'Точные числители, знаменатели, вклады и ссылки доступны в численном приложении.')
                    for i,(label,row) in enumerate(items[offset:offset+15]):
                        yy=128+34*i
                        text(30,yy,300,30,label,8,fit='box')
                        text(333,yy,width-363,30,row,8,fit='box')
    finally:painter.end()
    require(page==expected_pages,'D08_PRINT_COVERAGE','Фактическое число страниц расходится с индексом.')
    require(path.stat().st_size>1000,'D08_PDF','PDF не завершён.')


def publish(destination,prepared,*,labels=None,boundary=lambda:None,progress=lambda *a:None):
    Q.validate(prepared);labels=dict(labels or {});snapshot=prepared.snapshot;index=print_index(prepared)
    extra=fluorometry_pages(prepared,index)
    full=full_pages(prepared,index)
    revision=sealed(dict(schema=SCHEMA,numeric_id=snapshot['id'],labels=labels,renderer=RENDERER,renderer_sha256=file_hash(Path(__file__)),print_index=index,
        scope='COMPARISON_NUMERIC_PORTABLE',data_cut=snapshot['plan']['data_cut'],look_policy=snapshot['plan']['question']['look_policy'],
        **({'fluorometry_pages':extra} if extra else {}),**({'full_pages':full} if full else {})))
    root=Path(destination).resolve(strict=True);target=root/('compass-question-'+revision['id'][:24])
    require(not target.is_symlink(),'D08_PATH','Ссылка вместо каталога публикации.')
    if target.exists():
        require(read_publication(target)[1]==revision,'D08_PUBLICATION','Адрес занят другой редакцией.');return target
    need=8*sum(r['bytes'] for r in snapshot['cases'].values())+64*2**20
    require(shutil.disk_usage(root).free>=need,'D08_DISK','Недостаточно места для полного HTML/PDF и численного вложения; ничего не усечено.')
    with TemporaryDirectory(prefix='.D08-publication-',dir=root) as temp:
        stage=Path(temp)/'publication';stage.mkdir();(stage/'panels').mkdir()
        progress(1,3,'Подготовка точных чисел и таблиц')
        Q.write_suite(stage/'numeric',prepared,boundary=boundary)
        for name,data in exact_tables(prepared).items():atomic_bytes(stage/name,data)
        atomic_json(stage/'panels.json',snapshot['panels'])
        atomic_json(stage/'presentation.json',revision)
        atomic_json(stage/'sources.json',dict(scope=snapshot['numerical_scope'],source_proofs=snapshot['plan']['source_proofs'],
            source_cuts={cid:c['source']['plan']['source_proofs'] for cid,c in prepared.cases.items()},look_policy=revision['look_policy']))
        for panel in snapshot['panels']:
            boundary()
            if panel['state']=='NUMERIC':atomic_bytes(stage/'panels'/(panel['id']+'.svg'),svg(prepared,panel,labels).encode())
        files={p.relative_to(stage).as_posix():file_hash(p) for p in stage.rglob('*') if p.is_file() and not p.is_symlink()}
        attachment_manifest=sealed(dict(schema=ATTACHMENT_SCHEMA,numeric_id=snapshot['id'],files=files,scope='NUMERICAL_CASES_TABLES_AND_SOURCE_REFS;NO_RAW_WEIGHTS'))
        atomic_json(stage/'attachment-manifest.json',attachment_manifest)
        with ZipFile(stage/ATTACHMENT,'w',compression=ZIP_DEFLATED,compresslevel=1) as archive:
            for name in sorted([*files,'attachment-manifest.json']):archive.write(stage/name,name)
        require((stage/ATTACHMENT).stat().st_size<=512*2**20,'D08_ATTACHMENT_BUDGET','Вложение более512МиБ; ничего не усечено.')
        progress(2,3,'HTML и численное вложение');atomic_bytes(stage/'report.html',html(prepared,labels,external_images=True).encode())
        _pdf(stage/'report.pdf',stage/ATTACHMENT,prepared,labels,index,boundary,progress)
        progress(3,3,'Проверка вложения, индекса и сохранение публикации')
        _verify_attachment(stage/'report.pdf',file_hash(stage/ATTACHMENT),boundary)
        atomic_json(stage/'publication.json',revision)
        names=[p.relative_to(stage).as_posix() for p in stage.rglob('*') if p.is_file()]
        commit(stage,names,binding=dict(numeric_id=snapshot['id'],publication_id=revision['id']),kind='EXPERIMENT_QUESTION_PUBLICATION')
        read_publication(stage);boundary()
        try:stage.rename(target)
        except OSError:
            if not target.is_dir():raise
            require(read_publication(target)[1]==revision,'D08_PUBLICATION','Одновременная публикация другой редакции.')
        sync(root)
    return target


@contextmanager
def attachment(path):
    """Read standalone ZIP/PDF only after strict bounded closure verification."""
    path=Path(path)
    with TemporaryDirectory(prefix='compass-question-open-') as temp:
        root=Path(temp);zipped=path
        if path.suffix.lower()=='.pdf':
            zipped=root/'attached.zip'
            with zipped.open('xb') as output:_verify_attachment(path,None,lambda:None,output=output)
        with ZipFile(zipped) as archive:
            entries=archive.infolist();require(0<len(entries)<=5000 and sum(x.file_size for x in entries)<=512*2**20,'D08_ZIP_BUDGET','Слишком большое приложение.')
            keys=set()
            for item in entries:
                rel=Path(item.filename);key=unicodedata.normalize('NFC',item.filename).casefold()
                require(not rel.is_absolute() and '..' not in rel.parts and rel.parts and not item.is_dir() and '\\' not in item.filename
                    and ':' not in item.filename and key not in keys and (item.external_attr>>16)&0o170000!=0o120000,
                    'D08_ZIP_PATH','Небезопасный член приложения.')
                keys.add(key);target=inside(root,item.filename);target.parent.mkdir(parents=True,exist_ok=True)
                with archive.open(item) as inp,target.open('xb') as out:shutil.copyfileobj(inp,out)
        manifest=verify_sealed(read(root/'attachment-manifest.json'),ATTACHMENT_SCHEMA)
        require(set(manifest['files'])=={x.filename for x in entries}-{'attachment-manifest.json'},'D08_ATTACHMENT_CLOSURE','Численное приложение неполно.')
        for name,sha in manifest['files'].items():require(file_hash(inside(root,name))==sha,'D08_ATTACHMENT_CHANGED','Изменились байты приложения.')
        prepared=Q.read_suite(root/'numeric');require(prepared.snapshot['id']==manifest['numeric_id'],'D08_ATTACHMENT_CLOSURE','Вложены чужие числа.')
        validate_tables(root,prepared);yield root,prepared,manifest


def validate_tables(root,prepared):
    for name,data in exact_tables(prepared).items():require((root/name).read_bytes()==data,'D08_TABLE_NUMBERS','CSV и numeric rows расходятся.',file=name)
    require(read(root/'panels.json')==prepared.snapshot['panels'],'D08_PANEL_COVERAGE','Каталог экспорта неполон.')


def read_publication(path):
    p=Path(path)
    if p.suffix.lower() in ('.pdf','.zip'):
        with attachment(p) as (root,prepared,manifest):
            presentation=verify_sealed(read(root/'presentation.json'),SCHEMA)
            require(presentation['numeric_id']==prepared.snapshot['id'],'D08_ATTACHMENT_CLOSURE','Подписи принадлежат другому снимку.')
            validate_print_index(prepared,presentation['print_index'])
            require(presentation.get('fluorometry_pages',[])==fluorometry_pages(prepared,presentation['print_index']),
                    'D08_PRINT_COVERAGE','Неполные страницы флуориметрии.')
            require(presentation.get('full_pages',[])==full_pages(prepared,presentation['print_index']),
                    'D08_PRINT_COVERAGE','Техническое приложение полного сравнения неполно.')
            return prepared,presentation
    root=p.parent if p.is_file() else p;manifest=verify_sealed(read(root/'publication.json'),SCHEMA)
    require(not root.is_symlink(),'D08_PATH','Ссылка вместо каталога публикации.')
    verify_commit(root,binding=dict(numeric_id=manifest['numeric_id'],publication_id=manifest['id']),kind='EXPERIMENT_QUESTION_PUBLICATION')
    prepared=Q.read_suite(root/'numeric');require(prepared.snapshot['id']==manifest['numeric_id'],'D08_PUBLICATION','Публикация чужого снимка.')
    validate_print_index(prepared,manifest['print_index'])
    require(manifest.get('fluorometry_pages',[])==fluorometry_pages(prepared,manifest['print_index']),
            'D08_PRINT_COVERAGE','Неполные страницы флуориметрии.')
    require(manifest.get('full_pages',[])==full_pages(prepared,manifest['print_index']),
            'D08_PRINT_COVERAGE','Техническое приложение полного сравнения неполно.')
    validate_tables(root,prepared);_verify_attachment(root/'report.pdf',file_hash(root/ATTACHMENT),lambda:None)
    return prepared,manifest


def publish_process(destination,prepared,*,labels=None,boundary=lambda:None,progress=lambda *a:None):
    """Qt font/PDF objects belong to an isolated rendering process, never a GUI worker."""
    with TemporaryDirectory(prefix='compass-question-render-') as temp:
        from .experiment_numeric_transport import write
        root=Path(temp);write(root/'numeric',prepared,boundary=boundary);boundary();atomic_json(root/'labels.json',labels or {})
        env=dict(os.environ,QT_QPA_PLATFORM='offscreen',PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1')
        env['PYTHONPATH']=str(Path(__file__).parent.parent)+os.pathsep+os.environ.get('PYTHONPATH','')
        started=time.monotonic()
        with (root/'stdout.log').open('w') as stdout,(root/'stderr.log').open('w') as stderr:
            progress_file=root/'progress.json';last=None
            process=subprocess.Popen([sys.executable,'-B','-m',__name__,str(root/'numeric'),str(Path(destination).resolve()),str(root/'labels.json'),'--progress',str(progress_file)],env=env,stdout=stdout,stderr=stderr,start_new_session=True)
            try:
                while process.poll() is None:
                    boundary();require(time.monotonic()-started<1800,'D08_EXPORT_TIMEOUT','Экспорт сохранён на текущей границе; проверьте готовые публикации.')
                    if progress_file.is_file():
                        current=read(progress_file)
                        if current!=last:progress(current['current'],current['total'],current['label']);last=current
                    time.sleep(.2)
            except BaseException:
                if process.poll() is None:
                    os.killpg(process.pid,signal.SIGTERM)
                    try:process.wait(timeout=5)
                    except subprocess.TimeoutExpired:os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=5)
                raise
        require(process.returncode==0,'D08_EXPORT_PROCESS','Экспорт не завершён: '+(root/'stderr.log').read_text()[-3000:])
        if progress_file.is_file():
            current=read(progress_file);progress(current['current'],current['total'],current['label'])
        from .experiment_read_process import execute
        value=json.loads((root/'stdout.log').read_text());path=Path(value['publication'])
        checked=execute('PUBLICATION_READ',path,boundary=boundary,
            progress=lambda current,total,label:progress(2,3,'Проверка публикации · '+label))
        require(checked[0].snapshot==prepared.snapshot,'D08_EXPORT_SOURCE','Экспорт изменил числа.')
        progress(3,3,'Публикация и точные числа проверены');return path


def main():
    import argparse
    p=argparse.ArgumentParser();p.add_argument('numeric');p.add_argument('destination');p.add_argument('labels');p.add_argument('--progress');a=p.parse_args()
    def progress(current,total,label):
        if a.progress:atomic_json(Path(a.progress),dict(current=current,total=total,label=label))
    def stop(*_):raise KeyboardInterrupt('D08 export cancelled')
    signal.signal(signal.SIGTERM,stop)
    result=publish(a.destination,Q.read_suite(a.numeric),labels=read(a.labels),progress=progress);print(json.dumps(dict(publication=str(result))))

if __name__=='__main__':main()
