"""T08/S15 declaration-only remote view. No transport or execution controls."""
from dataclasses import dataclass
import json

from PySide6.QtWidgets import QVBoxLayout, QWidget
from compass_czi63x.contracts import canonical, require
from compass_czi63x.remote_identity_contract import (
    IDENTITY_FIELDS, RemoteServerSnapshot, compare_declared_identity,
)
from compass_czi63x.remote_observation_contract import (
    RemoteCommandContext, remote_observation_view,
)
from .platform_panel import label
from .runtime_panel import table, fill

CONNECTION_RU = {
    "CONNECTED": "Связь объявлена сервером; подключение не проверено",
    "DISCONNECTED": "Сообщено о разрыве связи",
    "RECONNECTING": "Сообщено о восстановлении связи",
}
OUTCOME_RU = {
    "REMOTE_OUTCOME_UNKNOWN": "Исход удалённого задания неизвестен",
    "DECLARED_SNAPSHOT_ONLY": "Получена только декларация; исход не подтверждён",
}


def reported(value):
    return "Не сообщено [null]" if value is None else str(value)


@dataclass(frozen=True)
class RemoteObservationSelection:
    serial: int
    context: RemoteCommandContext
    server: RemoteServerSnapshot
    source_fingerprint: str


@dataclass(frozen=True)
class RemoteObservationPresentation:
    view_json: str
    rows: tuple

    @property
    def data(self):
        return json.loads(self.view_json)

    @classmethod
    def from_observation(cls, observation, selection):
        view = remote_observation_view(
            observation, expected_context=selection.context,
            expected_server=selection.server,
            current_source_fingerprint=selection.source_fingerprint)
        server = observation.to_dict()["server_snapshot"]
        fields = (
            ("Проект", "project_id"), ("Исходный запрос", "command_id"),
            ("Задание", "job_id"), ("Попытка", "attempt_id"),
            ("SHA исходного payload", "payload_sha256"),
            ("SHA исходного плана", "task_spec_sha256"),
            ("Последнее сообщённое состояние", "reported_observed_state"),
            ("Сообщённое намерение", "reported_desired_intent"),
            ("Revision сообщённого задания", "reported_job_revision"),
            ("Ссылка на checkpoint — наличие не проверено", "reported_checkpoint_artifact_id"),
            ("Namespace", "environment_kind"),
        )
        rows = tuple((title, reported(view[key])) for title, key in fields)
        rows += tuple((title, reported(server[key])) for title, key in (
            ("Сервер — ожидаемая декларация", "server_id"),
            ("Экземпляр сервиса", "service_instance_id"),
            ("Загрузка сервера", "boot_id"),
            ("Рабочая область", "workspace_id"),
            ("Сборка приложения", "application_build"),
            ("Source fingerprint", "source_fingerprint"),
            ("SHA execution profile", "execution_profile_sha256"),
            ("SHA runtime lock", "runtime_lock_sha256"),
            ("GPU UUID — декларация", "gpu_uuid"),
            ("Время декларации — свежесть не проверена", "observed_at_utc"),
        ))
        return cls(canonical(view), rows)


class RemoteObservationPanel(QWidget):
    """Explicit supplied-record rendering; no API/client adapter is implemented here."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.serial, self.active, self.closed = 0, None, False
        self.presentation = self.previous_presentation = None
        self.phase, self.current_accepted = "NOT_SELECTED", False
        layout = QVBoxLayout(self)
        self.state_label = label("Удалённое задание не выбрано; сведения не запрошены.")
        layout.addWidget(self.state_label)
        self.scope_label = label(
            "Только отображение предоставленных деклараций. Подключение, авторизация, "
            "свежесть, завершение процесса и принятие артефактов не проверены. "
            "Из этого экрана нельзя повторить запрос или отправить сигнал заданию.")
        layout.addWidget(self.scope_label)
        self.outcome_label = label("Исход исполнения не подтверждён.")
        layout.addWidget(self.outcome_label)
        self.details = table(["Поле", "Сообщённое значение / причина отсутствия"])
        layout.addWidget(self.details)
        self.history_label = label("")
        layout.addWidget(self.history_label)
        self.history_details = table(["Историческое поле", "Прежняя декларация этого контекста"])
        layout.addWidget(self.history_details)

    def select_context(self, context, server, *, current_source_fingerprint):
        require(not self.closed, "Closed remote view cannot adopt another context.",
                code="UI_REMOTE_VIEW_CLOSED")
        require(type(context) is RemoteCommandContext and type(server) is RemoteServerSnapshot,
                "Independent typed original command and server are required.")
        context = RemoteCommandContext.from_dict(context.to_dict())
        server = RemoteServerSnapshot.from_dict(server.to_dict())
        c, s = context.to_dict(), server.to_dict()
        comparison = compare_declared_identity(
            server, expected={key: s[key] for key in IDENTITY_FIELDS},
            current_source_fingerprint=current_source_fingerprint)
        require(comparison.verdict == "DECLARATIONS_MATCH_ONLY"
                and c["project_id"] == s["project_id"]
                and c["environment_kind"] == s["environment_kind"],
                "Selected command/server/source declarations differ.",
                code="UI_REMOTE_SELECTION_MISMATCH")
        self.serial += 1
        self.active = RemoteObservationSelection(
            self.serial, context, server, current_source_fingerprint)
        self.presentation, self.previous_presentation, self.current_accepted = None, None, False
        self.history_label.clear()
        fill(self.history_details, ())
        self.phase = "NOT_OBSERVED"
        fill(self.details, tuple((name, reported(c[key])) for name, key in (
            ("Исходный запрос", "command_id"), ("Задание", "job_id"),
            ("Попытка", "attempt_id"), ("SHA исходного payload", "payload_sha256"),
            ("SHA исходного плана", "task_spec_sha256"))))
        self.state_label.setText("Выбран исходный контекст; декларация ещё не предоставлена.")
        self.outcome_label.setText("Исход исполнения не подтверждён.")
        return self.active

    def deliver(self, selection, observation):
        if self.closed or selection is not self.active or selection is None:
            return False
        try:
            presentation = RemoteObservationPresentation.from_observation(observation, selection)
        except Exception as error:
            self.reject(selection, error)
            return False
        previous = (self.presentation if self.presentation and
                    self.presentation.data["reported_observed_state"] is not None else
                    self.previous_presentation)
        if presentation.data["reported_observed_state"] is None and previous is not None:
            self.previous_presentation = previous
            self.history_label.setText(
                "История этого исходного контекста: в новой декларации задание не сообщено. "
                "Прежнее состояние ниже не подтверждает текущий исход.")
            fill(self.history_details, previous.rows)
        else:
            self.previous_presentation = None
            self.history_label.clear()
            fill(self.history_details, ())
        self.presentation, self.current_accepted = presentation, True
        self.phase = "DECLARATION_ONLY"
        data = presentation.data
        self.state_label.setText(CONNECTION_RU[data["connection_state"]] + ".")
        self.outcome_label.setText(OUTCOME_RU[data["outcome"]] + ".")
        fill(self.details, presentation.rows)
        return True

    def reject(self, selection, error):
        if self.closed or selection is not self.active or selection is None:
            return False
        self.current_accepted = False
        self.phase = "ERROR_RETAINED" if self.presentation else "ERROR"
        code = getattr(error, "code", "UI_REMOTE_DECLARATION_INVALID")
        if not isinstance(code, str) or len(code) > 128:
            code = "UI_REMOTE_DECLARATION_INVALID"
        self.state_label.setText(
            "Новые сведения не приняты [" + code + "]. " +
            ("Ниже сохранена прежняя декларация этого контекста." if self.presentation else
             "Подтверждённых деклараций пока нет."))
        self.outcome_label.setText("Текущий исход исполнения не подтверждён.")
        return True

    def closeEvent(self, event):
        self.closed, self.current_accepted = True, False
        self.active = None
        super().closeEvent(event)
