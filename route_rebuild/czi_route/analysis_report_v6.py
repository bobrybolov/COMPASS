"""Renderer6: complete-population numbers, lazy selected series and portable rows.

Only new reports use this module. Committed renderer1–5 payloads/HTML stay intact.
"""
import copy
import html
import json
import math
from pathlib import Path
from .analysis_contracts import *
from .analysis_report_statistics import population,readiness
from .report_render import safe_json

RENDERER='ANALYSIS_OFFLINE_PLOTLY_6'
MAX_SERIES=24


def _page(folder, name, rows, *, per_page=100):
    """Static file:// numerical pages: no server, fetch or custom URI required."""
    rows=list(rows);pages=max(1,math.ceil(len(rows)/per_page));entries=[]
    for page in range(pages):
        first=page*per_page;last=min(len(rows),first+per_page)
        nav=' · '.join('<a href="'+name+'-'+str(i)+'.html">'+str(i+1)+'</a>' for i in range(pages))
        body=['<!doctype html><meta charset="utf-8"><title>COMPASS · точные строки</title>',
              '<style>body{font:15px sans-serif;max-width:1200px;margin:24px}pre{white-space:pre-wrap;overflow-wrap:anywhere}article{border-top:1px solid #bbb;padding:10px}</style>',
              '<a href="../report.html">К отчёту</a><h1>'+html.escape(name)+'</h1>',
              '<p>'+str(first+1 if rows else 0)+'–'+str(last)+' / '+str(len(rows))+' строк · страница '+str(page+1)+'</p><nav>'+nav+'</nav>']
        for index,row in enumerate(rows[first:last],first):
            title=' · '.join(str(row[k]) for k in ('scene_id','target','id','metric_id','state') if k in row)
            body.append('<article id="row-'+str(index)+'"><h2>'+html.escape(title or str(index+1))+'</h2><pre>'+html.escape(json.dumps(row,ensure_ascii=False,indent=2,sort_keys=True))+'</pre></article>')
            if row.get('full_record'):
                body.append('<p><a href="../tables/'+html.escape(row['full_record']['file'],quote=True)+'">Полная неизменённая запись JSONL</a> · строка '+str(row['full_record']['line_1based'])+'</p>')
        path=folder/'pages'/(name+'-'+str(page)+'.html');path.parent.mkdir(parents=True,exist_ok=True)
        atomic_bytes(path,'\n'.join(body).encode());entries.append(str(path.relative_to(folder)))
    return dict(files=entries,rows=len(rows),page_rows=per_page)


def _object_pages(folder,manifest):
    def rows():
        for shard in manifest['shards']:
            for index,row in enumerate(iter_rows(folder/'tables',dict(shards=[shard],rows=shard['rows']))):
                f=row.get('fluorescence') or {};raw=f.get('context') or {};net=(f.get('net') or {}).get('context') or {}
                yield dict(id=row['id'],object_key=row['object_key'],source_unit_key=row['source_unit_key'],scene_id=row['scene_id'],target=row['target'],
                    observed_complete=row['observed_complete'],anchor_in_core=row['anchor_in_core'],
                    context=row['context'],core=row['core'],surface=row['surface'],
                    guard={k:row['guard'].get(k) for k in ('eligible','category','reason','flags')},
                    raw={k:raw[k] for k in ('mean','median','J_raw','V_um3','digital_endpoint_fraction') if k in raw},
                    net={k:net[k] for k in ('q_net','J_net','V_um3') if k in net},background=f.get('background'),QC=row.get('QC'),
                    full_record=dict(file=shard['file'],line_1based=index+1))
    return _page(folder,'objects',rows())


def _full_morphology(payload, stats):
    chart=next(c for c in payload['extra_charts'] if c['id']=='MORPH_SIGNAL')
    source=[];traces=[];selectors=[]
    labels={'observed_complete_volume_um3':('Все полные наблюдаемые','мкм³'),
            'guarded_volume_um3':('Допущенные guard','мкм³'),
            'axis_ratio_L1_L2':('Отношение главных осей','1'),
            'sphericity':('Сферичность','1'),'raw_mean_ADU':('Raw mean','ADU'),
            'net_mean_ADU':('Net mean','ADU')}
    for channel in stats['channels']:
        distributions=[(name,d,None) for name,d in channel['distributions'].items() if name not in ('raw_mean_ADU','net_mean_ADU')]
        distributions.extend((name,d,family) for family,parts in channel.get('signal_distributions',{}).items() for name,d in parts.items())
        for name,d,family in distributions:
            label,unit=labels[name];start=len(traces);offset=len(source)
            source.extend(dict(target=channel['target'],analysis_group=channel['analysis_group'],acquisition_family=family,feature=name,value=v,full_rank=round(y*d['numeric']),object_key=stats['display_object_keys'][str(row)],
                               source_object_row=row,full_numeric=d['numeric']) for v,y,row in zip(d['x'],d['y'],d['source_rows']))
            traces.append(dict(type='scatter',mode='lines+markers',name=channel['target']+' · '+label,
                               x=d['x'],y=d['y'],line=dict(shape='hv'),customdata=[dict(row=offset+i,source_object_row=row) for i,row in enumerate(d['source_rows'])]))
            selectors.append(dict(label=channel['target']+' · '+label+' · '+(family+' · ' if family else '')+channel['analysis_group'].split('|')[-1]+' · N='+str(d['numeric']),trace_indices=[start],xaxis_title=label+' ['+unit+']',yaxis_title='ECDF · полная выборка'))
    chart.update(table=source,traces=traces,selectors=selectors,state='OBSERVED' if traces else 'MISSING',
                 reason=None if traces else 'NO_COMPLETE_OBSERVED_OBJECTS',expected_rows=sum(c['counts'].get('complete_anchor_in_core',0) for c in stats['channels']),
                 display_rows=sum(len(t['x']) for t in traces),source_hash=identity(source),
                 numeric_scope='FULL_POPULATION_STATISTICS_EXACT_ECDF_RANKS; DISPLAY_ONLY_DECIMATION')


def _canonical(payload):
    """Never declare a canonical primary-C endpoint measured by a different route."""
    definitions=payload['canonical_G_catalogue']['definitions'];xy=all(u.get('route')=='SLICE_2D_STITCH_ANISOTROPIC' for u in payload['source_plan']['units'])
    result=[]
    for definition in definitions:
        id_=definition['chart_id'];number=int(id_[1:]);state='NOT_RUN';reason='REQUIRED_FROZEN_SOURCE_STAGE_NOT_CONNECTED'
        source=None;alternate=None
        if number in (1,2,56):state='OBSERVED';reason=None;source='EXPECTED_UNIT_ROSTER'
        elif number in (3,4,5,12):
            native=sum(bool(u.get('native')) for u in payload['source_plan']['units']);state='OBSERVED' if native==len(payload['source_plan']['units']) else 'PARTIAL' if native else 'NOT_RUN'
            reason=None if state=='OBSERVED' else 'VERIFIED_PREPARATION_AND_NATIVE_METADATA_REQUIRED';source='NATIVE_PREPARATION_BINDINGS'
        elif number in (6,7,58,59,60):
            n=sum(len(h['rows']) for h in payload.get('historical_screening',[]));state='HISTORICAL_CONDITIONAL' if n else 'NOT_RUN';reason='ORIGINAL_SCREENING_QUALIFICATION_AND_PROFILE_LIMITS_RETAINED' if n else reason;source='HISTORICAL_Q' if n else None
        elif xy and (13<=number<=55 or number==57 or 61<=number<=70):
            state='NOT_APPLICABLE';reason='CANONICAL_PRIMARY_C_ROUTE_DIFFERS_FROM_CURRENT_XY_ROUTE'
            alternate={13:'TRAIN_CURVES',14:'TRAIN_METADATA',15:'CHECK_AP',16:'CHECK_AP',17:'CHECK_RESULTS',18:'CHECK_RESULTS',19:'CHECK_RESULTS',20:'CHECK_RESULTS',21:'ANA06',22:'ANA06',33:'ANA05',34:'ANA05',35:'ANA07',36:'ANA07',37:'ANA07',38:'ANA07',39:'MORPH_SIGNAL',40:'MORPH_SIGNAL',41:'RAW_NET',42:'ANA08',43:'MORPH_SIGNAL',44:'RAW_NET',45:'MORPH_SIGNAL',46:'RAW_NET',47:'MORPH_SIGNAL',48:'ANA15',49:'ANA15',50:'GUARD_SENSITIVITY',51:'RAW_NET',54:'ANA10',55:'RAW_NET',64:'ANA18',67:'OBJECTS',68:'EXPECTED_UNIT_ROSTER'}.get(number)
        result.append(dict(id=id_,title=definition['title_ru'],state=state,reason=reason,
                           required_metrics=definition['metric_ids'],required_panel=definition['panel_id'],
                           scope=definition['arm_scope'],source_table=source,
                           actual_route_source=alternate,actual_route_available_separately=bool(alternate),
                           actual_route_replaces_primary_C=False))
    payload['canonical_G_catalogue']['bindings']=result


def _check_chart(payload):
    rows=payload['upstream']['CHECK'];traces=[];selectors=[]
    for target in TARGETS:
        start=len(traces)
        for mode in sorted({r['mode'] for r in rows if r['target']==target}):
            for metric in ('AP50','AP75'):
                group=[(i,r) for i,r in enumerate(rows) if r['target']==target and r['mode']==mode and (r.get('metrics') or {}).get('metrics',{}).get(metric,{}).get('value') is not None]
                if group:traces.append(dict(type='scatter',mode='markers',name=mode+' '+metric,
                    x=[r['scene_id'] for i,r in group],y=[r['metrics']['metrics'][metric]['value'] for i,r in group],customdata=[dict(row=i) for i,r in group]))
        if len(traces)>start:selectors.append(dict(label=target+' · сохранённые CHECK',trace_indices=list(range(start,len(traces))),xaxis_title='CHECK · одна приобретённая область',yaxis_title='AP@IoU = TP/(TP+FP+FN)'))
    payload['extra_charts'].append(dict(id='CHECK_AP',specification=dict(id='CHECK_AP',chapter=3,title_ru='BASE и выбранная модель на тех же CHECK',axes=dict(x='CHECK',y='AP'),source_table='CHECK_RESULTS'),
        table=rows,traces=traces,selectors=selectors,state='OBSERVED' if traces else 'MISSING',reason=None if traces else 'VERIFIED_CHECK_RESULTS_REQUIRED',expected_rows=len(rows),display_rows=sum(len(t['x']) for t in traces),source_hash=identity(rows),numeric_scope='INDEPENDENT_CHECK_ROSTER',cohort_id=payload['cohort']['id'],domain_scope='MATCHED_GT_AND_PREPARED_INPUT'))


def _cross_full(payload,folder,boundary):
    """Association categories and distributions use full shards, not examples."""
    selected=set(payload['cohort']['included_scenes'])
    for id_,table in [('ANA14','associations'),('ANA13','TH_in_NeuN')]:
        chart=next(c for c in payload['charts'] if c['id']==id_);rows=[];traces=[];selectors=[]
        for record in read(folder/'tables/cross-channel.json'):
            if record['scene_id'] not in selected or table not in record['tables']:continue
            boundary();offset=len(rows);points=list(iter_rows(inside(folder,record['folder']),record['tables'][table]))
            rows.extend(dict(r,scene_id=record['scene_id'],analysis_group=record['analysis_group']) for r in points)
            start=len(traces);label=record['scene_id']
            if id_=='ANA14':
                pairs=[(i,r) for i,r in enumerate(points) if r.get('complete_pair')]
                if pairs:
                    stride=max(1,math.ceil(len(pairs)/2000));shown=pairs[::stride]
                    traces.append(dict(type='scatter',mode='markers',name='Полные пары',x=[r['soma_volume_um3'] for i,r in shown],y=[r['nucleus_volume_um3'] for i,r in shown],customdata=[dict(row=offset+i,object_key=r.get('nucleus_object_key')) for i,r in shown]))
                states=sorted({r['state'] for r in points})
                if states:traces.append(dict(type='bar',name='Полные численные состояния',x=states,y=[sum(r['state']==s for r in points) for s in states],customdata=[dict(rows=[offset+i for i,r in enumerate(points) if r['state']==s]) for s in states]))
            else:
                for scale in ('raw','net'):
                    values=[]
                    for i,row in enumerate(points):
                        f=row.get('TH_fluorescence') or {};part=f.get('context') if scale=='raw' else (f.get('net') or {}).get('context');v=(part or {}).get('mean' if scale=='raw' else 'q_net')
                        if type(v) in (int,float) and math.isfinite(v):values.append((v,offset+i))
                    from .analysis_report_statistics import ecdf
                    d=ecdf(values)
                    if d['numeric']:traces.append(dict(type='scatter',mode='lines+markers',name='TH '+scale+' · N='+str(d['numeric']),x=d['x'],y=d['y'],customdata=[dict(row=i,object_key=rows[i]['neun_object_key']) for i in d['source_rows']],line=dict(shape='hv')))
            if len(traces)>start:selectors.append(dict(label=label,trace_indices=list(range(start,len(traces))),xaxis_title='Soma V, мкм³ / состояние' if id_=='ANA14' else 'TH mean, ADU',yaxis_title='Nucleus V, мкм³ / число' if id_=='ANA14' else 'ECDF полной выборки'))
        chart.update(table=rows,traces=traces,selectors=selectors,state='OBSERVED' if traces else 'MISSING',reason=None if traces else chart['reason'],source_hash=identity(rows),expected_rows=len(rows),display_rows=sum(len(t['x']) for t in traces),numeric_scope='FULL_SOURCE_SHARDS; DISPLAY_ONLY_DECIMATION')


def prepare(payload, staging, *, boundary=lambda:None):
    """Mutate only unpublished successor report; authoritative old units are read."""
    folder=Path(staging);p=payload
    stats=population(iter_rows(folder/'tables',p['object_table']),p['cohort']['included_scenes'],boundary=boundary)
    p['population_summary']=stats;_full_morphology(p,stats);_check_chart(p);_cross_full(p,folder,boundary)
    if not any(c.get('traces') for c in p['charts'] if c['id']=='ANA18'):
        from .analysis_model_pairs import chart as paired_chart
        before=next(c for c in p['charts'] if c['id']=='ANA18')
        p['charts']=[paired_chart(p['upstream']['CHECK'],before['specification']) if c['id']=='ANA18' else c for c in p['charts']]
    for c in p['extra_charts']:
        if c['id']=='TRAIN_CURVES' and not c['traces']:c['reason']='Loss/LR не записаны источником. Фактическая доза и TRAIN-validation приведены отдельно.'
        if c['id'].startswith('WINDOW_') and not c['traces']:c['reason']='Не подключена совместимая оценка текущего W по полному приобретённому Z. Исторический RAW screening показан отдельно; новый нейросетевой расчёт не выполнялся.'
    from .analysis_report_enrichment import full_object_diagnostics,influence,history,training_digest,training_validation
    full_object_diagnostics(p,folder,boundary)
    p['extra_charts'].extend([influence(p,folder,boundary),*history(p)])
    p['training_digest']=training_digest(p['upstream']['training'])
    p['extra_charts'].append(training_validation(p['training_digest']))
    _canonical(p)
    # Per-chart source rows live once in bounded shards; trace addresses stay
    # global and are resolved against those shards, including heatmap indices.
    for chart in p['charts']+p.get('extra_charts',[]):
        boundary();id_=chart['id'];source=chart['table'];chart['source_hash']=identity(source)
        chart['table_ref']=write_rows(folder/'tables','chart-'+id_.lower(),source)
        chart['source_pages']=_page(folder,'chart-'+id_,source);chart['table']=[]
        groups=chart.get('selectors') or ([dict(label='Все доступные',trace_indices=list(range(len(chart['traces']))),xaxis_title=chart['specification']['axes']['x'],yaxis_title=chart['specification']['axes']['y'])] if chart['traces'] else [])
        chart['series_assets']=[]
        for index,group in enumerate(groups):
            require(len(group['trace_indices'])<=MAX_SERIES,'ANALYSIS_DISPLAY_BUDGET','Выбранная группа превышает бюджет серий.')
            traces=[chart['traces'][i] for i in group['trace_indices']]
            relative='charts/'+id_+'/series-'+str(index)+'.js';path=inside(folder,relative);path.parent.mkdir(parents=True,exist_ok=True)
            data=dict(id=id_,group=index,indices=group['trace_indices'],traces=traces)
            atomic_bytes(path,('window.compassChartLoaded('+safe_json(data)+');').encode())
            chart['series_assets'].append(dict(file=relative,sha256=file_hash(path),bytes=path.stat().st_size))
        chart['selectors']=groups
    p['object_pages']=_object_pages(folder,p['object_table'])
    p['retention_pages']=_page(folder,'retention',p['upstream'].get('raw_retention',[]))
    p['report_readiness']=readiness(p,stats);p['report_profile']='ANALYSIS_1.2';p['html_revision']=3
    p['display_profile']=dict(max_active_series=MAX_SERIES,lazy=True,points_per_distribution=2000)
    # CHECK uses the independent frozen four-scene roster, never PROJECT.
    p['CHECK_scope']=dict(role='CHECK',selection_used=False,groups=p['upstream']['CHECK_summaries'],
                         weights_linked_rows=sum(bool(r.get('model_sha256')) for r in p['upstream']['CHECK']),expected_rows=len(p['upstream']['CHECK']),
                         prior_exposure=sorted({str(x) for r in p['upstream']['CHECK'] for x in (r.get('prior_CHECK_exposure') or [])}),GT_bias=sorted({r['GT_bias'] for r in p['upstream']['CHECK'] if r.get('GT_bias')}),
                         definition='AP@IoU=TP/(TP+FP+FN); macro over GT-positive stacks; micro from summed counts')
    return p


def validate_chart(root,chart):
    rows=list(iter_rows(Path(root)/'tables',chart['table_ref']))
    require(identity(rows)==chart['source_hash'],'ANALYSIS_CHART_CHANGED','Изменились полные строки графика.')
    for asset in chart['series_assets']:
        path=inside(root,asset['file']);require(file_hash(path)==asset['sha256'] and path.stat().st_size==asset['bytes'],'ANALYSIS_CHART_CHANGED','Изменилась группа графика.')
    require(all(len(g['trace_indices'])<=MAX_SERIES for g in chart['selectors']),'ANALYSIS_DISPLAY_BUDGET','Нарушен бюджет серий.')


def render(p):
    if p.get('html_revision',1)==1:
        from .analysis_report_v6_legacy1 import render as previous
        return previous(p)
    if p.get('html_revision')==2:
        from .analysis_report_v6_legacy2 import render as previous
        return previous(p)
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
            cs=p['CHECK_scope']
            body.append('<p>'+esc(cs['definition'])+'. Сохранённая оценка CHECK; подбор в этом расчёте по ней не выполняется.</p><p>Прямая привязка к весам: '+str(cs['weights_linked_rows'])+'/'+str(cs['expected_rows'])+' строк. Отсутствие привязки не подтверждает проверку текущих моделей. Предыдущий доступ к CHECK: '+esc(', '.join(cs['prior_exposure']) or 'не зарегистрирован')+'. Основание GT: '+esc(', '.join(cs['GT_bias']) or 'не зарегистрировано')+'.</p><table><tr><th>Канал / модель / метод</th><th>CHECK</th><th>AP50 micro</th><th>AP75 micro</th></tr>')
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
