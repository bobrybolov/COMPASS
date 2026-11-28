"""Offline P12 presentation. Deterministic tables are reconciled on every read."""
from __future__ import annotations

import csv
import html
import io
import json
from pathlib import Path
from .core import canonical


def safe_json(value):
    return canonical(value).decode().replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029')


def csv_bytes(rows, *, fields=None):
    stream = io.StringIO(newline='')
    fields = list(dict.fromkeys(k for row in rows for k in row)) if fields is None else fields
    if not fields:
        return b'\xef\xbb\xbf'
    writer = csv.DictWriter(stream, fields, lineterminator='\n')
    writer.writeheader()
    for row in rows:
        values = {}
        for key, value in row.items():
            if isinstance(value, (dict, list)):
                value = canonical(value).decode()
            if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
                value = "'"+value
            values[key] = '' if value is None else value
        writer.writerow(values)
    return ('\ufeff'+stream.getvalue()).encode()


def overview(data):
    asset = (Path(__file__).parent/'assets/plotly-4.1.1.min.js').read_text()
    if data['renderer_profile'] == 'P12_OFFLINE_PLOTLY_V3':
        from .experiment_view import overview_v3
        return overview_v3(data, asset, safe_json(data))
    if data['renderer_profile'] == 'P12_OFFLINE_PLOTLY_V4':
        from .experiment_view import overview_v4
        return overview_v4(data, asset, safe_json(data))
    title = html.escape(data['experiment']['title'])
    scope = ('SYN-ПРИМЕР · 8 виртуальных ячеек · реальных биологических образцов 0'
             if data['experiment']['scope'] == 'SYNTHETIC_DEMONSTRATION' else
             'РЕЕСТР ИСТОЧНИКОВ · первичный C не квалифицирован')
    page = '''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>'''+title+'''</title><style>
body{font:16px system-ui,sans-serif;background:#f2f5fa;color:#182c45;margin:0}header,main{max-width:1200px;margin:auto;padding:24px}header{background:white;border-bottom:3px solid #3477ad}
h1{font-size:27px}h2{font-size:20px}.notice{background:#fff0ce;padding:14px;border-radius:7px}select,input{padding:9px;margin:5px;border:1px solid #94a4b8;border-radius:4px}#plot{min-height:480px;background:white}table{border-collapse:collapse;width:100%;background:white}td,th{padding:9px;text-align:left;border-bottom:1px solid #d1dceb;vertical-align:top}pre{white-space:pre-wrap;overflow-wrap:anywhere}#matrix{display:grid;grid-template-columns:100px repeat(4,1fr);gap:8px;margin:20px 0}#matrix>div{padding:12px;border:1px solid #b4c3d4;background:white}#matrix .missing{background:#ffecdf}#matrix .syn{background:#e1f1ef}.controls{display:flex;flex-wrap:wrap;align-items:center}.reason{padding:18px;background:#e4ebf4}small{color:#4c6078}
</style><header><h1>'''+title+'''</h1><p class="notice"><strong>'''+scope+'''</strong><br>Ожидается 8 отдельных образцов; независимых повторностей внутри ячейки нет. Первичное научное сравнение не готово. Ни сцены, ни объекты не увеличивают n.</p><small>Снимок '''+html.escape(data['id'])+''' · просмотр не запускает обучение или обработку изображений</small></header>
<main><div id="matrix"></div><div class="controls"><label>Представление <select id="view"></select></label><label>Канал <select id="channel"><option value="488_soma">AF488 · сомы</option><option value="647_soma">AF647 · сомы</option><option value="DAPI_nucleus">DAPI · все ядра</option></select></label><label>Найти <input id="query" placeholder="Проект, статус, причина"></label></div>
<h2 id="title"></h2><div id="reason" class="reason"></div><div id="plot"></div><p id="coverage"></p><div style="overflow:auto"><table><thead id="head"></thead><tbody id="rows"></tbody></table></div><h2>Условия сравнения</h2><p>Плотность проекта — ΣN / ΣV, а не среднее плотностей сцен. QC FAIL не удаляет наблюдение. Только четыре отдельных контраста одного срока, без продольных линий, p-значений, биологических SEM/CI и псевдосчётов. Неподдержанные показатели остаются null с причиной. Net/raw, разные красители и поколения моделей не нормализуются по гистограммам.</p><h2>Происхождение выбранной строки</h2><pre id="detail">Выберите строку.</pre></main>
<script>'''+asset+'''</script><script>const DATA='''+safe_json(data)+''';
const $=id=>document.getElementById(id),colors={NaCl:'#2877bd',MPTP:'#c44c55'};
function cell(t){const e=document.createElement('div');e.textContent=t;return e}
$('matrix').append(cell(''),...[1,4,6,8].map(w=>cell(w+' недель')));
for(const t of ['NaCl','MPTP']){ $('matrix').append(cell(t));for(const w of [1,4,6,8]){const r=DATA.registry.rows.find(x=>x.treatment===t&&x.weeks_after_exposure===w),c=DATA.comparability.find(x=>x.design_cell_id===r.design_cell_id),e=cell((r.project_id||'Проект не назначен')+' · '+c.state);e.className=r.project_id?'syn':'missing';e.title=c.reasons.join('; ');$('matrix').append(e)}}
for(const c of DATA.charts){const e=document.createElement('option');e.value=c.id;e.textContent=c.id+' · '+c.title_ru+' · '+c.binding_state;$('view').append(e)}
function showTable(rows){const q=$('query').value.toLocaleLowerCase();rows=rows.filter(r=>JSON.stringify(r).toLocaleLowerCase().includes(q));const keys=[...new Set(rows.flatMap(r=>Object.keys(r)))];$('head').replaceChildren();$('rows').replaceChildren();const tr=document.createElement('tr');keys.forEach(k=>{const th=document.createElement('th');th.textContent=k;tr.append(th)});$('head').append(tr);for(const r of rows){const tr=document.createElement('tr');for(const k of keys){const td=document.createElement('td');td.textContent=r[k]==null?'—':typeof r[k]==='object'?JSON.stringify(r[k]):String(r[k]);tr.append(td)}tr.onclick=()=>$('detail').textContent=JSON.stringify(r,null,2);$('rows').append(tr)}$('coverage').textContent=rows.length+' строк показано · все исходные строки сохранены в JSONL/CSV'}
function render(){const c=DATA.charts.find(x=>x.id===$('view').value),channel=$('channel').value;let rows=[],traces=[];const layout={margin:{t:40,l:85,b:65,r:30},xaxis:{title:{text:'Недели после воздействия'},tickvals:[1,4,6,8]},yaxis:{title:{text:'маски/мм³'}},showlegend:true};$('title').textContent=c.title_ru;$('reason').textContent=c.rules+' · '+c.reason;const syn=c.binding_state==='SYNTHETIC_ONLY';
if(c.id==='E01')rows=DATA.registry.rows.map(r=>({...r,...DATA.comparability.find(x=>x.design_cell_id===r.design_cell_id)}));
else if(c.id==='E19')rows=DATA.comparability;
else if(['E03','E20'].includes(c.id))rows=DATA.same_time_contrasts.filter(r=>c.id==='E20'||r.channel===channel);
else rows=DATA.project_metrics.filter(r=>r.channel===channel&&(c.id==='E04'?r.metric_id!=='rho_common':r.metric_id==='rho_common'));
if(syn&&['E02','E13','E04'].includes(c.id)){for(const t of ['NaCl','MPTP']){const group=rows.filter(r=>r.treatment===t&&r.value!==null);traces.push({type:'scatter',mode:'markers',name:t+' · SYN',x:group.map(r=>r.weeks_after_exposure+(t==='NaCl'?-.12:.12)),y:group.map(r=>r.value),text:group.map(r=>r.project_id),marker:{size:14,color:colors[t]}})}if(c.id==='E04')layout.yaxis.title.text='отношение N на общей когорте';
if(c.id==='E13'){for(const t of ['NaCl','MPTP']){let x=[],y=[];for(const r of rows.filter(r=>r.treatment===t)){const rr=DATA.registry.rows.find(v=>v.design_cell_id===r.design_cell_id),s=DATA.sources[rr.source_id];for(const a of s.scenes){x.push(r.weeks_after_exposure+(t==='NaCl'?-.12:.12));y.push(1e9*a.counts[channel]/a.common_volume_um3)}}traces.push({type:'scatter',mode:'markers',name:t+' · сцены SYN, не n',x,y,marker:{size:6,opacity:.4,color:colors[t]}})}}}
if(syn&&c.id==='E03'){rows=rows.filter(r=>r.metric_id==='rho_common');traces=[{type:'scatter',mode:'markers',name:'Δ MPTP−NaCl · SYN',x:rows.map(r=>r.weeks_after_exposure),y:rows.map(r=>r.absolute_delta),marker:{size:14,color:'#8253ae'}}];layout.yaxis.zeroline=true}
if(syn&&c.id==='E20'){const labels=[...new Set(rows.map(r=>r.metric_id+' · '+r.channel))];traces=[{type:'heatmap',x:[1,4,6,8],y:labels,z:labels.map(k=>[1,4,6,8].map(w=>rows.find(r=>r.metric_id+' · '+r.channel===k&&r.weeks_after_exposure===w).log2fold)),text:labels.map(k=>[1,4,6,8].map(w=>{const v=rows.find(r=>r.metric_id+' · '+r.channel===k&&r.weeks_after_exposure===w).log2fold;return v===null?'—':v.toPrecision(6)})),texttemplate:'%{text}',zmid:0,colorscale:'RdBu',hoverongaps:false}];layout.yaxis.title.text='log2FC · SYN';layout.margin.l=220}
if(c.binding_state==='NOT_RUN')rows=[];$('plot').hidden=!traces.length;if(traces.length)Plotly.newPlot('plot',traces,layout,{responsive:true,displaylogo:false});else Plotly.purge('plot');showTable(rows)}
$('view').onchange=render;$('channel').onchange=render;$('query').oninput=render;render();
</script></html>'''
    if data['renderer_profile'] == 'P12_OFFLINE_PLOTLY_V2':
        page = page.replace("e.className=r.project_id?'syn':'missing';",
                            "e.className=c.state==='SYNTHETIC_ONLY'?'syn':'missing';")
    return page


def report_files(data):
    tables = dict(project_metrics=data['project_metrics'], same_time_contrasts=data['same_time_contrasts'],
                  comparability=data['comparability'], registry=data['registry']['rows'],
                  technical_controls=[dict(design_cell_id=r['design_cell_id'], arm_id=arm,
                                           status='NOT_RUN', reason='QUALIFIED_TECHNICAL_CONTROL_UNAVAILABLE')
                                      for r in data['registry']['rows'] for arm in ('A', 'B')])
    files = {'snapshot.json': canonical(data)+b'\n',
             'experiment_registry.json': canonical(data['registry'])+b'\n',
             'comparability.json': canonical(data['comparability'])+b'\n',
             'chart_catalogue.json': canonical(data['charts'])+b'\n',
             'source_tables.json': canonical(tables)+b'\n',
             'experiment_report.html': overview(data).encode()}
    for name, rows in tables.items():
        files[name+'.csv'] = csv_bytes(rows)
        if name in ('project_metrics', 'same_time_contrasts', 'technical_controls'):
            files[name+'.jsonl'] = b''.join(canonical(row)+b'\n' for row in rows)
    return files
