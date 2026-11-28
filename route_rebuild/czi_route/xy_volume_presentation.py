"""Human-readable views of already verified records. Never an artifact reader."""
import html,json,math

MODE_NAMES={'BASE':'Исходная модель','FINETUNE_XY_FIXED_100':'XY · 100 эпох','FINETUNE_XY_ADAPTIVE':'XY · адаптивная'}
TARGET_NAMES={'488_soma':'AF488 · сомы','647_soma':'AF647 · сомы','DAPI_nucleus':'DAPI · ядра'}
METHOD_NAMES={'G0':'G0 · физическая сшивка','G1':'G1 · граф с тройками','U0':'U0 · uSegment3D'}
STATE_NAMES={'RESOURCE_WAIT':'Ожидание ресурсов','RECOVERING':'Восстановление сохранённого этапа','REMOTE_OUTCOME_UNKNOWN':'Нужна сверка прежних заданий','UNSUPPORTED':'Метод неприменим к этой маске','SUCCEEDED':'Готово','QUEUED':'В очереди','READY':'Готово к запуску','RUNNING':'Вычисление','PAUSED':'Пауза сохранена','PAUSED_LIMIT':'Пауза по лимиту времени','PAUSING':'Сохранение паузы','CANCELLED':'Отменено','COMPLETE':'Готово','PARTIAL':'Выполнено частично','MASKS_READY':'Объём готов','WAIT_GT':'Нужна исходная 3D GT','WAIT_EVALUATION':'Ожидает оценки','WAIT_XY_3D':'Ожидает сборки','BLOCKED':'Нужны входные данные','FAILED':'Ошибка','PARTIAL_SOLUTION':'Решение не подтверждено','RECEIVING':'Получение результатов','RECEIVING_PAUSED':'Получение приостановлено'}
REASONS={'WAIT_GT':'Для оценки не приложена подтверждённая исходная 3D GT. Объём можно просматривать.','WAIT_EVALUATION':'Маска готова; оценка ещё не выполнена.','WAIT_XY_PREDICTION':'Не получены исходные XY-маски.','BLOCKED_ASSEMBLY_PROFILE':'Сначала нужен профиль по двум TRAIN.','BLOCKED_ASSEMBLY_PROFILE_SPACING':'Шаг приобретённого стека отличается от области TRAIN-профиля.','STALE_TRAIN_ASSEMBLY_PROFILE':'TRAIN изменился; нужен новый профиль сборки.','GT_3D_ID_SCOPE_UNCONFIRMED':'Для этой GT не подтверждена связь ID между слоями.','MISSING_XY_MODEL':'Не получена финальная модель XY для канала.','MISSING_SOURCE_CHANNEL':'В исходном стеке отсутствует канал.','MISSING_OR_STALE_COMMON_WINDOW':'Общее Z-окно отсутствует или устарело.','WAITING_UPSTREAM_P05_PREPARATION':'Подготовка изображения ещё не завершена.','USEG_UNSUPPORTED_FOREGROUND':'uSegment3D не нашёл опорную точку для формы этой маски; результат не подменён пустым.','XV_DISK':'Недостаточно места для безопасной записи.','XV_GRAPH_BUDGET':'Граф превышает установленный ресурсный предел.','XV_PARTIAL_SCORE':'Незавершённое решение не получает основную оценку.'}
FLAGS={'OBSERVED_BOUNDARY_OR_INVALID_SUPPORT':'Касание границы наблюдаемой области','COARSE_AXIAL_SAMPLING':'Шаг Z крупнее шага XY','LOW_AXIAL_SUPPORT':'Объект наблюдается менее чем на трёх Z','CORE_BOUNDARY_CONTACT_NOT_CONTEXT_TRUNCATION':'Касание границы core; контекст учитывается отдельно'}

def shown(value):
    if value is None:return '—'
    if isinstance(value,bool):return 'да' if value else 'нет'
    if isinstance(value,float):
        if not math.isfinite(value):raise ValueError('Nonfinite display value')
        return format(value,'.5g')
    return str(value)
def esc(value):return html.escape(shown(value))
def reason(value):
    if not value:return '—'
    code=str(value).split(':',1)[0]
    if code=='INCOMPLETE_SOURCE_COVERAGE':return 'Не получены все ожидаемые стеки'
    if code=='EMPTY_DENOMINATOR':return 'Нет объектов для этого знаменателя'
    return REASONS.get(code,STATE_NAMES.get(value,str(value)))
def table(headers,rows):return '<table><tr>'+''.join('<th>'+esc(h)+'</th>' for h in headers)+'</tr>'+''.join('<tr>'+''.join('<td>'+esc(c)+'</td>' for c in row)+'</tr>' for row in rows)+'</table>'
def page(body):return '<html><meta charset="utf-8"><style>body{font:12pt sans-serif;margin:16px;color:#172033}table{border-collapse:collapse}td,th{padding:7px;border:1px solid #bcc7d5;text-align:left}th{background:#eaf0f7}p{line-height:1.35}</style><body>'+body+'</body></html>'

def row_text(row):
    text=row['scene_id']+' · '+TARGET_NAMES.get(row['target'],row['target'])+' · '+MODE_NAMES.get(row['mode'],row['mode'])+' · '+METHOD_NAMES.get(row['method'],row['method'])
    text+='\n'+STATE_NAMES.get(row['state'],row['state'])+' · объектов: '+shown(row.get('objects'))+' · неопределённых связей: '+shown(row.get('ambiguous'))
    if row.get('reason'):text+='\n'+reason(row['reason'])
    if row.get('metrics'):text+='\n3D AP50: '+shown(row['metrics']['metrics']['AP50']['value'])+' · AP75: '+shown(row['metrics']['metrics']['AP75']['value'])
    return text

def report_html(value):
    checking=value['scope']=='CHECK';body='<h2>'+('3D CHECK и полнота результатов' if checking else 'Сборка 3D · все сцены проекта')+'</h2><p><b>'+('Синтетические данные · инженерная проверка.' if value['environment_kind']=='SYNTHETIC' else 'Реальные данные · научная квалификация не установлена.')+'</b></p>'
    body+='<p>Объёмы: '+esc(value['completed_units'])+' / '+esc(value['expected_units'])+'; оценки по исходной 3D GT: '+esc(value['evaluated_units'])+'. Биологическое n = 1. Объекты и слои не увеличивают число биологических повторов.</p>'
    body+='<p>AP для пустой GT не приравнивается к 1; отсутствующий расчёт показан прочерком. '+('Основные сравнения используют все четыре CHECK.' if checking else 'Полнота относится ко всей запланированной матрице сцен проекта; GT для сборки не требуется.')+' Параметры и длительность обучения по CHECK не подбираются.</p>'
    if value['environment_kind']=='REAL' and value['evaluated_units']:body+='<p>GT подготовлена на обработанном изображении с помощью модели и исправлена человеком; оценка не является слепой проверкой на исходном сигнале.</p>'
    rows=[];availability=[]
    for s in value['summaries']:
        for metric,m in s['metrics'].items():
            context=TARGET_NAMES.get(s['target'],s['target'])+' / '+MODE_NAMES.get(s['mode'],s['mode'])+' / '+s['method']
            rows.append([TARGET_NAMES.get(s['target'],s['target']),MODE_NAMES.get(s['mode'],s['mode']),s['method'],metric,shown(m.get('numeric_stacks'))+' / '+shown(s['expected_sources']),m['positive_stack_macro'],m['value']])
            availability.append([context,metric,m.get('available_minimum'),m.get('available_median'),reason(m.get('reason'))])
    body+='<h3>Общая оценка</h3><p>Стеков: числовых / ожидаемых. Macro — среднее по доступным положительным стекам; при неполном наборе оно остаётся предварительным. Micro требует полную выборку.</p>'+table(['Канал','Модель','Метод','Метрика','Стеков','Macro · положительные','Micro · вся выборка'],rows)
    body+='<h3>Доступные стеки и ограничения</h3>'+table(['Вариант','Метрика','Минимум','Медиана','Причина отсутствия полного результата'],availability)
    body+='<h3>Отдельные объёмы</h3>'+table(['Сцена','Канал','Модель','Метод','Состояние','Объекты','AP50','AP75','Причина'],[[r['scene_id'],TARGET_NAMES.get(r['target'],r['target']),MODE_NAMES.get(r['mode'],r['mode']),r['method'],STATE_NAMES.get(r['state'],r['state']),r.get('objects'),*(r['metrics']['metrics'][k]['value'] if r['metrics'] else None for k in ('AP50','AP75')),reason(r.get('reason'))] for r in value['rows']])
    pairs=[]
    for p in value['paired_summaries']:
        label=(MODE_NAMES.get(p['mode'],p['mode'])+' − '+MODE_NAMES.get(p['reference_mode'],p['reference_mode'])+' / '+p['method']) if p['kind']=='MODEL_EFFECT' else p['method']+' − '+p['reference_method']+' / '+MODE_NAMES.get(p['mode'],p['mode'])
        for metric,m in p['metrics'].items():pairs.append(['Влияние обучения' if p['kind']=='MODEL_EFFECT' else 'Влияние сборки',TARGET_NAMES.get(p['target'],p['target']),label,metric,m['full_mean'],m['available_mean'],m['numeric'],m['expected']])
    body+='<h3>Две отдельные оси сравнения</h3><p>Влияние обучения сравнивается при одном способе сборки. Влияние сборки — на одних XY-масках. Доступное среднее не подменяет полную выборку.</p>'+table(['Ось','Канал','Сравнение','Метрика','Разность · все CHECK','Разность · доступные','Числовых','Ожидается'],pairs)
    if any(p.get('runtime_state')!='MATCHED' for p in value['paired']):body+='<p><b>У части старых предсказаний окружение не подтверждено: сравнение остаётся диагностическим.</b></p>'
    return page(body+'<p>Это представление проверенного отчёта. Исходные JSON/CSV/HTML и маски не изменяются. Объём маски измеряет занятость вокселей, а объём ткани неизвестен.</p>')

def measurement_html(value):
    source=value['source'];m=value['measurements'];g=m['geometry'];extent='только core' if m['lineage']['extent']=='CORE_ONLY' else 'core и наблюдаемый контекст'
    body='<h2>Измерения выбранного объёма</h2><p>'+esc(source['scene_id'])+' · '+esc(TARGET_NAMES.get(source['target'],source['target']))+' · '+esc(MODE_NAMES.get(source['mode'],source['mode']))+' · '+esc(METHOD_NAMES.get(source['method'],source['method']))+'</p>'
    body+='<p>Объектов в core: <b>'+esc(g['N_intersect'])+'</b>; касаются границы наблюдения: '+esc(g['N_censored'])+'. Занято масками в core: <b>'+esc(g['V_mask_core_um3'])+' мкм³</b>. Область: '+esc(extent)+'.</p>'
    body+='<p>Это объём предсказанных масок, а не измеренный объём ткани или число целых клеток. Биологическое n = 1. Guard и научная квалификация не установлены.</p>'
    body+='<p>Нативный RAW не приложен к этому экспорту; флуоресценция не рассчитывалась. Обработанный W не заменяет RAW.</p>'
    body+=table(['Глобальный ID','Воксели core','Core, мкм³','Контекст, мкм³','Без касания границы наблюдения','Опорная точка в core','Особенности'],[[r['id'],r['core']['voxel_count'],r['core']['volume_um3'],r['context']['volume_um3'],r['observed_complete'],r['anchor_in_core'],'; '.join(FLAGS.get(f,f) for f in r['flags']) or '—'] for r in m['objects']])
    return page(body+'<p>Маски и ID доступны только для чтения. JSON/CSV/HTML сохраняют полный набор чисел и исходные технические идентификаторы.</p>')

def profile_text(profile,row):
    if profile is None:return row_text(row)+'\n\nПрофиль пока не готов.'
    c=profile.get('calibration');parts=[METHOD_NAMES.get(profile['method'],profile['method']),'Синтетический инженерный профиль' if profile['environment_kind']=='SYNTHETIC' else 'Профиль реальных данных, заморожен по двум TRAIN']
    if c:parts+=['TRAIN: '+', '.join(c['sources']),'Канал: '+TARGET_NAMES.get(c['target'],c['target']),'Шаг Z/Y/X, мкм: '+str(c['spacing_zyx_um'])]
    names={'tau_iou':'Минимальный IoU','L_max_um':'Предел расстояния, мкм','Z_max_um':'Предел расстояния по Z, мкм','solver_seconds':'Лимит одного решения, секунд','solver_nodes':'Лимит узлов решателя','maximum_variables':'Лимит переменных','ambiguity_margin_iou':'Допуск неоднозначности IoU','ambiguity_cost':'Допуск стоимости альтернативы'}
    parts+=['','Все зафиксированные параметры:']
    def visit(p,prefix=''):
        for k,v in p.items():
            if isinstance(v,dict):visit(v,prefix+k+'.')
            else:parts.append(names.get(k,prefix+k)+': '+shown(v))
    visit(profile['parameters']);parts+=['','CHECK не выбирал профиль. Научная квалификация не установлена.','Точный рецепт: '+profile['recipe_sha256']]
    return '\n'.join(parts)
