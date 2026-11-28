"""Typed project coverage and portable T54 reports; no significance/winner fit."""
from __future__ import annotations
import csv,html,io,json
from .transfer_metrics import paired_summary


def summarize(plan,commits):
    by_id={r['task']['id']:r for r in commits};rows=[]
    for task in plan['tasks']:
        actual=by_id.get(task['id']);metrics={}
        for key in ('AP50','AP75'):
            b=actual['base']['metrics'][key]['value'] if actual else None
            f=actual['frozen']['metrics'][key]['value'] if actual else None
            metrics[key]=dict(base=b,frozen=f,delta=None if b is None or f is None else f-b,
                delta_percentage_points=None if b is None or f is None else 100*(f-b))
        rows.append(dict(task_id=task['id'],scenario_id=task['scenario_id'],target=task['target'],
            test_project_id=task['test_project_id'],biological_unit_id=task['biological_unit_id'],
            state='MEASURED_SYN_ONLY' if actual else task['state'] if task['state']=='UNAVAILABLE' else 'NOT_RUN',
            reason=task['reason'] if not actual else None,metrics=metrics,
            expected_sources=task['expected_sources'],numeric_sources=len(actual['source_rows']) if actual else 0,
            local_fit_class=actual['local_fit_class'] if actual else 'UNKNOWN',
            novelty_class=actual['novelty_class'] if actual else 'UNKNOWN_OR_CONTAMINATED',
            test_use_history=actual['test_use_history'] if actual else task['source_test_use_history'],
            checkpoint_sha256=(task['model'] or {}).get('weights_sha256'),
            scientific_qualification='NOT_QUALIFIED',CHECK_released=False))
    summaries=[]
    for target in ('488_soma','647_soma','DAPI_nucleus'):
        kinds=('LOPO','LOTO','LOEO') if plan['kind']=='PIPELINE_PROCEDURE_TRANSFER' else sorted({t['scenario_id'] for t in plan['tasks'] if t['target']==target})
        for kind in kinds:
            field='scenario_kind' if plan['kind']=='PIPELINE_PROCEDURE_TRANSFER' else 'scenario_id'
            tasks=[t for t in plan['tasks'] if t['target']==target and t[field]==kind]
            ids={t['id'] for t in tasks};selected=[r for r in rows if r['task_id'] in ids]
            for metric in ('AP50','AP75'):
                summaries.append(dict(target=target,scenario_kind=kind,metric=metric,
                    **paired_summary([r['metrics'][metric] for r in selected],len(tasks))))
    return dict(schema='czi-route.transfer-report/1',evaluation_id=plan['id'],kind=plan['kind'],profile=plan['profile'],
        source_study_id=plan['source_study_id'],rows=rows,summaries=summaries,
        expected_procedure_cells=42,nominal_training_trajectories=126,
        expected_project_outcomes=len(plan['tasks']),measured_project_outcomes=len(commits),
        full_design_complete=bool(plan['tasks']) and len(commits)==len(plan['tasks']),
        scientific_procedure_state=plan['scientific_procedure_state'],scientific_exact_state=plan['scientific_exact_state'],
        CHECK_released=False,scientific_model_C=False,human_GT_created=False,real_biological_n_added=0,
        weights_selection_from_results=False,new_training_jobs=0,route_method_effects='NOT_TESTED',
        source_history_preserved=True,upstream_pretraining_claim='NOT_APPLICABLE_TO_SYN_ADAPTER_NO_BIOLOGICAL_CLAIM')


def report_files(data):
    e=lambda v:html.escape('—' if v is None else str(v))
    body=''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in
        (r['scenario_id'],r['target'],r['test_project_id'],r['state'],r['novelty_class'],r['test_use_history'],
         r['metrics']['AP50']['base'],r['metrics']['AP50']['frozen'],r['metrics']['AP50']['delta_percentage_points'],
         r['numeric_sources'],r['expected_sources'],r['reason']))+'</tr>' for r in data['rows'])
    summary=''.join('<tr>'+''.join('<td>'+e(v)+'</td>' for v in (s['target'],s['scenario_kind'],s['metric'],
        s['numeric_projects'],s['expected_projects'],(s['full_design'] or {}).get('mean'),
        (s['available_subset'] or {}).get('mean'),s['reason']))+'</tr>' for s in data['summaries'])
    text=('<!doctype html><html lang="ru"><meta charset="utf-8"><title>Оценка переноса · T54</title>'
        '<style>body{font:16px sans-serif;margin:24px;color:#203347}table{border-collapse:collapse}td,th{border:1px solid #bbc;padding:7px}.note{background:#fff0c8;padding:14px}</style>'
        '<h1>Оценка переноса сохранённых моделей · SYN</h1>'
        '<p class="note">Инженерные3D-фантомы и маленькая сеть. Полный CPSAM и научный T54 не квалифицированы. '
        'Реальный CHECK закрыт; человеческая GT0, реальные новые n0, common C не изменяется. '
        'Никакого обучения или выбора моделей по этим результатам.</p>'
        '<p>Тип: '+e(data['kind'])+'. Study '+e(data['source_study_id'])+'. Поколение '+e(data['evaluation_id'])+'. '
        f'Измерено проектов {data["measured_project_outcomes"]}/{data["expected_project_outcomes"]}. '
        'Полный procedure design:42 модели/126 планируемых обучений. Это не фактически выполненные126.</p>'
        '<p>Веса и base применены к одним байтам normalized W, одной acquired ZYX-сетке и одному frozen route. '
        'AP50/AP75 — micro TP/(TP+FP+FN) внутри проекта; FP отрицательных объёмов включены. '
        'Per-stack positive-object AP на отрицательной GT остаётся null. Дельта — frozen−base,100×дельта в процентных пунктах.</p>'
        '<h2>Все ожидаемые результаты проектов</h2><table><tr><th>Сценарий</th><th>Канал</th><th>Проект</th><th>Состояние</th><th>Lineage</th><th>История</th><th>Base AP50</th><th>Frozen AP50</th><th>Δ п.п.</th><th>Числовых</th><th>Ожидаемых источников</th><th>Причина</th></tr>'+body+'</table>'
        '<h2>Полный дизайн и доступная подвыборка</h2><p>Полная сводка null при неполноте. '
        'Нет scene/object p-values, SEM/CI или увеличения biological n. У точного checkpoint новизну определяет полная fit/reference/history lineage, а не диагональ матрицы.</p>'
        '<table><tr><th>Канал</th><th>Сценарий</th><th>Метрика</th><th>Числовых</th><th>Ожидаемых</th><th>Полная Δ</th><th>Доступная Δ</th><th>Причина</th></tr>'+summary+'</table>'
        '<p>Повторная reservation фиксируется до доступа к тестовым массивам; отмена/ошибка не делают их снова независимыми. '
        'Синтетическая reservation не подтверждает научную историю реальных CHECK. Неполные provenance/GT/runtime и O06/O07/O15/O21 сохраняют blockers. '
        'Route-method effects не измерены и не смешаны с эффектом весов.</p></html>')
    output=io.StringIO(newline='');writer=csv.writer(output)
    writer.writerow(['scenario_id','target','test_project_id','state','novelty_class','test_use_history','AP50_base','AP50_frozen','delta_percentage_points','numeric_sources','expected_sources','reason'])
    for r in data['rows']:
        writer.writerow([r['scenario_id'],r['target'],r['test_project_id'],r['state'],r['novelty_class'],r['test_use_history'],r['metrics']['AP50']['base'],r['metrics']['AP50']['frozen'],r['metrics']['AP50']['delta_percentage_points'],r['numeric_sources'],r['expected_sources'],r['reason']])
    return {'report.html':text.encode(),'projects.csv':output.getvalue().encode(),
        'project_metrics.jsonl':(''.join(json.dumps(r,ensure_ascii=False,sort_keys=True,allow_nan=False)+'\n' for r in data['rows'])).encode()}
