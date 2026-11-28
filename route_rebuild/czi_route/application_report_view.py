"""Bounded read-only report pages. Frozen reports and global counts stay intact."""
from __future__ import annotations

import html
import math

from .application_report import TARGET_NAMES, ROLE_NAMES, reason_text, state_text, z_text

PAGE_SIZE = 25


def render_report_page(payload, page):
    units = payload['expected_units']; counts = payload['completeness']
    if not isinstance(units, list) or not isinstance(counts, dict):
        raise ValueError('Неверная структура отчёта')
    pages = max(1, math.ceil(len(units)/PAGE_SIZE)); page = min(max(int(page), 1), pages)
    start = (page-1)*PAGE_SIZE; stop = min(start+PAGE_SIZE, len(units))
    esc = lambda value: html.escape(str(value))
    rows = []; details = []
    for unit in units[start:stop]:
        reasons = unit.get('reasons', []) or unit.get('flags', [])
        values = [unit['name'], TARGET_NAMES.get(unit['target'], unit['target']),
                  ROLE_NAMES.get(unit['source_role'], unit['source_role']), state_text(unit['state']),
                  {'EMPTY': 'Пустой', 'NONEMPTY': 'Непустой'}.get(unit.get('result'), 'Не выполнялось'),
                  unit.get('objects_core', '—'), '; '.join(reason_text(v) for v in reasons) or '—']
        rows.append('<tr>'+''.join('<td>'+esc(v)+'</td>' for v in values)+'</tr>')
        model = unit.get('model') or {}; grid = unit.get('geometry') or {}
        source = unit.get('source') or {}; runtime = unit.get('runtime') or {}
        core = grid.get('core_source_z', source.get('accepted_core_source_z'))
        geometry = 'Core Z '+z_text(core)+'; контекст Z '+z_text(grid.get('context_source_z'))
        if grid: geometry += '; шаг Z/Y/X '+('/'.join(str(v) for v in grid['spacing_zyx_um']))+' µm'
        model_text = ('Модель '+str(model.get('id', '—'))+'; SHA '+str(model.get('checkpoint_sha256', '—'))
                      if model else 'Целевая модель отсутствует; подробности — в сохранённом плане')
        seconds = (runtime.get('measured') or unit.get('guardian') or {}).get('seconds')
        timing = 'Время не измерено' if seconds is None else f'Расчёт: {seconds:.2f} с'
        if unit.get('reused_from'): timing += '; исходный результат из '+unit['reused_from']
        links = []
        for key, title in [('manifest', 'Манифест'), ('objects', 'Объекты')]:
            value = unit.get('artifacts', {}).get(key)
            if value: links.append('<a href="'+html.escape(value, quote=True)+'">'+title+'</a>')
        details.append('<tr><td>'+esc(unit['name']+' · '+TARGET_NAMES.get(unit['target'], unit['target']))+
                       '</td><td>'+esc(geometry)+'</td><td>'+esc(model_text)+'<br>'+esc(timing)+
                       '</td><td>'+('<br>'.join(links) or 'Результат не создан')+'</td></tr>')
    content = f'''<html><meta charset="utf-8"><style>body{{font:14px sans-serif;color:#234}}td,th{{border:1px solid #ccd;padding:5px}}th{{background:#eef3f7}}</style>
<h1>Применение модели: {esc(state_text(payload['state']))} ({esc(payload['state'])})</h1>
<p>Ожидалось {counts['expected']}; завершено {counts['DONE']}; заблокировано {counts['BLOCKED']}; ошибок {counts['FAILED']}; ожидает {counts['PENDING']}.
Отдельно: {counts['supported_completed']}/{counts['supported']} поддерживаемых. Общий знаменатель сохраняется при смене страницы.</p>
<p>Инженерный отчёт. Человеческая GT не использована; научная модель C не зарегистрирована. На новых входах точность не оценивается.</p>
<p>Попыток запуска в этой версии: {payload.get('new_network_attempts', 'не указано')}; повторно использовано: {payload.get('reused_units', 'не указано')}.
Объём — воксельная занятость. Core/контекст сохраняют ID. Полный O06 и квалифицированный T34/O15 остаются условиями реального применения.</p>
<table><tr><th>Стек</th><th>Канал</th><th>Роль</th><th>Состояние</th><th>Результат</th><th>Объектов core</th><th>Причины</th></tr>{''.join(rows)}</table>
<h2>Происхождение, геометрия и время · текущая страница</h2>
<table><tr><th>Стек / канал</th><th>Геометрия</th><th>Модель / время</th><th>Артефакты</th></tr>{''.join(details)}</table></html>'''
    return content, page, pages, f'Строки {start+1 if units else 0}–{stop} из {len(units)}. Полный отчёт сохранён без сокращения.'
