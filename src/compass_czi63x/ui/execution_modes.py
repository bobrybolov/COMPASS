"""T08/S15 capability presentation; does not select or qualify an execution target."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ExecutionModeView:
    mode_id: str
    title_ru: str
    topology_ru: str
    availability_ru: str
    qualification_ru: str
    reason_ru: str
    connect_enabled: bool = False
    apply_enabled: bool = False


def execution_mode_view(mode_id):
    if mode_id == "LOCAL_UBUNTU_CPU":
        return ExecutionModeView(
            mode_id, "Локальная Ubuntu — CPU",
            "Интерфейс и вычисления в локальной Ubuntu. CPU float32 — исходный reference.",
            "Локальный режим сохранён. Допуск проверяется для конкретной операции.",
            "Наличие клиента не подтверждает runtime, модели или научную квалификацию.",
            "Смена профиля пока не подключена. Используется переданный приложению клиент API; "
            "его размещение и execution target этим экраном не установлены.",
        )
    if mode_id == "REMOTE_SERVER_GPU":
        return ExecutionModeView(
            mode_id, "Сервер Ubuntu 26 — GPU",
            "Интерфейс — в локальной Ubuntu/UTM. Проекты, результаты, очередь и "
            "вычисления — на локальном диске сервера. "
            "Защищённое подключение через SSH; локально только ограниченный кэш для просмотра.",
            "Сервер не настроен. Подключение и удалённое исполнение ещё не реализованы.",
            "GPU, runtime, модель, ресурсы, Stop/recovery и научный профиль не квалифицированы.",
            "Нужны совместимый интерфейс подключения, подтверждённые сервер и проект, "
            "проверенный connection profile и отдельные qualification records. "
            "Переход на локальный CPU при потере сервера автоматически не выполняется.",
        )
    raise ValueError("Unsupported execution mode")


MODE_IDS = ("LOCAL_UBUNTU_CPU", "REMOTE_SERVER_GPU")
