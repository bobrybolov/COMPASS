"""Project roster and technical appendix shared by the full-dataset GUI and reports."""
from collections import Counter

from .analysis_contracts import identity

INPUT_ACTIONS={
    'LOCAL_APPLICATION_AVAILABLE':'Сверить и применить локально',
    'REMEASURE_FROM_EXISTING_MASKS':'Пересчитать сводку',
    'WAIT_INPUTS':'Ожидаются входы',
    'VERIFY_LOCAL_SOURCE_BEFORE_REMOTE_EXTRACTION':'Сверить native RAW',
    'REQUIRES_SEPARATE_REMOTE_COMMAND':'Отдельный запуск',
    'LOCAL_INPUT_REQUIRED':'Проверить локальные входы',
}


def input_action(row):
    value=row.get('execution')
    return INPUT_ACTIONS.get(value,value)


def tables(value):
    subjects=value['subjects']
    projects=[]
    fields=[]
    panels=[]
    for person in subjects:
        pid=person['project_id']
        projects.append({k:v for k,v in person.items() if k not in ('fields','panels')})
        fields.extend(dict(project_id=pid,**row) for row in person['fields'])
        panels.extend(dict(project_id=pid,**row) for row in person['panels'])
    result={
        'full-projects.csv':projects,
        'full-fields.csv':fields,
        'project-panels.csv':panels,
        'comparison-variants.csv':value['variants'],
        'deferred-inputs.csv':value['pending'],
    }
    if m:=value['technical_models']:
        from .experiment_transfer_results import flat
        result['model-checks.csv']=[flat(row) for row in m['rows']]
        result['model-pairs.csv']=[
            dict(before=r['before'],after=r['after'],target=r['target'],check_revision=r['check_revision'],
                 mode=r['mode'],level=r['level'],**pair) for r in m['statistics']['comparisons'] for pair in r['pairs']]
    if check:=value.get('historical_check'):
        result['af488-historical-check.csv']=[dict(
            report_id=check['report_id'],operator_id=check['operator_id'],candidate_id=check['candidate_id'],
            weights_sha256=check['weights_sha256'],gate=check['state'],gate_reasons=check['reasons'],**row)
            for row in check['rows']]
    return result


def project_rows(data,labels):
    for p in data['subjects']:
        yield dict(label=labels.get(p['project_id'],p['label']),**{k:v for k,v in p.items() if k!='label'},
            states=dict(Counter(f['state'] for f in p['fields'])),
            blockers=dict(Counter(f['operator_reason'] for f in p['fields'] if f['operator_reason'])),
            available=sum(r['state']=='EXACT_TABLE_AVAILABLE' for r in p['panels']),panels_expected=len(p['panels']))


def pending_rows(data,labels):
    for r in data['pending']:
        yield dict(r,label=labels.get(r['project_id'],r['project_id']),action=input_action(r),
                   address=identity({k:r.get(k) for k in ('project_id','scene_id','target','prediction_key','unit_key')}))


def html(data,labels):
    from .experiment_question_report import _table

    items=tables(data)
    content=('<h2>Полные датасеты · наблюдения и условная модель 40 мкм</h2>'
             '<p>Числители, знаменатели и физическая опора приведены в точных таблицах. Научный допуск указан для каждого показателя.</p>')
    content+=_table((('label','Животное'),('factors','Факторы'),('expected_fields','Ожидаемые поля'),('states','Состояния каналов'),
                     ('generation','Поколение масок'),('guard_id','P10'),('qc_confirmed','QC подтверждён'),
                     ('blockers','Поканальные условия'),('reason','Причина')),list(project_rows(data,labels)))
    content+='<h2>Каталог исходного проектного Analysis</h2>'
    content+=_table((('project_id','Проект'),('panel','Панель'),('title','Измерение'),('unit','Единица'),
                     ('table','Точная таблица'),('rows','Строки'),('state','Состояние'),
                     ('reason','Причина'),('source','SHA исходного Dataset')),items['project-panels.csv'])
    content+='<h2>Варианты сравнения</h2>'
    content+=_table((('title','Вариант'),('state','Состояние'),('reason','Причина')),data['variants'])
    content+='<h2>Адреса отложенных входов</h2><p>В таблице указано доступное действие для каждой пары поля и канала.</p>'
    content+=_table((('label','Проект'),('target','Канал'),('scene_id','Поле'),('stage','Этап'),
                     ('action','Действие'),('reason','Причина'),('bytes_hint','Входные байты'),('prediction_key','Прогноз'),
                     ('unit_key','Единица расчёта')),list(pending_rows(data,labels)))
    if 'model-checks.csv' in items:
        content+='<h2>Наблюдаемые рамки CHECK · техническое сравнение моделей</h2>'
        content+=_table((('project_id','Животное'),('scene_id','CHECK'),('target','Канал'),
                         ('model_id','Модель'),('weights_sha256','SHA весов'),('mode','RAW / W'),
                         ('level','XY / 3D'),('AP50','AP50'),('AP75','AP75'),
                         ('check_look','Просмотр CHECK'),('reason','Причина')),items['model-checks.csv'])
        content+='<h2>Разности на совпадающих CHECK</h2>'
        content+=_table((('before','До'),('after','После'),('scene_id','CHECK'),('target','Канал'),
                         ('metrics','Парные эффекты'),('reason','Причина')),items['model-pairs.csv'])
    if check:=data.get('historical_check'):
        content+='<h2>Архив допуска AF488 · наблюдаемые рамки CHECK</h2>'
        content+=_table((('state','Исторический допуск'),('checked','Проверено'),('expected','Ожидается'),
                         ('reasons','Причины'),('report_id','Отчёт')), [check])
        content+=_table((('project_id','Животное'),('scene_id','CHECK'),('N_GT','N GT'),('N_pred','N прогноз'),
                         ('V_um3','V, мкм³'),('ap50','AP50'),('ap75','AP75')),items['af488-historical-check.csv'])
    return content


def sections(data, labels):
    """Compact printable index. Complete ordered field/model rows are in the attachment."""
    projects=list(project_rows(data,labels))
    yield 'Полные датасеты', [
        (p['label'],f"{p['expected_fields']} полей · QC {'подтверждён' if p['qc_confirmed'] else 'ожидается'} · "
         +', '.join(f'{key}={value}' for key,value in sorted(p['factors'].items())))
        for p in projects]
    yield 'Варианты сравнения',[(r['title'],r['reason'] or 'Доступно') for r in data['variants']]
    yield 'Панели исходного Analysis',[
        (p['label']+' / '+r['panel'],f"{r['title']} · {r['unit']} · {r['table']} · " +
         (f"{r['rows']} строк" if r['rows'] else r['reason']))
        for p in projects for r in p['panels']]
    if data['pending']:
        counts=Counter((r['project_id'],r['target'],r['stage'],input_action(r),r['reason']) for r in data['pending'])
        yield 'Место расчёта и недостающие входы',[
            (labels.get(pid,pid)+' · '+str(t),' · '.join(v for v in
                (f'{count} полей',stage or 'локальный вход',action,reason) if v))
            for (pid,t,stage,action,reason),count in sorted(counts.items(),key=lambda x:str(x[0]))]
    if m:=data['technical_models']:
        from .experiment_transfer_results import flat
        rows=[flat(r) for r in m['rows']]
        yield 'Наблюдаемые рамки CHECK · модели',[
            (labels.get(r['project_id'],r['project_id'])+' / '+str(r['scene_id']),
             f"{r['target']} · {r['model_id'][:12]} · {r['mode']} / {r['level']} · AP50 {r['AP50']} · AP75 {r['AP75']} · "
             +str(r['reason'] or r['check_look'])) for r in rows]
    if check:=data.get('historical_check'):
        def short_scene(row):
            code=row['scene_id']
            return code if len(code)<=27 else code[:13]+'…'+code[-10:]

        yield 'Архив допуска AF488 · наблюдаемые рамки CHECK', [
            (check['state'],f"{check['checked']}/{check['expected']} · "+', '.join(check['reasons'])),
            ('Отчёт',check['report_id']),
            *((labels.get(r['project_id'],r['project_id'])+' / '+short_scene(r),
               f"N GT {r['N_GT']} · N прогноз {r['N_pred']} · V {r['V_um3']} мкм³ · AP50 {r['ap50']} · AP75 {r['ap75']}")
              for r in check['rows'])]


def article_experiment_summary(snapshot, options, rows):
    """Build the four-subject comparison with the explicit release factors."""
    from .article_release_render import compile_panels
    return compile_panels(snapshot, 'EXPERIMENT', options, rows)
