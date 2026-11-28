"""P09 presentation and provenance. JSON remains machine-readable and versioned."""
from __future__ import annotations
import html
import os
from pathlib import Path
from urllib.parse import quote

from .core import atomic_json, atomic_bytes
from .datasets import inside

TARGET_NAMES={'488_soma':'AF488 · сомы','647_soma':'AF647 · сомы','DAPI_nucleus':'DAPI · все ядра'}
ROLE_NAMES={'ENGINEERING_APPLY_NOT_TRAIN_OR_CHECK':'Новые искусственные данные',
            'OTHER_PROJECT_SCENE':'Сцена проекта','TRAIN_DEVELOPMENT':'TRAIN · разработка',
            'CHECK_DEVELOPMENT':'CHECK · контрольная сцена'}
STATE_NAMES={'PENDING':'Ожидает запуска','RUNNING':'Выполняется','PAUSED':'Приостановлено',
             'CANCELLED':'Отменено','DONE':'Завершено','BLOCKED':'Заблокировано','FAILED':'Ошибка',
             'PARTIAL':'Завершено частично','COMPLETE':'Завершено','COMPLETE_WITH_FLAGS':'Завершено с замечаниями',
             'WAITING_STORAGE':'Ожидает свободного места','RECOVERY_BLOCKED':'Требуется сверка исхода',
             'LIMIT_RESOURCES':'Достигнут лимит ресурсов','LIMIT_WALL_TIME':'Истёк срок версии'}
REASONS={'MISSING_TARGET_SPECIFIC_FINAL_MODEL':'Нет целевой дообученной модели','MISSING_SOURCE_CHANNEL':'Нет исходного канала',
 'BLOCKED_NORMALIZATION_DEGENERATE':'Постоянный сигнал: диапазон нормализации вырожден',
 'BLOCKED_NORMALIZATION_PROFILE':'Полный профиль нормализации O06 не зафиксирован',
 'O15_ROUTE_NOT_QUALIFIED':'3D-профиль O15 не квалифицирован','MISSING_OR_STALE_COMMON_WINDOW':'Нужно актуальное общее Z-окно',
 'WAITING_UPSTREAM_P05_PREPARATION':'Ожидает подготовки W по P05','PREPARATION_LINEAGE_INCOMPLETE':'Неполное происхождение подготовки',
 'PREPARATION_BINDING_MISMATCH':'Подготовка не соответствует сцене','PREDICTION_GRID_NOT_QUALIFIED':'Сетка применения не квалифицирована',
 'TOUCHES_CORE_BOUNDARY':'Объект касается границы выбранного окна','TOUCHES_CONTEXT_BOUNDARY':'Объект касается границы контекста',
 'TOUCHES_XY_BOUNDARY':'Объект у края кадра','SOURCE_TRUNCATION_CANDIDATE':'Возможно усечение исходным стеком',
 'INSUFFICIENT_OBSERVED_HALO':'Недостаточно наблюдаемых соседних слоёв','VALID_EMPTY_PREDICTION':'Корректный пустой результат',
 'APPLICATION_INPUT_CHANGED':'Изменился исходный W/support','APPLICATION_MODEL_CHANGED':'Изменились веса или отчёт модели',
 'PREDICTION_INTEGRITY_FAILED':'Не пройдена проверка сохранённого результата','APPLICATION_OUTCOME_UNKNOWN':'Исход прежней попытки не подтверждён'}

def reason_text(code):return REASONS.get(code,code)
def state_text(code):return STATE_NAMES.get(code,code)
def z_text(values):
 if not values:return 'не определено'
 return str(values[0]+1) if len(values)==1 else f'{values[0]+1}–{values[-1]+1} ({len(values)} слоёв)'

def build_report(root,plan,status):
 root=Path(root);project=root.parent.parent
 payload={'schema':plan['schema'],'report_revision':2,'run_id':root.name,'scope':plan['scope'],'plan_id':plan['plan_id'],
          'universe_sha256':plan['universe_sha256'],'completeness':status['completeness'],'state':status['state'],
          'expected_units':[],'scientific_model_C':False,'scientific_qualification':'NOT_ESTABLISHED',
          'GT_array_access':False,'CHECK_used_for_tuning':False,'artifacts':{'plan':'plan.json','ledger':'ledger.json'},
          'new_network_attempts':0,'reused_units':0}
 rows=[];provenance=[]
 escape=lambda v:html.escape(str(v))
 for unit in plan['units']:
  value=status['units'][unit['key']];card=unit.get('model');grid=unit.get('grid')
  model=({k:card.get(k) for k in ('id','target','checkpoint_sha256','model_kind','training_manifest_sha256','profile_sha256',
                               'normalization_policy_sha256','selection','quality_status','scientific_model_C')} if card else None)
  runtime={'frozen':card.get('runtime') if card else None,'measured':value.get('guardian'),
           'time_basis':'ORIGINAL_RESULT_WHEN_REUSED' if value.get('reused_from') else 'THIS_RUN',
           'new_network_attempt':bool(value.get('attempt') and not value.get('reused_from'))}
  artifacts={}
  if value.get('result_path'):
   destination=inside(project,value['result_path'])
   artifacts={k:os.path.relpath(destination/n,root) for k,n in [('manifest','inference_manifest.json'),('objects','objects.jsonl'),
               ('labels_core','labels_core.ome.tif'),('labels_context','labels_context.ome.tif'),('support','valid_support_core.ome.tif'),('fields','fields.npz')]}
  row={'key':unit['key'],'name':unit['name'],'target':unit['target'],'source_role':unit['role'],'data_kind':unit['data_kind'],
       **value,'model':model,'geometry':grid,'binding':unit['binding'],'route':unit.get('route_plan'),
       'source':unit['source'],'runtime':runtime,'artifacts':artifacts}
  payload['expected_units'].append(row);payload['new_network_attempts']+=runtime['new_network_attempt'];payload['reused_units']+=bool(value.get('reused_from'))
  result={'EMPTY':'Пустой','NONEMPTY':'Непустой'}.get(value.get('result'),'Не выполнялось')
  reasons='; '.join(reason_text(v) for v in value.get('reasons',[]) or value.get('flags',[])) or '—'
  columns=[unit['name'],TARGET_NAMES[unit['target']],ROLE_NAMES.get(unit['role'],unit['role']),state_text(value['state']),
           result,value.get('objects_core','—'),reasons]
  rows.append('<tr>'+''.join('<td>'+escape(v)+'</td>' for v in columns)+'</tr>')
  core=(grid or {}).get('core_source_z',unit['source'].get('accepted_core_source_z'))
  context=(grid or {}).get('context_source_z')
  geometry='Core Z '+z_text(core)+'; контекст Z '+z_text(context)
  if grid:geometry+='; шаг Z/Y/X '+('/'.join(str(x) for x in grid['spacing_zyx_um']))+' µm'
  model_text=(card['id'][:8]+' · SHA '+card['checkpoint_sha256'][:12]+'… · качество не принято' if card else 'Целевая модель отсутствует')
  seconds=(value.get('guardian') or {}).get('seconds')
  timing=('Исходный расчёт: ' if value.get('reused_from') else 'Расчёт: ')+(f'{seconds:.2f} с' if seconds is not None else 'время не измерено')
  if value.get('reused_from'):timing+='; повторно использовано из '+value['reused_from'][:8]
  links=[]
  if artifacts:
   for key,label in [('manifest','Манифест результата'),('objects','Объекты')]:
    links.append('<a href="'+quote(artifacts[key],safe='/..')+'">'+label+'</a>')
  provenance.append('<tr>'+''.join('<td>'+v+'</td>' for v in [escape(unit['name']+' · '+TARGET_NAMES[unit['target']]),
                   escape(geometry),escape(model_text)+'<br>'+escape(timing),'<br>'.join(links) or 'Результат не создан'])+'</tr>')
 payload['new_network_attempts']=sum(1 for _ in (root/'attempts').glob('*/request.json'))
 payload['attempt_count_basis']='DURABLE_REQUESTS_NOT_PROOF_OF_FORWARD_EXECUTION'
 c=status['completeness']
 content=f'''<!doctype html><html lang="ru"><meta charset="utf-8"><title>Применение модели</title>
<style>body{{font:15px sans-serif;color:#234;margin:16px}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccd;padding:6px}}th{{background:#eef3f7}}</style>
<h1>Применение модели: {escape(state_text(status['state']))} ({escape(status['state'])})</h1>
<p><b>Инженерная проверка. Человеческая GT не использована; научная модель C не зарегистрирована.</b></p>
<p>Ожидалось {c['expected']}; завершено {c['DONE']}; заблокировано {c['BLOCKED']}; ошибок {c['FAILED']}; ожидает {c['PENDING']}.
Отдельно: выполнено {c['supported_completed']} из {c['supported']} поддерживаемых единиц. Общий знаменатель сохраняется.</p>
<p>Попыток запуска модели в этой версии: {payload['new_network_attempts']}; повторно использовано: {payload['reused_units']}.
<a href="plan.json">Зафиксированный план и профили</a>.</p>
<p>Предсказания сохраняются отдельно от аннотаций. Core и контекст используют одни ID; объекты только из соседних слоёв не считаются в core.
Объём означает воксельную занятость, а не полный биологический объём. Пустой корректный результат, блокировка, ошибка и отсутствие запуска различаются.</p>
<p>Реальное применение требует целевых моделей, полного O06 и квалифицированного T34/O15. Качество исходной SYN-модели не принято;
NO_INNER_GAIN сохранён. Этот dense-прогон не выполняет adaptive или послойную сшивку.</p>
<table><tr><th>Стек</th><th>Канал</th><th>Роль</th><th>Состояние</th><th>Результат</th><th>Объектов core</th><th>Причины / замечания</th></tr>{''.join(rows)}</table>
<h2>Происхождение, геометрия и время</h2>
<p>Координаты Z показаны с единицы; в JSON сохранены исходные индексы с нуля. Полные SHA, модель, профиль, нормализация и пути артефактов доступны в плане, JSON-отчёте и манифестах. На новых входах GT нет, точность сегментации не оценивается.</p>
<table><tr><th>Стек / канал</th><th>Окно и физическая сетка</th><th>Модель и исполнение</th><th>Артефакты</th></tr>{''.join(provenance)}</table></html>'''
 return payload,content

def report_run(root,plan,status):
 payload,content=build_report(root,plan,status)
 atomic_json(Path(root)/'report.json',payload);atomic_bytes(Path(root)/'report.html',content.encode('utf-8'))
