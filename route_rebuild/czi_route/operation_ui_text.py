"""Localized captions for operation views. Stored values remain source evidence."""

import re

from .ui_text import ui


OPERATIONS = {
    'SUITABILITY_RANK3': ui('Пригодность FULL8 / RANK3'),
    'FINETUNE_FIXED_50': ui('Дообучение трёх каналов'),
    'FINETUNE_ADAPTIVE': ui('Адаптивное обучение · два TRAIN'),
    'APPLY_PROJECT_3D': ui('3D · весь проект'),
    'EXECUTE_UNITS': ui('Дочерняя задача'),
    'COMPARE_ABC': ui('A/B/C · CHECK / весь проект'),
    'FINETUNE_XY_FIXED_100': ui('Дообучение XY · 100 эпох'),
    'FINETUNE_XY_ADAPTIVE': ui('Адаптивное дообучение XY'),
    'CHECK_XY_2D': ui('Проверка XY на CHECK'),
    'CALIBRATE_XY_3D_PROFILE': ui('Профиль сборки 3D по TRAIN'),
    'SELECT_XY_3D_METHOD': ui('Выбор метода сборки 3D'),
    'ASSEMBLE_XY_3D': ui('Сборка 3D из XY'),
    'EVALUATE_XY_3D': ui('Оценка 3D на CHECK'),
    'PREDICT_XY_FOR_ASSEMBLY': ui('Предсказания XY для сборки'),
    'FINETUNE_EXPERIMENT': ui('Дообучение по нескольким проектам'),
    'EXPERIMENT_TRAIN': ui('Дообучение по нескольким проектам'),
    'CHECK_EXPERIMENT': ui('Проверка CHECK по нескольким проектам'),
    'CHECK_EXPERIMENT_3D': ui('Объёмный CHECK по нескольким проектам'),
    'APPLY_EXPERIMENT': ui('Применение модели'),
    'ASSEMBLE_EXPERIMENT': ui('Сборка 3D из XY'),
    'CHECK_CHANNEL_DENSITY': ui('Плотность на CHECK'),
    'IMPORT_CZI': ui('Импорт CZI'),
    'RANK3_RECOMPUTE': ui('Пересчёт RANK3'),
    'IMPORT_SCALAR_MEASUREMENTS': ui('Импорт измерений'),
    'CELLPOSE_SUITABILITY': ui('Пригодность к сегментации'),
    'RAW_Z_WINDOW': ui('Окно Z'),
    'LOAD_SELECTED_RAW': ui('Чтение RAW'),
    'PREPARE_W_V_512': ui('Подготовка W/V'),
    'IMPORT_PREPARED': ui('Импорт W/V'),
    'EXPORT_PREPARED_OME': ui('Экспорт OME-TIFF'),
    'ANNOTATION_SAMPLE_PREVIEW': ui('Выборка TRAIN'),
    'ANNOTATION_CHECK_PREVIEW': ui('Выборка CHECK'),
    'MICROSAM_SUGGESTION': ui('Предложение µSAM'),
    'EXPORT_TRAIN_SECTIONS': ui('Экспорт TRAIN'),
    'TRAIN_FLOW_TARGETS': ui('Поля обучения'),
    'OWNER_CORRECTED_DATA_IMPORT': ui('Импорт исправленной разметки'),
    'REAL_TRAINING_START': ui('Дообучение'),
    'O06_TRAIN_PILOT': ui('Проверка O06'),
    'TRAIN_W_CONTEXT': ui('Подготовка W для TRAIN'),
    'TRAINING_BACKEND_PROBE': ui('Проверка среды обучения'),
    'ENGINEERING_TRAINING': ui('Проверка обучения'),
    'SYNTHETIC_3D_ROUTE': ui('Синтетический тест'),
    'FULL_CELLPOSE_ROUTE': ui('Полный Cellpose · синтетика'),
    'PROJECT_APPLICATION': ui('Применение модели'),
    'MEASUREMENT_RUN': ui('Измерения'),
    'PROJECT_REPORT': ui('Отчёт проекта'),
    'PROJECT_REPORT_EXPORT': ui('Экспорт отчёта проекта'),
}
STATES = {
    'QUEUED': ui('В очереди'), 'PENDING': ui('В очереди'), 'ASSIGNED': ui('Назначено'),
    'RUNNING': ui('Выполняется'), 'PAUSING': ui('Сохраняется остановка'),
    'PAUSED': ui('Остановлено'), 'CANCELLING': ui('Отмена'), 'CANCELLED': ui('Отменено'),
    'SUCCEEDED': ui('Завершено'), 'COMPLETE': ui('Завершено'), 'DONE': ui('Готово'),
    'FAILED': ui('Ошибка'), 'INTERRUPTED': ui('Прервано'), 'REJECTED': ui('Отклонено'),
    'OUTCOME_UNKNOWN': ui('Исход неизвестен'), 'WAIT_RESOURCE': ui('Ожидает ресурсы'),
    'LAUNCHING': ui('Запускается'), 'PARTIAL': ui('Частично завершено'),
    'BLOCKED': ui('Заблокировано'), 'UNSCORABLE': ui('Оценка недоступна'),
    'COMMITTED': ui('Результат сохранён'), 'RESULT_SAVED': ui('Получено · ожидает приёма'),
    'STALE': ui('Устаревший снимок'), 'UNKNOWN': ui('Неизвестное состояние'),
}
PLACES = {'LOCAL': ui('На этом компьютере'), 'SERVER': ui('На сервере'), 'REMOTE': ui('На сервере')}
ENVIRONMENTS = {'REAL': ui('Реальные данные'), 'SYNTHETIC': ui('Синтетические данные')}
UNITS = {
    'steps': ui('шагов'), 'units': ui('единиц'), 'planes': ui('плоскостей'),
    'updates': ui('обновлений'), 'scenes': ui('сцен'), 'models': ui('моделей'),
    'scene_channels': ui('сцена × канал'), 'scene_channel_arms': ui('сцена × канал × вариант'),
}
REASONS = {
    'AUTH_REQUIRED': ui('Нет доступа к серверу.'),
    'SERVER_INSTANCE_CHANGED': ui('Изменилась сессия сервера. Сверьте исходную команду.'),
    'SERVER_IDENTITY_CHANGED': ui('Ответил другой сервер; запись заблокирована.'),
    'WORKSPACE_CHANGED': ui('Ответил другой workspace.'),
    'SOURCE_BUILD_MISMATCH': ui('Исходники клиента и сервера различаются; запись заблокирована.'),
    'REMOTE_OUTCOME_UNKNOWN': ui('Исход команды не подтверждён. Сверьте исходную попытку.'),
    'REMOTE_HTTP_ERROR': ui('Сервер отверг запрос.'),
    'OPERATION_INPUT_STALE': ui('Входы задания изменились. Проверьте текущую редакцию.'),
    'OPERATION_AUTHORITY_CHANGED': ui('Изменилось право записи: сначала сверьте прежнее задание.'),
    'ORIGINAL_OWNER_NOT_CONFIRMED': ui('Исходный исполнитель больше не подтверждён. Сверьте попытку.'),
    'RESULT_AVAILABLE_NOT_COMMITTED': ui('Результат сохранён и ожидает приёма проектом.'),
    'ORIGINAL_PROJECT_COMMIT_RECONCILED': ui('Запись результата в исходном проекте подтверждена.'),
    'RECONCILE_ORIGINAL_ATTEMPT_BEFORE_RETRY': ui('Перед повтором сверьте исходную попытку.'),
    'WORKER_EXIT_WITHOUT_RECEIPT': ui('Исполнитель завершился без квитанции.'),
    'MISSING_UNIT_RECEIPT': ui('Квитанция единицы обработки отсутствует.'),
    'GPU_OOM': ui('Исполнителю не хватило памяти GPU.'),
    'RESOURCE_WAIT': ui('Задание ожидает свободных ресурсов.'),
    'BATCH_DEADLINE': ui('Исчерпан лимит времени партии.'),
    'EXPORT_DISK_FULL': ui('Для записи результата не хватает места.'),
    'OPERATION_RESULT_DISK': ui('Недостаточно места для сохранения результата.'),
    'DOWNLOAD_INCOMPLETE': ui('Получена неполная часть результата.'),
    'DOWNLOAD_HASH': ui('Контрольная сумма полученного результата расходится.'),
    'RECEIVE_PART_IDENTITY': ui('Неверная карта частей.'),
}
CODE = re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,95}')


def caption(labels, value, fallback):
    if isinstance(value, str):
        if value in labels:
            return labels[value]
        if CODE.fullmatch(value):
            return fallback + ' · ' + value
    return fallback


def problem_text(error, *, reason=None):
    """Give an actionable summary without interpreting arbitrary source text."""
    if not error and not reason:
        return None
    item = error if isinstance(error, dict) else {}
    code = item.get('code')
    if not isinstance(code, str) or not CODE.fullmatch(code):
        code = reason if isinstance(reason, str) and reason in REASONS else None
    summary = REASONS.get(code, ui('Исходные сведения доступны в подробностях.'))
    details = item.get('details')
    details = details if isinstance(details, dict) else {}
    status = details.get('status')
    if code in ('REMOTE_HTTP_ERROR','REMOTE_OUTCOME_UNKNOWN') and type(status) is int and 100 <= status <= 599:
        summary += ui(' HTTP {0}.', status)
    exit_code = item.get('exit_code', details.get('exit_code'))
    if code == 'WORKER_EXIT_WITHOUT_RECEIPT' and type(exit_code) is int:
        summary += ui(' Код завершения {0}.', exit_code)
    return summary + ui(' · Код {0}', code) if code else summary
