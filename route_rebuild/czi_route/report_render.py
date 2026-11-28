"""Deterministic offline overview and Plotly specifications from frozen rows."""
from __future__ import annotations
import base64,collections,html,json,math
from pathlib import Path
from .core import file_hash,RouteError,identity
from .report_data import NAMES,TARGETS,panel_names
ASSETS=Path(__file__).parent/'assets'
STATE_NAMES={'RECORDED':'Есть запись','DONE':'Завершено','BLOCKED':'Заблокировано','PENDING':'Не выполнено','FAILED':'Ошибка'}
COLORS={'488_soma':'#16895d','647_soma':'#b23493','DAPI_nucleus':'#276cc3'}
STAGES={'metadata':'Метаданные','rating':'Рейтинг','window':'Окно Z','preparation':'Подготовка','product_C':'Модель C','measurements_C':'Измерения C'}

def js_asset():
 meta=json.loads((ASSETS/'plotly.json').read_text());path=ASSETS/'plotly-4.1.1.min.js'
 if meta['version']!='4.1.1' or meta['sha256']!='3b6e15d45dbb7fca5bd2094291e961ddc5472cd887009e6009a56dab668d721f' or file_hash(path)!=meta['sha256']:raise RouteError('REPORT_PLOTLY_CHANGED','Изменился закреплённый локальный Plotly.')
 return path.read_text()

def safe_json(value):return json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':')).replace('<','\\u003c').replace('\u2028','\\u2028').replace('\u2029','\\u2029')

def _layout(title,x='',y=''):
 return {'title':{'text':html.escape(title),'font':{'size':17}},'xaxis':{'title':{'text':x},'zeroline':True},'yaxis':{'title':{'text':y},'automargin':True},
         'margin':{'l':180,'r':30,'t':95,'b':90},'paper_bgcolor':'white','plot_bgcolor':'#f5f8fc','font':{'family':'DejaVu Sans, sans-serif','size':12},
         'annotations':[{'text':'Инженерный снимок · C не квалифицирована · n=1','xref':'paper','yref':'paper','x':0,'y':1.13,'showarrow':False,'font':{'size':11,'color':'#955300'}}]}

def figures(data):
 result=[];units=data['primary']['units'];scenes={s['id']:s for s in data['scenes']}
 def add(id,title,traces,layout,keys,scope,table):
  table=[dict(row,report_row_key=id+'/'+str(i)+'/'+identity(row)) for i,row in enumerate(table)]
  result.append(dict(id=id,title=title,data=traces,layout=layout,row_keys=keys,scope=scope,table=table,config={'responsive':True,'displaylogo':False,'modeBarButtonsToRemove':['toImage']}))
 selected=units[:25];states=list(STAGES);categories=list(STATE_NAMES)
 add('G01','G01 · Зарегистрированные этапы · первые25 ожидаемых единиц',
     [{'type':'heatmap','x':list(STAGES.values()),'y':[f"{u['scene']} · {NAMES[u['target']]}" for u in selected],
       'z':[[categories.index(u['states'][s]) for s in states] for u in selected],
       'text':[[STATE_NAMES[u['states'][s]] for s in states] for u in selected],
       'customdata':[[u['key'] for s in states] for u in selected],'hovertemplate':'%{y}<br>%{x}: %{text}<extra></extra>',
       'zmin':0,'zmax':4,'colorscale':[[0,'#8ac5d0'],[.2499,'#8ac5d0'],[.25,'#1c9868'],[.4999,'#1c9868'],[.5,'#dab368'],[.7499,'#dab368'],[.75,'#d7dde6'],[1,'#b63d42']],
       'colorbar':{'tickvals':list(range(5)),'ticktext':[STATE_NAMES[k] for k in categories]},'xgap':1,'ygap':1}],
     _layout('G01 · Полнота зарегистрированных этапов'),[u['key'] for u in units],{'shown':len(selected),'expected':len(units),'states_are':'REGISTERED_NOT_REEXECUTED'},units)
 groups=sorted({(u['file_key'],u['file'],u['target']) for u in units});traces=[]
 colors={'RECORDED':'#8ac5d0','DONE':'#16895d','BLOCKED':'#dab368','PENDING':'#d7dde6','FAILED':'#b63d42'}
 for stage in STAGES:
  for state in STATE_NAMES:
   counts=[sum(u['file_key']==key and u['target']==t and u['states'][stage]==state for u in units) for key,f,t in groups]
   traces.append({'type':'bar','name':STATE_NAMES[state],'x':[[html.escape(f)+' · '+key[:8] for key,f,t in groups],[NAMES[t] for key,f,t in groups]],'y':counts,
                  'marker':{'color':colors[state]},'visible':stage=='product_C','hovertemplate':'%{x}<br>Сцен: %{y}<extra>%{fullData.name}</extra>'})
 layout=_layout('G02 · Абсолютное число сцен по источнику / каналу','CZI / целевой канал','Число сцен');layout['barmode']='stack';layout['yaxis']['rangemode']='tozero'
 layout['updatemenus']=[{'buttons':[{'label':label,'method':'update','args':[{'visible':[j//5==i for j in range(len(traces))]}]} for i,(stage,label) in enumerate(STAGES.items())],'active':4,'x':1,'y':1.15}]
 add('G02','G02 · Полнота по файлам, каналам и этапам',traces,layout,[u['key'] for u in units],{'expected':len(units),'facets':'stage','note':'Каналы не складываются в биологические повторы'},units)
 geo=[];seen=set()
 for s in data['scenes']:
  pitch=s.get('spacing_xyz_um') or []
  if len(pitch)!=3 or any(v is None or not math.isfinite(v) or v<=0 for v in pitch):continue
  k=(s.get('source_sha256'),s.get('file_id'),tuple(pitch))
  if k in seen:continue
  seen.add(k);geo.append(dict(key=s['id'],file=s.get('file_name') or s['name'],x=pitch[0],y=pitch[2]))
 add('G03','G03 · Зарегистрированная геометрия съёмки',[{'type':'scatter','mode':'markers','x':[v['x'] for v in geo],'y':[v['y'] for v in geo],'text':[html.escape(v['file']) for v in geo],'customdata':[v['key'] for v in geo],'marker':{'size':12,'color':'#276cc3'}}],
     _layout('G03 · Геометрия; сопоставимость прочих настроек не установлена','Native X-шаг, мкм','Приобретённый Z-шаг, мкм'),[v['key'] for v in geo],{'numeric':len(geo),'expected_scenes':len(data['scenes'])},geo)
 rankgroups=collections.defaultdict(list)
 for r in data['ratings']:
  if not r.get('stale') and r.get('H3') is not None:rankgroups[(r['target'],r.get('profile_id'))].append(r)
 if rankgroups:
  group=next((g for g in rankgroups if g[0]=='488_soma'),next(iter(rankgroups)));rank=sorted(rankgroups[group],key=lambda r:(-r['H3'],r['scene_key']));shown=rank[:25]
  add('G07','G07 · Frozen рейтинг · '+NAMES[group[0]],
      [{'type':'scatter','mode':'markers','x':[r['H3'] for r in shown],'y':[html.escape(scenes.get(r['scene_key'],{}).get('name',r['scene_key'])) for r in shown],
        'text':[r['role']+' · предварительный профиль '+str(group[1]) for r in shown],'customdata':[r['scene_key'] for r in shown],'marker':{'size':9,'color':COLORS[group[0]],'symbol':['circle' if r['role'].startswith('TRAIN') else 'diamond' if r['role'].startswith('CHECK') else 'circle-open' for r in shown]}}],
      _layout('G07 · Первые25; предварительный frozen H3, не точность модели','H3, пункты0–100','Сцена'),[r['scene_key'] for r in rank],{'shown':len(shown),'numeric':len(rank),'profile':group[1],'target':group[0]},rank)
  r=next((r for r in rank if r.get('planes')),None)
  if r:
   scene=scenes.get(r['scene_key'],{});pitch=scene.get('spacing_xyz_um') or [];dz=pitch[2] if len(pitch)==3 else None
   if dz and dz>0:
    planes=r['planes'];core=r.get('core_source_z') or [];layout=_layout('G06 · Один frozen профиль/сцена; пропуски не0','Приобретённый Z относительно начала стека, мкм','Сцена')
    if core:layout['shapes']=[{'type':'rect','xref':'x','yref':'paper','x0':min(core)*dz,'x1':(max(core)+1)*dz,'y0':0,'y1':1,'line':{'color':'#e58924','width':3},'fillcolor':'rgba(0,0,0,0)'}]
    add('G06','G06 · Приобретённые слои и frozen core',[{'type':'heatmap','x':[(p['source_z']+.5)*dz for p in planes],
        'y':[scene.get('name',r['scene_key'])],'z':[[p.get('conditional') for p in planes]],'zmin':0,'zmax':100,
        'colorscale':'Viridis','customdata':[[r['scene_key'] for p in planes]],'hovertemplate':'Z=%{x}мкм · рейтинг=%{z}<extra></extra>'}],layout,
        [r['scene_key']],{'numeric':sum(p.get('conditional') is not None for p in planes),'expected':len(planes),'profile':r['profile_id'],'target':r['target']},planes)
 prep=[{'scene_key':p['scene_key'],'artifact_sha256':p['artifact_sha256'],'manifest':p['manifest']} for p in data['preparations']]
 add('G12','G12 · Сохранённая подготовка: параметры и происхождение',[],_layout('G12 · Полные параметры в tables/preparation.json'),[p['scene_key'] for p in prep],{'recorded':len(prep)},prep)
 inventory=[dict(kind=k.split('/')[0],id=k.split('/',1)[1],sha256=h) for k,h in sorted(data['source_bindings'].items())]
 add('G56','G56 · Полный инвентарь / хэши',[],_layout('G56 · Версии, источник и полные таблицы'),sorted(data['source_bindings']),{'recorded':len(inventory)},inventory)
 obs=data['objects'];descriptors=[('OBS_CORE_VOLUME','Наблюдаемый core-объём','мкм³',lambda m:m['core']['volume_um3']),
  ('OBS_CONTEXT_VOLUME','Наблюдаемый контекстный объём','мкм³',lambda m:m['context']['volume_um3']),
  ('OBS_SURFACE','Вторичная поверхность; без repair','мкм²',lambda m:m['surface']['area_um2']),
  ('OBS_RAW_MEAN','Native raw mean · без калибровки','исходная единица канала',lambda m:(m['fluorescence'].get('core') or {}).get('mean'))]
 for id,title,unit,getter in descriptors:
  traces=[];keys=[];table=[]
  for u in data['units']:
   entries=[o for o in obs if o['unit_key']==u['key']];valid=[(o,getter(o['metrics'])) for o in entries if getter(o['metrics']) is not None]
   if not valid:continue
   raw_unit=u.get('summary',{}).get('raw',{}).get('unit') or 'Не установлена'
   traces.append({'type':'scatter','mode':'markers','name':html.escape(u['name'])+' · '+NAMES[u['target']],
       'meta':{'target':u['target'],'raw_unit':raw_unit},
       'x':[v for o,v in valid],'y':[str(o['metrics']['id']) for o,v in valid],'customdata':[o['key'] for o,v in valid],
       'text':['Полный в контексте' if o['metrics']['observed_complete'] else 'Наблюдаемый фрагмент' for o,v in valid],
       'marker':{'color':COLORS.get(u['target'],'#16895d'),'size':12,'symbol':['circle' if o['metrics']['observed_complete'] else 'x' for o,v in valid]}})
   keys.extend(o['key'] for o,v in valid);table.extend({'object_key':o['key'],'value':v,'unit':raw_unit if id=='OBS_RAW_MEAN' else unit,'target':u['target'],'source_unit':u['key']} for o,v in valid)
  layout=_layout(title+' · не первичный C',unit,'Исходный3D ID');groups=[]
  if id=='OBS_RAW_MEAN':
   groups=sorted({(t['meta']['target'],t['meta']['raw_unit']) for t in traces})
   if groups:
    for t in traces:t['visible']=(t['meta']['target'],t['meta']['raw_unit'])==groups[0]
    layout['xaxis']['title']['text']=html.escape(groups[0][1]);layout['title']['text']+=' · '+NAMES[groups[0][0]]
    layout['updatemenus']=[{'buttons':[{'label':NAMES[target]+' · '+u,'method':'update','args':[{'visible':[(t['meta']['target'],t['meta']['raw_unit'])==(target,u) for t in traces]},{'xaxis.title.text':html.escape(u),'title.text':title+' · '+NAMES[target]}]} for target,u in groups],'x':1,'y':1.16}]
  add(id,'Инженерное приложение · '+title,traces,layout,keys,
      {'numeric':len(keys),'known_intersect_objects':len(obs),'unknown_units':sum(u['state']!='DONE' for u in data['units']),'primary_C':False,'raw_groups':groups if id=='OBS_RAW_MEAN' else None},table)
 # Exact ECDF per unchanged source unit and completeness class; no pooled-cell inference.
 traces=[];table=[];keys=[]
 for u in data['units']:
  for complete in (True,False):
   entries=[o for o in obs if o['unit_key']==u['key'] and o['metrics']['observed_complete']==complete]
   counter=collections.Counter(o['metrics']['context']['volume_um3'] for o in entries);cum=0;xs=[];ys=[]
   for x,n in sorted(counter.items()):cum+=n;xs.append(x);ys.append(cum/len(entries))
   if entries:traces.append({'type':'scatter','mode':'lines+markers','line':{'shape':'hv','color':COLORS.get(u['target'])},'name':html.escape(u['name'])+(' · полные' if complete else ' · фрагменты'),'x':xs,'y':ys})
   table.extend(dict(object_key=o['key'],volume_um3=o['metrics']['context']['volume_um3'],source_unit=u['key'],observed_complete=complete) for o in entries);keys.extend(o['key'] for o in entries)
 layout=_layout('Контекстный voxel-объём · ECDF отдельно по единице/полноте','Voxel volume, мкм³','Накопленная доля');layout['yaxis']['range']=[0,1];layout['xaxis']['type']='log'
 add('OBS_ECDF','Инженерное приложение · точные ECDF',traces,layout,keys,{'numeric':len(keys),'biological_n':1,'pooling':False},table)
 # V1/V2 figures are retained exactly for published immutable HTML.
 if data.get('renderer',{}).get('profile') in ('LOCAL_PLOTLY_QT_V3','LOCAL_PLOTLY_QT_V4'):
  for f in result:
   layout=f['layout'];layout['margin']['t']=110
   layout['title'].update(x=.02,y=.98,xanchor='left',yanchor='top')
   for annotation in layout.get('annotations',[]):
    annotation.update(x=0,y=1.04,xanchor='left',yanchor='bottom')
 return result

def overview(data):
 specs=figures(data);asset=js_asset();payload=safe_json(data);fig=safe_json(specs)
 title=html.escape(data['project']['title']);rid=html.escape(data['id']);expected=data['primary']['expected'];m=data['measurement'];annex=f"{m['counts']['DONE']}/{m['counts']['expected']}" if m else 'не выбран'
 result = '''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
+<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; worker-src blob:;">
+<title>Отчёт проекта</title><style>body{font:15px 'DejaVu Sans',sans-serif;margin:0;background:#f3f6fb;color:#18283a}header,main{max-width:1200px;margin:auto;padding:20px}header{background:white;border-bottom:3px solid #276cc3}.notice{padding:12px;background:#fff0d1;border-radius:8px}.controls{display:flex;gap:12px;align-items:center;flex-wrap:wrap;padding:14px 0}select,input,button{padding:9px;border:1px solid #9aa9bb;border-radius:5px;background:white}#plot{height:640px;background:white}table{border-collapse:collapse;width:100%;background:white}td,th{padding:8px;border-bottom:1px solid #d3deea;text-align:left}button,tr[data-key]{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;max-height:250px;overflow:auto}#atlas img{max-width:100%}.small{font-size:12px;color:#526479}h2{font-size:19px}.unavailable{padding:20px;background:#e8edf4;border:1px dashed #8996a8}</style>
+<header><h1>'''+title+'''</h1><div>Снимок '''+rid+''' · biological n=1</div><p class="notice"><b>Научный продукт C не подтверждён.</b> Первичный состав:0/'''+str(expected)+''' завершённых единиц. Число объектов первичного C неизвестно. Инженерное приложение: '''+annex+'''. Оно не подменяет продукт C.</p></header>
+<main><p>Этот HTML работает без сети. Полные объёмы доступны только в приложении при наличии проверенного кэша; здесь — сохранённые ортогональные срезы. Просмотр не запускает измерений/обучения.</p>
+<div class="controls"><label>Представление <select id="view"></select></label><label>Найти строку <input id="query" placeholder="Сцена, канал, ID"></label><button id="csv">CSV выбранного состава</button><button id="selection">Манифест выбора</button></div>
+<div id="scope" class="notice"></div><div id="plot"></div><p id="reason" class="unavailable" hidden></p><div class="controls"><button id="prev">←</button><span id="position"></span><button id="next">→</button></div><table><thead id="thead"></thead><tbody id="rows"></tbody></table>
+<h2>Выбранная строка и происхождение</h2><pre id="details">Выберите точку или строку таблицы.</pre><div id="atlas"></div><h2>Ограничения</h2><ul id="limits"></ul><p class="small">SVG/PDF и полные CSV в ZIP относятся к стандартному frozen составу. Текущий фильтр меняет только показ и CSV/манифест выбора. Человеческая GT не создавалась; AP/ошибки CHECK, guard/net/tissue и сравнения A/B/C не выдумываются.</p></main>
+<script>'''+asset+'''</script><script>const PANELS='''+safe_json(panel_names())+''';const SNAP='''+payload+''';const FIG='''+fig+r''';
+const $=id=>document.getElementById(id);let page=1,cohort=[],current=null;
+const objects=new Map(SNAP.objects.map(o=>[o.key,o]));const primary=new Map(SNAP.primary.units.map(o=>[o.key,o]));
+function text(el,v){el.textContent=v==null?'—':typeof v==='object'?JSON.stringify(v):String(v)}
+function select(key){const o=objects.get(key)||primary.get(key)||SNAP.scenes.find(s=>s.id===key);text($('details'),o||{key});$('atlas').replaceChildren();if(o&&o.atlas_data){const img=document.createElement('img');img.src=o.atlas_data;img.alt='YX/ZX/ZY · физические оси · ближайший сосед';$('atlas').append(img)}if(objects.has(key)&&location.hash==='#gui'){location.href='czi-report://object?unit='+encodeURIComponent(o.unit_key)+'&id='+o.metrics.id}}
+for(const [id,title] of Object.entries(PANELS)){const group=document.createElement('optgroup');group.label=title;for(const c of SNAP.charts.filter(c=>c.panel===id)){const opt=document.createElement('option');opt.value=c.id;opt.textContent=c.id+' · '+c.specification.title_ru+(c.state==='AVAILABLE'?'':' · '+c.state);group.append(opt)}$('view').append(group)}
+for(const f of FIG.filter(f=>f.id.startsWith('OBS_'))){const opt=document.createElement('option');opt.value=f.id;opt.textContent=f.title;$('view').append(opt)}
+$('view').value='G01';
+for(const v of SNAP.limits){const li=document.createElement('li');li.textContent=v;$('limits').append(li)}
+function rowkey(r){return r.report_row_key}
+function lookupkey(r){return r.key||r.object_key||r.scene_key||r.id||''}
+function render(){current=FIG.find(f=>f.id===$('view').value);const c=SNAP.charts.find(c=>c.id===$('view').value);const q=$('query').value.toLocaleLowerCase('ru');cohort=current?current.table.filter(r=>JSON.stringify(r).toLocaleLowerCase('ru').includes(q)):[];const max=Math.max(1,Math.ceil(cohort.length/25));page=Math.min(page,max);text($('position'),page+'/'+max+' · '+cohort.length+' строк · полный состав сохранён');$('rows').replaceChildren();$('thead').replaceChildren();
+ const fields=current&&current.table.length?Object.keys(current.table[0]).filter(k=>!['manifest','summary','metrics','planes','report_row_key'].includes(k)):[];const hr=document.createElement('tr');for(const k of fields){const th=document.createElement('th');text(th,k);hr.append(th)}$('thead').append(hr);
+ for(const r of cohort.slice((page-1)*25,page*25)){const tr=document.createElement('tr');tr.dataset.key=rowkey(r);tr.onclick=()=>{const key=lookupkey(r);select(key);if(!objects.has(key)&&!primary.has(key))text($('details'),r)};for(const k of fields){const td=document.createElement('td');text(td,r[k]);tr.append(td)}$('rows').append(tr)}
+ text($('scope'),current?{view:current.id,scope:current.scope,filtered_rows:cohort.length,plot:'Стандартный frozen срез; фильтр ниже относится к таблице',scientific_model_C:false}:c);
+ $('reason').hidden=!!current;$('plot').hidden=!current;if(!current){text($('reason'),c?c.reason+' · '+c.specification.interpretation:'Нет доступного источника');return}
+ if(!current.data.length){$('plot').hidden=true;if(!current.table.length){$('reason').hidden=false;text($('reason'),'Нет численных данных для этого представления; это не нулевое наблюдение.')}return}Plotly.newPlot('plot',current.data,current.layout,current.config).then(g=>g.on('plotly_click',e=>{const point=e.points[0];if(point.customdata)select(point.customdata)}));}
+function download(name,data,type){const u=URL.createObjectURL(new Blob([data],{type}));const a=document.createElement('a');a.href=u;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(u),1000)}
+function quote(v){if(typeof v==='string'&&/^[\s]*[=+@\-]/.test(v))v="'"+v;return '"'+String(v==null?'':typeof v==='object'?JSON.stringify(v):v).replaceAll('"','""')+'"'}
+function selection(){return {schema:'czi-route.report-selection/1',snapshot_id:SNAP.id,source_fingerprint:SNAP.source_fingerprint,view:$('view').value,filter:$('query').value,row_keys:cohort.map(rowkey),filtered_rows:cohort.length,full_table_rows:current?current.table.length:0,primary_expected:SNAP.primary.expected,biological_n:1,scientific_model_C:false}}
+ $('csv').onclick=()=>{if(!current)return;const keys=[...new Set(cohort.flatMap(r=>Object.keys(r)))];download('selection.csv','\uFEFF'+[keys.map(quote).join(','),...cohort.map(r=>keys.map(k=>quote(r[k])).join(','))].join('\r\n'),'text/csv;charset=utf-8');};$('selection').onclick=()=>download('selection.json',JSON.stringify(selection(),null,2),'application/json');
+ $('view').onchange=()=>{page=1;render()};$('query').oninput=()=>{page=1;render()};$('prev').onclick=()=>{page=Math.max(1,page-1);render()};$('next').onclick=()=>{if(page*25<cohort.length)page++;render()};render();window.reportReady=true;
+</script></html>'''.replace('\n+','\n')

 # Retain the exact V1 template for immutable snapshots already published.
 return result.replace('\n+','\n') if data.get('renderer',{}).get('profile') in ('LOCAL_PLOTLY_QT_V2','LOCAL_PLOTLY_QT_V3','LOCAL_PLOTLY_QT_V4') else result
