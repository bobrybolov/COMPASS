"""Renderer3: bounded primary summary and verified point-to-source selections."""
import html,json
from .report_render import safe_json


def primary_rows_v3(summary):
    rows=[]
    for c in summary['channels']:
        ms={m['metric_id']:m for m in c['metrics']}
        def choose(prefix):
            return next((ms[prefix+':'+d] for d in ('T_COMMON','COMMON_ROI','GUARD','ROI') if prefix+':'+d in ms and ms[prefix+':'+d]['value'] is not None),ms.get(prefix+':GUARD') or ms.get(prefix+':ROI'))
        rows.append(dict(target=c['target'],analysis_group=c['analysis_group'],N=choose('N'),rho=choose('rho'),phi=choose('phi'),volume=choose('V'),median_volume=ms.get('guarded:median_full_volume'),q=ms.get('guarded:median_q_net'),J_over_V=choose('mask_J_over_domain'),received=c['measured_units'],expected=c['expected_units']))
    return rows


def primary_rows(summary):
    """N, counting V, rho and occupancy always refer to one named domain."""
    rows=[]
    for c in summary['channels']:
        ms={m['metric_id']:m for m in c['metrics']};domains=('T_COMMON','COMMON_ROI','GUARD','ROI')
        def available(d):return ms.get('N:'+d,{}).get('value') is not None and ms.get('rho:'+d,{}).get('value') is not None and (ms.get('V:'+d,{}).get('value') or 0)>0
        domain='ROI' if not c['expected_units'] else next((d for d in domains if available(d)),next((d for d in domains if 'N:'+d in ms and ms['N:'+d]['value'] is not None),'ROI'))
        rows.append(dict(target=c['target'],analysis_group=c['analysis_group'],domain_id=domain,N=ms.get('N:'+domain),rho=ms.get('rho:'+domain),phi=ms.get('phi:'+domain),volume=ms.get('V:'+domain),median_volume=ms.get('guarded:median_full_volume'),q=ms.get('guarded:median_q_net'),J_over_V=ms.get('mask_J_over_domain:'+domain),received=c['measured_units'],expected=c['expected_units']))
    return rows


def render(p):
    esc=lambda x:html.escape(str(x));chart_list=p['charts']+p.get('extra_charts',[])
    def val(m):
        if m is None:return '— · нет входа'
        if m['value'] is None:return '— · '+esc(m['reason'])
        return esc(format(m['value'],'.7g'))+' <small>'+esc(m['unit'])+' · '+esc(m['domain_id'])+' · '+str(m['numeric'])+'/'+str(m['expected'])+'</small>'
    def details(title,value):return '<details><summary>'+esc(title)+'</summary><pre>'+esc(json.dumps(value,ensure_ascii=False,indent=2,sort_keys=True))+'</pre></details>'
    body='<h1>COMPASS · Анализ проекта</h1><p>'+esc(p['project_id'])+' · biological n=1 · '+('рассчитано ' if p.get('renderer')=='ANALYSIS_OFFLINE_PLOTLY_5' else 'получено ')+str(p['coverage']['measured'])+'/'+str(p['coverage']['expected'])+' · '+str(p['coverage'].get('selected_known_objects',p['coverage']['known_objects']))+' объектов в выбранных сценах.</p><p>Обнаружения в полях (FIELD_INSTANCE). Объём масок не является объёмом ткани. Научная квалификация не установлена. TRAIN-подбор и независимые CHECK имеют отдельные роли.</p><nav>'+''.join('<a href="#chapter'+str(i)+'">'+str(i)+' · '+esc(title)+'</a>' for i,title in enumerate(p['chapters'],1))+'</nav>'
    for chapter,title in enumerate(p['chapters'],1):
        body+='<section id="chapter'+str(chapter)+'"><h2>'+str(chapter)+' · '+esc(title)+'</h2>'
        if chapter==1:
            body+='<table><thead><tr><th>Канал / вариант</th>'+('<th>Расчёт</th><th>N в области</th>' if p.get('renderer')=='ANALYSIS_OFFLINE_PLOTLY_5' else '<th>Маски</th><th>N</th>')+'<th>Counting V</th><th>ρ</th><th>Occupancy</th><th>Медиана V</th><th>Медиана q net</th><th>Raw masks J/V</th></tr></thead><tbody>'
            for r in (primary_rows_v3(p['summary']) if p.get('renderer')=='ANALYSIS_OFFLINE_PLOTLY_3' else primary_rows(p['summary'])):body+='<tr><td>'+esc(r['target']+' · '+r['analysis_group'][:8])+'</td><td>'+str(r['received'])+'/'+str(r['expected'])+'</td>'+''.join('<td>'+val(r[k])+'</td>' for k in ('N','volume','rho','phi','median_volume','q','J_over_V'))+'</tr>'
            body+='</tbody></table>'
            if p.get('renderer')=='ANALYSIS_OFFLINE_PLOTLY_5':body+='<p>N в области — объекты с якорем внутри указанной физической области подсчёта. Число всех масок, пересекающих core (N_intersect), хранится отдельно в таблице сцен. Поля могут перекрываться; эти обнаружения не являются числом уникальных клеток образца.</p>'
            body+=details('Модели, маршрут и фактические профили',p['route_models'])+details('Готовность стадий и ограничения',p['release_readiness'])
        if chapter==2:body+=details('P18 paired support, retained depth и native signal',dict(windows=p['upstream']['window_contrasts'],signal=p['upstream']['raw_retention']))
        if chapter==3:body+='<p>CHECK оценивает закреплённый результат. Параметры и длительность обучения по CHECK не выбираются. Loss/LR показаны только при наличии сохранённых численных событий.</p>'+details('TRAIN dose, folds, checkpoint SHA и причины остановки',p['upstream']['training'])+details('CHECK 3D GT, macro/micro и GT-empty FP',dict(rows=p['upstream']['CHECK'],summaries=p['upstream']['CHECK_summaries']))+'<div class="plot" id="check-AP"></div>'
        if chapter==5:body+=details('Решения сцен и изменённые знаменатели',p['summary']['selection_accounting'])+details('Версия включения сцен',p['cohort'])
        if chapter==7:body+=details('Полная поканальная сводка: complements, raw/net, scales, ratio terms',p['summary'])
        if chapter==11:body+=details('Геометрия полей, пересечения и зарегистрированный partition',p.get('field_geometry'))+details('Сводки по анатомии/стороне/уровню',p['summary'].get('anatomical_groups',[]))
        if chapter==12:body+='<p>40 мкм — заданная номинальная толщина. Оценки отделены от измеренного объёма. Перенос guard density имеет собственный physical-support binding; усадка не применяется без отдельного поддержанного отображения.</p>'
        for c in chart_list:
            if c['specification']['chapter']!=chapter:continue
            body+='<article><h3>'+esc(c['id']+' · '+c['specification']['title_ru'])+'</h3><p>'+esc(c['state']+' · '+(c['reason'] or 'Нажмите точку или ячейку для исходных строк'))+'</p><div class="plot" id="'+c['id']+'"></div><p class="print-only">Полные численные строки и источники находятся в таблицах ZIP.</p>'+details('Источник, scope и показанные строки',dict(spec=c['specification'],display_rows=c['display_rows'],table_rows=len(c['table']),preview=c['table'][:5],object_display=p['object_display_coverage']))+'</article>'
        if chapter==10:
            for model in p.get('cluster_results',[]):
                for group in model.get('profiles',[]):
                    body+='<p>'+esc(model['target']+' '+model['mode']+' · '+str(group['component']))
                    for key,label in [('typical_object','типичный'),('boundary_object','пограничный')]:
                        if group.get(key):body+=' · <a href="compass-analysis://object/'+esc(group[key])+'">'+label+' объект</a>'
                    body+='</p>'
        if chapter==14:body+=details('Source plan, hashes, scientific pins и limits',dict(plan_id=p['plan_id'],cohort_id=p['cohort']['id'],sources=p['source_plan']['sources'],limits=p['profile'],tables=p.get('numerical_tables',{})))+'<p>G01–G70 сохранены с исходными definitions и адресной готовностью. XY-маршрут не заполняет неподтверждённые primary C slots.</p>'
        body+='</section>'
    data=[{k:c[k] for k in ('id','traces','selectors','specification','layout') if k in c} for c in chart_list]
    script='''const charts=CHARTS;window.compassPlotsReady=false;const promises=[];
for(const c of charts){if(!c.traces.length)continue;const groups=c.selectors||[],first=groups[0];const traces=c.traces.map((t,i)=>({...t,visible:!first||first.trace_indices.includes(i)}));const layout={margin:{t:95,b:100,l:90,r:35},xaxis:{title:{text:first?first.xaxis_title:c.specification.axes.x},automargin:true},yaxis:{title:{text:first?first.yaxis_title:c.specification.axes.y},automargin:true},hovermode:'closest',...(c.layout||{})};if(c.id==='WINDOW_H'){layout.xaxis.range=[0,100];layout.yaxis.range=[0,100]}
if(groups.length>1)layout.updatemenus=[{buttons:groups.map(g=>({label:g.label,method:'update',args:[{visible:c.traces.map((t,i)=>g.trace_indices.includes(i))},{'xaxis.title.text':g.xaxis_title,'yaxis.title.text':g.yaxis_title}]})),x:0,y:1.24}];
promises.push(Plotly.newPlot(c.id,traces,layout,{responsive:true,displaylogo:false}).then(()=>{document.getElementById(c.id).on('plotly_click',e=>{const p=e.points[0],selection={chart:c.id,trace:p.curveNumber,point:p.pointNumber,customdata:p.customdata};location.href='compass-analysis://selection/'+encodeURIComponent(JSON.stringify(selection))})}));}
const checks=CHECKS;const ap=checks.filter(r=>r.metrics&&r.metrics.metrics&&r.metrics.metrics.AP50&&r.metrics.metrics.AP50.value!==null);if(ap.length)promises.push(Plotly.newPlot('check-AP',['AP50','AP75'].map(k=>({type:'scatter',mode:'markers',name:k,x:ap.map(r=>r.scene_id+' '+r.target+' '+r.mode+' '+r.method),y:ap.map(r=>r.metrics.metrics[k].value)})),{xaxis:{title:{text:'CHECK / канал / веса / сборка'}},yaxis:{title:{text:'3D AP'},range:[0,1]}},{responsive:true}));Promise.all(promises).then(()=>{window.compassPlotsReady=true});'''.replace('CHARTS',safe_json(data)).replace('CHECKS',safe_json(p['upstream']['CHECK']))
    css='body{font:15px sans-serif;margin:24px;color:#17233b;max-width:1600px}nav{display:flex;gap:10px;flex-wrap:wrap}section{border-top:1px solid #ccd5e0;margin-top:30px}table{border-collapse:collapse;width:100%;font-size:12px}td,th{border:1px solid #ccd5e0;padding:7px;text-align:left}small{display:block;color:#465575}pre{white-space:pre-wrap;overflow-wrap:anywhere}.plot:empty{display:none}.plot{height:480px}article{margin-top:28px}details{max-height:420px;overflow:auto;margin:12px 0}.print-only{display:none}@media print{body{font-size:11px;margin:0}nav,details,.modebar{display:none!important}section{break-before:page}section:first-of-type{break-before:auto}h2,h3{break-after:avoid}table{font-size:9px}tr{break-inside:avoid}td,th{overflow-wrap:anywhere}.plot{height:480px;break-inside:avoid}.print-only{display:block;font-size:10px}}'
    return '<!doctype html><html lang="ru"><meta charset="utf-8"><title>COMPASS · Анализ</title><style>'+css+'</style><script src="assets/plotly.js"></script><body>'+body+'<script>'+script+'</script></body></html>'
