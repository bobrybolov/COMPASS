"""Russian display text only. Original request/view values are never transformed."""
STAGE_TITLES = {
    "INPUT": "Проверка исходных данных и каналов",
    "CALIBRATED_NATIVE": "Калибровка или сохранение исходного сигнала",
    "SPITFIR_NATIVE": "Подавление шума SPITFIR",
    "GAUSSIAN_XY_NATIVE": "Фильтрация Gaussian в плоскости XY",
    "SOFT_Z_NATIVE": "Согласование диапазона сигнала по Z",
    "NORMALIZE_PRESENTATION_N": "Фиксированная шкала для просмотра (N)",
    "MCLAHE_NATIVE_PRESENTATION": "Локальный контраст и смешивание для просмотра",
    "XY512": "Одно физическое преобразование XY512",
    "RENDER_GEOMETRY": "Описание геометрии просмотра",
    "PUBLISH": "Сохранение результата и техническая проверка",
}
TARGET_TITLES = {
    "488_soma": "Сомы — 488 (заявлено)",
    "647_soma": "Сомы — 647 (заявлено)",
    "DAPI_nucleus": "Ядра — DAPI (заявлено)",
}
INPUT_TITLES = {
    "raw": "Исходный сигнал", "R": "После калибровки", "D": "После подавления шума",
    "G": "После фильтра XY", "W": "Рабочий сигнал W", "N": "Шкала просмотра N",
    "W,V": "Рабочий сигнал и просмотр", "W512,V512": "После геометрии XY512",
}
REFERENCE_REASONS = {
    "REFERENCE_NOT_PROVIDED": "Эталон не предоставлен",
    "REFERENCE_ROLE_FORBIDDEN": "CHECK или текущее предсказание не могут быть эталоном",
    "DEVELOPMENT_REQUIRES_EXPLORATORY_PROFILE": "Development-эталон требует исследовательского режима",
    "REFERENCE_NOT_FROZEN": "Версия эталона не закреплена",
    "COMPATIBILITY_NOT_VERIFIED": "Совместимость не подтверждена",
    "ACQUISITION_STRATUM_MISMATCH": "Условия съёмки не совпадают",
}
VALUE_TITLES = {
    "D10_minor": "Малый диаметр D10", "D90_equivalent": "Эквивалентный диаметр D90",
    "H75": "Высота H75", "wall_P10": "Толщина стенки P10", "gap_P10": "Зазор P10",
}
DOMAIN_TITLES = (
    "Заявленные Z-слои источника", "Основная область анализа",
    "Обязательная область с соседними слоями", "Полный контекст подготовки",
    "Нормализация для модели",
)
DOMAIN_MEANINGS = (
    "Индексы Z из исходного запроса", "Позиции в контексте → индексы Z источника",
    "Основная область и минимальные соседние слои", "Все заявленные Z-слои",
    "Отдельная область для этапа модели",
)
DOMAIN_NOTES = (
    "Только заявлено; исходный файл не перепроверен", "Границы заявлены в запросе",
    "Включает основную область, а не только внешний halo",
    "Полный контекст не сокращается до области анализа",
    "Область ещё не определена; применение модели заблокировано",
)
ROLE_TITLES = {
    "raw": "Исходный сигнал для измерений",
    "W": "Рабочий вход модели до отдельной нормализации",
    "W512": "Рабочий вход модели после XY512, до нормализации",
    "N": "Фиксированная шкала для просмотра",
    "M": "Локальный контраст для просмотра",
    "V": "Смешанное представление для просмотра",
    "V512": "Представление для просмотра после XY512",
}
UNIT_TITLES = {
    "NATIVE_DIGITAL_UNITS": "Цифровые отсчёты источника",
    "DECLARED_DIGITAL_UNITS": "Заявленные цифровые единицы",
    "NORMALIZED": "Нормализованные единицы просмотра",
}


def stage_rows(presentation):
    return tuple((STAGE_TITLES.get(r["stage"], "Неподдерживаемый этап"),
                  TARGET_TITLES.get(r["semantic_target"], "Неподдерживаемая цель"),
                  "В описании не задан" if r["input_representation"] is None else
                  INPUT_TITLES.get(r["input_representation"], "См. исходное описание"),
                  "Не выполнено", "Ещё не рассчитаны")
                 for r in presentation.data["stage_records"])


def domain_rows(presentation):
    return tuple((DOMAIN_TITLES[i], DOMAIN_MEANINGS[i],
                  "Ещё не определена" if i == 4 else row[2], DOMAIN_NOTES[i])
                 for i, row in enumerate(presentation.domain_rows()))


def reference_rows(presentation):
    refs = {r["channel"]: r for r in presentation.attempt.request.to_dict()["scalar_references"]}
    rows = []
    states = {"MISSING": "Не предоставлен", "REJECTED": "Не подходит по правилам",
              "ELIGIBLE_BY_DECLARATION_ONLY": "Условия совпали по описанию"}
    for row in presentation.data["reference_evaluations"]:
        ref = refs.get(row["semantic_target"])
        if ref is None:
            values = "Значения не предоставлены"
        else:
            parts = []
            for key, value in ref["values_um"].items():
                missing = ref["missing_reasons"].get(key)
                explanation = "не измерено" if missing == "NOT_MEASURED" else "не предоставлено"
                parts.append(VALUE_TITLES[key] + ": " +
                             (explanation if value is None else str(value) + " мкм"))
            values = "; ".join(parts)
        reason = "; ".join(REFERENCE_REASONS.get(r, "Дополнительная причина — в подробностях")
                           for r in row["reasons"]) or "Сведения об эталоне не проверены по источнику"
        rows.append((TARGET_TITLES.get(row["semantic_target"], "Неподдерживаемая цель"),
                     states.get(row["state"], "Неподдерживаемое состояние"), reason, values))
    return tuple(rows)


def representation_rows(presentation):
    return tuple((r["id"], ROLE_TITLES.get(r["id"], "Роль не поддержана"),
                  UNIT_TITLES.get(r["units"], "Единицы не поддержаны"), "Не вычислено")
                 for r in presentation.data["representations"])


def error_text(error, *, request=False, context=False):
    code = getattr(error, "code", None)
    if context:
        return "Сведения о проекте и подключении не подтверждены. Обновите контекст."
    if request:
        if code == "UI_PREPARATION_REQUEST_INVALID":
            return "Исходный запрос повреждён. Предоставьте его заново."
        return "Запрос не удалось связать с выбранным проектом и источником."
    if code == "UI_CONNECTION_ERROR":
        return "Связь с приложением прервана. Ответ плана не подтверждён."
    if getattr(error, "status", None) == 501:
        return "Просмотр описания плана пока недоступен в этом окружении."
    return "Не удалось проверить описание плана. Ответ не подтверждён."
