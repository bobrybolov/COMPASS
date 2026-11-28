"""Metadata-only route guidance; never a substitute for execution gates."""

from .ui_text import ui
from .core import TARGETS,RouteError

TITLES = [ui("CZI и метаданные"), ui("Пригодность"), ui("Общее Z-окно"), ui("Изображения W/V"),
          ui("Выборка 2 TRAIN + 4 CHECK"), ui("Интерактивная аннотация"), ui("Сечения и потоки"), ui("Дообучение и отчёт"), ui("Пакетное применение модели"), ui("Наблюдаемые измерения 3D"), ui("Отчёт проекта")]


def application_readiness(project, relative):
    """Read durable scalars; never repair history or open model/GT arrays."""
    import json
    from .datasets import inside
    try:
        root = inside(project.directory, relative)
        plan = json.loads((root/'plan.json').read_text()); run = json.loads((root/'run.json').read_text())
        if plan['run_id'] != root.name or run['run_id'] != root.name or run['plan_id'] != plan['plan_id']:
            raise ValueError('run/plan identity')
        if set(run['units']) != {u['key'] for u in plan['units']}: raise ValueError('unit universe')
        counts = {key: 0 for key in ('DONE','BLOCKED','FAILED','PENDING')}
        for value in run['units'].values(): counts[value['state']] += 1
        return run['state'], (ui('Версия {0}: {1}/{2} ожидаемых единиц; заблокировано {3}, ошибок {4}, ожидает {5}. Состояние прочитано из сохранённой версии. SYN не квалифицирует реальную модель C.',
                                  (root.name[:8]), (counts['DONE']), (len(plan['units'])), (counts['BLOCKED']), (counts['FAILED']), (counts['PENDING'])))
    except (OSError,ValueError,KeyError,TypeError):
        return ui('Недоступно'), ui('Не удалось прочитать сохранённую версию. Готовность не установлена; история сохранена.')


def route_readiness(project, scene_id=None, *, application_path=None, measurement_path=None, report_path=None, report_state=None):
    if project is None:
        rows=[{"title": t, "state": ui("Ожидает проект"), "detail": ui("Создайте или откройте проект одного образца.")} for t in TITLES]
        if report_path and report_state:rows[-1].update(state=report_state,detail=ui('Выбран автономный отчёт; исходный проект не открыт. Научная квалификация отдельно.'))
        return rows
    scenes = project.list("scene")
    scene = project.get("scene", scene_id) if scene_id else None
    ratings = (project.get("rating", "current") or {}).get("rows", [])
    current = [r for r in ratings if r["scene_key"] == scene_id and not r.get("stale")]
    window = project.get("window", scene_id) if scene_id else None
    prepared = project.get("prepared", scene_id) if scene_id else None
    sample = project.get("sample", "current")
    from .datasets import annotation_task_status
    all_tasks = project.list('annotation_task')
    tasks = [t for t in all_tasks if annotation_task_status(project,t)['usable']]
    references = project.list("reference")
    sections = project.list("section_dataset")
    flows = project.list("training_flow_cache")
    routes = project.list("full_cellpose_route") + project.list("synthetic_route")
    rows = []
    def add(state, detail):
        rows.append({"title": TITLES[len(rows)], "state": state, "detail": detail})
    add(ui("Подключено") if scenes else ui("Ожидает CZI"),
        ui('Сцен: {0}. ', (len(scenes))) + (ui("Выбрана: ") + scene.get("name", scene_id) if scene else ui("Выберите сцену в таблице.")) + ui(" Один образец, n=1."))
    add(ui("Измерения доступны") if current else ui("Ожидает измерения"),
        ui('У выбранной сцены актуальных строк: {0}; каналов: {1}/3. Предварительные оценки и научная квалификация различаются.', (len(current)), (len({r['target'] for r in current}))))
    add(ui("Устарело") if window and window.get("stale") else ui("Рассчитано") if window else ui("Ожидает raw"),
        (ui('Raw-рекомендация: Z {0}–{1}. ', (window['source_z'][0] + 1), (window['source_z'][-1] + 1)) if window else ui("Добавьте native CZI и рассчитайте общее окно. "))
        + ui("Все каналы используют одно окно; AF488 имеет приоритет."))
    if prepared:
        core = prepared["manifest"].get("core_source_z", prepared["manifest"]["source_z"])
        conflict = window and core != window["source_z"]
        exported = bool(prepared.get('OME_path')) or any(r.get("scene_key") == scene_id and r.get("artifact_sha256") == prepared["artifact"]["sha256"] for r in project.list("prepared_export"))
        add(ui("Устарело") if prepared.get("stale") else ui("Окна различаются") if conflict else ui("OME сохранён") if exported else ui("Сохранено"),
            ui('W/V: core Z {0}–{1}. ', (core[0] + 1), (core[-1] + 1)) +
            (ui("Raw-рекомендация другая; frozen задания сохраняют своё окно. Для новых заданий W/V должны совпасть с выборкой.") if conflict else ui("OME-экспорт проверен; путь указан над изображениями.") if exported else ui("Просмотрите raw/W/V и сохраните OME-экспорт.")))
    else:
        add(ui("Ожидает W/V"), ui("Подготовьте изображения по raw-окну либо импортируйте W/V с точным манифестом."))
    add(ui("Устарело") if sample and sample.get("stale") else ui("Зафиксировано") if sample and sample.get("frozen") else ui("Ожидает фиксации"),
        ui('Выбрано сцен: {0}/6. Заданий с текущими входами: {1}/18; в истории: {2}. CHECK запрещён для настройки/обучения.',
            (len((sample or {}).get('selected', []))), (len(tasks)), (len(all_tasks))))
    from .datasets import reference_status,train_role
    current_refs = [r for r in references if reference_status(project,r,training=False)['usable']]
    current_train = {r['id'] for r in current_refs if train_role(r.get('lineage',{}).get('role'))}
    human = sum(r.get("reference_class") == "HUMAN_CORRECTED_MODEL_ASSISTED_REFERENCE"
                and r.get('validation_scope')!='ENGINEERING_GUI_TEST'
                and r.get('data_kind',r.get('lineage',{}).get('data_kind'))!='SYNTHETIC_DEMONSTRATION'
                and project.meta('validation_scope')!='ENGINEERING_GUI_TEST' for r in current_refs)
    add(ui("Есть человеческие версии") if human else ui("Есть тестовые версии") if current_refs else ui("Нужна новая фиксация") if references else ui("Ожидает проверки"),
        ui('Заданий: {0}; актуальных версий: {1}, человеческих: {2}; в истории: {3}. Актуальность проверена по метаданным; целостность файлов проверяется при использовании.',
            (len(tasks)), (len(current_refs)), (human), (len(references))))
    rows[-1]["annotation_counts"] = len(tasks), len(current_refs), human, len(references)
    current_sections = sum(r.get('reference_id') in current_train for r in sections)
    current_flows = sum(r.get('inputs',{}).get('lineage',{}).get('reference_id') in current_train for r in flows)
    add(ui("Есть актуальные результаты") if current_sections else ui("Только история") if sections else ui("Ожидает TRAIN reference"),
        ui('Для текущих TRAIN: наборов сечений {0}, потоков {1}. Всего в истории: {2} наборов, {3} потоков. Только TRAIN; тестовые результаты не являются научной GT.',
            (current_sections), (current_flows), (len(sections)), (len(flows))))
    real_input=project.setting('real_train_input_manifest','')
    if real_input:
        try:
            from .real_training_data import input_manifest
            input_manifest(real_input,verify_files=False)
            add(ui('Реальные TRAIN · P08 0.4'),ui('Оба TRAIN участвуют в фиксированном обучении: 50 эпох, 50 сечений/канал. '
                'Прогресс и управление — «Реальные TRAIN · 50 эпох». Точность не оценивалась; CHECK закрыт.'))
        except (OSError,ValueError,KeyError,TypeError,RouteError):
            add(ui('Входы P08 0.4 недоступны'),ui('Проверьте выбранный манифест исправленных TRAIN. История сохранена; другой режим не подставляется.'))
    else:
        add(ui("Доступен SYN-цикл"), ui('Синтетических запусков в истории: {0}. Реальный маршрут требует человеческой GT, полного O06 и квалифицированного T34/O15; качество полного SYN Cellpose не принято.', (len(routes))))
    applications=sorted(project.list('project_application'),key=lambda v:v.get('created_at',''))
    last=applications[-1] if applications else None
    relative = application_path or (last or {}).get('path')
    if relative: add(*application_readiness(project,relative))
    else: add(ui('Ожидает фиксации состава'),ui('Зафиксируйте полный состав. Предсказания, человеческая GT и научная квалификация различаются.'))
    measurements=sorted(project.list('measurement_run'),key=lambda v:v.get('created_at',''))
    relative=measurement_path or (measurements[-1]['path'] if measurements else None)
    if relative:
        try:
            from .measurements import measurement_snapshot
            from .application import read
            from .datasets import inside
            root=inside(project.directory,relative);plan=read(root/'plan.json');state,counts,_=measurement_snapshot(root,plan)
            add(state,ui('Выбрана версия {0}: {1}/{2}; заблокировано {3}, ошибок {4}. О08/O09/O10 и научная квалификация отдельно.',
                          (root.name[:8]), (counts['DONE']), (counts['expected']), (counts['BLOCKED']), (counts['FAILED'])))
        except (OSError,ValueError,KeyError,TypeError,RouteError) as error:
            add(ui('Недоступно'),ui('Не удалось подтвердить сохранённую версию измерений: ')+str(error))
    else: add(ui('Ожидает результата'),ui('После шага 9 зафиксируйте измерения либо выполните отдельную аналитическую 3D-проверку без GT.'))
    reports=sorted(project.list('project_report'),key=lambda v:v.get('created_at',''))
    relative=report_path or (reports[-1]['path'] if reports else None)
    if relative:
        try:
            import json
            from pathlib import Path
            from .report_data import source_state
            root=Path(relative) if Path(relative).is_absolute() else project.directory/relative
            data=json.loads((root/'snapshot.json').read_text())
            state=report_state or ('READ_ONLY_IMPORTED' if root.resolve().parent!=(project.directory/'report_releases').resolve() else
                   'CURRENT' if data['source_fingerprint']==source_state(project.directory)[0] else 'STALE / READ_ONLY')
            add(state,ui('Версия {0}:70 G с binding/ограничением; C0/{1}, число объектов UNKNOWN. Целостность проверяется при открытии.', (data['id'][:8]), (data['primary']['expected'])))
        except (OSError,ValueError,KeyError,TypeError):add(ui('Недоступно'),ui('Не удалось прочитать выбранную версию отчёта.'))
    else:add(ui('Ожидает снимка'),ui('Создайте immutable отчёт из сохранённых данных; автономные HTML/CSV/SVG/PDF и readonly ZIP.'))
    return rows
