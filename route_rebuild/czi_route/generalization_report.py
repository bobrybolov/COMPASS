"""Immutable planning report. Accuracy rows stay null until a future qualified executor."""
from __future__ import annotations

import html
from .core import canonical
from .experiment_report import safe_json, csv_bytes

REASONS = {
    'PROJECT_OR_BIOLOGICAL_ID_UNMAPPED': 'Не зарегистрирован проект или биологический образец',
    'TRAIN_SUPPORT_UNKNOWN': 'Доступность TRAIN неизвестна',
    'CHECK_SUPPORT_UNKNOWN': 'Доступность CHECK неизвестна',
    'INSUFFICIENT_GROUP_TRAIN_SUPPORT': 'Не хватает TRAIN в одной из внутренних групп',
    'NO_CHECK_GT': 'Нет CHECK GT',
    'OUTER_PROJECT_ALIAS_LEAK': 'Алиас исключённого образца попал в TRAIN',
    'GLOBAL_CHECK_IN_TRAIN': 'CHECK попал в TRAIN через источник или алиас',
    'REFERENCE_FIT_OVERLAP': 'Эталон использовал исключённый проект',
    'REUSED_DEVELOPMENT_TEST': 'CHECK уже использовался при разработке',
    'TEST_USE_HISTORY_UNKNOWN': 'История использования CHECK неизвестна',
    'INCOMPLETE_TRAIN_TILE_MANIFEST': 'Неизвестен полный состав valid tiles TRAIN',
    'GT_ARRAYS_NOT_VERIFIED': 'Массивы GT этим модулем не проверены',
    'O06_NORMALIZATION_UNRESOLVED': 'O06: профиль нормализации не определён',
    'O15_ROUTE_NOT_QUALIFIED': 'Маршрут сегментации не квалифицирован',
    'REFERENCE_FIT_NOT_EXECUTED': 'Fold-эталон не сформирован',
    'GROUP_TRAINING_AND_RESEARCH_EVALUATION_NOT_IMPLEMENTED': 'Групповое обучение и оценка ещё не подключены',
}
STATES = {'SYN_PLAN_CHECKED': 'SYN: план проверен', 'BLOCKED': 'План ограничен',
          'NOT_IMPLEMENTED': 'Исполнитель не подключён', 'NOT_RUN': 'Не выполнялось'}


def reason_text(reasons):
    return '; '.join(REASONS.get(v, v) for v in reasons)


def overview(data):
    title = html.escape(data['title'])
    synthetic = data['catalog']['data_origin'] == 'SYNTHETIC_PLANNING_METADATA'
    notice = ('SYN · виртуальные сведения о доступности и tiles; реальных образцов и новых аннотаций 0.'
              if synthetic else 'Реестр сведений о данных · UNKNOWN не равен отсутствию или нулю.')
    if data['experiment_scope'] == 'SYNTHETIC_DEMONSTRATION' and not synthetic:
        notice = 'SYN-источник P12 · доступность TRAIN/CHECK UNKNOWN; реальных биологических образцов0.'
    return '''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>'''+title+'''</title><style>
body{font:16px system-ui,sans-serif;margin:0;background:#f2f5fa;color:#182c45}header,main{max-width:1220px;margin:auto;padding:24px}header{background:white;border-bottom:3px solid #3477ad}h1{font-size:27px}.note{background:#fff0ce;padding:15px;border-radius:6px}select,input{padding:9px;margin:4px}table{border-collapse:collapse;width:100%;background:white}th,td{padding:10px;border-bottom:1px solid #d1dceb;text-align:left;vertical-align:top}td.blocked{background:#ffecdf}td.syn{background:#e1f1ef}tr{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:white;padding:15px}.scroll{overflow:auto;max-height:470px}.stats{display:flex;gap:16px;flex-wrap:wrap}.stats>div{background:white;padding:15px}
</style><header><h1>'''+title+'''</h1><p class="note">'''+notice+'''<br>Исследование процедуры отдельно от точного checkpoint и общего продуктового C. Ни folds, ни сцены не увеличивают biological n.</p><p>План '''+html.escape(data['id'])+''' · P19/0.3 · неизменяемый снимок</p><p>Просмотр и экспорт не запускают обучение, применение моделей или чтение GT-массивов.</p></header><main>
<div class="stats"><div>14 внешних сценариев</div><div>42 внешних + 84 внутренних = 126 номинальных обучений</div><div>Фактических обучений: 0 · Моделей: 0 · Accuracy: NOT_RUN</div></div>
<p>7 / 6 / 4 проекта TRAIN для LOPO / LOTO / LOEO. Две внутренние группы не пересекаются по проектам; CHECK не участвует в градиентах и выборе параметров. Все плановые модели должны быть frozen до открытия CHECK-результатов.</p>
<label>Представление <select id="view"></select></label><label>Канал <select id="target"><option value="488_soma">AF488 · сомы</option><option value="647_soma">AF647 · сомы</option><option value="DAPI_nucleus">DAPI · все ядра</option></select></label><label>Поиск <input id="query" placeholder="Сценарий, проект, причина"></label>
<h2 id="title"></h2><p id="reason"></p><div class="scroll"><table><thead id="head"></thead><tbody id="rows"></tbody></table></div><p id="coverage"></p><h2>Происхождение и состав</h2><pre id="detail">Выберите строку. Для ячейки доступны обе inner-группы, роли, M и точные веса tiles.</pre>
<h2>Границы выводов</h2><p>Проверка метаданных не подтверждает научную готовность GT/моделей. Предобучение: UNKNOWN. Сведения SYN не заменяют реальные данные. Старое использование CHECK сохраняется; повторный freeze его не стирает. Отсутствие входа или сбой не являются AP=0.</p><p>LOPO/LOTO/LOEO используют одни восемь n и пересекающиеся TRAIN; без fold-wise SEM/CI и биологических p-values. Перенос процедуры не является независимой проверкой точных финальных весов C. Недостающие модели не обучаются ради заполнения transfer matrix.</p></main>
<script>const DATA='''+safe_json(data)+''';
const $=id=>document.getElementById(id);
for(const c of DATA.charts){const e=document.createElement('option');e.value=c.id;e.textContent=c.id+' · '+c.title_ru+' · '+c.binding_state;$('view').append(e)}
const names={scenario_id:'Сценарий',target:'Канал',train_cells:'TRAIN · ячейки',excluded_cells:'Исключены',metadata_status:'Метаданные',runtime_status:'Исполнение',reasons:'Причины',M:'M только из outer TRAIN',train_project_ids:'TRAIN проекты',excluded_project_ids:'Исключённые проекты',inner_groups:'Внутренние группы',checkpoint_hash:'Checkpoint',state:'Состояние',AP50:'AP50',AP75:'AP75'};
function text(v){if(v===null)return 'UNKNOWN';if(Array.isArray(v))return v.join('; ');if(typeof v==='object')return JSON.stringify(v);return DATA.status_labels[v]||String(v)}
function render(){const c=DATA.charts.find(x=>x.id===$('view').value),t=$('target').value,q=$('query').value.toLocaleLowerCase();let rows=[];$('title').textContent=c.title_ru;$('reason').textContent=c.rules+' · '+(c.id==='E21'?'Запланированные составы; модели ещё не обучены':c.id==='E31'?'План содержит42ячейки; обучение не выполнялось':'Нет квалифицированных исследовательских предсказаний');
if(c.id==='E21')rows=DATA.cells.filter(x=>x.target===t).map(x=>({scenario_id:x.scenario_id,train_project_ids:x.train_project_ids,excluded_project_ids:x.excluded_project_ids,inner_groups:x.inner_groups,checkpoint_hash:null,state:'PLANNED_MEMBERSHIP_ONLY'}));
if(c.id==='E31')rows=DATA.cells.filter(x=>x.target===t).map(x=>({scenario_id:x.scenario_id,target:x.target,train_cells:x.train_cells,excluded_cells:x.excluded_cells,metadata_status:x.metadata_status,runtime_status:x.runtime_status,reasons:x.reasons.map(k=>DATA.reason_labels[k]||k),M:x.M}));
if(c.id==='E22')rows=DATA.transfer_matrix.filter(x=>x.target===t);
rows=rows.filter(r=>JSON.stringify(r).toLocaleLowerCase().includes(q));$('head').replaceChildren();$('rows').replaceChildren();const keys=[...new Set(rows.flatMap(r=>Object.keys(r)))],tr=document.createElement('tr');for(const k of keys){const e=document.createElement('th');e.textContent=names[k]||k;tr.append(e)}$('head').append(tr);
for(const r of rows){const tr=document.createElement('tr');for(const k of keys){const td=document.createElement('td');td.textContent=text(r[k]);if(k==='metadata_status')td.className=r[k]==='BLOCKED'?'blocked':'syn';tr.append(td)}tr.onclick=()=>{$('detail').textContent=JSON.stringify(DATA.cells.find(x=>x.scenario_id===r.scenario_id&&x.target===t)||r,null,2)};$('rows').append(tr)}
$('coverage').textContent=rows.length+' строк показано · 42 ожидаемых target-ячейки, 72 ожидаемых project-outcomes; численных accuracy-результатов 0';$('detail').textContent='Выберите строку для подробностей.';}
$('view').value='E31';$('view').onchange=render;$('target').onchange=render;$('query').oninput=render;render();
</script></html>'''


def report_files(data):
    files = {'generalization_plan.json': canonical(data)+b'\n',
             'generalization_scenario_registry.json': canonical(data['scenarios'])+b'\n',
             'availability.json': canonical(data['catalog'])+b'\n',
             'model_training_provenance.json': canonical(data['catalog']['model_registrations'])+b'\n',
             'leakage_audit.json': canonical([dict(scenario_id=c['scenario_id'], target=c['target'], **c['leakage_audit']) for c in data['cells']])+b'\n',
             'heldout_project_predictions_manifest.json': canonical(dict(state='NOT_RUN', predictions=[], expected_project_outcomes=data['expected_project_outcomes']))+b'\n',
             'transfer_matrix.json': canonical(data['transfer_matrix'])+b'\n',
             'generalization_coverage.json': canonical(data['coverage'])+b'\n',
             'generalization_subgroup_metrics.jsonl': b'',
             'generalization_report.html': overview(data).encode(),
             'scenario_target_cells.csv': csv_bytes([dict(scenario_id=c['scenario_id'], target=c['target'],
                 metadata_status=c['metadata_status'], runtime_status=c['runtime_status'], M=c['M'],
                 train_cells=c['train_cells'], excluded_cells=c['excluded_cells'], reasons=c['reasons']) for c in data['cells']]),
             'generalization_project_summary.jsonl': b''.join(canonical(row)+b'\n' for row in data['expected_project_outcomes'])}
    files['generalization_metrics.jsonl'] = b''.join(canonical(dict(**r, metric_id=m['id'], unit=m['unit']))+b'\n'
        for r in data['expected_project_outcomes'] for m in data['metric_dictionary'])
    return files
