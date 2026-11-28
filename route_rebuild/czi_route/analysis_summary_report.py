"""One set of analytic values for the Qt view and portable reports."""
from __future__ import annotations

from collections import defaultdict
from html import escape
from io import StringIO
import csv
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from . import analysis_summary_analytics as A, experiment_animal_summary as X
from .analysis_contracts import require, sealed, verify_sealed
from .analysis_input_passport import _json, _read_bytes
from .ui_text import join_text, ui
from .core import atomic_bytes, canonical, check_cancel, file_hash
from .analysis_dataset_math import number, sample
from .analysis_dataset_report import ATTACHMENT as PACKAGE, _verify_attachment

LABELS = {
    'V':ui('Наблюдаемая опора'),'N':ui('Число обнаружений'),'DENSITY':ui('Плотность обнаружений'),
    'MASK_V':ui('Занятый объём'),'FREE_V':ui('Свободный объём'),'MASK_FRACTION':ui('Доля масок'),
    'RATIO_N':ui('Отношение числа объектов'),'RATIO_N_RESIDUAL':ui('Отношение плотностей на остаточную опору'),
    'RATIO_V':ui('Отношение объёмов масок'),'RATIO_V_RESIDUAL':ui('Отношение объёмных долей на остаточную опору'),
    'DELTA_N':ui('Разность числа объектов'),'DICE':ui('Совпадение Dice'),'OVERLAP_A':ui('Доля объёма A внутри B'),
    'OVERLAP_B':ui('Доля объёма B внутри A'),'ANCHOR_FRACTION_IN_DONOR':ui('Доля якорей внутри масок донора'),
    'RAW_DISTRIBUTION':ui('Объёмное распределение RAW'),
    'RAW_WHOLE':ui('Интеграл native RAW'),'RAW_MASK':ui('Интеграл RAW в масках'),'RAW_COMPLEMENT':ui('Интеграл RAW вне масок'),
    'RAW_WHOLE_MEAN':ui('RAW на объём наблюдения'),'RAW_MASK_MEAN':ui('Средний RAW в масках'),
    'RAW_COMPLEMENT_MEAN':ui('Средний RAW вне масок'),'RAW_MASK_ON_SUPPORT':ui('Вклад сигнала масок на объём наблюдения'),
    'RAW_COMPLEMENT_ON_SUPPORT':ui('Вклад сигнала вне масок на объём наблюдения'),'RAW_MASK_SIGNAL_FRACTION':ui('Доля RAW в масках'),
    'RAW_SUPPORT_COVERAGE':ui('Объёмный охват RAW'),'RAW_SUPPORT_VOLUME':ui('Объём опоры RAW'),
    'RAW_MASK_VOLUME':ui('Объём масок с RAW'),'NET_MASK':ui('Интеграл с поправкой на фон'),
    'NET_MASK_MEAN':ui('Средний сигнал с поправкой на фон'),'NET_ON_SUPPORT':ui('Сигнал с поправкой на фон на всю опору'),
    'NET_VOLUME_COVERAGE':ui('Объёмный охват поправки фона'),'OBJECT_RAW_MEDIAN':ui('Медиана объектной интенсивности'),
    'OBJECT_RAW_CONTRAST':ui('Контраст объекта к локальному фону (RAW)'),
    'MORPH_MEDIAN':ui('Морфометрия полных объектов'),'MORPH_FRAGMENT_MEDIAN':ui('Морфометрия фрагментов'),
    'AXIAL_DENSITY':ui('Послойная плотность по якорям'),'ANCHOR_XY':ui('Карта якорей XY'),
    'NN_MEDIAN':ui('Ближайший сосед'),'SPATIAL_K':ui('Пространственная K₃'),'SPATIAL_g':ui('Кольцевая g'),
    'SPATIAL_F':ui('Пустое пространство F'),'SPATIAL_G':ui('Расстояния до соседей G'),
    'CLUSTER_SHARE':ui('Доля компоненты'),'CLUSTER_COVERAGE':ui('Охват кластерных назначений'),
    'CLUSTER_DENSITY':ui('Плотность компоненты'),'P16_COVERAGE':ui('Охват P16'),'P16_BAD_K':ui('BAD среди известных'),
    'P16_BAD_LOWER':ui('Нижняя оценка BAD'),'P16_BAD_UPPER':ui('Верхняя оценка BAD'),
    'Z_N':ui('Якоря для анализа Z'),'Z_O':ui('Наблюдаемая представленность Z'),'Z_E':ui('Ожидаемая представленность Z'),
    'Z_ER':ui('Отношение O/E по Z'),'Z_DELTA_PP':ui('Разность представленности Z'),
    'TH_RAW_IN_NEUN':ui('Native TH внутри масок NeuN'),'TH_POS_IN_NEUN':ui('Доля положительных NeuN по сигналу TH'),
    'NEUN_DAPI_LINK_SHARE':ui('Однозначные связи NeuN–DAPI'),'NEUN_DAPI_VOLUME_RATIO':ui('Отношение объёмов ядра и сомы'),
    'CHECK_BASE_FT_AP50':ui('Изменение AP50 после дообучения на CHECK'),
    'WINDOW_Q_GAIN':ui('Сохранённая оценка пригодности Z-окна'),'ABC_COUNT_DELTA':ui('Разность обнаружений C–B'),
}
REASONS = {
    'MIXED_NATIVE_RAW_FAMILIES':'Несопоставимые семейства native RAW',
    'RAW_SCALE_UNRESOLVED':'Нужна общая калиброванная шкала RAW',
    'RAW_FAMILY_UNRESOLVED':'Семейство съёмки native RAW не подтверждено',
    'RAW_FAMILY_BRIDGE_MISSING':'В калибровке нет семейства съёмки',
    'RAW_OUTSIDE_LINEAR_RANGE':'Сигнал выходит за подтверждённый диапазон калибровки',
    'RAW_CALIBRATION_SCOPE_INCOMPLETE':'Часть полей не прошла проверку общей шкалы',
    'RAW_CALIBRATION_NOT_FINITE':'Результат преобразования вне численного диапазона',
    'RAW_SATURATION_UNKNOWN':'Доля насыщения не подтверждена',
    'RAW_SATURATED':'Доля насыщения превышает допуск',
    'RAW_FRACTION_ZERO_NOT_QUALIFIED':'Доля сигнала требует общей шкалы с подтверждённым нулём',
    'NET_BACKGROUND_POLICY_UNQUALIFIED':'Для сравнения net нужна общая калибровка поправки на локальный фон',
    'OBJECT_RAW_CALIBRATION_SCOPE_REQUIRED':'Требуется подтверждённая область объектного RAW',
    'NO_QUALIFIED_OBJECT_CONTRAST':'Нет полных CORE-объектов с пригодным RAW и локальным фоном',
    'RAW_OBJECT_SATURATED_OR_ENDPOINT_UNKNOWN':'Достигнут предел цифрового диапазона либо неизвестен охват',
    'BOUND_P10_BACKGROUND_UNAVAILABLE':'Нет закреплённой оценки локального фона',
    'BACKGROUND_MAD_ZERO_OR_UNKNOWN':'Разброс локального фона равен нулю либо неизвестен',
    'OBJECT_NATIVE_SUPPORT_UNAVAILABLE':'Объектный RAW недоступен на всей измеряемой опоре',
    'CONTRAST_REQUIRES_COMMON_CORE_ANCHORS':'Выберите полные объекты с якорем в общей CORE',
    'COMMON_PCA_GMM_UNAVAILABLE':'Общий закреплённый эталон PCA/GMM отсутствует',
    'COMMON_P10_UNAVAILABLE':'Требуется один закреплённый эталон P10',
    'COMMON_P10_FIELDS_REQUIRED':'Подключите исходный численный снимок и контекстные маски',
    'COMMON_P10_FIELD_RECALC_REQUIRED':'Для части полей требуются исходные контекстные маски и наблюдаемая опора',
    'COMMON_P10_ZONE_SIGNAL_RECALC_REQUIRED':'Для измерения в новой зоне P10 требуется пересчёт численных вкладов',
    'COMMON_SPATIAL_REFERENCE_UNPROVEN':'Требуется общая пространственная опора и поправка',
    'SPATIAL_REFERENCE_UNAVAILABLE':'Сохранённый пространственный расчёт отсутствует',
    'NEED_50_COMPLETE_OBJECTS_AND_3_SCENES':'Недостаточно допущенных полных объектов для эталона',
    'FROZEN_AXIAL_MARGIN_UNAVAILABLE':'Нет подтверждённого отступа для представленности Z',
    'NATIVE_RAW_UNAVAILABLE':'Native RAW для этой опоры недоступен',
    'EXACT_RAW_DISTRIBUTION_SCOPE_REQUIRED':'Нет сохранённого распределения RAW для выбранного состава и опоры',
    'NO_ELIGIBLE_OBJECT_FEATURES':'Для выбранного признака нет пригодных объектов',
    'INCOMPLETE_NET_COVERAGE':'Поправка на фон доступна для части объёма масок',
    'EMPTY_MEASURED_SUPPORT':'Измеренная опора пуста',
    'ZERO_OR_UNKNOWN_DENOMINATOR':'Знаменатель пуст или неизвестен',
    'NO_COMPLETE_GUARD_REFERENCE':'Требуется эталон внутренней рамки для проекта',
    'PARTIAL_FIELD_COVERAGE':'Покрыта часть выбранных полей',
    'SELECT_FIELD_FOR_SPATIAL_PLOT':'Для графика выберите поле и всю CORE',
    'EXACT_ANCHOR_POPULATION_UNAVAILABLE':'Сохранённая опись якорей не совпала с вкладом поля',
    'CLUSTER_ADMISSION_REFERENCE_CHANGED':'Назначения относятся к другой рамке P10',
    'CLUSTER_ADMISSION_SCOPE_MISMATCH':'Допуск сохранённых назначений отличается от выбранной опоры',
    'CLUSTER_COMPONENT_UNKNOWN':'Такой компоненты нет в закреплённой модели',
    'CLUSTER_FAMILY_DENOMINATOR_UNBOUND':'Для семейства не закреплён пригодный объём',
    'STRICT_FILTER_PROVENANCE_DIFFERS':'Фильтрация опирается на разные редакции P16',
    'PHYSICAL_FRAME_MISMATCH':'Различаются физические опоры',
    'WAIT_ANALYSIS':'Ожидается численная сводка животного',
    'INCOMPLETE_DECLARED_PAIR':'Доступна часть заранее объявленных полей пары',
    'MISSING_REQUIRED_STRATUM':'Отсутствует подтверждённый вклад обязательной страты',
    'STRATA_ESTIMAND_UNSUPPORTED':'Этот показатель не нормируется взвешиванием страт',
    'EXACT_INTERSECTION_UNAVAILABLE':'Для выбранных масок отсутствует точное пересечение',
    'OBJECT_DONOR_MEMBERSHIP_UNBOUND':'Нужна опись объектов для донорской опоры',
    'P10_OUTER_NOT_APPLICABLE':'P10 применим внутри рамки',
    'SCENARIO_NOT_IN_SUMMARY':'Состав или профиль отсутствует в закреплённой сводке',
    'COMMON_PAIR_FRAME_REQUIRED':'Требуется одна физическая опора для пары',
    'REGISTERED_UNION_PARTITION_AND_OWNERSHIP_REQUIRED':'Требуется регистрация объединения полей',
    'COMMON_SAMPLING_FRAME_UNBOUND':'Общая опора сравнения не закреплена для этих сводок',
    'WAIT_ANIMAL_SUMMARY':'Ожидаются сводки проектов',
    'WAIT_METRIC':'Измерение для части ожидаемых животных недоступно',
    'WAIT_MEMBERS':'В дизайне ожидаются дополнительные животные',
    'FIELD_INSTANCE_ONLY':'Сравнение на уровне обследованных полей',
    'INCOMPLETE_DECLARED_PAIRS':'Требуются полные зарегистрированные пары',
    'PAIR_ID_MISSING':'Отсутствует идентификатор пары',
}
COMPARABILITY = dict(COMPARABLE=ui('Сопоставимо'),DESCRIPTIVE_WITH_LIMITATIONS=ui('Описательное сравнение'),
                     NOT_COMPARABLE=ui('Только локальные значения'),UNKNOWN=ui('Требуется подтверждение сопоставимости'))
WIDTH,HEIGHT = 960,370
PALETTE = ('#15735d','#225c9b','#a25035','#8756a1','#6b6938','#3e6790')
NUMERIC_FILES = ('analysis.json','values.csv','contributions.csv')
SCHEMA = 'compass.animal-analytic-publication/1'
MAX_BYTES = 128*1024**2


def label(code):
    return LABELS.get(code,code)


def reason(code):
    if not code:return '—'
    if code.startswith(('MEASUREMENT_CONFOUNDED:','PROVENANCE_UNKNOWN:')):
        status,target,pin=code.split(':')
        title='Различаются' if status=='MEASUREMENT_CONFOUNDED' else 'Не подтверждены'
        pin={'preparation_policy_sha256':'правила подготовки W','model_sha256':'веса модели',
             'inference_profile_sha256':'профиль инференса','model_input_contract_sha256':'условия входа W',
             'profile_sha256':'профиль сборки','method':'метод сборки','route':'маршрут','mode':'режим'}.get(pin,pin)
        return f'{title} параметры {A.NAMES.get(target,target)} · {pin}'
    return REASONS.get(code,code)


def fmt(value):
    return '—' if value is None else format(value,'.8g') if type(value) is float else str(value)

AXIS_UNITS = {
    'мкм': ui('мкм'), 'мкм²': ui('мкм²'), 'мкм³': ui('мкм³'), 'мм³': ui('мм³'),
    'обнаружения/мм³': ui('обнаружения/мм³'), 'обнаружения': ui('обнаружения'),
    'слои': ui('слои'), 'доля': ui('доля'), 'объекты': ui('объекты'), 'п.п.': ui('п.п.'),
    'ADU·мкм³': ui('ADU·мкм³'), 'объекты/мм³': ui('объекты/мм³'),
}


def axis_unit(unit):
    return AXIS_UNITS.get(unit,unit)


def _series(record):
    points=record['points']
    card=record['card']
    metric=record['query']['metric']
    if metric=='ANCHOR_XY':
        rows=[(*p['coordinate'][:2],i) for i,p in enumerate(points)]
        return [(ui('Якоря'),rows,False)],ui('X, мкм'),ui('Y, мкм'),None
    if metric=='AXIAL_DENSITY':
        rows=[(p['z_um'],p['value'],i) for i,p in enumerate(points) if number(p['value'])]
        return [(ui('Якоря по Z'),rows,True)],ui('Исходная Z, мкм'),card['unit'],None
    if metric=='RAW_DISTRIBUTION':
        families=defaultdict(list)
        for r in points:
            families[r['family']].append((r['level'],r['value'],None))
        return [(ui('Семейство {0}',k),sorted(v),True) for k,v in sorted(families.items())],'Native RAW, ADU',ui('Доля объёма'),None
    if card.get('curve'):
        rows=[(v['radius_um'],v['value'],None) for v in card['curve'] if number(v['value'])]
        return [(ui('Кривая по радиусу'),rows,True)],ui('Радиус, мкм'),card['unit'],None
    if metric in (*A.MORPH,'OBJECT_RAW_MEDIAN','OBJECT_RAW_CONTRAST','NN_MEDIAN','NEUN_DAPI_VOLUME_RATIO'):
        families=defaultdict(list)
        for i,point in enumerate(points):
            if number(point.get('value')):
                key=point.get('family') if card.get('by_family') else None
                families[key].append((point['value'],i))
        series=[]
        for family in sorted(families,key=str):
            sorted_rows=sorted(families[family])
            n=len(sorted_rows)
            # Display quantile samples for large distributions. The table keeps every ID.
            positions=range(n) if n<=481 else sorted({round((n-1)*i/480) for i in range(481)})
            rows=[(sorted_rows[k][0],(k+1)/n,sorted_rows[k][1]) for k in positions]
            series.append((ui('Семейство {0}',family) if family else ui('Объекты'),rows,True))
        return series,card['unit'],ui('Накопленная доля'),None
    grouped=defaultdict(list)
    for i,point in enumerate(points):
        if number(point.get('value')):
            grouped[(point.get('family'),point['scene_id'])].append((point['value'],i))
    if card.get('by_family') and len(card['by_family'])>1:
        series=[(ui('Семейство {0}',k),[(i+1,sample(x for x,_ in rows)['median'],rows[0][1])
                 for i,(key,rows) in enumerate(grouped.items()) if str(key[0])==k],False)
                for k in card['by_family']]
    else:
        rows=[(i+1,sample(x for x,_ in rows)['median'],rows[0][1])
              for i,rows in enumerate(grouped.values())]
        series=[(ui('Медианы по полям') if any(len(v)>1 for v in grouped.values()) else ui('Поля'),rows,False)]
    return series,ui('Поле в порядке таблицы'),card['unit'] or record['endpoint']['unit'],card['value']


def _plot(series,x_axis,y_axis,*,avg=None,animal_labels=None,separate=False,series_color=None,translate=str):
    x_axis=translate(axis_unit(x_axis))
    y_axis=translate(axis_unit(y_axis))
    series=[s for s in series if s[1]]
    full_width=WIDTH
    columns=min(3,len(series)) if separate else 1
    bands=math.ceil(len(series)/columns) if separate and columns else 1
    height=HEIGHT*max(1,bands)
    parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{full_width}" height="{height}" viewBox="0 0 {full_width} {height}">',
           f'<rect width="{full_width}" height="{height}" fill="#f9fafb"/>']
    hits=[]
    numeric=[v for _,points,_ in series for _,v,_ in points]
    if not numeric:
        note=escape(translate(ui('Для выбранного показателя нет доступных значений')))
        parts.append(f'<text x="36" y="82" font-size="20" fill="#334155">{note}</text>')
    x_all=[x for _,points,_ in series for x,_,_ in points]
    for idx,(title,points,connect) in enumerate(series):
        color=series_color or PALETTE[idx%len(PALETTE)]
        width=(full_width-32)/columns
        col,band=(idx%columns,idx//columns) if separate else (0,0)
        left=89+col*width; right=width*(col+1)-4
        y0=HEIGHT*band
        top,bottom=y0+78,y0+267
        xv=[x for x,_,_ in points] if separate else x_all
        yv=[y for _,y,_ in points] if separate else numeric
        if number(avg) and not separate:
            yv=yv+[avg]
        lo,hi=min(yv),max(yv)
        gap=(hi-lo) or max(1.,abs(hi)*.14)
        lo,hi=lo-.08*gap,hi+.08*gap
        xmin,xmax=min(xv),max(xv)
        if animal_labels and not separate and len(animal_labels)>1:
            xmin,xmax=min(animal_labels)-.15,max(animal_labels)+.15
        def xy(x,y):
            px=left+(right-left)*(x-xmin)/(xmax-xmin) if xmax>xmin else (left+right)/2
            return px,bottom-(bottom-top)*(y-lo)/(hi-lo)
        if idx==0 or separate:
            heading=translate(title) if separate else y_axis
            parts.append(f'<text x="{left}" y="{y0+38}" font-size="15" fill="#21384a">{escape(heading)}</text>')
            if separate and not animal_labels:
                parts.append(f'<text x="{left}" y="{y0+58}" font-size="12" fill="#21384a">{escape(y_axis)}</text>')
            for tick in range(5):
                v=lo+(hi-lo)*tick/4;yy=xy(xmin,v)[1]
                parts.append(f'<path d="M{left:.2f} {yy:.2f}H{right:.2f}" stroke="#d4dce4"/>'
                             f'<text x="{left-8:.2f}" y="{yy+4:.2f}" text-anchor="end" font-size="12">{escape(fmt(v))}</text>')
            if animal_labels and not separate:
                for x,name in animal_labels.items():
                    px,_=xy(x,lo)
                    parts.append(f'<text x="{px:.2f}" y="{y0+294}" text-anchor="middle" font-size="13">{escape(name)}</text>')
            elif not animal_labels:
                xticks=[xmin,(xmin+xmax)/2,xmax] if xmax>xmin else [xmin]
                for x in xticks:
                    px,_=xy(x,lo)
                    parts.append(f'<text x="{px:.2f}" y="{y0+288}" text-anchor="middle" font-size="12">{escape(fmt(x))}</text>')
                parts.append(f'<text x="{(left+right)/2:.2f}" y="{y0+313}" text-anchor="middle" font-size="14">{escape(x_axis)}</text>')
        if connect:
            coords=' '.join(f'{px:.2f},{py:.2f}' for px,py in (xy(x,y) for x,y,_ in points))
            parts.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="2"/>')
        for x,y,key in points:
            px,py=xy(x,y)
            parts.append(f'<circle cx="{px:.2f}" cy="{py:.2f}" r="{6 if animal_labels else 3}" fill="{color}"/>')
            if key is not None:
                hits.append((px,py,key))
        if number(avg) and idx==0 and not separate and not animal_labels:
            yy=xy(xmin,avg)[1]
            guide=escape(translate(ui('Пунктир · итог животного')))
            parts.append(f'<path d="M{left:.2f} {yy:.2f}H{right:.2f}" stroke="#3f505d" stroke-dasharray="5 3"/>'
                         f'<text x="97" y="343" font-size="13" fill="#334155">{guide}</text>')
        if separate and animal_labels:
            scale=escape(translate(ui('Индивидуальная шкала')))
            parts.append(f'<text x="{(left+right)/2:.2f}" y="{y0+305}" text-anchor="middle" font-size="13">{scale}</text>')
    return ''.join(parts+['</svg>']),hits


def project_order(value):
    order=list(dict.fromkeys(pid for group in value['result']['groups'] for pid in group['projects']))
    return order+sorted(set(value['observations'])-set(order))


def plot(value,*,translate=str):
    if value['schema']==A.SCHEMA:
        series,x_axis,y_axis,avg=_series(value)
        return _plot(series,x_axis,y_axis,avg=avg,separate=len(series)>1,translate=translate)
    observations=value['observations']
    units={cell['unit'] for cell in observations.values() if number(cell.get('value'))}
    comparable=value['result']['comparability_status'] in ('COMPARABLE','DESCRIPTIVE_WITH_LIMITATIONS')
    common=comparable and len(units)==1
    names={}
    rows=[]
    for index,pid in enumerate(project_order(value),1):
        cell=observations[pid]
        name=value['plan']['inputs'][pid]['biological_unit_id']
        names[index]=name
        if number(cell.get('value')):
            rows.append((name,[(index,cell['value'],pid)],False))
    q=value['query']
    index=q['component'] if q['metric'] in A.CLUSTERS else A.G.TARGETS.index(q['target'])
    color=PALETTE[index%len(PALETTE)]
    if common:
        points=[point for _,group,_ in rows for point in group]
        return _plot([('Животные',points,False)],ui('Животное'),next(iter(units)),
                     animal_labels=names,series_color=color,translate=translate)
    return _plot(rows,ui('Животное'),ui('Локальные значения'),separate=True,animal_labels=names,
                 series_color=color,translate=translate)


def chart(value):
    return plot(value)[0]


def value_rows(value):
    if value['schema']==A.SCHEMA:
        return [(value['project'].get('biological_unit_id') or value['source_project_id'],value['id'],value['card'])]
    plan=value['plan']
    return [(plan['inputs'][p]['biological_unit_id'],value['observations'][p].get('case_id'),
             value['observations'][p]) for p in project_order(value)]


def description(q):
    cohorts=dict(ALL_EXPECTED=ui('Все поля'),QC_SELECTED=ui('Утверждённые QC'),EXPLICIT_INCLUDE=ui('Оставленные явно'),
                 EXPLICIT_EXCLUDE=ui('Исключённые явно'),BROAD_STRICT=ui('Расширенный QC'))
    profiles=dict(ALL_IDS=ui('Все ID'),WITHOUT_BAD=ui('Без BAD'),WITHOUT_BAD_OR_CENSORED=ui('Без BAD и усечённых'),
                  STRICT_SCALARS=ui('Строгие маски'))
    count=dict(N_anchor=ui('По якорю'),N_intersect=ui('По пересечению'),N_P10=ui('Полные объекты P10'))
    zones=dict(WHOLE=ui('Вся опора'),INNER=ui('Внутри рамки'),OUTER=ui('Снаружи рамки'))
    metric=q['metric'];target=A.NAMES[q['target']]
    if q.get('donor'):
        target=ui('{0} в {1}',target,A.NAMES[q['donor']])
    elif q.get('partner') and metric in A.PAIR:
        target+=' / '+A.NAMES[q['partner']]
    names=[target,cohorts.get(q['cohort'],q['cohort'])]
    if not metric.startswith('P16') and metric not in (*A.DIAGNOSTICS,'RAW_DISTRIBUTION'):
        names.append(profiles[q['target_profile']])
        if q['donor_profile']!=q['target_profile'] and (q['donor'] or metric in A.PAIR):
            names.append(ui('Донор · {0}',profiles[q['donor_profile']]))
    if metric in (*A.GEOMETRY,*A.SIGNAL,*A.MORPH):
        names.append(zones[q['zone']])
    if metric in A.COUNTS_SENSITIVE:
        names.append(count[q['count_rule']])
    scaled=q['depth']==A.S.SECTION and (metric in A.SECTION_SENSITIVE or metric in A.SIGNAL and q['signal_depth'])
    names.append(ui('Оценка на {0:g} мкм',q['thickness_um']) if scaled else ui('Наблюдение'))
    return join_text(' · ',names)

def _table(headers,rows):
    return '<table><thead><tr>'+''.join(f'<th>{escape(str(h))}</th>' for h in headers)+'</tr></thead><tbody>'+''.join(
        '<tr>'+''.join(f'<td>{escape(fmt(x))}</td>' for x in row)+'</tr>' for row in rows)+'</tbody></table>'


def scenario_name(key):
    cohort,profile=key.split('|')
    name={'ALL_EXPECTED':'Все поля','QC_SELECTED':'Утверждённые QC','BROAD_STRICT':'Расширенный QC'}.get(cohort,cohort)
    masks={'ALL_IDS':'все маски','STRICT_SCALARS':'строгие маски'}.get(profile,profile)
    return name+' · '+masks


def optical_details(value):
    if value['query']['metric'] not in (*A.NATIVE_SIGNAL,'OBJECT_RAW_CONTRAST'):
        return ''
    records=([value] if value['schema']==A.SCHEMA else
             [value['measurements'][p] for p in project_order(value) if value['measurements'].get(p)])
    parts=[]
    for record in records:
        card=record['card']
        bio=record['project'].get('biological_unit_id') or record['source_project_id']
        name=record['query']['metric']
        points=record['points']
        native=card.get('native_observation') or card
        families=card.get('by_family',{})
        rows=[]
        for family,row in sorted(families.items()):
            if row['value'] is not None:
                rows.append((family,row['value'],row.get('unit','ADU'),row['coverage']['numeric'],
                             row.get('denominator')))
        note=('<p>Контраст к локальному фону, безразмерная техническая диагностика.</p>'
              if name=='OBJECT_RAW_CONTRAST' else
              '<p>Общая шкала '+escape(card['unit'])+' · <code>'+escape(card['raw_calibration'])+'</code></p>'
              if card.get('raw_calibration') else
              '<p>Наблюдение в локальной шкале.</p>' if not number(card.get('value')) or name not in A.SIGNAL_GEOMETRIC else '')
        c=card['coverage']
        if 'expected_objects' in c:
            note+=f"<p>Измерено объектов {c['numeric_objects']}/{c['expected_objects']}.</p>"
        if native and (native.get('state')!=card['state'] or native.get('value')!=card['value']):
            note+='<p>'+escape('Исходное наблюдение '+fmt(native.get('value'))+' '+(native.get('unit') or '')+
                               ' · '+reason(native.get('reason')) )+'</p>'
        if points and name!='OBJECT_RAW_CONTRAST' and any(r.get('family') is None for r in points):
            n=len({r['scene_id'] for r in points if r.get('family') is None})
            if n:note+=f'<p>Семейство съёмки не подтверждено у полей: {n}.</p>'
        if card.get('reason'):
            note+='<p>'+escape(reason(card['reason']))+'</p>'
        if rows:
            note+=_table(('Семейство съёмки','Исходное значение','Единицы','Поля','Знаменатель'),rows)
        rejections=card.get('reasons')
        if isinstance(rejections,dict) and rejections:
            note+=_table(('Причина недопуска','Число объектов' if 'expected_objects' in c else 'Число полей'),
                         [(reason(k),n) for k,n in sorted(rejections.items())])
        if note:
            parts.append('<h4>'+escape(bio)+'</h4>'+note)
    return '<h3>Нативный сигнал и охват</h3>'+''.join(parts) if parts else ''


def p10_details(value):
    common=value.get('decisions',{}).get('common_p10')
    if not common:
        return ''
    profile=_table(('Канал','D95 X, Y, Z, мкм','Полных объектов TRAIN','Полей TRAIN'),
        [(A.NAMES[t],', '.join(fmt(v) for v in common['D95_xyz_um'][t]),r['objects'],r['scenes'])
         for t,r in common['support'].items()])
    readiness=_table(('Животное','Пересчёт сводки'),
        [(value['plan']['inputs'][pid]['biological_unit_id'],'Готов' if r['state']=='READY' else reason(r['reason']))
         for pid,r in common['preparation'].items() if pid in value['plan']['inputs']])
    return '<h3>Общий эталон P10</h3><p><code>'+escape(common['reference_id'])+'</code></p>'+profile+readiness


def details_html(value):
    if value['schema']!=A.SCHEMA:
        result=value['result']
        blocks=[f"<p>Биологическое n={value['biological_n']} · {escape(result['comparability_status'])} · "
                f"Δ {escape(fmt(result['estimate']))}</p>"]
        blocks.append('<ul>'+''.join('<li>'+escape(reason(r))+'</li>' for r in result['reasons'])+'</ul>')
        blocks.append(_table(('Группа','Допущено / ожидается','Среднее','SD'),
            [(g['term_id'],f"{len(g['retained_projects'])}/{g['expected'] if g['expected'] is not None else len(g['declared_projects'])}",
              g['value'],g['SD']) for g in result['groups']]))
        blocks.append('<h3>Чувствительность к составу</h3>'+_table(
            ('Животное','Сценарий','Значение','Числитель','Знаменатель','Поля'),
            [(value['plan']['inputs'][pid]['biological_unit_id'],scenario_name(name),v['card']['value'],
              v['card'].get('numerator'),v['card'].get('denominator'),
              f"{v['card']['coverage']['numeric']}/{v['card']['coverage']['expected']}")
             for pid in project_order(value) for name,v in value['sensitivity'].get(pid,{}).items()]))
        return ''.join(blocks)+p10_details(value)+optical_details(value)
    c=value['card']
    content=f"<p>{escape(reason(c['reason']))} · {escape(c['state'])} · {escape(value['actual_depth'])}</p>"
    if c.get('reference_id'):
        content+='<p>Модель PCA/GMM <code>'+escape(c['reference_id'])+'</code></p>'
    if 'eligible_objects' in c:
        content+=_table(('Поля','Полных объектов','Допущено','Назначено','В компоненте'),[
            (f"{c['admissible_fields']}/{c['expected_fields']}",c['complete_objects'],
             c['eligible_objects'],c['assigned_objects'],c['component_objects'])])
    if c.get('strata'):
        content+=_table(('Страта','Вес','Значение','Поля'),[(key,row['weight'],row['value'],
                    f"{row['coverage']['numeric']}/{row['coverage']['expected']}")
                    for key,row in c['strata'].items()])
    if c.get('count_sensitivity'):
        d=c['count_sensitivity']
        content+=_table(('Разность счёта','До равенства','Для смены знака','Изменение'), [
            (d['delta'],d['to_equal'],d['to_reverse'],d['change_channels'])])
    if c.get('check_bias'):
        content+=_table(('CHECK · GT TH−NeuN','Разность предсказаний','Разность смещений'),
                       [(v['GT_difference'],v['prediction_difference'],v['bias_difference']) for v in c['check_bias']])
    if c.get('by_family') and value['query']['metric'] not in (*A.NATIVE_SIGNAL,'OBJECT_RAW_CONTRAST'):
        content+=_table(('Семейство','Значение','Знаменатель','Поля'),[
            (family,row['value'],row.get('denominator'),f"{row['coverage']['numeric']}/{row['coverage']['expected']}")
            for family,row in c['by_family'].items()])
    if c.get('distribution'):
        d=c['distribution']
        keys=('numeric','minimum','maximum','mean','SD','P10','P25','median','P75','P90','P95','IQR')
        content+=_table(('Объекты','Мин.','Макс.','Среднее','SD','P10','P25','Медиана','P75','P90','P95','IQR'),
                        [[d.get(k) for k in keys]])
    return content


def html(value):
    q=value['query'];title=label(q['metric']);rows=value_rows(value)
    result=value.get('result')
    extra=''
    if result:
        extra='<h2>Контраст</h2><p>'+escape(f"Δ {fmt(result['estimate'])} · кратность {fmt(result['fold'])} · "
             f"разность долей, п.п. {fmt(result.get('percentage_points'))}")+'</p>'
    else:
        c=value['card']
        extra=f'<p>{escape(c.get("actual_support") or c.get("native_domain") or "")} · {escape(value["actual_depth"])}</p>'
        if c.get('reference_id'):extra+=f'<p>PCA/GMM {escape(c["reference_id"])}</p>'
        if c.get('by_family') and value['query']['metric'] not in (*A.NATIVE_SIGNAL,'OBJECT_RAW_CONTRAST'):
            extra+='<h2>Семейства съёмки</h2>'+_table(('Семейство','Значение','Знаменатель'),
                [(k,r['value'],r.get('denominator')) for k,r in c['by_family'].items()])
    return ('<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<style>body{font:16px system-ui;color:#203548;max-width:1100px;margin:32px auto;padding:0 18px}'
            'table{border-collapse:collapse;width:100%;font-size:.9em}td,th{border-bottom:1px solid #dce4ed;padding:8px;text-align:left}'
            'svg{max-width:100%;height:auto}code{overflow-wrap:anywhere}</style>'
            f'<title>COMPASS · {escape(title)}</title><h1>{escape(title)}</h1><p>{escape(description(q))}</p>'
            f'<p>{escape(A.unit_and_formula(q)["formula"])}</p>{chart(value)}'
            +_table(('Животное','Число','Числитель','Знаменатель','Единицы','Поля','Основание'),
              [(name,c['value'],c.get('numerator'),c.get('denominator'),c['unit'],
                f"{c['coverage']['numeric']}/{c['coverage']['expected']}",reason(c.get('reason'))) for name,_,c in rows])
            +details_html(value)+extra+f'<p>Редакция <code>{value["id"]}</code></p>'
            '<p><a href="values.csv">Точные значения</a> · <a href="contributions.csv">Вклады и ID</a> · '
            '<a href="analysis.json">Численная публикация JSON</a></p></html>')


def _csv(headers,records):
    s=StringIO(newline='')
    w=csv.writer(s);w.writerow(headers)
    w.writerows(records)
    return s.getvalue().encode()


def exact_tables(value):
    listed=value_rows(value)
    values=_csv(('animal','case_id','value','numerator','denominator','unit','state','reason','eligible_fields','expected_fields'),
                ((n,i,r['value'],r.get('numerator'),r.get('denominator'),r['unit'],r['state'],r.get('reason'),
                  r['coverage']['numeric'],r['coverage']['expected']) for n,i,r in listed))
    measurements=[value] if value['schema']==A.SCHEMA else [m for m in value['measurements'].values() if m]
    contributions=_csv(('animal','case_id','scene_id','object_id','object_key','value','numerator','denominator',
                         'physical_row_id','source','reason','target','donor','zone','depth','filter','family','case_context'),
        ((m['project'].get('biological_unit_id'),m['id'],r['scene_id'],r.get('id'),r.get('object_key'),
           r.get('value'),r.get('numerator'),r.get('denominator'),r.get('source_id'),
           canonical(r['source']).decode() if r.get('source') else None,r.get('reason'),
           r.get('object_target') or m['query']['target'],m['query']['donor'],m['query']['zone'],m['actual_depth'],
           m['query']['target_profile'],r.get('family'),canonical(m['query']).decode())
         for m in measurements for r in m['points']))
    return values,contributions


def verify(value):
    if value.get('schema')==A.SCHEMA:
        verify_sealed(value,A.SCHEMA)
        require(A.query(**value['query'])==value['query'] and value['endpoint']==A.unit_and_formula(value['query'])
                and value['biological_n']==1 and value['actual_depth'] in A.S.DEPTHS,
                'ANALYTIC_QUERY','Изменилась редакция измерения.')
        return value
    return X.validate(value)


def _parse(raw):
    return verify(verify_sealed(_json(raw),SCHEMA)['measurement'])


def _read_zip(path):
    try:
        with ZipFile(path) as archive:
            members=archive.infolist()
            require(len(members)==len(NUMERIC_FILES) and set(archive.namelist())==set(NUMERIC_FILES)
                    and all(not part.is_dir() and part.file_size<=MAX_BYTES for part in members),
                    'ANALYTIC_ATTACHMENT','Численное приложение неполно или превышает допустимый размер.')
            value=_parse(archive.read('analysis.json'))
            for name,expected in zip(NUMERIC_FILES[1:],exact_tables(value)):
                require(archive.read(name)==expected,'ANALYTIC_ATTACHMENT','Таблицы расходятся с численной записью.')
            return value
    except BadZipFile as error:
        require(False,'ANALYTIC_ATTACHMENT',f'Повреждено численное приложение. {error}')


def read(path):
    p=Path(path)
    if p.is_dir():
        p=p/'analysis.json'
    if p.suffix.lower()=='.zip':
        return _read_zip(p)
    if p.suffix.lower()=='.pdf':
        with TemporaryDirectory(prefix='compass-analytic-read-') as temp:
            target=Path(temp)/PACKAGE
            with target.open('xb') as output:
                _verify_attachment(p,None,lambda:None,output=output)
            return _read_zip(target)
    raw,_=_read_bytes(p,MAX_BYTES)
    return _parse(raw)


def _pdf(path,attachment,value):
    from PySide6.QtCore import QByteArray,QMarginsF,QRectF
    from PySide6.QtGui import QGuiApplication,QPdfWriter,QPageSize,QPageLayout,QPainter,QFont,QColor,QTextDocument
    from PySide6.QtSvg import QSvgRenderer
    app=QGuiApplication.instance() or QGuiApplication(['compass-analytics','-platform','offscreen'])
    writer=QPdfWriter(str(path));writer.setResolution(96)
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.A4),QPageLayout.Landscape,QMarginsF(10,10,10,10)))
    writer.setTitle('COMPASS · '+label(value['query']['metric']))
    writer.addFileAttachment(PACKAGE,QByteArray(attachment.read_bytes()),'application/zip')
    p=QPainter(writer)
    require(p.isActive(),'ANALYTIC_PDF','Не удалось создать PDF.')
    def text(x,y,title,size=11):
        p.setFont(QFont('DejaVu Sans',size));p.setPen(QColor('#203548'));p.drawText(x,y,title)
    try:
        text(10,26,label(value['query']['metric']),18)
        text(10,50,description(value['query']),9)
        renderer=QSvgRenderer(QByteArray(chart(value).encode()))
        require(renderer.isValid(),'ANALYTIC_CHART','Не удалось прочитать график.')
        renderer.render(p,QRectF(6,60,writer.width()-12,340))
        y=429
        for n,_,r in value_rows(value):
            text(10,y,f"{n}  {fmt(r['value'])} {r['unit'] or ''}   "
                f"Числитель {fmt(r.get('numerator'))}  Знаменатель {fmt(r.get('denominator'))}   "
                f"Поля {r['coverage']['numeric']}/{r['coverage']['expected']}")
            y+=22
            if y>writer.height()-75:
                require(writer.newPage(),'ANALYTIC_PDF','Ошибка новой страницы.')
                y=40
        text(10,y+15,'Точные таблицы и исходные ID во вложении '+PACKAGE,9)
        text(10,y+35,value['id'],9)
        if value.get('result'):
            require(writer.newPage(),'ANALYTIC_PDF','Ошибка новой страницы.')
            result=value['result']
            text(10,26,'Допуск и чувствительность',18)
            notes=QTextDocument()
            notes.setHtml('<p>'+escape(result['comparability_status']+' · Δ '+fmt(result['estimate']))+'</p><ul>'+
                ''.join('<li>'+escape(reason(r))+'</li>' for r in result['reasons'])+'</ul>'+
                _table(('Животное','Сценарий','Значение','Охват'),[
                    (value['plan']['inputs'][pid]['biological_unit_id'],n,v['card']['value'],
                     f"{v['card']['coverage']['numeric']}/{v['card']['coverage']['expected']}")
                    for pid,scopes in value['sensitivity'].items() for n,v in sorted(scopes.items())]))
            notes.setTextWidth(writer.width()-30)
            p.save();p.translate(10,42);notes.drawContents(p,QRectF(0,0,writer.width()-30,writer.height()-70));p.restore()
        optical=p10_details(value)+optical_details(value)
        if optical:
            notes=QTextDocument()
            notes.setHtml(optical)
            notes.setTextWidth(writer.width()-30)
            page_height=writer.height()-64
            top=0
            while top<notes.size().height():
                require(writer.newPage(),'ANALYTIC_PDF','Ошибка новой страницы.')
                p.save();p.setClipRect(QRectF(10,26,writer.width()-30,page_height));p.translate(10,26-top)
                notes.drawContents(p,QRectF(0,top,writer.width()-30,page_height))
                p.restore()
                top+=page_height
    finally:
        p.end()


def publish(directory,value,*,cancel=None):
    verify(value)
    dst=Path(directory).expanduser().resolve()
    require(dst.parent.is_dir() and not dst.exists(),'ANALYTIC_PUBLISH_PATH','Укажите новое имя папки отчёта.')
    with TemporaryDirectory(dir=dst.parent,prefix='.compass-analytics-') as tmp:
        stage=Path(tmp)/'ready';stage.mkdir()
        values,points=exact_tables(value)
        data=canonical(sealed(dict(schema=SCHEMA,measurement=value)))
        require(len(data)<=MAX_BYTES,'ANALYTIC_SIZE','Публикация превышает лимит переносимого файла.')
        for name,blob in (('analysis.json',data),('values.csv',values),('contributions.csv',points),
                          ('report.html',html(value).encode())):
            check_cancel(cancel);atomic_bytes(stage/name,blob)
        with ZipFile(stage/PACKAGE,'w',ZIP_DEFLATED) as f:
            for name in NUMERIC_FILES:
                f.write(stage/name,name)
        cmd=[sys.executable,'-m','czi_route.analysis_summary_report','--pdf',str(stage)]
        with (Path(tmp)/'pdf.log').open('wb') as log:
            worker=subprocess.Popen(cmd,env=dict(os.environ,QT_QPA_PLATFORM='offscreen'),stdout=log,stderr=subprocess.STDOUT)
            try:
                while worker.poll() is None:
                    check_cancel(cancel)
                    try:worker.wait(timeout=.2)
                    except subprocess.TimeoutExpired:pass
            finally:
                if worker.poll() is None:
                    worker.terminate()
                    try:worker.wait(timeout=5)
                    except subprocess.TimeoutExpired:worker.kill();worker.wait()
        require(worker.returncode==0,'ANALYTIC_PDF','Сбой формирования PDF. '+(
            (Path(tmp)/'pdf.log').read_text(errors='replace')[-450:] if worker.returncode else ''))
        _verify_attachment(stage/'report.pdf',file_hash(stage/PACKAGE),lambda:check_cancel(cancel))
        check_cancel(cancel)
        require(not dst.exists(),'ANALYTIC_PUBLISH_PATH','Папка отчёта уже существует.')
        stage.rename(dst)
    return dst


if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--pdf':
        p=Path(sys.argv[2]);_pdf(p/'report.pdf',p/PACKAGE,read(p))
