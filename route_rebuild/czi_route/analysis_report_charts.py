"""Additive renderer3 chart bindings. Saved renderer1/2 remain byte-stable."""
import copy,math
import numpy as np
from .analysis_contracts import *


def finish(spec,source,traces,selectors=(),reason=None,**extra):
    return dict(specification=spec,id=spec['id'],state='OBSERVED' if traces else 'MISSING',reason=None if traces else reason or 'NO_ELIGIBLE_NUMERIC_ROWS',traces=traces,selectors=list(selectors),table=source,expected_rows=len(source),display_rows=sum(len(t.get('x',[])) for t in traces),numeric_scope='EXACT_SOURCE_TABLE_DISPLAY_COVERAGE_DECLARED',cohort_id=None,domain_scope='NAMED_IN_SOURCE_TABLE',source_hash=identity(source),**extra)


def selector(label,start,traces,x,y):return dict(label=label,trace_indices=list(range(start,len(traces))),xaxis_title=x,yaxis_title=y)

def charts(payload,objects,units,clusters,cross,extrap,legacy):
    out=copy.deepcopy(legacy);by={c['id']:c for c in out};selected=set(payload['cohort']['included_scenes'])
    def replace(id_,source,traces,selectors=(),reason=None):
        by[id_].update(finish(by[id_]['specification'],source,traces,selectors,reason));by[id_]['cohort_id']=payload['cohort']['id']
    source=payload['upstream']['factorial']['rows']
    for id_ in ('ANA02','ANA03'):
        traces=[];selectors=[]
        for row in source:
            if row.get('state')=='UNSUPPORTED':continue
            cells=row['cells'];start=len(traces);label=row['scene_id']+' · '+row['target']+' · '+row['metric_id']+' ['+row['unit']+']'
            if id_=='ANA02':
                values=[[cells.get(w+'_'+g,{}).get('value') for w in ('BASE','FT')] for g in ('Gref','Gstar')]
                if any(v is not None for line in values for v in line):traces.append(dict(type='heatmap',name=label,x=['BASE','FT'],y=['Gref','Gstar'],z=values,customdata=[[dict(row=source.index(row),cell=w+'_'+g) for w in ('BASE','FT')] for g in ('Gref','Gstar')]))
            else:
                for g in ('Gref','Gstar'):
                    values=[cells.get(w+'_'+g,{}).get('value') for w in ('BASE','FT')]
                    if any(v is not None for v in values):traces.append(dict(type='scatter',mode='lines+markers',name=g,x=['BASE','FT'],y=values,customdata=[dict(row=source.index(row),cell=w+'_'+g) for w in ('BASE','FT')]))
            if len(traces)>start:selectors.append(selector(label,start,traces,'Веса · доступно '+str(row.get('available_cells',0))+'/4',row['metric_id']+' ['+row['unit']+']'))
        replace(id_,source,traces,selectors,'MISSING_OR_INCOMPATIBLE_FACTORIAL_CELLS')
    source=payload['summary'].get('selection_accounting',[]);traces=[];selectors=[]
    for i,row in enumerate(source):
        for field,unit in [('N','обнаруженные anchors'),('V_um3','мкм³ ROI'),('rho_per_mm3','anchors/mm³')]:
            start=len(traces);traces.append(dict(type='bar',name=row['target'],x=['ALL received','Selected received'],y=[row['all_received'][field],row['selected_received'][field]],customdata=[dict(row=i),dict(row=i)]));selectors.append(selector(row['target']+' · '+row['analysis_group'][:8]+' · '+field,start,traces,'Состав полученных полей до guard · unknown сохранён',unit))
    replace('ANA05',source,traces,selectors,'NO_RECEIVED_SCENE_COUNTS')
    source=payload['summary']['ratios'];traces=[];selectors=[]
    for i,row in enumerate(source):
        if row['value'] is None:continue
        a,b=row['components'];start=len(traces)
        traces.append(dict(type='bar',name='Исходные terms',x=[a.get('target','A'),b.get('target','B')],y=[a['value'],b['value']],customdata=[dict(row=i),dict(row=i)],xaxis='x',yaxis='y'))
        traces.append(dict(type='bar',name='Отношение pooled terms',x=[row['metric_id']],y=[row['value']],customdata=[dict(row=i)],xaxis='x2',yaxis='y2'));selectors.append(selector(row['metric_id']+' · '+row['analysis_group'][:8],start,traces,'Общие сцены / область','Terms ['+a['unit']+']'))
    replace('ANA07',source,traces,selectors,'COMMON_SCENES_DOMAIN_OR_CHANNEL_MISSING');by['ANA07']['layout']=dict(grid=dict(rows=1,columns=2,pattern='independent'),yaxis2=dict(title=dict(text='Ratio of sums, 1')),xaxis2=dict(title=dict(text='Область указана в metric ID')))
    source=[];traces=[];selectors=[]
    for u,r in units:
        if u['scene_id'] not in selected:continue
        for domain,sg in r.get('domain_signals',{}).items():
            C=sg.get('C',{});N=C.get('N');V=sg.get('physical_domain_volume_um3');vm=C.get('V_raw_um3')
            for scale in ('raw','net'):
                J=C.get('J_raw' if scale=='raw' else 'J_net');direct=C.get(scale+'_contribution_J_over_domain');valid=V and N and vm and direct is not None and (scale=='raw' or C.get('net_numeric')==N and np.isclose(C.get('V_net_um3',0),vm))
                if not valid:continue
                row=dict(scene_id=u['scene_id'],target=u['target'],analysis_group=u['analysis_group'],source_unit_key=u['key'],domain=domain,scale=scale,C=C['ids'],N_over_domain=N/V,mean_intersection_volume=vm/N,volume_weighted_q=J/vm,product=(N/V)*(vm/N)*(J/vm),direct_J_over_domain=direct,signal_unit=sg['unit']);i=len(source);source.append(row);start=len(traces)
                for j,field in enumerate(('N_over_domain','mean_intersection_volume','volume_weighted_q','direct_J_over_domain')):
                    suffix='' if j==0 else str(j+1);traces.append(dict(type='bar',name=field,x=[field],y=[row[field]],customdata=[dict(row=i)],xaxis='x'+suffix,yaxis='y'+suffix))
                selectors.append(selector(u['scene_id']+' · '+u['target']+' · '+domain+' · '+scale,start,traces,'Одна C и один T','N/V, objects/um³'))
    replace('ANA08',source,traces,selectors,'SAME_COHORT_DOMAIN_NATIVE_SUPPORT_REQUIRED');by['ANA08']['layout']=dict(grid=dict(rows=1,columns=4,pattern='independent'),yaxis2=dict(title=dict(text='Mean V(i∩T), um³')),yaxis3=dict(title=dict(text='ΣJ/ΣV, ADU')),yaxis4=dict(title=dict(text='ΣJ/V(T), ADU')))
    source=[];traces=[];selectors=[]
    for c in clusters:
        for population in c.get('population',[]):
            row=dict(population,target=c['target'],feature_mode=c['mode'],model_id=c.get('model_id'),assignment_coverage=c.get('assignment_coverage'));i=len(source);source.append(row);start=len(traces);values=population.get('clusters',[])
            if not values:continue
            for j,(field,label) in enumerate([('fraction_among_assigned','Доля среди назначенных'),('density_per_mm3','Назначенные objects/mm³')]):
                suffix='' if j==0 else '2';traces.append(dict(type='bar',name=label,x=[str(r['component']) for r in values],y=[r[field] for r in values],customdata=[dict(row=i) for r in values],xaxis='x'+suffix,yaxis='y'+suffix))
            selectors.append(selector(c['target']+' · '+c['mode']+' · '+population['analysis_group'][:8],start,traces,'Компонента frozen model','Fraction among assigned, 1'))
    replace('ANA11',source,traces,selectors,'FITTED_MODEL_AND_ASSIGNMENT_SUPPORT_REQUIRED');by['ANA11']['layout']=dict(grid=dict(rows=1,columns=2,pattern='independent'),xaxis2=dict(title=dict(text='Та же компонента / counting area')),yaxis2=dict(title=dict(text='Назначенные objects/mm³; coverage в source')))
    # Graph chains are read from delivered graph certificates, never Z extent.
    source=[dict(r['assembly'],scene_id=u['scene_id'],target=u['target'],method=u.get('method') or 'UNKNOWN',source_unit_key=u['key']) for u,r in units if u['scene_id'] in selected and r.get('assembly')];traces=[];selectors=[]
    for i,s in enumerate(source):
        label=s['scene_id']+' · '+s['target']+' · '+s['method'];hist=s.get('chain_length_histogram');start=len(traces)
        if hist:
            N=sum(h['count'] for h in hist);traces.append(dict(type='scatter',mode='lines+markers',name=label,x=[h['length_components'] for h in hist],y=(np.cumsum([h['count'] for h in hist])/N).tolist(),customdata=[dict(row=i) for h in hist]));selectors.append(selector(label+' · chains',start,traces,'Число связанных XY-компонент','ECDF цепей'))
        spans=s.get('chain_span_histogram_um',[]);start=len(traces)
        if spans:
            N=sum(h['count'] for h in spans);traces.append(dict(type='scatter',mode='lines+markers',name=label,x=[h['span_um'] for h in spans],y=(np.cumsum([h['count'] for h in spans])/N).tolist(),customdata=[dict(row=i) for h in spans]));selectors.append(selector(label+' · acquired chain span',start,traces,'Acquired-Z voxel-support span цепи, мкм','ECDF graph chains (не длина клетки)'))
        link_depth=s.get('link_depth',[]);start=len(traces)
        if link_depth:
            traces.append(dict(type='scatter',mode='lines+markers',name=label+' · ambiguity',x=[d['source_z_from'] for d in link_depth],y=[d['uncertain'] for d in link_depth],customdata=[dict(row=i) for d in link_depth]));selectors.append(selector(label+' · ambiguity',start,traces,'Source Z начала связи','Число uncertain graph links'))
        start=len(traces)
        fields=[k for k in ('foreground_added','foreground_removed','foreground_retained') if s.get(k) is not None]
        if fields:traces.append(dict(type='bar',name=label,x=fields,y=[s[k] for k in fields],customdata=[dict(row=i) for k in fields]));selectors.append(selector(label+' · foreground',start,traces,'Сохранение foreground · uncertainty в таблице','Воксели входной XY-сетки'))
    replace('ANA04',source,traces,selectors,'VERIFIED_GRAPH_OR_U0_FOREGROUND_DIAGNOSTICS_REQUIRED')
    # Stability and BIC have separate axes and selectors.
    traces=[];selectors=[];source=[]
    for c in clusters:
        label=c['target']+' · '+c['mode'];start=len(traces);source.extend(dict(r,target=c['target'],mode=c['mode'],kind='BIC') for r in c.get('candidates',[]));valid=[r for r in c.get('candidates',[]) if r.get('BIC') is not None]
        if valid:traces.append(dict(type='scatter',mode='lines+markers',name=label,x=[r['K'] for r in valid],y=[r['BIC'] for r in valid],customdata=[dict(rows=[i for i,row in enumerate(source) if row.get('target')==c['target'] and row.get('mode')==c['mode'] and row.get('K')==r['K'] and row.get('kind')=='BIC']) for r in valid]));selectors.append(selector(label+' · BIC',start,traces,'K','BIC'))
        for field in ('agreement','ARI','mean_profile_shift'):
            start=len(traces);rows=[r for r in c.get('stability',[]) if r.get('state')=='OBSERVED' and r.get(field) is not None]
            if rows:traces.append(dict(type='scatter',mode='markers',name=label+' · '+field,x=[r['kind']+' '+r['group'] for r in rows],y=[r[field] for r in rows]));selectors.append(selector(label+' · '+field,start,traces,'Seed / исключённый CZI либо сцена (техническая проверка)',field))
        source.extend(dict(r,target=c['target'],mode=c['mode']) for r in c.get('stability',[]))
    replace('ANA12',source,traces,selectors,'CLUSTER_REFERENCE_OR_STABILITY_UNAVAILABLE')
    for id_ in ('ANA13','ANA14'):
        source=[];traces=[];selectors=[]
        for c in cross:
            if c['scene_id'] not in selected:continue
            label=c['scene_id']+' · '+c['analysis_group'][:8];points=c.get('examples',{}).get('TH_in_NeuN' if id_=='ANA13' else 'associations',[]);offset=len(source);source.extend(dict(r,scene_id=c['scene_id'],analysis_group=c['analysis_group']) for r in points)
            if id_=='ANA13':
                for scale in ('raw','net'):
                    valid=[]
                    for j,r in enumerate(points):
                        f=r['TH_fluorescence'];part=f.get('context') if scale=='raw' else (f.get('net') or {}).get('context');v=(part or {}).get('mean' if scale=='raw' else 'q_net')
                        if v is not None:valid.append((j,r,v))
                    start=len(traces)
                    if valid:traces.append(dict(type='scatter',mode='markers',name=label+' · '+scale,x=[r.get('neun_volume_um3') for _,r,v in valid],y=[v for _,r,v in valid],customdata=[dict(row=offset+j,object_key=r['neun_object_key']) for j,r,v in valid]));selectors.append(selector(label+' · '+scale,start,traces,'NeuN soma volume, мкм³','TH '+scale+', ADU'))
                    start=len(traces);ordered=sorted(valid,key=lambda v:v[2])
                    if ordered:traces.append(dict(type='scatter',mode='lines+markers',name=label+' · '+scale+' ECDF',x=[v for j,r,v in ordered],y=[(i+1)/len(ordered) for i in range(len(ordered))],customdata=[dict(row=offset+j,object_key=r['neun_object_key']) for j,r,v in ordered],line=dict(shape='hv')));selectors.append(selector(label+' · '+scale+' ECDF',start,traces,'TH '+scale+', ADU','ECDF NeuN masks independent of TH detection'))
            else:
                valid=[(j,r) for j,r in enumerate(points) if r.get('complete_pair')];start=len(traces)
                if valid:traces.append(dict(type='scatter',mode='markers',name=label,x=[r['soma_volume_um3'] for j,r in valid],y=[r['nucleus_volume_um3'] for j,r in valid],customdata=[dict(row=offset+j,object_key=r.get('nucleus_object_key')) for j,r in valid]));selectors.append(selector(label+' · полные пары',start,traces,'Soma volume, мкм³','Nucleus volume, мкм³'))
                states=sorted({r['state'] for r in points});start=len(traces)
                if states:traces.append(dict(type='bar',name=label,x=states,y=[sum(r['state']==s for r in points) for s in states],customdata=[dict(rows=[offset+j for j,r in enumerate(points) if r['state']==s]) for s in states]));selectors.append(selector(label+' · состояния',start,traces,'Геометрическая association, не cell identity','Наблюдаемые ядра'))
        replace(id_,source,traces,selectors,'REGISTERED_CROSS_CHANNEL_OR_NATIVE_INPUT_REQUIRED')
    source=[];traces=[];selectors=[]
    for u,r in units:
        if u['scene_id'] not in selected:continue
        start=len(traces);label=u['scene_id']+' · '+u['target']+' · '+u['analysis_group'][:8];points=r.get('spatial',[]);offset=len(source);source.extend(dict(s,scene_id=u['scene_id'],target=u['target'],source_unit_key=u['key']) for s in points)
        for axes in ((0,1),(0,2),(1,2)):
            valid=[(i,s) for i,s in enumerate(points) if (s.get('registered') or {}).get('XYZ_um') is not None];start=len(traces)
            if valid:traces.append(dict(type='scatter',mode='markers',name=label,x=[s['registered']['XYZ_um'][axes[0]] for i,s in valid],y=[s['registered']['XYZ_um'][axes[1]] for i,s in valid],customdata=[dict(row=offset+i,object_key=s['object_key']) for i,s in valid]));selectors.append(selector(label+' · '+''.join('XYZ'[a] for a in axes),start,traces,'XYZ'[axes[0]]+', мкм (registered)','XYZ'[axes[1]]+', мкм (registered)'))
        for domain in sorted({s['domain'] for s in r.get('depth_profile',[])}):
            depth=[dict(s) for s in r['depth_profile'] if s['domain']==domain];depth_offset=len(source)
            for d in depth:
                for endpoint in ('J_whole_raw','J_mask_raw'):
                    d[endpoint+'_over_V']=d['signal'][endpoint]/d['signal']['V_um3'] if d.get('signal') and d['signal']['V_um3'] else None
            source.extend(dict(s,scene_id=u['scene_id'],target=u['target'],source_unit_key=u['key']) for s in depth)
            for field,unit in [('rho_per_mm3','objects/mm³'),('occupancy','1'),('V_um3','мкм³ support'),('N_anchor','anchors (каждый ровно один Z)'),('J_whole_raw_over_V','ADU whole raw / support'),('J_mask_raw_over_V','ADU mask raw / support')]:
                start=len(traces)
                if any(s.get(field) is not None for s in depth):traces.append(dict(type='scatter',mode='lines+markers',name=label+' · '+domain,x=[s['z_center_um'] for s in depth],y=[s.get(field) for s in depth],customdata=[dict(row=depth_offset+i) for i,s in enumerate(depth)]));selectors.append(selector(label+' · '+domain+' · '+field,start,traces,'Приобретённая глубина, мкм',unit))
    replace('ANA15',source,traces,selectors,'REGISTERED_XYZ_OR_OBSERVED_DEPTH_SUPPORT_REQUIRED')
    # ANA18 retains actual paired contrasts; cohort composition is ANA05.
    c=by['ANA18'];replace('ANA18',list(c['table']),list(c['traces']),list(c['selectors']),c['reason'])
    for c in out:
        source=c['table']
        for trace in c['traces']:
            if trace.get('customdata') is not None:continue
            if trace['type']=='heatmap':
                # Feature heatmap row corresponds to one saved component profile.
                if c['id']=='ANA10':
                    labels=trace.get('y',[]);available=[i for i,r in enumerate(source) if 'scaled_center' in r];trace['customdata']=[[dict(rows=[available[j]]) if j<len(available) else dict(rows=[]) for x in trace['x']] for j in range(len(labels))]
                continue
            addresses=[]
            for x,y in zip(trace.get('x',[]),trace.get('y',[])):
                chosen=[]
                for i,r in enumerate(source):
                    id_=c['id']
                    match=(id_=='ANA01' and str(x)==r.get('target','')+' '+r.get('method','')+' '+str(r.get('candidate')) and y==r.get('AP50')) or (id_=='ANA05' and r.get('target')==trace.get('name') and (x=='ALL measured' or r.get('included'))) or (id_=='ANA06' and r.get('target')==trace.get('name') and r.get('category')==x) or (id_=='ANA08' and r.get('direct')==x and r.get('product')==y) or (id_=='ANA12' and x==r.get('kind','')+' '+str(r.get('group',''))) or (id_=='ANA16' and x==r.get('scene_id','')+' '+r.get('target','')) or (id_=='ANA17' and x==r.get('name') and y==r.get('Nhat_40'))
                    if match:chosen.append(i)
                addresses.append(dict(rows=chosen or list(range(len(source)))))
            trace['customdata']=addresses
    return out


def supplementary(payload,objects,units):
    specs=[('WINDOW_Q','Q по приобретённым Z',2,'source Z','Q, 0…100','WINDOW_PLANES'),('WINDOW_H','Полный стек и окно',2,'H full','H window','WINDOW_PAIRED'),('WINDOW_CURVES','Пороговое обогащение',2,'Порог 0…100','K/M / ER / percentage points','WINDOW_THRESHOLDS'),('TRAIN_CURVES','Доза и ход TRAIN',3,'Update / epoch','Loss / LR','TRAIN_CURVES'),('MORPH_SIGNAL','Форма, raw и net',8,'Физический объём','ECDF / shape / ADU','OBJECTS'),('RAW_NET','Флуоресценция и оболочка',9,'Raw / shell / domain','Net / coverage / J','OBJECTS'),('GUARD_SENSITIVITY','Guard, размер и глубина',6,'Размер / глубина','Exclusion fraction / objects','OBJECTS')];output=[]
    for id_,title,chapter,x,y,table in specs:
        spec=dict(id=id_,title_ru=title,chapter=chapter,axes=dict(x=x,y=y),binding=table,source_table=table,observation_unit='SOURCE_ROWS_WITH_FROZEN_SUPPORT',numeric_slots=[y],eligibility='NUMERIC_WITH_REASON_AND_EXPLICIT_SCOPE',color_plus_text=True);source=[];traces=[];selectors=[]
        if id_.startswith('WINDOW'):
            for w in payload['upstream']['window_contrasts']:
                label=w['target']+' · '+w['Q_profile'][:8];start=len(traces)
                if id_=='WINDOW_H':
                    rows=[r for r in w['rows'] if r.get('H_full') is not None and r.get('H_window') is not None];offset=len(source);source.extend(rows)
                    if rows:traces.append(dict(type='scatter',mode='markers',name=label,x=[r['H_full'] for r in rows],y=[r['H_window'] for r in rows],customdata=[dict(row=offset+i) for i,r in enumerate(rows)]));traces.append(dict(type='scatter',mode='lines',name='y=x',x=[0,100],y=[0,100]));selectors.append(selector(label,start,traces,'H full, 0…100','H window, 0…100'))
                elif id_=='WINDOW_Q':
                    for item in w.get('sources',[]):
                        rows=item.get('planes',[]);offset=len(source);source.extend(dict(r,target=w['target']) for r in rows)
                        if rows:traces.append(dict(type='heatmap',name=label,x=[r['source_z'] for r in rows],y=[item['rows'][0]['scene_id']],z=[[r.get('Q') for r in rows]],customdata=[[dict(row=offset+i) for i,r in enumerate(rows)]]));selectors.append(selector(label+' · '+item['rows'][0]['scene_id'],len(traces)-1,traces,'Source Z · core в точных строках','Q profile (0…100)'))
                else:
                    rows=w['curves'];offset=len(source);source.extend(dict(r,target=w['target'],Q_profile=w['Q_profile']) for r in rows)
                    for kind,fields,unit in [('K/M',('K_full','K_window'),'Доля стеков'),('delta',('delta_percentage_points',),'Процентные пункты'),('ER',('ER',),'K window / K full; null при 0')]:
                        start=len(traces)
                        for field in fields:traces.append(dict(type='scatter',mode='lines',name=label+' · '+field,x=[r['threshold'] for r in rows],y=[r[field]/r['M'] if kind=='K/M' and r['M'] else None if kind=='K/M' else r.get(field) for r in rows],customdata=[dict(row=offset+i) for i,r in enumerate(rows)]))
                        if kind=='ER':traces.append(dict(type='scatter',mode='lines',name='ER=1',x=[0,100],y=[1,1]))
                        selectors.append(selector(label+' · '+kind,start,traces,'Порог Q, 0…100',unit))
        elif id_=='TRAIN_CURVES':
            source=payload.get('training_curves',[])
            for key in sorted({(r.get('target','?'),r.get('fold','?'),r['endpoint']) for r in source}):
                rows=[(i,r) for i,r in enumerate(source) if (r.get('target','?'),r.get('fold','?'),r['endpoint'])==key];start=len(traces)
                if rows:traces.append(dict(type='scatter',mode='lines+markers',name=' · '.join(key),x=[r['step'] for i,r in rows],y=[r['value'] for i,r in rows],customdata=[dict(row=i) for i,r in rows]));selectors.append(selector(' · '.join(key),start,traces,'Фактический update / epoch',key[2]))
        else:
            source=objects
            for target in TARGETS:
                rows=[(i,r) for i,r in enumerate(objects) if r['target']==target];eligible=[(i,r) for i,r in rows if r['observed_complete'] and r['anchor_in_core']]
                if id_=='MORPH_SIGNAL':
                    for label,field,unit in [('Все полные','volume','мкм³'),('Guard полные','guard_volume','мкм³'),('Raw q','q_raw','ADU'),('Net q','q_net','ADU')]:
                        values=[]
                        for i,r in eligible:
                            f=r.get('fluorescence',{});v=r['context']['volume_um3'] if field=='volume' or field=='guard_volume' and r['guard']['eligible'] is True else (f.get('context') or {}).get('mean') if field=='q_raw' else ((f.get('net') or {}).get('context') or {}).get('q_net') if field=='q_net' else None
                            if v is not None:values.append((v,i))
                        values.sort();start=len(traces)
                        if values:traces.append(dict(type='scatter',mode='lines+markers',name=target+' · '+label,x=[v for v,i in values],y=[(j+1)/len(values) for j in range(len(values))],customdata=[dict(row=i) for v,i in values],line=dict(shape='hv')));selectors.append(selector(target+' · '+label,start,traces,label+' ['+unit+']','ECDF · display coverage указано в паспорте'))
                    for field in ('axis_ratio_L1_L2','sphericity'):
                        valid=[(i,r) for i,r in eligible if (r.get('surface',{}) if field=='sphericity' else r['context']).get(field) is not None];start=len(traces)
                        if valid:traces.append(dict(type='scatter',mode='markers',name=target,x=[r['context']['volume_um3'] for i,r in valid],y=[(r.get('surface',{}) if field=='sphericity' else r['context'])[field] for i,r in valid],customdata=[dict(row=i) for i,r in valid]));selectors.append(selector(target+' · '+field,start,traces,'Full volume, мкм³',field))
                elif id_=='RAW_NET':
                    valid=[(i,r) for i,r in eligible if (r.get('fluorescence',{}).get('net') or {}).get('context')];start=len(traces)
                    if valid:traces.append(dict(type='scatter',mode='markers',name=target,x=[r['fluorescence']['context']['mean'] for i,r in valid],y=[r['fluorescence']['net']['context']['q_net'] for i,r in valid],customdata=[dict(row=i) for i,r in valid]));selectors.append(selector(target+' · raw/net',start,traces,'Raw mean, ADU','Net q, ADU'))
                    valid=[(i,r) for i,r in rows if r.get('fluorescence',{}).get('background')];start=len(traces)
                    if valid:traces.append(dict(type='scatter',mode='markers',name=target,x=[r['context']['volume_um3'] for i,r in valid],y=[r['fluorescence']['background'].get('coverage') for i,r in valid],customdata=[dict(row=i) for i,r in valid]));selectors.append(selector(target+' · shell',start,traces,'Full volume, мкм³','Usable shell fraction'))
                else:
                    for axis,label in [('volume','Full volume, мкм³'),('depth','Anchor Z, мкм')]:
                        valid=sorted([(r['context']['volume_um3'] if axis=='volume' else r['context']['anchor_xyz_um'][2],i,r) for i,r in eligible if type(r['guard'].get('eligible')) is bool]);start=len(traces)
                        if valid:
                            bins=np.array_split(np.arange(len(valid)),min(10,len(valid)));xx=[];yy=[];cd=[]
                            for group in bins:xx.append(float(np.mean([valid[j][0] for j in group])));yy.append(sum(valid[j][2]['guard']['eligible'] is False for j in group)/len(group));cd.append(dict(rows=[valid[j][1] for j in group]))
                            traces.append(dict(type='scatter',mode='lines+markers',name=target,x=xx,y=yy,customdata=cd));selectors.append(selector(target+' · '+axis,start,traces,label,'Доля guard-excluded среди полных anchor-in-core'))
        value=finish(spec,source,traces,selectors,'EXACT_INPUT_ROWS_OR_REQUIRED_SUPPORT_UNAVAILABLE');value['cohort_id']=payload['cohort']['id'];output.append(value)
    return output
