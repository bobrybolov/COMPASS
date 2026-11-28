"""Frozen renderer6 HTML revision2; preserve existing committed archives."""
import html,json
from .analysis_contracts import *
from .report_render import safe_json

def render(p):
    from .analysis_report_render import primary_rows
    esc=lambda value:html.escape(str(value))
    charts=p['charts']+p.get('extra_charts',[]);ready=p['report_readiness']
    body=['<h1>COMPASS · Анализ проекта</h1>',
          '<p>'+esc(p['project_id'])+' · n=1 · геометрия '+str(p['coverage']['measured'])+'/'+str(p['coverage']['expected'])+' · '+str(p['coverage']['selected_known_objects'])+' объектных записей</p>',
          '<p class="notice">Содержательная готовность: '+esc(ready['content_state'])+'. RAW '+str(ready['native']['bound'])+'/'+str(ready['native']['expected'])+'; аналитические графики '+str(ready['charts']['numeric'])+'/'+str(ready['charts']['expected'])+'. Обнаружения в полях; объём масок не является объёмом ткани.</p>',
          '<nav>'+''.join('<a href="#chapter'+str(i)+'">'+str(i)+' · '+esc(t)+'</a>' for i,t in enumerate(p['chapters'],1))+'</nav>',
          '<p><a href="pages/objects-0.html">Все объекты и точные числа</a> · <a href="tables/project-metrics.csv">Численные сводки CSV</a></p>']
    def value(m):
        return '—' if not m or m.get('value') is None else format(m['value'],'.7g')+' '+esc(m['unit'])
    for index,title in enumerate(p['chapters'],1):
        body.append('<section id="chapter'+str(index)+'"><h2>'+str(index)+' · '+esc(title)+'</h2>')
        status=ready['chapters'][index-1]
        body.append('<p>'+('Сводка и численные таблицы' if not status['expected_charts'] else esc(status['state'])+' · численные представления '+str(status['numeric_charts'])+'/'+str(status['expected_charts']))+'. '+esc(status['action'])+'</p>')
        if index==1:
            body.append('<table><tr><th>Канал / область</th><th>Расчёт</th><th>N якорей</th><th>V support</th><th>ρ</th><th>Occupancy</th></tr>')
            for row in primary_rows(p['summary']):body.append('<tr><td>'+esc(row['target']+' · '+row['domain_id'])+'</td><td>'+str(row['received'])+'/'+str(row['expected'])+'</td>'+''.join('<td>'+value(row[k])+'</td>' for k in ('N','volume','rho','phi'))+'</tr>')
            body.append('</table><p>N якорей, N пересечений core и N guard имеют разные определения. Перекрытие полей не установлено; уникальное число клеток образца не определено.</p>')
        if index==3:
            body.append('<h3>Фактическая доза обучения</h3><table><tr><th>Канал / режим</th><th>TRAIN</th><th>Эпохи / updates</th><th>Остановка</th></tr>')
            for m in p['training_digest']['models']:
                reason=m['selection'].get('stop_reason','Не сохранено');reason={'DETERIORATION':'Ухудшение TRAIN-validation','PLATEAU':'Плато TRAIN-validation','MAX_EPOCHS':'Предел эпох','BUDGET':'Предел бюджета'}.get(reason,reason)
                body.append('<tr><td>'+esc(m['target']+' / '+{'ADAPTIVE':'адаптивное XY','FINETUNE_XY_ADAPTIVE':'адаптивное XY','FIXED_100':'100 эпох XY'}.get(m['mode'],m['mode']))+'</td><td>'+esc(', '.join(m['sources']))+'</td><td>'+str(m['epochs'])+' / '+str(m['updates'])+'</td><td>'+esc(reason)+'</td></tr>')
            body.append('</table><p>TRAIN-контроллер: '+str(len(p['training_digest']['events']))+' сохранённых событий. Loss и LR показываются только при наличии фактических записей.</p>')
            body.append('<p>'+esc(p['CHECK_scope']['definition'])+'. Только закреплённая независимая CHECK-оценка; подбор по ней не выполняется.</p><table><tr><th>Канал / модель / метод</th><th>CHECK</th><th>AP50 micro</th><th>AP75 micro</th></tr>')
            for row in p['upstream']['CHECK_summaries']:
                body.append('<tr><td>'+esc(row['target']+' / '+{'FINETUNE_XY_ADAPTIVE':'адаптивное XY','FINETUNE_XY_FIXED_100':'100 эпох XY'}.get(row['mode'],row['mode'])+' / '+row['method'])+'</td><td>'+str(row.get('numeric_sources','—'))+'/'+str(row['expected_sources'])+'</td>'+''.join('<td>'+('—' if row['metrics'][key].get('value') is None else format(row['metrics'][key]['value'],'.5g'))+'</td>' for key in ('AP50','AP75'))+'</tr>')
            body.append('</table>')
        if index==2:
            retention=p['upstream'].get('raw_retention',[])
            body.append('<p>RAW и обработанное W имеют разные роли. Интегралы сигнала ниже относятся к оригинальному RAW в том же физическом поле; маски рассчитаны по W. Исторический screening не переименован в оценку текущего W.</p><p>Полный RAW / окно: '+str(sum(r.get('fraction') is not None for r in retention))+'/'+str(len(p['source_plan']['units']))+' поканальных единиц. <a href="pages/retention-0.html">Диапазоны Z и точные интегралы</a></p>')
            for history_ in p.get('historical_screening',[]):body.append('<p>Сохранённый рейтинг: '+str(len(history_['rows']))+' строк. '+esc(history_['method']['qualification'])+'; исходные flags и раздельные DAPI-профили сохранены.</p>')
        if index==6:
            reference=p['source_plan']['profiles'].get('guard')
            if reference:
                body.append('<p>Guard из '+esc(reference['role'])+' · '+esc(reference['name'])+'. Поддержка: '+esc('; '.join(t+': '+str(s['objects'])+' объектов / '+str(s['scenes'])+' сцен; '+(', '.join(s['flags']) or 'без флага низкой поддержки') for t,s in reference['support'].items()))+'. Это техническая опора, научная квалификация не установлена.</p>')
            body.append('<table><tr><th>Канал</th><th>Пересекают core</th><th>Полные наблюдаемые</th><th>Цензурированы</th><th>Guard да</th><th>Guard нет</th><th>Guard неизвестен</th></tr>')
            for channel in p['population_summary']['channels']:
                c=channel['counts'];body.append('<tr><td>'+esc(channel['target'])+'</td>'+''.join('<td>'+str(c.get(k,0))+'</td>' for k in ('intersects_core','complete_observed','censored','guard_eligible','guard_excluded','guard_unknown'))+'</tr>')
            body.append('</table><p>Неизвестный допуск не является исключением. Описательная морфология полных наблюдаемых объектов отделена от guard-популяции.</p>')
        if index==9:
            body.append('<p>Численное покрытие всех объектных строк: '+esc('; '.join(c['target']+': RAW '+str(c['counts'].get('raw_numeric',0))+', фон '+str(c['counts'].get('background_numeric',0))+', net '+str(c['counts'].get('net_numeric',0))+' / '+str(c['counts'].get('intersects_core',0)) for c in p['population_summary']['channels']))+'. Отрицательный net сохраняется.</p>')
        if index==10:
            for model in p.get('cluster_results',[]):
                channel=next(c for c in p['population_summary']['channels'] if c['target']==model['target']);reason=model.get('reason')
                if channel['counts'].get('guard_unknown') and not channel['counts'].get('guard_eligible'):reason='Сначала подключите проверенный TRAIN guard-reference; допуск объектов пока неизвестен.'
                body.append('<p>'+esc(model['target']+' / '+model['mode']+' · '+model['state']+' · '+str(reason or ''))+'</p>')
        if index==12:body.append('<p>Оценка 40 мкм доступна только с собственным основанием областей, толщины и представительности. Измеренные поля сохраняются отдельно от экстраполяции.</p>')
        if index==14:
            body.append('<details><summary>Происхождение и полнота</summary><pre>'+esc(json.dumps(dict(plan=p['plan_id'],cohort=p['cohort']['id'],readiness=ready),ensure_ascii=False,indent=2,sort_keys=True))+'</pre></details>')
            body.append('<table><tr><th>Каталог</th><th>Применимость / готовность</th><th>Основание</th></tr>'+''.join('<tr><td>'+esc(c['id']+' '+c['title'])+'</td><td>'+esc(c['state'])+'</td><td>'+esc(c['reason'] or 'Полный roster в таблице сцен')+'</td></tr>' for c in p['canonical_G_catalogue']['bindings'])+'</table>')
        for c in charts:
            if c['specification']['chapter']!=index:continue
            body.append('<article><h3>'+esc(c['id']+' · '+c['specification']['title_ru'])+'</h3><p>'+esc(c['state']+' · '+str(c['reason'] or 'Статистика по полной выборке; отображение ограничено'))+'</p>')
            if c['traces']:
                body.append('<label>Представление <select id="select-'+c['id']+'" onchange="compassLoad(\''+c['id']+'\',Number(this.value))">'+''.join('<option value="'+str(i)+'">'+esc(g['label'])+'</option>' for i,g in enumerate(c['selectors']))+'</select></label><div class="plot" id="'+c['id']+'"></div><p id="error-'+c['id']+'" role="alert"></p>')
            body.append('<p><a href="pages/chart-'+c['id']+'-0.html">Полные строки источника</a> · numeric source rows '+str(c['table_ref']['rows'])+' · display points '+str(c['display_rows'])+'</p></article>')
        body.append('</section>')
    metadata=[{k:c[k] for k in ('id','selectors','specification','layout','series_assets','source_pages') if k in c} for c in charts if c['traces']]
    script=r'''const charts=METADATA, chartMap=Object.fromEntries(charts.map(c=>[c.id,c]));
window.compassPlotsReady=false;window.compassPlotErrors={};const pending=new Map(),loaded=new Set(),active=new Map(),saved=new Map(),chains=new Map();
function compassReady(){window.compassPlotsReady=Array.from(pending.values()).every(x=>!x)&&Object.keys(window.compassPlotErrors).length===0;}
function compassPurge(id){const node=document.getElementById(id);if(node?._fullLayout){saved.set(id,{group:Number(node.dataset.group),layout:JSON.parse(JSON.stringify(node.layout)),visible:node.data.map(t=>t.visible)});Plotly.purge(node);}active.delete(id);loaded.delete(id);}
async function compassReserve(id,n){while([...active.values()].reduce((a,b)=>a+b,0)-(active.get(id)||0)+n>24){const old=[...active.keys()].find(k=>k!==id&&!pending.get(k));if(old)compassPurge(old);else await new Promise(resolve=>setTimeout(resolve,20));}active.delete(id);active.set(id,n);}
window.compassChartLoaded=function(d){const c=chartMap[d.id];if(!c||pending.get(d.id)!==d.group+1)return;
 const chain=(chains.get(d.id)||Promise.resolve()).catch(()=>{}).then(async()=>{if(pending.get(d.id)!==d.group+1)return;await compassReserve(d.id,d.traces.length);if(pending.get(d.id)!==d.group+1)return;
 const g=c.selectors[d.group],old=saved.get(d.id),layout={margin:{t:30,b:80,l:90,r:30},xaxis:{title:{text:g.xaxis_title},automargin:true},yaxis:{title:{text:g.yaxis_title},automargin:true},...(c.layout||{})};
 if(old&&old.group===d.group){Object.assign(layout,old.layout);d.traces.forEach((t,i)=>{if(old.visible[i]!==undefined)t.visible=old.visible[i]});}
 await Plotly.react(d.id,d.traces,layout,{responsive:true,displaylogo:false});const node=document.getElementById(d.id);node.dataset.group=d.group;node.removeAllListeners('plotly_click');node.on('plotly_click',event=>{const point=event.points[0],selection={chart:d.id,trace:d.indices[point.curveNumber],point:point.pointNumber,customdata:point.customdata};if(window.compassHost===true)location.href='compass-analysis://selection/'+encodeURIComponent(JSON.stringify(selection));else{const cd=point.customdata||{},row=Number.isInteger(cd.row)?cd.row:(cd.rows||[])[0];location.href='pages/chart-'+d.id+'-'+(Number.isInteger(row)?Math.floor(row/100):0)+'.html'+(Number.isInteger(row)?'#row-'+row:'');}});pending.set(d.id,0);loaded.add(d.id);delete window.compassPlotErrors[d.id];compassReady();});chains.set(d.id,chain);chain.catch(error=>compassError(d.id,error));};
function compassError(id,error){pending.set(id,0);window.compassPlotErrors[id]=String(error);document.getElementById('error-'+id).textContent='Ошибка графика: '+String(error);compassReady();}
function compassLoad(id,index){const c=chartMap[id];if(saved.get(id)?.group!==index)saved.delete(id);pending.set(id,index+1);window.compassPlotsReady=false;const script=document.createElement('script');script.src=c.series_assets[index].file;script.onload=()=>script.remove();script.onerror=()=>compassError(id,'Не удалось прочитать закреплённую группу');document.body.appendChild(script);}
window.compassLoad=compassLoad;window.compassEnsure=id=>{if(!loaded.has(id)&&!pending.get(id))compassLoad(id,Number(document.getElementById('select-'+id).value));return new Promise((resolve,reject)=>{const deadline=Date.now()+240000;function poll(){if(window.compassPlotErrors[id])reject(new Error(window.compassPlotErrors[id]));else if(loaded.has(id)&&!pending.get(id))resolve(document.getElementById(id));else if(Date.now()>deadline)reject(new Error('CHART_TIME_LIMIT'));else setTimeout(poll,25);}poll();});};
window.compassPreparePDF=async()=>{const generation=(window.compassPrintGeneration||0)+1;window.compassPrintGeneration=generation;window.compassPrinting=true;window.compassPrintProgress={completed:0,total:charts.length};window.compassPrintReady=false;window.compassPrintError=null;const plots=[];try{for(const c of charts){if(window.compassPrintGeneration!==generation)return;const node=await window.compassEnsure(c.id);if(window.compassPrintGeneration!==generation)return;const snapshot={id:c.id,height:node._fullLayout.height,visible:node.data.map(t=>t.visible!==false&&t.visible!=='legendonly'),xaxis:node.layout.xaxis,yaxis:node.layout.yaxis,axes:Object.fromEntries(Object.entries(node.layout).filter(([k])=>/^[xy]axis[0-9]*$/.test(k))),grid:node.layout.grid};plots.push(snapshot);const data=await Plotly.toImage(node,{format:'svg',width:1200,height:470});if(window.compassPrintGeneration!==generation)return;const image=document.createElement('img');image.src=data;image.className='compass-print-chart';image.style.cssText='display:none;width:100%;height:auto';node.after(image);compassPurge(c.id);window.compassPrintProgress.completed++;}const style=document.createElement('style');style.id='compass-print-charts';style.textContent='@media print{.plot{display:none!important}.compass-print-chart{display:block!important}}';document.head.appendChild(style);window.compassPrintSelection={title:document.title,chapters:document.querySelectorAll('section').length,plots,display_profile:'LAZY_GLOBAL_SERIES_24_PDF_SERIAL_SVG_1'};window.compassPrintReady=true;}catch(error){window.compassPrintError=String(error);}};
window.compassFinishPDF=()=>{window.compassPrintGeneration=(window.compassPrintGeneration||0)+1;window.compassPrinting=false;document.querySelectorAll('.compass-print-chart').forEach(n=>n.remove());document.getElementById('compass-print-charts')?.remove();window.compassPrintReady=false;window.compassPrintSelection=null;charts.forEach(c=>{const n=document.getElementById(c.id),r=n.getBoundingClientRect();if(r.top<innerHeight+200&&r.bottom>-200)window.compassEnsure(c.id).catch(()=>{});});};
const observer=new IntersectionObserver(items=>items.forEach(item=>{if(window.compassPrinting)return;if(item.isIntersecting&&!loaded.has(item.target.id)&&!pending.get(item.target.id))window.compassEnsure(item.target.id).catch(()=>{});else if(!item.isIntersecting&&loaded.has(item.target.id)&&!pending.get(item.target.id)){const id=item.target.id,group=Number(document.getElementById('select-'+id).value);compassPurge(id);if(saved.has(id))saved.get(id).group=group;}}),{rootMargin:'200px'});charts.forEach(c=>observer.observe(document.getElementById(c.id)));compassReady();'''.replace('METADATA',safe_json(metadata))
    css='body{font:15px sans-serif;margin:24px;color:#17233b;max-width:1500px}nav{display:flex;gap:10px;flex-wrap:wrap}.notice{background:#fff3cc;padding:14px}section{border-top:1px solid #ccd5e0;margin-top:25px}table{border-collapse:collapse;width:100%;font-size:13px}td,th{border:1px solid #ccd5e0;padding:7px;text-align:left}.plot{height:470px}select{max-width:95%;padding:7px}pre{white-space:pre-wrap;overflow-wrap:anywhere}article{margin:20px 0}@media print{nav,select,details{display:none}.plot{break-inside:avoid}section{break-before:page}section:first-of-type{break-before:auto}}'
    return '<!doctype html><html lang="ru"><meta charset="utf-8"><title>COMPASS · Анализ</title><style>'+css+'</style><script src="assets/plotly.js"></script><body>'+''.join(body)+'<script>'+script+'</script></body></html>'
