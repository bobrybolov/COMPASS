"""Language and layout projections of a sealed F08 numerical snapshot."""
import csv
import gzip
from html import escape
import json
import os
import subprocess
import sys
import time

from .analysis_contracts import require
from .article_release_panels import FAMILIES, TARGETS, LABELS, common_masks
from .article_profile_sources import SPACES
from . import article_release_atlas as atlas
from .article_release_graphics import special_chart, field_variation, atlas_link, transfer_matrices, TRANSFER_METRICS

DEFAULTS=dict(target='ALL',domain='GEOMETRY',region='D',cohort='QC',space=SPACES[0],branch='LOCAL',amplitude='RANK')
OPTIONS=dict(target=('ALL',*TARGETS),domain=('GEOMETRY','TISSUE','DONOR_UNION','DONOR_FRAME','HISTORICAL_RESIDUAL'),
             region=('D','I','E','IC','EC'),cohort=('ALL','QC'),space=SPACES,branch=('LOCAL','COMMON'),
             amplitude=('RANK','NATIVE','CALIBRATED'))
RU_DEFS=(
 'Число различных полей и CZI в исходном и подтверждённом составе каждой мыши.',
 '10⁹ × сумма якорей / сумма объёмов в мкм³ по одним и тем же полям.',
 'Измеренное N и сумма 40/h × N по полям с допустимой моделью глубины.',
 'Объём пересечения, делённый отдельно на объём целевых и донорских масок.',
 'Плотность отдельного поля и взвешенная по объёму плотность каждого CZI.',
 'Счёт и плотность до и после четырёх диагностик на тех же полях; числитель и знаменатель сохранены.',
 'Интеграл native RAW, делённый на физический объём в пределах режима съёмки.',
 'Медиана измеренного фона и фон-скорректированного сигнала объектов с охватом.',
 'Полевое измерение в единицах закреплённой калибровки.',
 'Квартили признаков объектов. Процентиль интенсивности определён внутри животного, маркера и режима.',
 'Компоненты закреплённой модели и охват назначения в выбранном пространстве признаков.',
 'Объекты по CZI, режиму и числу приобретённых плоскостей Z.',
 'Разность и отношение двух указанных животных при совместимости определения и опоры.',
 'Оба животных на общих режимах съёмки с отдельным охватом каждого.',
 'Приобретённые плоскости рекомендуемого, центрального и выбранного окна и поканальная диагностика.',
 'Истории TRAIN по животному и маркеру, остановка и идентификатор весов.',
 'Парные эффекты RAW/W × BASE/local и ошибки конечных измерений P10 на одних CHECK.',
 'Сшивка, закреплённая по TRAIN, и её результат на CHECK в границах GT.',
 'Модели донора на тех же CHECK получателя, включая исходную BASE.',
 'Записанные обновления по модели, маркеру и животному с унаследованной дозой.',
 'Парные показатели при закреплённых дозах обучения. CHECK использован для оценки.',
 'Прежний подтверждённый отчёт или численный архив с совпадающей редакцией проекта.')
REASONS={
 'WAIT_COMMON_BASE_W_G0_P10':('Нет единого оператора BASE/W/G0/P10','Common BASE/W/G0/P10 operator unavailable'),
 'CALIBRATION_UNAVAILABLE':('Нет привязанной калибровки','No bound calibration'),
 'PAIR_MASKS_OR_SUPPORT_MISSING':('Нет совместимых объёмных масок или опоры','Compatible volumetric masks or support unavailable'),
 'WAIT_QC_REVIEW':('Ожидается решение QC','QC decision pending'),
 'TISSUE_SUPPORT_UNKNOWN':('Нет зарегистрированной тканевой опоры','Tissue support unavailable'),
 'ZERO_REFERENCE':('Нулевое значение у первого животного','Zero reference value'),
 'EXPERIMENT_SCOPE':('Сравнение двух животных доступно в отчёте эксперимента','Two-animal comparisons are available in the experiment report'),
 'FIELD_SUPPORT_D_GEOMETRY':('Разброс полей измерен для D на геометрической опоре','Field variability was measured on D geometric support'),
 'WAIT_COMMON_CLASSIFIER':('Нет классификатора, закреплённого для общего оператора','No classifier frozen for this common operator'),
 'NO_ASSIGNED_OBJECTS':('Нет назначенных объектов','No assigned objects'),
 'NO_ELIGIBLE_OBJECTS':('Нет пригодных объектов','No eligible objects'),
 'ZERO_MASK_VOLUME':('Измеренный объём масок равен нулю','Measured mask volume is zero'),
 'ZERO_SUPPORT':('Нулевой объём опоры','Support volume is zero'),
 'NO_PAIRED_FIELDS':('Нет измеренных пар полей','No measured field pairs'),
 'PARTIAL':('Частичный охват','Partial coverage'),
 'UNAVAILABLE':('Недостаточно измерений','Insufficient measurements'),
 'PRESERVED_NUMERIC':('Сохранены исходные численные таблицы','Original numeric tables preserved'),
 'PRESERVED':('Сохранён прежний отчёт','Original publication preserved')}


def settings(s, values=None):
    result={**DEFAULTS,'animals':list(s['order']),**(values or {})}
    require(set(result)==set(DEFAULTS)|{'animals'} and all(result[k] in allowed for k,allowed in OPTIONS.items()),
            'ARTICLE_RELEASE_FILTER')
    animals=result['animals']
    require(isinstance(animals,list) and 2<=len(animals)<=4 and len(set(animals))==len(animals)
            and set(animals)<=set(s['order']),'ARTICLE_RELEASE_FILTER')
    result['animals']=[a for a in s['order'] if a in animals]
    return result


def number(x):
    if x in (None,''):
        return '—'
    n=float(x)
    if 1_000<=abs(n)<1_000_000_000_000:
        return f'{n:,.0f}'.replace(',',' ')
    return f'{n:,.5g}'.replace(',',' ')


def caption(code,lang):
    pair=REASONS.get(code)
    return pair[lang=='en'] if pair else str(code or '')


def planes_text(planes):
    if not planes:
        return '—'
    if len(planes)>1 and all(b==a+1 for a,b in zip(planes,planes[1:])):
        return f'{planes[0]}–{planes[-1]}'
    return ','.join(map(str,planes))


def reference_text(spec, lang):
    ref=spec.get('reference')
    if ref=='ARCHIVAL_MODEL_ASSISTED_NOT_INDEPENDENT_V03':
        text=('Эталон CHECK — архивная разметка с подсказкой модели.' if lang=='ru' else
              'CHECK reference labels were prepared with model assistance.')
    else:
        text='CHECK · '+str(ref or 'UNKNOWN')
    if spec.get('check_selection') is False:
        text+=(' CHECK использован только для оценки.' if lang=='ru' else ' CHECK was reserved for evaluation.')
    return text


def gate_text(gate, lang):
    if ' | ' in gate:
        return ' / '.join(gate_text(g,lang) for g in gate.split(' | '))
    reason, _, subjects = gate.partition(' · ')
    return caption(reason, lang) + (' · ' + subjects if subjects else '')


def selection_text(options,lang):
    if 'animal' in options:
        return options['animal']+' · biological n = 1'
    ru=lang=='ru'
    labels=(('animals','Животные','Animals'),('target','Маркер','Marker'),('region','Область','Region'),
            ('domain','Опора','Support'),('cohort','Состав','Cohort'),('branch','Модели','Models'),
            ('space','Признаки','Features'),('amplitude','Шкала','Scale'))
    return ' · '.join((r if ru else e)+' — '+(', '.join(options[k]) if k=='animals' else LABELS.get(options[k],options[k]))
                      for k,r,e in labels)


def label(row):
    target,domain=row['target'],row['domain']
    if domain in TARGETS and row['series']=='donor':
        target,domain=domain,target
    marker=LABELS.get(target,target)
    if domain in TARGETS:
        marker+=' → '+LABELS[domain]
    return ' · '.join(str(v) for v in (row['animal'],row['cohort'] if row['metric'] in ('CZI','FIELDS') else '',
        marker,row['metric'],row['series'],row['mode'][:9],row['address'][:10]) if v)


def scope_rows(rows,family,scope,animals):
    if scope=='EXPERIMENT':
        return [r for r in rows if r['animal'] in animals and
                (family not in ('matched','comparison') or r['series'] in animals) and
                (family!='transfer' or r['series']=='BASE' or r['series'] in animals)]
    if family in ('matched','comparison'):
        return []
    return [r for r in rows if r['animal']==scope]


MASK_FAMILIES = {'density','depth','quality','fields','pairs','clusters','shape','strata'}


def common_reason(key, row, common, references, space):
    target = row['target']
    if not common_masks(common, target, row.get('domain') or 'GEOMETRY'):
        return 'WAIT_COMMON_BASE_W_G0_P10'
    if key == 'clusters':
        ref = references.get(target, {}).get(space, {})
        if ref.get('state') != 'COMMON_OPERATOR' or ref.get('operator') != common[target]['operator']:
            return 'WAIT_COMMON_CLASSIFIER'
    return ''


def selected_marker(key,row):
    if key=='pairs' and row['series']=='donor':
        return row['domain']
    return row['target']


def spotlight(key,rows,scope,options,common):
    o=options if scope=='EXPERIMENT' else {**DEFAULTS,'animals':[scope]}
    rows=[r for r in rows if (key=='coverage' or not r['cohort'] or r['cohort']==o['cohort'])
          and (o['target']=='ALL' or not r['target'] or selected_marker(key,r)==o['target'])]
    subset={
        'density':dict(domain=o['domain'],region=o['region']), 'depth':dict(domain=o['domain'],region=o['region']),
        'quality':dict(domain=o['domain'],region=o['region'],series='ALL'), 'pairs':dict(region=o['region'],metric='INTERSECTION_FRACTION'),
        'fields':dict(metric='CZI_DENSITY'),'background':dict(metric='NET',rule='UNION_4'),
        'shape':dict(region=o['region'],rule='UNION_4',series='MEDIAN'),
        'clusters':dict(region=o['region'],rule='UNION_4',space=o['space'],metric='COMPONENT_SHARE'),
        'raw':dict(metric='WINDOW',rule='ALL'), 'strata':dict(region='D'),
        'comparison':dict(region=o['region'],domain=o['domain'],metric='RIGHT_OVER_LEFT'),
        'matched':dict(metric='SHARED_MODES'), 'factorial':dict(metric='3D_AP50',series='WEIGHTS_W'),
        'history':dict(metric='best_AP50'), 'stitch':dict(metric='TRAIN_MEAN_AP50'),
        'transfer':dict(metric='3D_AP50'),'dose':dict(metric='CURRENT'),
        'cumulative':dict(metric='3D_AP50'),'windows':dict(metric='DELTA_MEAN')}
    filters=subset.get(key,{})
    rows=[r for r in rows if all(r[k]==v for k,v in filters.items())]
    if key=='shape':
        keys={'volume_um3','relative_q_net_percentile'} if o['amplitude']=='RANK' else {'volume_um3','sphericity'}
        rows=[r for r in rows if r['metric'] in keys]
    if key=='quality':
        rows=[r for r in rows if r['metric'] in ('BEFORE','AFTER')]
    if key=='depth':
        rows=[r for r in rows if r['metric'] in ('N','N40')]
    if scope=='EXPERIMENT' and o['branch']=='COMMON' and key in ('density','depth','quality','fields','pairs','clusters','shape','strata'):
        rows=[r for r in rows if common_masks(common,r['target'],r.get('domain') or 'GEOMETRY')]
    # Balance excerpts across animals; the full scoped CSV contains every row.
    groups={}
    for r in rows:
        groups.setdefault(r['animal'],[]).append(r)
    limit={'depth':24,'transfer':20}.get(key,16)
    selected=[]
    ordered=[groups[a] for a in o['animals'] if a in groups]+[group for a,group in groups.items() if a not in o['animals']]
    for i in range(max(map(len,ordered),default=0)):
        selected.extend(group[i] for group in ordered if i<len(group))
        if len(selected)>=limit:
            break
    return selected[:limit]


DETAIL_COLUMNS = {
    'quality': ('BEFORE','AFTER','DELTA_N','DELTA_V','DELTA_DENSITY'),
    'clusters': ('COMPONENT_COUNT','COMPONENT_SHARE','COMPONENT_PER_ELIGIBLE','COMPONENT_DENSITY'),
    'pairs': ('INTERSECTION_FRACTION','CONTACT_ZERO','CONTACT_ONE','CONTACT_MULTIPLE','CONTACT_LINKED'),
    'factorial': tuple(TRANSFER_METRICS),
    'cumulative': tuple(TRANSFER_METRICS),
}
DETAIL_HEADERS = {
    'quality': (('До · N/мм³','После · N/мм³','ΔN','ΔV · мкм³','Δρ · N/мм³'),('Before · N/mm³','After · N/mm³','ΔN','ΔV · µm³','Δρ · N/mm³')),
    'clusters': (('Объекты','Доля назначенных','Доля пригодных','N/мм³'),('Objects','Share of assigned','Share of eligible','N/mm³')),
    'pairs': (('Доля объёма','0 контактов','1 контакт','≥2 контактов','С контактом'),('Volume fraction','0 contacts','1 contact','≥2 contacts','Any contact')),
    'factorial': (('3D AP50','Ошибка N','Ошибка N/мм³'),('3D AP50','Count error','Error N/mm³')),
    'cumulative': (('3D AP50','Ошибка N','Ошибка N/мм³'),('3D AP50','Count error','Error N/mm³')),
}


def detail_table(key, rows, lang):
    en=lang=='en'
    headers=['Mouse / marker' if en else 'Мышь / маркер', 'Series' if en else 'Серия',
             *DETAIL_HEADERS[key][en], 'Fields' if en else 'Поля']
    groups={}
    for r in rows:
        if r['metric'] in DETAIL_COLUMNS[key]:
            groups.setdefault((r['animal'],r['target'],r['domain'],r['series']),{})[r['metric']]=r
    lines=[]
    for (animal,target,domain,series),cells in groups.items():
        first=next(iter(cells.values()))
        values=[number(cells[m]['value']) if m in cells else '—' for m in DETAIL_COLUMNS[key]]
        series_label=series
        if key=='pairs':
            main,other=(target,domain) if series=='target' else (domain,target)
            series_label=LABELS[main]+' → '+LABELS[other]
        addresses=[v['row_id'] for v in cells.values()]
        lines.append((addresses,[animal+' / '+LABELS[selected_marker(key,first)],series_label,*values,first['covered']+'/'+first['expected']]))
    return headers,lines


STYLE="""*{box-sizing:border-box}body{margin:0;background:#f4f6f4;color:#1a3339;font:16px/1.55 system-ui,sans-serif}main{max-width:1120px;margin:auto;padding:clamp(16px,4vw,52px)}h1{font:600 clamp(28px,5vw,51px)/1.05 Georgia,serif;margin:12px 0}h2{font:600 25px/1.2 Georgia,serif;color:#104f57}section{padding:20px 0 28px;border-bottom:1px solid #b6c9c8}header{border-top:5px solid #187681;padding:20px 0}a{color:#075e6c}nav{display:flex;gap:12px;flex-wrap:wrap}.scroll{overflow:auto}table{width:100%;border-collapse:collapse;font-size:14px}td,th{text-align:left;padding:5px 7px;border-bottom:1px solid #d8e0de}td.num{text-align:right;font-variant-numeric:tabular-nums}svg{background:white;border-radius:4px}small,code{overflow-wrap:anywhere}pre{white-space:pre-wrap;overflow-wrap:anywhere}#address,#details{overflow-wrap:anywhere}select{max-width:95%;padding:5px}"""


def chart(rows):
    data=[r for r in rows if r['value']!='']
    if len(data)<2 or len({r['unit'] for r in data})!=1:
        return ''
    vals=[float(r['value']) for r in data]
    low,high=min(0.,min(vals)),max(0.,max(vals))
    if low==high:
        return ''
    dots=[]
    for i,(r,v) in enumerate(zip(data,vals)):
        y=20+i*20
        x=320+330*(v-low)/(high-low)
        dots.append(f'<g data-row-id="{r["row_id"]}"><title>{escape(label(r))} · {escape(str(v))}</title><text x="5" y="{y+4}">{escape(label(r)[:47])}</text>'+
                    f'<circle cx="{x:.2f}" cy="{y}" r="4" fill="#167777"/></g>')
    return (f'<svg viewBox="0 0 700 {42+20*len(vals)}" style="width:min(100%,760px)" role="img" aria-label="{escape(data[0]["unit"])}">'
            '<g font-size="11" fill="#193c42">'+''.join(dots)+
            f'<text x="320" y="{34+20*len(vals)}">{number(low)}</text><text text-anchor="end" x="660" y="{34+20*len(vals)}">{number(high)} {escape(data[0]["unit"])}</text></g></svg>')


def append_evidence(pack, folder, animals, boundary):
    from shutil import copyfileobj
    from zipfile import ZipFile
    from .article_release_sources import zip_entry
    from .core import canonical
    closed=set(animals)
    for code,name in (('F03','fields.zip'),('F04','photometry.zip'),('F05','profiles.zip')):
        with ZipFile(folder/'sources'/code/name) as src:
            entries=[r for r in json.loads(src.read('index.json')) if r['animal'] in closed]
            with zip_entry(pack,code+'/selected-index.json') as dst:
                dst.write(canonical(entries))
            for r in entries:
                boundary()
                names=([r['prefix']+'/'+t+'.json' for t in TARGETS] if code=='F05' else [r['file']])
                for item in names:
                    with src.open(item) as inp,zip_entry(pack,code+'/'+item) as dst:
                        copyfileobj(inp,dst)
    for code in ('F06','F07'):
        # Explicit experiment-wide source. Do not discard donor provenance in a project appendix.
        with (folder/'sources'/code/'tables.json.gz').open('rb') as inp,zip_entry(pack,code+'/experiment-tables.json.gz') as dst:
            copyfileobj(inp,dst)


def render_all(stage, folder, snap, options, boundary, progress):
    from .analysis_dataset_report import article_project_summary
    from .experiment_full_report import article_experiment_summary
    allrows={}
    for key,panel in snap['panels'].items():
        with (folder/panel['path']).open(encoding='utf-8',newline='') as f:
            allrows[key]=list(csv.DictReader(f))
    roster=atlas.prepare(stage,folder,snap,boundary)
    with gzip.open(folder/'sources/F06/tables.json.gz','rt',encoding='utf-8') as stream:
        technical=json.load(stream)
    windows={(r['animal'],r['scene']):r for r in technical['windows']}
    require(len(windows)==len(technical['windows']),'ARTICLE_RELEASE_ROSTER')
    del technical
    for field in roster:
        window=windows.get((field['animal'],field['scene']))
        if window:
            require(field['czi']==window['czi'],'ARTICLE_RELEASE_ROSTER')
        field['z_window']={k:(window.get(k) if window else None) for k in ('recommended','central','selected','evidence')}
        field['z_window']['state']=window['state'] if window else 'UNAVAILABLE'
    (stage/'atlas'/'atlas.js').write_text(atlas.SCRIPT,encoding='utf-8')
    (stage/'report.css').write_text(STYLE,encoding='utf-8')
    for lang in ('ru','en'):
        atlas.page(stage,lang)
    authority=json.loads((folder/snap['sources']['F06']['manifest']).read_bytes())
    docs=[]
    jobs=[]
    for index, scope in enumerate([*snap['order'],'EXPERIMENT']):
        boundary()
        progress(index,5,scope)
        if scope=='EXPERIMENT':
            panels=article_experiment_summary(snap,options,allrows)
        else:
            panels=article_project_summary(snap,scope,options,allrows)
        slug='experiment' if scope=='EXPERIMENT' else snap['projects'][scope]['project_id']
        path=stage/slug
        path.mkdir()
        from .article_release_panels import COLUMNS
        for panel in panels:
            with (path/(panel['id']+'.csv')).open('w',encoding='utf-8',newline='') as stream:
                w=csv.DictWriter(stream,COLUMNS,lineterminator='\n')
                w.writeheader()
                w.writerows(panel.pop('scoped_rows'))
        fields=[f for f in roster if f['animal'] in (options['animals'] if scope=='EXPERIMENT' else [scope])]
        history=[dict(animal=a,**r) for a in (options['animals'] if scope=='EXPERIMENT' else [scope]) for r in snap['previous'][a]]
        with (path/'field-addresses.csv').open('w',encoding='utf-8',newline='') as st:
            cols=('animal','scene','czi','selectors','core','qc','z_window')
            writer=csv.DictWriter(st,cols,lineterminator='\n')
            writer.writeheader()
            for field in fields:
                writer.writerow({k:json.dumps(field[k],ensure_ascii=False) if k in ('selectors','core','z_window') else field[k] for k in cols})
        figure_rows=[dict(family=p['id'],source=snap['sources'].get(p['source'],{}).get('id') or snap['projects'].get(scope,{}).get('numeric_id') or snap['id'],
                          project_numerical_ids=[snap['projects'][a]['numeric_id'] for a in (options['animals'] if scope=='EXPERIMENT' else [scope])],
                          scope=scope,definition=p['definition'],table=p['id']+'.csv',
                          status=p['gate'] or ('OBSERVED' if p['displayed_measured'] else 'UNAVAILABLE'),
                          displayed=p['displayed'],displayed_measured=p['displayed_measured'],
                          rows=[r['row_id'] for r in p['shown']],detail_rows=[r['row_id'] for r in p['detail']],measured=p['observed'],expected=p['rows']) for p in panels]
        (path/'figures.json').write_text(json.dumps(figure_rows,ensure_ascii=False),encoding='utf-8')
        from zipfile import ZipFile
        from .article_release_sources import zip_entry
        from shutil import copyfileobj
        from .core import canonical
        with ZipFile(path/'tables.zip','w') as pack:
            append_evidence(pack,folder,options['animals'] if scope=='EXPERIMENT' else [scope],boundary)
            for file in [*sorted(path.glob('*.csv')),path/'figures.json']:
                with zip_entry(pack,file.name) as dst,file.open('rb') as src:
                    copyfileobj(src,dst)
            with zip_entry(pack,'provenance.json') as dst:
                dst.write(canonical(dict(snapshot=snap['id'],scope=scope,source_ids={k:v['id'] for k,v in snap['sources'].items()},
                                          panels=snap['panels'],options=options if scope=='EXPERIMENT' else dict(animal=scope))))
        for lang in ('ru','en'):
            title=(('Сравнение животных' if lang=='ru' else 'Animal comparison') if scope=='EXPERIMENT' else scope)
            spec=dict(scope=scope,title=title,language=lang,panels=panels,fields=fields,snapshot=snap['id'],
                      history=history,reference=authority.get('reference'),check_selection=authority.get('CHECK_used_for_selection'),options=options if scope=='EXPERIMENT' else dict(animal=scope),
                      ids={k:v['id'] for k,v in snap['sources'].items()})
            stem=slug+'/'+lang
            (stage/(stem+'.html')).write_text(html(spec),encoding='utf-8')
            jobs.append(dict(stem=stem,data=spec))
            docs.append(dict(scope=scope,language=lang,html=stem+'.html',pdf=stem+'.pdf',
                             panels=[p['id'] for p in panels],fields=len(fields)))
    jobfile=stage/'print-jobs.json'
    jobfile.write_text(json.dumps(jobs,ensure_ascii=False),encoding='utf-8')
    with subprocess.Popen([sys.executable,'-m','czi_route.article_release_print',str(jobfile)],
                          env={**os.environ,'QT_QPA_PLATFORM':'offscreen'}) as child:
        try:
            while child.poll() is None:
                boundary()
                time.sleep(.1)
            require(child.returncode==0,'ARTICLE_RELEASE_PDF')
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait()
    jobfile.unlink()
    for lang in ('ru','en'):
        title='Отчёты четырёх проектов' if lang=='ru' else 'Four-project reports'
        links=[]
        for report in (r for r in docs if r['language']==lang):
            text=report['scope'] if report['scope']!='EXPERIMENT' else ('Сравнение животных' if lang=='ru' else 'Animal comparison')
            links.append(f'<section><h2>{escape(text)}</h2><nav><a href="{report["html"]}">HTML</a><a href="{report["pdf"]}">PDF</a></nav></section>')
        (stage/('index.html' if lang=='ru' else 'index-en.html')).write_text(
            f'<!doctype html><html lang="{lang}"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'<title>{title}</title><link rel="stylesheet" href="report.css"><main><header><small>COMPASS · F08</small>'
            f'<h1>{title}</h1><a href="index.html">RU</a> · <a href="index-en.html">EN</a></header>'+''.join(links)+'</main></html>',encoding='utf-8')
    return docs


def compile_panels(snapshot,scope,options,allrows):
    result=[]
    for i,(key,(src,ru,en,definition)) in enumerate(FAMILIES.items(),1):
        rows=scope_rows(allrows[key],key,scope,options['animals'])
        o=options if scope=='EXPERIMENT' else DEFAULTS
        roster=options['animals'] if scope=='EXPERIMENT' else snapshot['order']
        eligible=[r for r in rows if (key=='coverage' or not r['cohort'] or r['cohort']==o['cohort'])
                  and (not r['target'] or o['target'] in ('ALL',selected_marker(key,r)))]
        if key in ('density','depth','quality','comparison'):
            eligible=[r for r in eligible if (r['domain'],r['region'])==(o['domain'],o['region'])]
        elif key in ('pairs','clusters','shape','strata'):
            eligible=[r for r in eligible if r['region']==o['region']]
        if key=='clusters':
            eligible=[r for r in eligible if r['space']==o['space'] and r['rule']=='UNION_4']
        gate=''
        if key in ('matched','comparison') and scope!='EXPERIMENT':
            gate='EXPERIMENT_SCOPE'
        if key=='fields' and (o['domain'],o['region'])!=('GEOMETRY','D'):
            eligible=[]
            gate='FIELD_SUPPORT_D_GEOMETRY'
        if o['branch']=='COMMON' and (key in MASK_FAMILIES or key in ('background','raw','matched')):
            accepted=[]
            waiting={}
            for r in eligible:
                if (key=='raw' and r['metric']=='WINDOW') or (key=='matched' and r['metric'] not in ('LEFT_DENSITY','RIGHT_DENSITY')):
                    accepted.append(r)
                    continue
                if key=='matched' and (r['region'],r['domain'])!=(o['region'],o['domain']):
                    continue
                reason=common_reason(key,r,snapshot['common'],snapshot.get('classifier_common',{}),o['space'])
                if reason:
                    markers=waiting.setdefault(reason,set())
                    markers.add(LABELS[r['target']] + (' / '+LABELS[r['domain']] if r['domain'] in TARGETS else ''))
                else:
                    accepted.append(r)
            if waiting:
                gate=' | '.join(reason+' · '+', '.join(sorted(markers)) for reason,markers in sorted(waiting.items()))
            eligible=accepted
        positions={animal:i for i,animal in enumerate(roster)}
        eligible.sort(key=lambda r:positions[r['animal']])
        shown=spotlight(key,eligible,scope,options,snapshot['common'])
        if key=='clusters':
            # Keep the assignment denominator and unsupported fits visible for each marker.
            shown=[r for r in eligible if r['metric'] in ('SELECTED','ELIGIBLE','ASSIGNED')]
        detail=[]
        if key=='matched':
            detail=[r for r in eligible if r['metric'] in ('LEFT','RIGHT') or
                    r['metric'] in ('LEFT_DENSITY','RIGHT_DENSITY') and r['region']==o['region'] and r['domain']==o['domain']
                    and (o['branch']=='LOCAL' or common_masks(snapshot['common'],r['target'],r['domain']))]
        elif key=='transfer':
            detail=[r for r in eligible if r['metric'] in TRANSFER_METRICS]
        elif key in ('fields','quality','clusters','pairs'):
            detail=eligible
        elif key in ('factorial','cumulative'):
            detail=[r for r in eligible if r['metric'] in TRANSFER_METRICS]
        displayed={r['row_id']:r for r in shown+detail}
        result.append(dict(detail=detail,gate=gate,id=key,index=i,source=src,ru=ru,en=en,definition={'en':definition,'ru':RU_DEFS[i-1]},
                           animals=roster,displayed=len(displayed),displayed_measured=sum(r['value']!='' for r in displayed.values()),
                           rows=len(rows),observed=sum(r['value']!='' for r in rows),shown=shown,scoped_rows=rows))
    return result


def html(spec):
    esc=lambda x:escape(str(x),quote=True)
    lang=spec['language']
    def words(ru,en):
        return ru if lang=='ru' else en
    title=esc(spec['title'])
    other='en' if lang=='ru' else 'ru'
    items=[f'<!doctype html><html lang="{lang}"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{title} · COMPASS</title><link rel="stylesheet" href="../report.css"><main>',
           '<header><small>COMPASS · F03–F07</small>'+f'<h1>{title}</h1><p>'+
           words('Одна мышь на проект. Разброс по полям описывает одно животное.','One mouse per project. Field variation describes one animal.')+
           f'</p><small>{esc(selection_text(spec["options"],lang))}</small></header>',
           f'<nav><a href="{lang}.pdf">PDF</a><a href="tables.zip">CSV / ZIP</a><a href="figures.json">'+words('Источники графиков','Figure sources')+f'</a><a href="{other}.html">{other.upper()}</a>'+
           f'<a href="../atlas/index-{lang}.html?animal={esc(spec["options"].get("animals",[spec["scope"]])[0])}">'+words('Поля и исходные ID','Fields and original IDs')+'</a>'+
           f'<a href="../../{spec["snapshot"]}/snapshot.json">'+words('Численный снимок','Numerical snapshot')+'</a></nav>']
    items.append('<nav><a href="#fields">'+words('Разброс по полям','Field variation')+
                 '</a><a href="#transfer">'+words('Перенос моделей','Model transfer')+'</a></nav>')
    if spec.get('reference'):
        items.append('<p>'+esc(reference_text(spec,lang))+'</p>')
    if spec['scope']=='EXPERIMENT':
        amplitude={'RANK':'shape','NATIVE':'raw','CALIBRATED':'amplitude'}[spec['options']['amplitude']]
        address='#'+amplitude
        items.append('<p><a href="#density">'+words('Плотность','Density')+'</a> · <a href="'+address+'">'+
                     words('Выбранная шкала интенсивности','Selected intensity scale')+'</a> · <a href="#matched">'+
                     words('Общие режимы','Matched modes')+'</a></p>')
    for p in spec['panels']:
        key=p['id']
        head=f'A{p["index"]:02d}'
        items.append(f'<section id="{key}"><small>{head} · {p["source"]}</small><h2>{esc(p[lang])}</h2><p>{esc(p["definition"][lang])}</p>')
        if p['gate']:
            items.append('<p>'+esc(gate_text(p['gate'],lang))+'</p>')
            if p['gate']=='EXPERIMENT_SCOPE':
                items.append(f'<a href="../experiment/{lang}.html#{key}">'+words('Открыть сравнение','Open comparison')+'</a>')
        if key=='transfer':
            for matrix_title, drawing in transfer_matrices(p['detail'],lang,p['animals']):
                items.append('<h3>'+esc(matrix_title)+'</h3>'+drawing)
        rr=p['shown']
        if key!='transfer' and (key not in ('raw','background','amplitude','matched') or spec['scope']!='EXPERIMENT' and len({r['mode'] for r in rr})<=1):
            items.append(special_chart(key,rr) or chart(rr))
        if rr:
            items.append('<div class="scroll"><table><thead><tr>'+''.join('<th>'+s+'</th>' for s in
                (words('Строка','Row'),words('Значение','Value'),words('Ед.','Unit'),words('Охват','Coverage'),words('Статус','Status')))+'</tr></thead><tbody>')
            for r in rr:
                cov='/'.join(str(r[k]) for k in ('covered','expected')) if r['expected']!='' else '—'
                items.append(f'<tr id="row-{r["row_id"]}"><td>{esc(label(r))}</td><td class="num">{number(r["value"])}</td>'+
                             f'<td>{esc(r["unit"])}</td><td>{cov}</td><td>{esc(caption(r["status"],lang))}</td></tr>')
            items.append('</tbody></table></div>')
        else:
            items.append('<p>'+words('Для выбранного среза нет численных строк.','No numerical rows for the selected scope.')+'</p>')
        if key=='fields' and p['detail']:
            items.append('<p>'+words('D · геометрическая опора. Точки — поля, кольца — объединённые CZI.',
                                     'D · geometric support. Dots show fields, rings show pooled CZI.')+'</p>'+field_variation(p['detail'],lang))
            fields={}
            for r in p['detail']:
                if r['metric']=='FIELD_DENSITY' and r['value']!='':
                    fields.setdefault((r['animal'],r['target']),r)
            if fields:
                items.append('<p>'+words('Первое измеренное поле каждого ряда','First measured field in each series')+'</p><nav>'+
                             ''.join('<a data-field-target="'+esc(t)+'" href="'+esc(atlas_link(r,lang))+'">'+
                                     esc(a+' / '+LABELS[t])+'</a>' for (a,t),r in fields.items())+'</nav>')
        if key=='windows':
            items.append('<details><summary>'+words('Рекомендуемое, центральное и выбранное окна по полям','Recommended, central and selected windows by field')+'</summary><table><thead><tr>'+
                         ''.join('<th>'+x+'</th>' for x in (words('Мышь / поле','Mouse / field'),words('Рекомендуемое','Recommended'),
                         words('Центральное','Central'),words('Выбранное','Selected'),'QC'))+'</tr></thead><tbody>')
            for field in spec['fields']:
                w=field['z_window']
                cells=[field['animal']+' / '+field['scene'],*(planes_text(w[k]) for k in ('recommended','central','selected')),
                       ('?' if field['qc'] is None else '+' if field['qc'] else '−')]
                items.append('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in cells)+'</tr>')
            items.append('</tbody></table></details><a href="field-addresses.csv">'+words('Исходные Z и адреса','Acquired Z and field addresses')+'</a>')
        if key in DETAIL_COLUMNS and p['detail']:
            headers, lines = detail_table(key,p['detail'],lang)
            items.append('<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(c)+'</th>' for c in headers)+'</tr></thead><tbody>')
            for ids, cells in lines:
                items.append('<tr data-row-ids="'+' '.join(ids)+'">'+''.join('<td>'+esc(c)+'</td>' for c in cells)+'</tr>')
            items.append('</tbody></table></div>')
        if key=='matched' and p['detail']:
            items.append('<h3>'+words('Измерения в совпадающих режимах','Measurements in matched modes')+'</h3><div class="scroll"><table>')
            items.append('<tr>'+''.join('<th>'+esc(k)+'</th>' for k in
                (words('Пара','Pair'),words('Животное','Animal'),words('Маркер и режим','Marker and mode'),
                 words('Значение','Value'),words('Поля','Fields')))+'</tr>')
            for r in p['detail']:
                animal=r['animal'] if r['metric'].startswith('LEFT') else r['series']
                cells=[r['animal']+' / '+r['series'],animal,LABELS[r['target']]+' · '+r['mode'][:16],
                       number(r['value'])+' '+r['unit'],r['covered']+'/'+r['expected']]
                items.append('<tr data-row-id="'+r['row_id']+'">'+''.join('<td>'+esc(x)+'</td>' for x in cells)+'</tr>')
            items.append('</table></div>')
        source={'F03':'fields.zip','F04':'photometry.zip','F05':'profiles.zip','F06':'tables.json.gz','F07':'tables.json.gz'}.get(p['source'])
        if source:
            items.append(f'<a href="../../{spec["snapshot"]}/sources/{p["source"]}/{source}">'+words('Исходные таблицы','Source tables')+'</a>')
        items.append(f'<p><a href="{key}.csv">'+words('Точная таблица','Exact table')+f'</a> · {p["observed"]}/{p["rows"]} '+
                     words('строк со значением в точной таблице','rows with a value in the exact table')+'</p></section>')
    items.append('<h2>'+words('Исходные отчёты и таблицы','Original reports and tables')+'</h2>')
    for h in spec['history']:
        dest=h.get('file')
        items.append('<p>'+esc(h['animal'])+' · '+(f'<a href="../../{spec["snapshot"]}/{esc(dest)}">{esc(caption(h["status"],lang))} (ZIP)</a>' if dest else esc(h['status']))+'</p>')
    items.append('<footer><small>SHA-256 '+spec['snapshot']+'</small></footer></main></html>')
    return ''.join(items)
