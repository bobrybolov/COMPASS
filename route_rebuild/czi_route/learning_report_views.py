"""Offline CHECK presentation with explicit declared and available denominators."""
from .learning_check_metrics import number
from .ui_text import ui,join_text,escape_text


def e(x):return escape_text('—' if x is None else x)


def table(head,rows):
    return '<table border="1" cellspacing="0" cellpadding="5" width="100%"><tr bgcolor="#eaf1f7">'+join_text('',('<th>'+e(x)+'</th>' for x in head))+'</tr>'+join_text('',('<tr>'+join_text('',('<td>'+e(x)+'</td>' for x in r))+'</tr>' for r in rows))+'</table>'


def _details(head, rows, *, full):
    # A live language switch rebuilds even hidden QTextDocuments. Avoid a
    # table cell layout per metric in large previews. Keep the table in HTML
    # exports and retain each animal, exact variant and value in the monitor.
    if full or len(rows) <= 16:
        return table(head, rows)
    columns = join_text('  ·  ', (e(title) for title in head))
    lines = (join_text('  ·  ', (e(x) for x in row)) for row in rows)
    return '<p><b>'+columns+'</b></p><p>'+join_text('<br>', lines)+'</p>'


def check_html(value,*,include_rows=True):
    if not value:return ui('<p>Не выполнялся.</p>')
    text=ui('<p>Получено {0} / {1} логических единиц.',e(value['completed_rows']),e(value['expected_rows']))
    if value['expected_rows'] is None:text+=ui(' Известная часть состава: {0}.',e(value.get('known_expected_rows')))
    text+=ui(' Полный численный результат: {0}.',ui('да') if value.get('numeric_complete') else ui('нет'))+'</p>'
    if value.get('summary'):
        rows=[];projects=[]
        for g in value['summary']['groups']:
            a,b=(g['metrics'][k] for k in ('AP50','AP75'))
            rows.append([g['target'],g['variant'],a['full_mean'],b['full_mean'],a['available_mean'],b['available_mean'],
                str(a['numeric_n'])+'/'+str(a['expected_n']),a['reason']])
            for p in g['projects']:
                a,b=(p['metrics'][k] for k in ('AP50','AP75'))
                projects.append([p['biological_unit_id'],g['target'],g['variant'],p['completed_stacks'],p['expected_stacks'],
                    a['full_mean'],b['full_mean'],a['available_mean'],a['reason']])
        text+=ui('<h3>Равновесное среднее по биологическим n</h3><p>Сначала среднее стеков внутри n, затем равный вклад n. AVAILABLE_ONLY имеет отдельный состав; пропуски и неопределённые пустые случаи не равны нулю.</p>')
        text+=table([ui('Канал'),ui('Вариант'),ui('AP50 полный'),ui('AP75 полный'),ui('AP50 доступные'),ui('AP75 доступные'),ui('Численно n / ожидается'),ui('Причина')],rows)
        # A bounded rich-text preview is a summary, never a silently shortened
        # report. Full individual rows remain in the paginated tables and HTML.
        if include_rows or len(projects)<=144:
            text+=ui('<h3>Каждый биологический n</h3>')+_details(['n',ui('Канал'),ui('Вариант'),ui('Получено стеков'),ui('Ожидается'),ui('AP50 полный'),ui('AP75 полный'),ui('AP50 доступные'),ui('Причина')],projects,full=include_rows)
        else:text+=ui('<p>Все {0} строк отдельных n доступны в полном отчёте и парных сравнениях.</p>',len(projects))
        changes=[[r['biological_unit_id'],r['target'],'CHILD − '+r['reference'],r['metrics']['AP50']['delta'],r['metrics']['AP75']['delta'],r['metrics']['AP50']['reason']]
                 for r in value['summary']['regressions']]
        if include_rows or len(changes)<=144:
            text+=ui('<h3>Изменение относительно BASE / PARENT</h3>')+_details(['n',ui('Канал'),ui('Сравнение'),'ΔAP50','ΔAP75',ui('Причина')],changes,full=include_rows)
        else:text+=ui('<p>Все {0} парных строк доступны в полном отчёте и парных сравнениях.</p>',len(changes))
    if not include_rows:
        return text+ui('<p>Все поля, готовые и недоступные строки: {0}. Откройте соответствующую таблицу CHECK и полный сохранённый отчёт.</p>',len(value['rows'])+len(value.get('missing',[])))
    rows=[]
    for r in value['rows']:
        m=r['metrics'];rows.append([r['biological_unit_id'],r['scene_id'],r['target'],r['variant'],number(m,'AP50'),number(m,'AP75'),
            m.get('count_error'),m.get('split_candidates'),m.get('merge_candidates'),r['state']])
    text+=ui('<h3>Все стеки и варианты · одни и те же W / GT</h3>')+table(['n',ui('Стек'),ui('Канал'),ui('Вариант'),'AP50','AP75','ΔN',ui('Разделения'),ui('Слияния'),ui('Статус')],rows)
    if value.get('missing'):
        text+=ui('<h3>Ожидания и недоступность</h3>')+table([ui('n / проект'),ui('Стек'),ui('Канал'),ui('Вариант'),ui('Состояние'),ui('Причина')],[
            [r.get('biological_unit_id',r.get('project_id')),r.get('scene_id'),r.get('target'),r.get('variant'),r['state'],r.get('reason')]
            for r in value['missing']])
    return text
