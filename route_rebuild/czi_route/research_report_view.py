"""Offline T55 presentation. Plot specifications use typed frozen backend rows."""
from __future__ import annotations
import html
from .core import identity
from .report_render import js_asset,safe_json
from .research_report_data import query_view,PROCEDURE,EXACT,TARGETS,VIEW_PROFILE,VIEW_PROFILES,ALL_TARGETS

TARGET_NAMES={'488_soma':'AF488 · сомы','647_soma':'AF647 · сомы','DAPI_nucleus':'DAPI · ядра'}
LABELS={'TP':'TP','FP':'FP','FN':'FN','precision':'Точность · precision','recall':'Полнота · recall',
 'N_GT':'Объектов GT','N_pred':'Предсказанных объектов','split_fraction':'Доля split GT',
 'merge_per100_GT':'Merge на100GT','VI_split_bits':'VI split, бит','VI_merge_bits':'VI merge, бит',
 'count_error':'Ошибка числа: prediction−GT','guard_density_error':'Ошибка guard-плотности',
 'matched_log2V_bias':'Matched log2V bias','matched_q_difference':'Matched q difference',
 'rating':'Исходный рейтинг','size':'TRAIN size strata','contrast':'TRAIN raw GT contrast','depth':'Глубина / anchors',
 'weeks_after_exposure':'Недели после воздействия','treatment':'Воздействие','grid_z_um':'SYN grid Z, мкм',
 'grid_y_um':'SYN grid Y, мкм','grid_x_um':'SYN grid X, мкм','acquisition_batch':'Партия съёмки',
 'staining_batch':'Партия окраски','native_sampling':'Native sampling'}
MEASURES={
 'E27':['FP','FN','TP','precision','recall','N_GT','N_pred','split_fraction','merge_per100_GT','VI_split_bits','VI_merge_bits'],
 'E28':['rating','size','contrast','depth'],
 'E29':['count_error','guard_density_error','matched_log2V_bias','matched_q_difference'],
 'E30':['weeks_after_exposure','treatment','grid_z_um','grid_y_um','grid_x_um','acquisition_batch','staining_batch','native_sampling','rating','size','contrast','depth']}


def compact_labels(result):
    """Short matrix glyphs with full original text retained in hover data."""
    id=result['id']
    for trace in result['data']:
        if trace.get('type')!='heatmap' or 'text' not in trace or id not in ('E21','E22') or 'customdata' in trace:continue
        full=trace['text'];trace['customdata']=full
        if id=='E22':
            short={'SEEN_LOCAL':'S','REUSED_DEVELOPMENT_TEST':'R','UNKNOWN_OR_CONTAMINATED':'?',
                'PAIRED_BASE_PROFILE_NOT_UNSEEN_CLAIM':'парно'}
            trace['text']=[[text.split('<br>')[0]+'<br>'+short.get(text.split('<br>')[-1],'?') for text in row] for row in full]
            result['caption']+=' S — участвовал в fit; R — повторный тест; ? — происхождение не подтверждено; парно — base для того же профиля, без утверждения unseen.'
        else:
            short={'EXCLUDED_FROM_LOCAL_FIT':'Исключён','PLANNED_TRAIN':'План TRAIN','PLANNED_EXCLUDED':'План: вне TRAIN','UNKNOWN':'?'}
            trace['text']=[[short.get(text,text.replace('GRADIENT','G').replace('INNER','I').replace('POLICY','P').replace('REFERENCE','R')) for text in row] for row in full]
            result['caption']+=' G — градиенты; I — inner; P — настройка; R — эталон. Полное происхождение — в строках и подсказках.'
        trace['hovertemplate']='%{y}<br>%{x}<br>%{customdata}<extra></extra>'
    return result


def figure(data,id,*,target='488_soma',metric='AP50',mode=PROCEDURE,measure=None):
    if data.get('view_profile') in VIEW_PROFILES and id not in ('E22','E23','E24','E25','E26','E27'):metric='AP50'
    if data.get('view_profile') in VIEW_PROFILES and id not in ('E27','E28','E29','E30'):
        mode=EXACT if id=='E22' else PROCEDURE
    measure=measure or (MEASURES[id][0] if id in MEASURES else None)
    q=query_view(data,id,target=target,metric=metric,mode=mode,measure=measure)
    target=q['target']
    rows=q['rows'];spec=q['specification'];traces=[]
    title=id+' · '+spec['title_ru'];name=title+' · '+TARGET_NAMES.get(target,'Все каналы')+' · '+metric
    layout=dict(title=dict(text=html.escape(name),x=.02,y=.98,font=dict(size=16)),
        margin=dict(l=130,r=40,t=115,b=130),font=dict(family='DejaVu Sans, sans-serif',size=11),
        paper_bgcolor='white',plot_bgcolor='#f4f7fc',hovermode='closest',
        xaxis=dict(automargin=True),yaxis=dict(automargin=True,zeroline=True),
        annotations=[dict(text='SYN / метаданные · scientific NOT_QUALIFIED · просмотр без ML',xref='paper',yref='paper',x=0,y=1.12,showarrow=False,xanchor='left',font=dict(color='#8b5c18',size=11))])
    project_labels={p['project_id']:p['design_cell_id'] for p in data['projects'] if p['project_id'] is not None}
    def project(r):return project_labels.get(r.get('project_id')) or r.get('design_cell_id') or 'UNMAPPED'
    def text(r):return html.escape(str({k:v for k,v in r.items() if k not in ('provenance','lineage','row_id')}))
    def category(r):return r.get('scenario_id','')+' · '+project(r)
    if id=='E21':
        key=lambda r:r.get('membership_key') or r['checkpoint_sha256'] or 'PLANNED:'+r['scenario_id']
        x=[p['design_cell_id'] for p in data['projects']];models=list(dict.fromkeys(key(r) for r in rows))
        y=[next(r['scenario_id'] for r in rows if key(r)==h)+' · '+('метаданные' if h.startswith('REGISTRATION:') else h[:8] if not h.startswith('PLANNED:') else 'план') for h in models]
        z=[];labels=[]
        for h in models:
            values=[next(r for r in rows if key(r)==h and project(r)==p) for p in x]
            z.append([2 if r['status']!='FROZEN_LINEAGE_SYN' else 1 if r['role']=='EXCLUDED_FROM_LOCAL_FIT' else 0 for r in values]);labels.append([r['role'] for r in values])
        traces=[dict(type='heatmap',x=x,y=y,z=z,text=labels,texttemplate='%{text}',textfont=dict(size=9),zmin=0,zmax=2,
            colorscale=[[0,'#76b4ce'],[.49,'#76b4ce'],[.5,'#d5e6d9'],[.74,'#d5e6d9'],[.75,'#e3e5eb'],[1,'#e3e5eb']],showscale=False,
            hovertemplate='%{y}<br>%{x}<br>%{text}<extra></extra>',xgap=2,ygap=2)]
        layout['margin']['l']=200;layout['yaxis']['title']=dict(text='Checkpoint / ожидаемая модель; план отдельно от фактического fit')
    elif id=='E22':
        x=[p['design_cell_id'] for p in data['projects']]
        keys=list(dict.fromkeys((r['arm'],r['checkpoint_sha256'],r['scenario_id']) for r in rows));y=[];z=[];texts=[];missing=[]
        for arm,h,scenario in keys:
            label=('Общий C' if arm in ('common_C','declared_COMMON_C_PRODUCT') else 'Base' if arm in ('base','base_unavailable','declared_BASE_PREPARED') else 'FT')+(' · метаданные' if arm.startswith('declared_') else '')+' · '+scenario+' · '+(h or 'не зарегистрирован')[:8];y.append(label)
            values=[next(r for r in rows if (r['arm'],r['checkpoint_sha256'],r['scenario_id'])==(arm,h,scenario) and project(r)==p) for p in x]
            z.append([r['value'] for r in values]);texts.append([('—' if r['value'] is None else format(r['value'],'.3g'))+'<br>'+html.escape(r['novelty_class']) for r in values])
            missing.extend((p,label,text(r)) for p,r in zip(x,values) if r['value'] is None)
        traces=[dict(type='heatmap',x=x,y=y,z=z,text=texts,texttemplate='%{text}',textfont=dict(size=9),zmin=0,zmax=1,colorscale='Viridis',colorbar=dict(title=dict(text=metric)),hoverongaps=False,xgap=2,ygap=2)]
        if missing:traces.append(dict(type='scatter',mode='markers',x=[v[0] for v in missing],y=[v[1] for v in missing],text=[v[2] for v in missing],marker=dict(symbol='x',color='#777',size=10),name='Недоступно / не выполнялось',hovertemplate='%{text}<extra></extra>'))
        layout['margin']['l']=240
    elif id in ('E23','E24','E25','E26'):
        x=[project(r) for r in rows]
        if id=='E25':x=[str(next(p['weeks_after_exposure'] for p in data['projects'] if p['design_cell_id']==project(r)))+'нед · '+project(r) for r in rows]
        if id=='E26':x=[('MPTP→NaCl' if next(p['treatment'] for p in data['projects'] if p['design_cell_id']==project(r))=='NaCl' else 'NaCl→MPTP')+' · '+project(r) for r in rows]
        layout['xaxis'].update(type='category',categoryorder='array',categoryarray=x,tickangle=-35)
        if id=='E24':
            traces=[dict(type='scatter',mode='markers',x=x,y=[r['value'] for r in rows],text=[text(r) for r in rows],marker=dict(size=12,color=['#bb4553' if r['value'] is not None and r['value']<0 else '#277d9c' for r in rows]),name='FT−Base',connectgaps=False,hovertemplate='%{text}<extra></extra>')]
            layout['yaxis']['title']=dict(text='100 × (AP_FT − AP_base), п.п.');layout['shapes']=[dict(type='line',xref='paper',x0=0,x1=1,y0=0,y1=0,line=dict(color='#777',width=1))]
            summary=next(s for s in data['summaries'] if (s['scenario_kind'],s['target'],s['metric'])==('LOPO',target,metric))
            layout['annotations'].append(dict(text='Полная сводка '+('недоступна' if summary['full_design'] is None else 'доступна')+'; доступная подвыборка '+html.escape(str(summary['available_subset'])),xref='paper',yref='paper',x=0,y=1.05,showarrow=False,xanchor='left',font=dict(size=10)))
        else:
            for arm,color,symbol in [('base','#67788b','circle-open'),('frozen','#168b78','diamond')]:
                traces.append(dict(type='scatter',mode='markers',x=x,y=[r[arm] for r in rows],text=[text(r) for r in rows],marker=dict(size=12,color=color,symbol=symbol),name='Base' if arm=='base' else 'Frozen outer',connectgaps=False,hovertemplate='%{text}<extra></extra>'))
            layout['yaxis'].update(title=dict(text=metric+' · micro проекта'),range=[-.03,1.05])
        if not any(r['base'] is not None or r['frozen'] is not None for r in rows):traces=[]
    elif id in ('E27','E29'):
        for arm,color in [('base','#67788b'),('frozen','#168b78')]:
            selected=[r for r in rows if r.get('arm')==arm and r['value'] is not None]
            if selected:traces.append(dict(type='scatter',mode='markers',x=[category(r) for r in selected],y=[r['value'] for r in selected],text=[text(r) for r in selected],marker=dict(size=11,color=color),name=arm,hovertemplate='%{text}<extra></extra>'))
        layout['xaxis'].update(type='category',tickangle=-40,categoryorder='array',categoryarray=list(dict.fromkeys(category(r) for r in rows)))
        layout['yaxis']['title']=dict(text=LABELS.get(measure,measure));layout['title']['text']+=' · '+html.escape(LABELS.get(measure,measure))
    elif id=='E30':
        selected=[r for r in rows if r['value'] is not None]
        if selected:traces=[dict(type='scatter',mode='markers',x=[category(r) for r in selected],y=[r['value'] for r in selected],text=[text(r) for r in selected],marker=dict(size=12,color='#5d87b9'),name='Зарегистрировано · SYN',hovertemplate='%{text}<extra></extra>')]
        layout['xaxis'].update(type='category',tickangle=-40);layout['yaxis']['title']=dict(text=LABELS.get(measure,measure));layout['title']['text']+=' · '+html.escape(LABELS.get(measure,measure))
    elif id=='E31':
        x=list(dict.fromkeys(r['scenario_id'] for r in rows));y=list(TARGET_NAMES.values());z=[];labels=[]
        for t in TARGETS:
            selected=[next(r for r in rows if r['scenario_id']==s and r['target']==t) for s in x]
            z.append([2 if r['numeric_projects']==r['expected_projects'] else 1 if r['numeric_projects'] else 0 for r in selected])
            labels.append([str(r['numeric_projects'])+'/'+str(r['expected_projects'])+'<br>'+r['status'] for r in selected])
        traces=[dict(type='heatmap',x=x,y=y,z=z,text=labels,texttemplate='%{text}',textfont=dict(size=9),zmin=0,zmax=2,
            colorscale=[[0,'#d9dfe8'],[.49,'#d9dfe8'],[.5,'#f1d592'],[.74,'#f1d592'],[.75,'#82c8b5'],[1,'#82c8b5']],showscale=False,xgap=2,ygap=2,hovertemplate='%{x}<br>%{y}<br>%{text}<extra></extra>')]
        layout['margin']['l']=125;layout['xaxis']['tickangle']=-50;layout['title']['text']='E31 · 42 ожидаемых procedure cells; exact отдельно в сводке'
    caption=spec['rules']+' Показан frozen срез; фильтр строк таблицы не меняет график или знаменатели.'
    empty=None if traces else 'Нет поддержанных численных данных. '+('; '.join(sorted({r.get('reason') or r['status'] for r in rows})) if rows else 'Результаты этого типа не подключены.')
    result=dict(id=id,data=traces,layout=layout,config=dict(responsive=True,displaylogo=False),caption=caption,
        empty_reason=empty,scope=dict(target=target,metric=metric,mode=mode,measure=measure,rows=len(rows),scientific_qualified=False),
        query=q,figure_key=identity(dict(report_id=data['id'],id=id,target=target,metric=metric,mode=mode,measure=measure)))
    if data.get('view_profile') in VIEW_PROFILES:compact_labels(result)
    if data.get('view_profile')==VIEW_PROFILE and id in ('E21','E22','E31'):
        legend={'E21':'G — градиенты; I — inner; P — настройка; R — эталон.<br>План и метаданные не подтверждают фактический fit.',
            'E22':'S — участвовал в fit; R — повторный тест; ? — происхождение неизвестно.<br>парно — base для того же профиля; unseen-происхождение не утверждается.',
            'E31':'Серый — нет численных результатов; зелёный — покрыт SYN-состав.<br>Число покрытых проектов не означает научную квалификацию.'}[id]
        result['layout']['margin']['b']=145
        result['layout']['annotations'].append(dict(text=legend,xref='paper',yref='paper',x=0,y=-.20,xanchor='left',yanchor='top',showarrow=False,font=dict(size=10,color='#526174')))
    return result


def overview(data):
    # Figures are generated by the same backend query in the GUI. Offline HTML
    # receives all supported facets, with source rows stored once per report.
    specifications=[]
    for id in data['tables']:
        for target in (TARGETS[:1] if id=='E31' and data.get('view_profile')==VIEW_PROFILE else TARGETS):
            for metric in (('AP50','AP75') if id in ('E22','E23','E24','E25','E26','E27') else ('AP50',)):
                for mode in ((PROCEDURE,EXACT) if id in ('E27','E28','E29','E30') else (PROCEDURE,)):
                    for measure in MEASURES.get(id) or [None]:
                        f=figure(data,id,target=target,metric=metric,mode=mode,measure=measure)
                        # Full rows are authoritative in DATA; do not duplicate them in every plot facet.
                        f['query'].pop('rows');specifications.append(f)
    page='''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; worker-src blob:">
<title>'''+html.escape(data['title'])+'''</title><style>
body{font:15px system-ui,sans-serif;color:#203448;background:#f3f6fb;margin:0}header,main{max-width:1400px;margin:auto;padding:20px}header{background:white;border-bottom:3px solid #278092}h1{font-size:26px}h2{font-size:19px}.notice{background:#fff0cf;padding:13px;border-radius:6px}.controls{display:flex;gap:12px;flex-wrap:wrap;padding:12px 0;align-items:center}select,input,button{padding:9px;border:1px solid #a1b1c0;border-radius:5px;background:white}#plot{height:650px;background:white}.empty{padding:22px;background:#e6edf5}.scroll{overflow:auto;max-height:450px}table{border-collapse:collapse;background:white;width:100%}td,th{padding:8px;border-bottom:1px solid #ced8e3;vertical-align:top;text-align:left}tr{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:white;padding:12px;max-height:350px;overflow:auto}.small{font-size:12px;color:#526174}
</style><header><h1>'''+html.escape(data['title'])+'''</h1><p class="notice">SYN / зарегистрированные метаданные · научная квалификация NOT_QUALIFIED. Исследование отдельно от общего C. Просмотр и экспорт не запускают ML.</p><p id="coverage"></p><a href="'''+data['primary_experiment_relative_path']+'''">Основной эксперимент · E01–E20 · отдельный frozen снимок</a></header><main>
<div class="controls"><label>Вид <select id="view"></select></label><label>Канал <select id="target"></select></label><label>Метрика <select id="metric"><option>AP50</option><option>AP75</option></select></label><label>Evidence <select id="mode"><option value="PIPELINE_PROCEDURE_TRANSFER">Процедура</option><option value="EXACT_CHECKPOINT_TEST">Точный checkpoint</option></select></label><label>Показатель <select id="measure"></select></label></div>
<h2 id="title"></h2><p id="caption"></p><div id="plot"></div><p id="empty" class="empty" hidden></p><div class="controls"><button id="svg">SVG текущего вида</button><button id="png">PNG текущего вида</button><label>Фильтр таблицы <input id="query" placeholder="Проект, статус, причина"></label><button id="csv">CSV видимых строк</button></div><p id="count" class="small"></p><div class="scroll"><table><thead id="head"></thead><tbody id="rows"></tbody></table></div><h2>Происхождение выбранной строки</h2><pre id="detail">Выберите строку таблицы.</pre><h2>Сводки по проектам</h2><pre id="summary"></pre><h2>Границы выводов</h2><ul id="limits"></ul></main>
<script>'''+js_asset()+'''</script><script>const DATA='''+safe_json(data)+''';const FIGURES='''+safe_json(specifications)+''';const OPTIONS='''+safe_json(MEASURES)+''';const LABELS='''+safe_json(LABELS)+''';
const $=id=>document.getElementById(id);let current=null,visible=[];
function option(select,value,label){const e=document.createElement('option');e.value=value;e.textContent=label;select.append(e)}
for(const c of DATA.charts)option($('view'),c.id,c.id+' · '+c.specification.title_ru);
for(const [key,label] of Object.entries('''+safe_json(TARGET_NAMES)+'''))option($('target'),key,label);
for(const line of DATA.limits){const li=document.createElement('li');li.textContent=line;$('limits').append(li)}
const cov=DATA.coverage;$('coverage').textContent='Procedure '+cov.numeric_procedure_projects+'/'+cov.expected_procedure_projects+'; exact '+cov.exact_numeric_projects+'/'+(cov.exact_expected_projects===null?'не подключён':cov.exact_expected_projects)+'. Уникальных существующих checkpoints '+cov.existing_checkpoints_unique+'. Траекторий завершено '+cov.actual_training_trajectories+' /126 планируемых. Новых реальных n0.';
function print(v){return v===null?'—':typeof v==='object'?JSON.stringify(v):String(v)}
function table(){const id=$('view').value,target=$('target').value,metric=$('metric').value,mode=$('mode').value,measure=$('measure').value||null,q=$('query').value.toLocaleLowerCase();let rows=DATA.tables[id].filter(r=>id==='E31'||r.target===target);if(['E22','E23','E24','E25','E26','E27'].includes(id))rows=rows.filter(r=>r.metric===metric);if(['E27','E28','E29','E30'].includes(id))rows=rows.filter(r=>r.mode===mode);if(measure)rows=rows.filter(r=>(id==='E27'?r.measure:r.metric)===measure);const full=rows.length;visible=rows.filter(r=>JSON.stringify(r).toLocaleLowerCase().includes(q));$('head').replaceChildren();$('rows').replaceChildren();const fields=[...new Set(visible.flatMap(r=>Object.keys(r)))].filter(k=>!['row_id','provenance','lineage'].includes(k));const tr=document.createElement('tr');for(const k of fields){const th=document.createElement('th');th.textContent=k;tr.append(th)}$('head').append(tr);for(const r of visible.slice(0,250)){const tr=document.createElement('tr');for(const k of fields){const td=document.createElement('td');td.textContent=print(r[k]);tr.append(td)}tr.onclick=()=>$('detail').textContent=JSON.stringify(r,null,2);$('rows').append(tr)}$('count').textContent='Фильтр: '+visible.length+'/'+full+' строк; первые250 в таблице, все строки в CSV/JSON. Фильтр не меняет frozen график.';}
function render(reset){const id=$('view').value;if(reset){$('measure').replaceChildren();for(const m of OPTIONS[id]||[])option($('measure'),m,LABELS[m]||m)}const measure=$('measure').value||null,target=$('target').value;let metric=$('metric').value,mode=$('mode').value;if(!['E22','E23','E24','E25','E26','E27'].includes(id))metric='AP50';if(!['E27','E28','E29','E30'].includes(id))mode='PIPELINE_PROCEDURE_TRANSFER';current=FIGURES.find(f=>f.id===id&&f.scope.target===target&&f.scope.metric===metric&&f.scope.mode===mode&&f.scope.measure===measure);$('title').textContent=DATA.charts.find(c=>c.id===id).specification.title_ru;$('caption').textContent=current.caption;$('plot').hidden=!!current.empty_reason;$('empty').hidden=!current.empty_reason;$('empty').textContent=current.empty_reason||'';if(current.data.length)Plotly.newPlot('plot',current.data,current.layout,current.config);else Plotly.purge('plot');$('summary').textContent=JSON.stringify(DATA.summaries.filter(s=>s.target===target&&s.metric===$('metric').value),null,2);table();window.reportReady=true;}
function download(name,bytes,type){const url=URL.createObjectURL(new Blob([bytes],{type}));const a=document.createElement('a');a.href=url;a.download=name;a.click();URL.revokeObjectURL(url)}
for(const format of ['svg','png'])$(format).onclick=async()=>{if(!current||!current.data.length)return;const uri=await Plotly.toImage('plot',{format,width:1200,height:700});const a=document.createElement('a');a.href=uri;a.download=current.id+'-'+$('target').value+'-'+$('metric').value+'.'+format;a.click()};
function quote(v){let s=v===null?'':typeof v==='object'?JSON.stringify(v):String(v);if(/^[\\s]*[=+@-]/.test(s))s="'"+s;return '"'+s.replaceAll('"','""')+'"'}
$('csv').onclick=()=>{const fields=[...new Set(visible.flatMap(r=>Object.keys(r)))];download($('view').value+'.csv','\\uFEFF'+[fields.map(quote).join(','),...visible.map(r=>fields.map(k=>quote(r[k]===undefined?null:r[k])).join(','))].join('\\r\\n'),'text/csv;charset=utf-8')};
$('view').onchange=()=>render(true);for(const id of ['target','metric','mode','measure'])$(id).onchange=()=>render(false);$('query').oninput=table;render(true);
</script></html>'''
    if data.get('view_profile') in VIEW_PROFILES:
        page=page.replace("mode='PIPELINE_PROCEDURE_TRANSFER';current=FIGURES.find", "mode='PIPELINE_PROCEDURE_TRANSFER';if(id==='E22')mode='EXACT_CHECKPOINT_TEST';$('mode').value=mode;$('mode').disabled=!['E27','E28','E29','E30'].includes(id);current=FIGURES.find")
    if data.get('view_profile')==VIEW_PROFILE:page=interactive_v3(page)
    return page


def interactive_v3(page):
    """Versioned client behavior; historical trusted HTML is kept byte-exact."""
    page=page.replace('function print(v){return v===null?', 'function print(v){return v==null?')
    start=page.index('function render(reset)');end=page.index('\nfunction download',start)
    page=page[:start]+'''let renderGeneration=0,renderQueue=Promise.resolve(),imageBusy=false;
option($('target'),'ALL_TARGETS','Все каналы · E31');
function exportState(){for(const id of ['svg','png'])$(id).disabled=imageBusy||!window.reportReady||!current||!current.data.length||!!current.empty_reason;}
function render(reset){
 const generation=++renderGeneration,id=$('view').value;
 if(reset){$('measure').replaceChildren();for(const m of OPTIONS[id]||[])option($('measure'),m,LABELS[m]||m)}
 const hasMetric=['E22','E23','E24','E25','E26','E27'].includes(id),hasMode=['E27','E28','E29','E30'].includes(id);
 let target=$('target').value,metric=hasMetric?$('metric').value:'AP50',mode=hasMode?$('mode').value:id==='E22'?'EXACT_CHECKPOINT_TEST':'PIPELINE_PROCEDURE_TRANSFER';
 target=id==='E31'?'ALL_TARGETS':target==='ALL_TARGETS'?'488_soma':target;
 $('target').value=target;$('target').disabled=id==='E31';for(const option of $('target').options)option.disabled=option.value==='ALL_TARGETS'&&id!=='E31';
 $('metric').value=metric;$('metric').disabled=!hasMetric;$('mode').value=mode;$('mode').disabled=!hasMode;$('measure').disabled=!(OPTIONS[id]||[]).length;
 const measure=$('measure').value||null;current=FIGURES.find(f=>f.id===id&&f.scope.target===target&&f.scope.metric===metric&&f.scope.mode===mode&&f.scope.measure===measure);
 window.reportReady=false;window.reportError=null;exportState();
 if(!current){$('empty').hidden=false;$('empty').textContent='Ошибка: отсутствует привязка выбранного вида.';window.reportError='VIEW_BINDING_MISSING';return}
 const selected=current;$('title').textContent=DATA.charts.find(c=>c.id===id).specification.title_ru;$('caption').textContent=selected.caption;
 $('plot').hidden=!!selected.empty_reason;$('empty').hidden=!selected.empty_reason;$('empty').textContent=selected.empty_reason||'';
 $('summary').textContent=JSON.stringify(DATA.summaries.filter(s=>(target==='ALL_TARGETS'||s.target===target)&&s.metric===metric),null,2);table();
 renderQueue=renderQueue.catch(()=>{}).then(async()=>{if(generation!==renderGeneration)return;
  if(selected.data.length&&!selected.empty_reason)await Plotly.newPlot('plot',selected.data,selected.layout,selected.config);else Plotly.purge('plot');
  if(generation===renderGeneration){window.reportReady=true;exportState()}
 }).catch(error=>{if(generation!==renderGeneration)return;window.reportError=String(error);$('plot').hidden=true;$('empty').hidden=false;$('empty').textContent='Ошибка отображения: '+String(error);exportState()});
}'''+page[end:]
    start=page.index("for(const format of ['svg','png'])$(format).onclick=");end=page.index('\nfunction quote',start)
    return page[:start]+'''for(const format of ['svg','png'])$(format).onclick=async()=>{
 if(imageBusy||!window.reportReady||!current||!current.data.length||current.empty_reason)return;
 const selected=current;imageBusy=true;exportState();
 try{const uri=await Plotly.toImage('plot',{format,width:1200,height:700});
  if(!window.reportReady||current.figure_key!==selected.figure_key)return;
  const a=document.createElement('a');a.href=uri;a.download=selected.id+'-'+selected.scope.target+'-'+selected.scope.metric+'.'+format;a.click();
 }catch(error){$('empty').hidden=false;$('empty').textContent='Ошибка экспорта: '+String(error)}finally{imageBusy=false;exportState()}
};'''+page[end:]
