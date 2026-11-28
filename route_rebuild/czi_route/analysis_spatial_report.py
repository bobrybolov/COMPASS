"""Autonomous spatial report, exact numerical pages and closed ZIP exports."""
from __future__ import annotations

import csv
import html
import io
import json
import shutil
import unicodedata
import uuid
import zipfile
from collections import defaultdict
from pathlib import Path

import numpy as np

from .analysis_contracts import *
from .analysis_spatial_contracts import TABLES, COLORS, TARGET_NAMES, clean, validate_result, validate_plan
from .report_render import safe_json, js_asset

CHAPTERS = ['Обзор', 'Плотность', 'Глубина', 'Соседство', 'Организация', 'Признаки', 'Устойчивость']
ESC = lambda value: html.escape(str(value))


def _snapshot_index(root, verified_result_id):
    """Bind a table read to a strictly verified result, then verify its shards."""
    p = validate_plan(root); folder = Path(root)/'result'
    proof = verify_sealed(read(folder/'commit.json'), 'compass.analysis-commit/1')
    require(proof['kind'] == 'SPATIAL_RESULT' and proof['binding'] == {'plan_id': p['id']}
            and file_hash(folder/'result.json') == proof['files'].get('result.json'),
            'SPATIAL_RESULT', 'Изменился снимок таблиц.')
    result = verify_sealed(read(folder/'result.json'), 'compass.analysis-spatial-result/1')
    require(result['id'] == verified_result_id and result['plan_id'] == p['id'],
            'SPATIAL_RESULT', 'Откройте актуальную версию снимка.')
    return p, result, proof


def _matches(row, spec):
    return (all(not spec.get(k) or row.get(k) == spec[k] for k in
                ('scene_id', 'target', 'domain', 'population', 'representative'))
            and (not spec.get('text') or spec['text'].casefold() in
                 json.dumps(row, ensure_ascii=False, sort_keys=True).casefold()))


def query(root, spec=None, *, verified_result_id=None):
    root = Path(root); spec = dict(spec or {})
    final = (root/'result/commit.json').is_file()
    proof = None
    if verified_result_id:
        require(final, 'SPATIAL_RESULT', 'Подтверждённый результат больше недоступен.')
        p, r, proof = _snapshot_index(root, verified_result_id)
    else:
        p, r = validate_result(root) if final else (validate_plan(root), None)
    table = spec.get('table', 'FIELD_DENSITY')
    require(table in TABLES, 'SPATIAL_TABLE', 'Неизвестная таблица.')
    offset, limit = spec.get('offset', 0), spec.get('limit', 100)
    require(type(offset) is int and offset >= 0 and type(limit) is int and 1 <= limit <= 1000,
            'SPATIAL_PAGE', 'Неверная страница.')
    selected, total = [], 0
    completed = len(p['roster']) if final else len(list((root/'parts').glob('*/observed/commit.json')))
    manifest = r['tables'][table] if r else None
    if proof:
        require(all(proof['files'].get(s['file']) == s['sha256'] for s in manifest['shards']),
                'SPATIAL_RESULT', 'Таблица не относится к подтверждённому результату.')
    def source_rows():
        if final:
            yield from iter_rows(root/'result', manifest); return
        if table == 'HYPOTHESES':
            for h in p['hypotheses']:
                yield dict(h, p_value=None, p_holm=None, reason='PREREGISTERED_NOT_YET_TESTED',
                           minimum_B=p['minimum_formal_B'], family_size=len(p['hypotheses']))
            return
        from .analysis_spatial_workflow import read_part
        for f in sorted((root/'parts').glob('*/*/commit.json'))+sorted((root/'cross-parts').glob('*/commit.json')):
            part = read_part(f.parent, p['id'])
            yield from iter_rows(f.parent, part['tables'][table])
        if table == 'FIELD_DENSITY':
            for unit in p['roster']:
                if not (root/'parts'/unit['key']/'observed/commit.json').is_file():
                    yield dict(unit, unit_key=unit['key'], metric='density', value=None, N=None, V_um3=None,
                               unit='objects/mm3', state='NOT_RUN', reason='OBSERVED_PHASE_NOT_COMMITTED',
                               domain='COMMON_ROI', population='COUNTING', representative='anchor')
    if manifest and not any(spec.get(k) for k in ('scene_id', 'target', 'domain', 'population', 'representative', 'text')):
        selected = list(iter_rows(root/'result', manifest, offset=offset, limit=limit))
        total = manifest['rows']
    else:
        for row in source_rows():
            if not _matches(row, spec): continue
            if offset <= total < offset+limit: selected.append(row)
            total += 1
    from .analysis_spatial_inputs import source_freshness
    return dict(plan_id=p['id'], result_id=r['id'] if r else None, spec=spec, rows=selected,
                total=total, shown=len(selected), source_cohort_id=p['cohort']['id'], filters_modify_cohort=False,
                complete=final, committed_observed_units=completed, expected_units=len(p['roster']),
                source_freshness=(None if proof else source_freshness(root, p, strict=False)),
                verification_scope='PINNED_RESULT_AND_SELECTED_TABLE' if proof else 'FULL_SNAPSHOT')


def inspection(root, key, object_key=None):
    from .analysis_spatial_inputs import load_input
    p = __import__('czi_route.analysis_spatial_contracts', fromlist=['validate_plan']).validate_plan(root)
    require(key in p['inputs'], 'SPATIAL_OBJECT', 'Чужая единица.')
    value, rows, labels, support = load_input(root, key)
    require(value['id'] == p['inputs'][key], 'SPATIAL_INPUT_CHANGED', 'Маски другого снимка.')
    require(value['state'] == 'READY', 'SPATIAL_OBJECT', value.get('reason', 'Нет массива.'))
    chosen = next((r for r in rows if r['object_key'] == object_key), None) if object_key else next(iter(rows), None)
    require(object_key is None or chosen, 'SPATIAL_OBJECT', 'ID отсутствует в этой версии.')
    return dict(unit=value['unit'], result=dict(guard=value['guard'], domains=value['domains']),
                objects=rows, selected=chosen, labels=labels, support=support, native=value['unit'].get('native'),
                tissue=None, tissue_reason='SPATIAL_SUPPORT_IS_OBSERVATION_NOT_TISSUE', portable=True)


def export_csv(root, spec, destination):
    p, r = validate_result(root); table = spec.get('table', 'FIELD_DENSITY')
    require(table in TABLES, 'SPATIAL_TABLE', 'Неизвестная таблица.')
    return _write_csv(p, r, spec, (row for row in iter_rows(Path(root)/'result', r['tables'][table])
                                  if _matches(row, spec)), destination)


def _write_csv(p, r, spec, rows, destination):
    destination = Path(destination); require(not destination.exists(), 'SPATIAL_EXPORT_EXISTS', 'Файл уже есть.')
    if not isinstance(rows, list): rows = list(rows)
    fields = sorted({k for row in rows for k in row})
    data = io.StringIO(); writer = csv.DictWriter(data, fieldnames=fields); writer.writeheader()
    for row in rows:
        writer.writerow({k: json.dumps(v, ensure_ascii=False, sort_keys=True) if isinstance(v, (dict, list))
                         else '' if v is None else v for k, v in row.items()})
    atomic_bytes(destination, data.getvalue().encode('utf-8-sig'))
    selection = sealed(dict(schema='compass.analysis-spatial-csv/1', plan_id=p['id'], result_id=r['id'],
        query={k: v for k, v in spec.items() if k not in ('offset', 'limit')}, rows=len(rows),
        csv_sha256=file_hash(destination), null_policy='EMPTY_WITH_STATE_AND_REASON', display_decimation=False))
    atomic_json(destination.with_suffix(destination.suffix+'.query.json'), selection)
    return selection


def _trace(rows, target, x, y, name=None, *, mode='markers', **extra):
    chosen = [r for r in rows if r.get('target') == target]
    if mode.startswith('lines'):
        chosen.sort(key=lambda row: (row.get(x) is None, row.get(x)))
    return dict(type='scatter', mode=mode, name=name or TARGET_NAMES[target],
                x=[r.get(x) for r in chosen], y=[r.get(y) for r in chosen],
                marker=dict(color=COLORS[target], size=7), line=dict(color=COLORS[target]),
                customdata=chosen, **extra)


def _reference_traces(rows, target, models):
    traces = []
    for model in models:
        refs = sorted((row for row in rows if row.get('model') == model and row.get('radius_um') is not None),
                      key=lambda row: row['radius_um'])
        if not any(row.get('reference_lower') is not None for row in refs):
            continue
        for bound, name in [('reference_lower', '2,5%'), ('reference_upper', '97,5%')]:
            traces.append(dict(type='scatter', mode='lines', name=model+' '+name,
                x=[row['radius_um'] for row in refs], y=[row.get(bound) for row in refs],
                line=dict(dash='dot' if model == 'M0' else 'dash', color=COLORS[target]), customdata=refs))
    return traces


def panels(tables, plan):
    """One active panel at a time; no more than 24 traces, display-only cap."""
    result = []
    indexed = {}
    for name, rows in tables.items():
        bag = defaultdict(list)
        for row in rows:
            bag[(row.get('scene_id'), row.get('target'))].append(row)
        indexed[name] = bag
    primary = [r for r in tables['FIELD_DENSITY'] if r.get('domain') == 'COMMON_ROI'
               and r.get('population') == 'COUNTING' and r.get('representative') == 'anchor'
               and r['metric'] == 'density']
    overview = [r for r in tables['FIELD_DENSITY'] if r.get('metric') == 'pooled_density'
                and r.get('domain') == 'COMMON_ROI' and r.get('population') == 'COUNTING'
                and r.get('representative') == 'anchor' and r.get('cohort') == 'ALL']
    def add(chapter, title, traces, *, scene='ALL', target='ALL', x='', y='', rows=None, coverage_key='value'):
        require(len(traces) <= 24, 'SPATIAL_DISPLAY_SERIES', 'Превышен предел 24 series.')
        rows = rows or []
        coverage = sum(r.get(coverage_key) is not None for r in rows)
        panel_id = identity([chapter, title, scene, target])
        scope = ('ALL' if scene == 'ALL' else
                 'поле в выбранной выборке' if scene in plan['cohort']['included_scenes'] else
                 'поле вне выбранной выборки')
        result.append(dict(chapter=chapter, title=title, scene=scene, target=target,
            id=panel_id,
            traces=clean(traces), layout=dict(title=dict(text=title),
                xaxis=dict(title=dict(text=x), automargin=True),
                yaxis=dict(title=dict(text=y), automargin=True),
                margin=dict(l=95, r=30, t=90, b=130), showlegend=True,
                annotations=[dict(text='Числовых строк '+str(coverage)+' / '+str(len(rows))+' · '+scope+' · COMMON_ROI · n=1',
                                  x=0, y=1.09, xref='paper', yref='paper', showarrow=False, xanchor='left')]),
            query=dict(plan_id=plan['id'], cohort_id=plan['cohort']['id'], domain='COMMON_ROI',
                       scene=scene, target=target, panel_id=panel_id, display_only=True), rows=rows))
    add(0, 'ALL · COMMON_ROI · отношение сумм N/V · biological n=1',
        [dict(type='bar', name=TARGET_NAMES[t], x=[TARGET_NAMES[t]],
              y=[next((r['value'] for r in overview if r['target'] == t), None)],
              marker=dict(color=COLORS[t]), customdata=[next((r for r in overview if r['target'] == t), {})])
         for t in TARGET_NAMES], y='объектов/мм³', rows=overview)
    add(1, 'ALL · COMMON_ROI · плотность полей, не биологические повторы',
        [_trace([{**r, 'field': plan['scene_ids'].index(r['scene_id'])+1} for r in primary], t,
                'field', 'value', hovertemplate='%{customdata.scene_id}<br>%{y} объектов/мм³<extra></extra>')
         for t in TARGET_NAMES], x='Поле · номер в закреплённом реестре', y='объектов/мм³', rows=primary)
    # Scientific PDF has all-field N and V, independently of interactive selectors.
    add(1, 'ALL · COMMON_ROI · N и V, точные знаменатели в строках',
        [_trace(primary, t, 'V_um3', 'N') for t in TARGET_NAMES], x='V наблюдения, мкм³', y='N обнаружений', rows=primary)
    for scene in plan['scene_ids']:
        for target in TARGET_NAMES:
            selected = lambda table: indexed[table].get((scene, target), [])
            d = selected('DEPTH_PROFILE')
            add(2, TARGET_NAMES[target]+' · '+scene+' · acquired Z / COMMON_ROI',
                [_trace(d, target, 'source_z', 'value', mode='lines+markers')],
                scene=scene, target=target, x='Исходный приобретённый Z', y='объектов/мм³', rows=d)
            for field, label, units in (('N', 'Число обнаружений', 'объекты'), ('V_um3', 'Наблюдаемый объём', 'мкм³'),
                                        ('occupancy', 'Заполненность масками', 'доля'),
                                        ('raw_mean_ADU', 'Сохранённый RAW по якорям', 'ADU'),
                                        ('net_mean_ADU', 'Сохранённый net по якорям', 'ADU')):
                if d:
                    add(2, TARGET_NAMES[target]+' · '+scene+' · '+label,
                        [_trace(d, target, 'source_z', field, mode='lines+markers')],
                        scene=scene, target=target, x='Исходный приобретённый Z', y=units, rows=d, coverage_key=field)
            n = [r for r in selected('NEIGHBOURS') if r['metric'] == 'nearest_distance']
            add(3, TARGET_NAMES[target]+' · '+scene+' · ближайший сосед и доказанный край',
                [_trace(n, target, 'clearance_um', 'value')], scene=scene, target=target,
                x='Расстояние до Wᶜ, мкм', y='Сосед, мкм', rows=n)
            near = selected('NEIGHBOURHOODS')
            for other in sorted({r.get('target_channel') for r in near if r.get('target_channel')}):
                for metric, units in (('G', 'доля'), ('eta_um3', 'объектов/мкм³'), ('enrichment', 'безразмерно')):
                    rows = [r for r in near if r.get('target_channel') == other and r['metric'] == metric]
                    if not rows: continue
                    traces = [_trace([r for r in rows if r['link_variant'] == variant], target,
                        'radius_um', 'value', title, mode='lines+markers')
                        for variant, title in [('ALL_OBJECTS', 'Наблюдаемое'),
                                               ('EXCLUDE_SOMA_NUCLEUS', 'Диагностика: без связанных пар')]
                        if any(r['link_variant'] == variant for r in rows)]
                    code = 'cross:'+target+'->'+other+':'+metric
                    refs = [r for r in indexed['SIMULATION_SUMMARY'].get((scene, '488_soma'), []) if r['metric'] == code]
                    traces += _reference_traces(refs, target, plan['configuration']['models'])
                    add(3, TARGET_NAMES[target]+' → '+TARGET_NAMES[other]+' · '+scene+' · '+metric,
                        traces, scene=scene, target=target, x='r, мкм', y=units, rows=rows)
            for metric in ('G', 'K', 'g', 'F', 'Az', 'cos2theta'):
                c = [r for r in selected('DIRECTIONAL' if metric in ('Az', 'cos2theta') else 'SPATIAL_CURVES') if r['metric'] == metric]
                traces = [_trace(c, target, 'radius_um', 'value', 'Наблюдаемое '+metric, mode='lines+markers')]
                traces += _reference_traces([r for r in selected('SIMULATION_SUMMARY') if r['metric'] == metric],
                                            target, plan['configuration']['models'])
                add(4, TARGET_NAMES[target]+' · '+scene+' · '+metric+' · референс модели', traces,
                    scene=scene, target=target, x='r, мкм', y='мкм³' if metric == 'K' else 'безразмерно', rows=c)
            m = selected('MARK_ASSOCIATION')
            for metric, y in [('mark_environment_spearman', 'Spearman'), ('rank_semivariogram', 'Вариограмма рангов²')]:
                traces = []
                for mark in sorted({r['mark'] for r in m}):
                    rows = [r for r in m if r['mark'] == mark and r['metric'] == metric]
                    traces.append(_trace(rows, target, 'radius_um', 'value', mark, mode='lines+markers'))
                add(5, TARGET_NAMES[target]+' · '+scene+' · '+y,
                    traces, scene=scene, target=target, x='r, мкм', y=y, rows=[r for r in m if r['metric'] == metric])
            maps = selected('LOCAL_MAPS')
            for size in (25., 12.5, 50.):
                mm = [r for r in maps if r['map_size_um'] == size]
                nx = max((r['ix'] for r in mm), default=-1)+1
                ny = max((r['iy'] for r in mm), default=-1)+1
                zz = [[None for _ in range(nx)] for _ in range(ny)]
                custom = [[None for _ in range(nx)] for _ in range(ny)]
                for row in mm:
                    zz[row['iy']][row['ix']] = row['value']; custom[row['iy']][row['ix']] = row
                xe = sorted({x for row in mm for x in (row['lower_xyz_um'][0], row['upper_xyz_um'][0])})
                ye = sorted({y for row in mm for y in (row['lower_xyz_um'][1], row['upper_xyz_um'][1])})
                add(1, TARGET_NAMES[target]+' · '+scene+' · XY '+str(size)+' мкм · фактический V',
                    [dict(type='heatmap', name=TARGET_NAMES[target], x=xe, y=ye, z=zz,
                          colorscale=[[0, '#f7f9fc'], [1, COLORS[target]]],
                          colorbar=dict(title='объектов/мм³'), customdata=custom,
                          hoverongaps=False)], scene=scene, target=target, x='X, мкм', y='Y, мкм', rows=mm)
    for kind, label in [('CZI', 'одного CZI'), ('SCENE', 'одной сцены')]:
        stability = [r for r in tables['STABILITY'] if r['metric'] == 'leave_one_out_density_delta'
                     and r['removed_kind'] == kind and r['cohort'] == 'ALL']
        add(6, 'ALL · COMMON_ROI · влияние '+label,
            [_trace(stability, t, 'removed_id', 'value') for t in TARGET_NAMES],
            x='Исключение для диагностики', y='Δ плотности, объектов/мм³', rows=stability)
    return result


def create_report(root, *, boundary=lambda: None):
    root = Path(root); p, r = validate_result(root); folder = root/'report'
    if (folder/'commit.json').exists():
        verify_commit(folder, binding=dict(result_id=r['id']), kind='SPATIAL_REPORT')
        return folder/'report.html'
    staging = root/'.report-building'
    if staging.exists():
        previous = read(staging/'building.json')
        require(previous == dict(result_id=r['id']), 'SPATIAL_REPORT_CHANGED', 'Чужой незавершённый отчёт.')
        shutil.rmtree(staging)
    folder = staging; folder.mkdir(); atomic_json(folder/'building.json', dict(result_id=r['id']))
    assets = folder/'assets'; assets.mkdir()
    atomic_bytes(assets/'plotly.js', js_asset().encode())
    tables = {n: list(iter_rows(root/'result', m)) for n, m in r['tables'].items()}
    views = panels(tables, p); index = []; figure_folder = folder/'panels'; figure_folder.mkdir(exist_ok=True)
    for i, panel in enumerate(views):
        boundary(); name = 'panels/'+format(i, '05d')+'.js'
        atomic_bytes(folder/name, ('window.compassSpatialPanel='+safe_json(panel)+';').encode())
        index.append({k: panel[k] for k in ('id', 'chapter', 'title', 'scene', 'target')})
        index[-1]['path'] = name
    table_folder = folder/'numbers'; table_folder.mkdir(exist_ok=True)
    catalog = {}
    for name in TABLES:
        boundary(); rows = tables[name]; pages = []
        _write_csv(p, r, dict(table=name), rows, table_folder/(name+'.csv'))
        for start in range(0, max(1, len(rows)), 250):
            page = name+'-'+format(start//250, '05d')+'.html'; pages.append(page)
            shown = rows[start:start+250]; headers = sorted({k for row in shown for k in row})
            body = '<h1>'+name+'</h1><p>Точные строки '+str(start)+'–'+str(min(start+250, len(rows)))+' из '+str(len(rows))+'.</p>'
            body += '<a href="'+name+'.csv">Полный CSV</a> · <a href="../report.html">Отчёт</a>'
            body += '<table><tr>'+''.join('<th>'+ESC(k)+'</th>' for k in headers)+'</tr>'
            for row in shown:
                body += '<tr>'+''.join('<td>'+ESC(json.dumps(row.get(k), ensure_ascii=False) if isinstance(row.get(k), (list, dict))
                                                else '—' if row.get(k) is None else row.get(k))+'</td>' for k in headers)+'</tr>'
            body += '</table>'
            if start: body += '<a href="'+name+'-'+format(start//250-1, '05d')+'.html">Предыдущие</a> '
            if start+250 < len(rows): body += '<a href="'+name+'-'+format(start//250+1, '05d')+'.html">Следующие</a>'
            atomic_bytes(table_folder/page, ('<!doctype html><meta charset="utf-8"><style>body{font:14px sans-serif}table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:5px;max-width:380px;overflow-wrap:anywhere}</style>'+body).encode())
        catalog[name] = dict(rows=len(rows), pages=pages, CSV=name+'.csv')
    css = 'body{font:15px sans-serif;color:#183047;margin:24px}nav,.filters{display:flex;gap:8px;flex-wrap:wrap;align-items:center}button,select{padding:8px}button[aria-pressed=true]{background:#174b67;color:white}#selector{max-width:100%;width:100%}#plot{height:510px}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:300px;overflow:auto}.note{background:#f3f6fa;padding:14px}table{border-collapse:collapse;font-size:11px}td,th{border:1px solid #ccd5df;padding:5px;overflow-wrap:anywhere}tr{break-inside:avoid}@media print{nav,.filters,select,button{display:none}pre{max-height:none}#plot{height:420px}h2{break-before:page}h2:first-of-type{break-before:auto}thead{display:table-header-group}}'
    header = '<h1>COMPASS · Локальный пространственный анализ</h1><p>'+ESC(p['project_id'])+' · biological n=1 · '+str(len(p['scene_ids']))+' сцен / '+str(len(p['roster']))+' единиц.</p>'
    scope = 'Только наблюдаемые показатели; условные модели не рассчитывались.' if not p['configuration']['B'] else 'Модели '+', '.join(p['configuration']['models'])+' · B='+str(p['configuration']['B'])+' · '+('формальный условный тест' if p['configuration']['mode']=='FORMAL_CONDITIONAL' else 'исследовательские референсы')+'.'
    header += '<p class="note">COMMON_ROI · числовые плотности '+str(r['summary']['main_density_numeric'])+' / '+str(len(p['roster']))+' · выборка '+ESC(p['cohort']['kind'])+' ('+str(r['summary']['included_scenes'])+' сцен). '+ESC(scope)+' Обнаружения относятся к отдельным полям. Референсный диапазон модели — не биологический доверительный интервал.</p>'
    numerical = '<h2>Полные численные страницы</h2>'+''.join('<p><a href="numbers/'+v['pages'][0]+'">'+n+'</a> · '+str(v['rows'])+' строк · <a href="numbers/'+n+'.csv">CSV</a></p>' for n, v in catalog.items())
    technical = '<h2>Техническое приложение</h2><p>План '+p['id']+'; результат '+r['id']+'.</p><pre>'+ESC(json.dumps(dict(recipe=p['recipe'], runtime=p['runtime'], configuration=p['configuration'], summary=r['summary'], limitations=r['limitations']), ensure_ascii=False, indent=2))+'</pre>'
    script = '''const INDEX=INDEX_DATA;let current=0,serial=0,chapter=0;window.compassSpatialReady=false;
const selector=document.getElementById('selector'), scene=document.getElementById('scene'), channel=document.getElementById('channel'), nav=[...document.querySelectorAll('nav button')];
function option(select,value,label){const o=document.createElement('option');o.value=value;o.textContent=label;select.append(o)}
for(const id of new Set(INDEX.map(p=>p.scene)))if(id!=='ALL')option(scene,id,id);
for(const [id,label] of Object.entries(TARGETS))option(channel,id,label);
window.compassSpatialLoad=function(i){current=+i;const request=++serial,index=current;selector.value=current;window.compassSpatialReady=false;const s=document.createElement('script');s.src=INDEX[current].path;s.onload=()=>{const p=window.compassSpatialPanel;s.remove();if(request!==serial||p.id!==INDEX[index].id)return;window.compassSpatialActivePanel=p;window.compassSpatialSelection=p.query;Plotly.react('plot',p.traces,p.layout,{responsive:true,displaylogo:false}).then(()=>{if(request!==serial)return;window.compassSpatialReady=true;document.getElementById('plot').removeAllListeners?.('plotly_click');document.getElementById('plot').on('plotly_click',e=>{const row=e.points[0].customdata;document.getElementById('detail').textContent=JSON.stringify(row,null,2);if(window.compassHost)location.href='compass-analysis://selection/'+encodeURIComponent(JSON.stringify(row))})})};document.head.append(s)};
function choices(){selector.replaceChildren();nav.forEach(b=>b.setAttribute('aria-pressed',String(+b.dataset.chapter===chapter)));
for(let i=0;i<INDEX.length;i++){const p=INDEX[i];const global=chapter===0||chapter===6;if(p.chapter===chapter&&(!scene.value||global||p.scene===scene.value)&&(!channel.value||p.target==='ALL'||p.target===channel.value))option(selector,i,p.title)}
if(selector.options.length){selector.disabled=false;document.getElementById('empty').hidden=true;compassSpatialLoad(selector.value)}else{serial++;selector.disabled=true;window.compassSpatialReady=false;Plotly.purge('plot');document.getElementById('empty').hidden=false}
}
selector.onchange=()=>compassSpatialLoad(selector.value);scene.onchange=choices;channel.onchange=choices;nav.forEach(b=>b.onclick=()=>{chapter=+b.dataset.chapter;choices()});choices();'''.replace('INDEX_DATA', safe_json(index)).replace('TARGETS', safe_json(TARGET_NAMES))
    filters = '<p class="filters"><label>Сцена <select id="scene"><option value="">Все</option></select></label><label>Канал <select id="channel"><option value="">Все</option></select></label></p><p><select id="selector" aria-label="Показатель"></select></p><p id="empty" hidden>Для этого фильтра нет панели. Полные строки и причины доступны ниже.</p>'
    html_text = '<!doctype html><html lang="ru"><meta charset="utf-8"><title>COMPASS · Пространственный анализ</title><style>'+css+'</style><script src="assets/plotly.js"></script><body>'+header+'<nav>'+''.join('<button data-chapter="'+str(i)+'">'+title+'</button>' for i, title in enumerate(CHAPTERS))+'</nav>'+filters+'<div id="plot"></div><pre id="detail">Клик по точке открывает точную строку.</pre>'+numerical+technical+'<script>'+script+'</script></body></html>'
    atomic_bytes(folder/'report.html', html_text.encode())
    # Print profile deliberately includes all-field overview, N/V, density and
    # influence, plus the complete field and channel roster and hypothesis family.
    pdf_panels = [v for v in views if v['scene'] == 'ALL']
    pdf_body = header
    for i, panel in enumerate(pdf_panels):
        pdf_body += '<h2>'+ESC(panel['title'])+'</h2><div id="pdf'+str(i)+'" style="height:420px"></div>'
    for table_name, fields in [('FIELD_DENSITY', ['scene_id', 'target', 'domain', 'N', 'V_um3', 'value', 'state', 'reason']),
                               ('HYPOTHESES', ['scene_id', 'target', 'model', 'metric', 'state', 'reason', 'p_value', 'p_holm'])]:
        rows = tables[table_name]
        if table_name == 'FIELD_DENSITY': rows = [row for row in rows if row.get('domain') == 'COMMON_ROI' and row.get('population', 'COUNTING') == 'COUNTING' and row.get('representative', 'anchor') == 'anchor']
        pdf_body += '<h2>'+table_name+' · полный реестр</h2><table><thead><tr>'+''.join('<th>'+k+'</th>' for k in fields)+'</tr></thead><tbody>'
        for row in rows: pdf_body += '<tr>'+''.join('<td>'+ESC('—' if row.get(k) is None else row[k])+'</td>' for k in fields)+'</tr>'
        pdf_body += '</tbody></table>'
    pdf_body += numerical+technical
    pdf_js = 'const panels='+safe_json(pdf_panels)+';window.compassSpatialPrintReady=false;(async()=>{try{for(let i=0;i<panels.length;i++){const p=panels[i];await Plotly.newPlot("pdf"+i,p.traces,p.layout,{staticPlot:true,responsive:false})}await document.fonts.ready;window.compassSpatialPrintReady=true}catch(e){window.compassSpatialPrintError=String(e)}})()'
    atomic_bytes(folder/'print.html', ('<!doctype html><meta charset="utf-8"><style>'+css+'</style><script src="assets/plotly.js"></script>'+pdf_body+'<script>'+pdf_js+'</script>').encode())
    manifest = sealed(dict(schema='compass.analysis-spatial-report/1', result_id=r['id'], plan_id=p['id'],
        renderer='SPATIAL_OFFLINE_2', panels=index, numerical_tables=catalog,
        simultaneous_series_limit=24, PDF_profile='FIXED_ALL_FIELD_SUMMARY_FULL_TECHNICAL_APPENDIX',
        input_scenes=len(p['scene_ids']), input_units=len(p['roster']), source_cohort=p['cohort']['id']))
    atomic_json(folder/'report.json', manifest)
    files = [str(f.relative_to(folder)) for f in folder.rglob('*') if f.is_file() and f.name != 'commit.json']
    commit(folder, files, binding=dict(result_id=r['id']), kind='SPATIAL_REPORT')
    folder.rename(root/'report')
    return root/'report/report.html'


def export_bundle(root, destination, *, boundary=lambda: None):
    root, destination = Path(root), Path(destination)
    p, r = validate_result(root)
    require(not destination.exists() and not destination.resolve().is_relative_to(root.resolve()),
            'SPATIAL_EXPORT_EXISTS', 'ZIP должен быть новым файлом вне каталога запуска.')
    create_report(root, boundary=boundary)
    files = sorted(f for f in root.rglob('*') if f.is_file() and not f.is_symlink()
                   and f.name not in ('owner.lock',) and not f.name.endswith('.partial'))
    paths, index = set(), {}
    temporary = destination.with_name('.'+destination.name+'.partial')
    require(not temporary.exists(), 'SPATIAL_EXPORT_EXISTS', 'Сначала сверяйте прежний незавершённый экспорт.')
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            for f in files:
                boundary(); name = str(f.relative_to(root)); collision = unicodedata.normalize('NFC', name).casefold()
                require(collision not in paths, 'SPATIAL_PATH_COLLISION', 'Несовместимые переносимые имена.')
                paths.add(collision); b = file_binding(f); index[name] = dict(sha256=b['sha256'], bytes=b['bytes'])
                archive.write(f, name)
            archive.writestr('BUNDLE.json', canonical(sealed(dict(schema='compass.analysis-spatial-bundle/1',
                plan_id=p['id'], result_id=r['id'], files=index, biological_n=1, offline=True,
                original_sources_required_for_numeric_view=False, resumable_without_original_authority=False))))
        temporary.replace(destination)
    except BaseException:
        temporary.unlink(missing_ok=True); raise
    return dict(path=str(destination), sha256=file_hash(destination), bytes=destination.stat().st_size,
                plan_id=p['id'], result_id=r['id'])


def import_bundle(archive, destination, *, maximum_MiB=8192, boundary=lambda: None):
    destination = Path(destination)
    require(not destination.exists(), 'SPATIAL_IMPORT_EXISTS', 'Нужна новая папка снимка.')
    temporary = destination.with_name('.'+destination.name+'.importing')
    require(not temporary.exists(), 'SPATIAL_IMPORT_EXISTS', 'Сверьте прежний импорт.')
    temporary.mkdir(parents=True)
    container = temporary
    try:
        with zipfile.ZipFile(archive) as z:
            names = z.namelist()
            normalized = [unicodedata.normalize('NFC', n).casefold() for n in names]
            require(len(names) == len(set(names)) == len(set(normalized)) and 'BUNDLE.json' in names
                    and sum(i.file_size for i in z.infolist()) <= maximum_MiB*1024**2,
                    'SPATIAL_IMPORT_BUDGET', 'Повреждён или превышен бюджет пакета.')
            bundle = verify_sealed(json.loads(z.read('BUNDLE.json')), 'compass.analysis-spatial-bundle/1')
            require(set(names) == set(bundle['files']) | {'BUNDLE.json'}, 'SPATIAL_BUNDLE', 'Нарушен состав ZIP.')
            plan = verify_sealed(json.loads(z.read('plan.json')), 'compass.analysis-spatial-plan/1')
            require(str(uuid.UUID(plan['run_id'])) == plan['run_id'], 'SPATIAL_BUNDLE', 'Неверный ID запуска.')
            temporary = container/plan['run_id']; temporary.mkdir()
            for name, expected in bundle['files'].items():
                boundary(); path = inside(temporary, name); info = z.getinfo(name)
                require(info.file_size == expected['bytes'] and (info.external_attr >> 16) & 0o170000 != 0o120000,
                        'SPATIAL_BUNDLE', 'Неверный файл пакета.')
                path.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, path.open('wb') as out: shutil.copyfileobj(src, out, 1024**2)
                require(file_hash(path) == expected['sha256'], 'SPATIAL_BUNDLE', 'Контрольная сумма не совпала.')
        # The immutable run ID is part of the contract; destination is a parent,
        # not an arbitrary renaming of the run itself.
        p = verify_sealed(read(temporary/'plan.json'), 'compass.analysis-spatial-plan/1')
        pp, rr = validate_result(temporary)
        require(pp['id'] == bundle['plan_id'] and rr['id'] == bundle['result_id'], 'SPATIAL_BUNDLE', 'Чужой результат.')
        final = destination/p['run_id']
        atomic_json(container/'IMPORTED.json', dict(plan_id=pp['id'], result_id=rr['id'], run=str(final), read_only=True))
        container.rename(destination)
        return final
    except BaseException:
        if container.exists(): shutil.rmtree(container)
        raise
