"""Offline CHECK presentation with explicit declared and available denominators."""
import html
from .learning_check_metrics import number


def e(x):return html.escape('—' if x is None else str(x))


def table(head,rows):
    return '<table border="1" cellspacing="0" cellpadding="5" width="100%"><tr bgcolor="#eaf1f7">'+''.join('<th>'+e(x)+'</th>' for x in head)+'</tr>'+''.join('<tr>'+''.join('<td>'+e(x)+'</td>' for x in r)+'</tr>' for r in rows)+'</table>'


def check_html(value):
    if not value:return '<p>Не выполнялся.</p>'
    text='<p>Получено '+e(value['completed_rows'])+' / '+e(value['expected_rows'])+' логических единиц.'
    if value['expected_rows'] is None:text+=' Известная часть состава: '+e(value.get('known_expected_rows'))+'.'
    text+=' Полный численный результат: '+('да' if value.get('numeric_complete') else 'нет')+'.</p>'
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
        text+='<h3>Равновесное среднее по биологическим n</h3><p>Сначала среднее стеков внутри n, затем равный вклад n. AVAILABLE_ONLY имеет отдельный состав; пропуски и неопределённые пустые случаи не равны нулю.</p>'
        text+=table(['Канал','Вариант','AP50 полный','AP75 полный','AP50 доступные','AP75 доступные','Численно n / ожидается','Причина'],rows)
        text+='<h3>Каждый биологический n</h3>'+table(['n','Канал','Вариант','Получено стеков','Ожидается','AP50 полный','AP75 полный','AP50 доступные','Причина'],projects)
        changes=[]
        for r in value['summary']['regressions']:
            changes.append([r['biological_unit_id'],r['target'],'CHILD − '+r['reference'],r['metrics']['AP50']['delta'],r['metrics']['AP75']['delta'],r['metrics']['AP50']['reason']])
        text+='<h3>Изменение относительно BASE / PARENT</h3>'+table(['n','Канал','Сравнение','ΔAP50','ΔAP75','Причина'],changes)
    rows=[]
    for r in value['rows']:
        m=r['metrics'];rows.append([r['biological_unit_id'],r['scene_id'],r['target'],r['variant'],number(m,'AP50'),number(m,'AP75'),
            m.get('count_error'),m.get('split_candidates'),m.get('merge_candidates'),r['state']])
    text+='<h3>Все стеки и варианты · одни и те же W / GT</h3>'+table(['n','Стек','Канал','Вариант','AP50','AP75','ΔN','Разделения','Слияния','Статус'],rows)
    if value.get('missing'):
        text+='<h3>Ожидания и недоступность</h3>'+table(['n / проект','Стек','Канал','Вариант','Состояние','Причина'],[
            [r.get('biological_unit_id',r.get('project_id')),r.get('scene_id'),r.get('target'),r.get('variant'),r['state'],r.get('reason')]
            for r in value['missing']])
    return text
