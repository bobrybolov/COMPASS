"""S15 read-only SOURCE_BYTE_IO queue status; no configuration or dispatch command."""
from dataclasses import dataclass
from hashlib import sha256
import json

from PySide6.QtWidgets import QAbstractItemView, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget
from compass_czi63x.contracts import canonical, closed, identifier
from compass_czi63x.records import sha
from .async_calls import AsyncCalls
from .foundation_client import ClientError, Snapshot
from .platform_panel import label


@dataclass(frozen=True)
class ByteQueuePresentation:
    snapshot: Snapshot
    data_json: str

    @property
    def data(self):
        return json.loads(self.data_json)

    @classmethod
    def parse(cls, snapshot, *, source_fingerprint, namespace_id, environment):
        try:
            if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != "platform/byte-queue"
                    or snapshot.state != "READY" or snapshot.blockers
                    or environment not in {"REAL", "SYNTHETIC"}
                    or snapshot.environment_kind != environment):
                raise ValueError("unconfirmed queue status header")
            data = snapshot.data
            closed(data, {"schema_version", "configuration_state", "configuration_revision",
                          "source_fingerprint", "namespace_id", "environment_kind", "operation", "scope",
                          "dispatch_state", "reason_code", "last_job_id", "started_attempts",
                          "terminal_attempts", "max_attempts", "bound_policy_revision",
                          "scientific_dispatch", "native_czi_decoder"})
            if (data["schema_version"] != "byte-queue-status/1"
                    or data["source_fingerprint"] != source_fingerprint or not sha(source_fingerprint)
                    or data["namespace_id"] != namespace_id or not identifier(namespace_id)
                    or data["environment_kind"] != environment
                    or data["operation"] != "verify-declared-source-bytes/1"
                    or data["scope"] != "SOURCE_BYTE_IO"
                    or data["scientific_dispatch"] != "NOT_QUALIFIED"
                    or data["native_czi_decoder"] != "NOT_RUN"
                    or data["configuration_state"] not in {"NOT_CONFIGURED", "CONFIGURED", "BLOCKED"}
                    or data["dispatch_state"] not in {"IDLE", "ADMITTING", "RUNNING", "WAITING_RESOURCES",
                                                       "ADMISSION_CLOSED", "BLOCKED"}
                    or snapshot.revision != sha256(canonical(data).encode()).hexdigest()):
                raise ValueError("unsupported or foreign queue status")
            for key in ("reason_code", "last_job_id"):
                if data[key] is not None and not identifier(data[key]):
                    raise ValueError("invalid reason/job identity")
            for key in ("configuration_revision", "bound_policy_revision"):
                if data[key] is not None and not sha(data[key]):
                    raise ValueError("invalid configuration/policy revision")
            started, terminal, maximum = (data[k] for k in
                                         ("started_attempts", "terminal_attempts", "max_attempts"))
            if (type(started) is not int or type(terminal) is not int
                    or not 0 <= terminal <= started
                    or maximum is not None and (type(maximum) is not int or not 1 <= maximum <= 100)):
                raise ValueError("invalid attempt counters")
            if data["configuration_state"] == "CONFIGURED":
                if (maximum is None or started > maximum
                        or data["configuration_revision"] is None or data["bound_policy_revision"] is None):
                    raise ValueError("missing configured bounds")
            elif (maximum is not None or data["configuration_revision"] is not None
                  or data["bound_policy_revision"] is not None or started != 0 or terminal != 0
                  or data["last_job_id"] is not None or data["reason_code"] is None
                  or data["dispatch_state"] != ("BLOCKED" if data["configuration_state"] == "BLOCKED"
                                                else "ADMISSION_CLOSED")):
                raise ValueError("contradictory unavailable configuration")
            return cls(snapshot, canonical(data))
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_BYTE_QUEUE_STATUS",
                              "Состояние очереди байтов не связано с текущим namespace и источниками.") from error

    @property
    def rows(self):
        d = self.data
        config = {"NOT_CONFIGURED": "Не настроена", "CONFIGURED": "Настроена", "BLOCKED": "Заблокирована"}
        dispatch = {"IDLE": "Ожидание задач", "ADMITTING": "Проверка допуска", "RUNNING": "Выполнение",
                    "WAITING_RESOURCES": "Ожидание ресурсов", "ADMISSION_CLOSED": "Допуск закрыт",
                    "BLOCKED": "Заблокировано"}
        return (
            ("Среда приложения", d["environment_kind"]),
            ("Настройка очереди", config[d["configuration_state"]] + " [" + d["configuration_state"] + "]"),
            ("Состояние очереди", dispatch[d["dispatch_state"]] + " [" + d["dispatch_state"] + "]"),
            ("Причина", d["reason_code"] or "Нет сообщённой причины"),
            ("Область", "Только проверка объявленных байтов [SOURCE_BYTE_IO]"),
            ("Запущено / завершено попыток", str(d["started_attempts"]) + " / " + str(d["terminal_attempts"])),
            ("Предел попыток", str(d["max_attempts"]) if d["max_attempts"] is not None else "Не предоставлен"),
            ("Последняя задача", d["last_job_id"] or "Не предоставлена"),
            ("Научные расчёты", "Не квалифицирован [NOT_QUALIFIED]"),
            ("Декодирование CZI", "Не выполнялось [NOT_RUN]"),
        )


class ByteQueuePanel(QWidget):
    def __init__(self, client, *, expected_fingerprint, namespace_id, environment=None, parent=None):
        super().__init__(parent)
        self.client, self.expected_fingerprint = client, expected_fingerprint
        self.namespace_id, self.environment = namespace_id, environment
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial, self.busy, self.phase, self.presentation = 0, False, "NOT_LOADED", None
        self.closed = False
        layout = QVBoxLayout(self)
        layout.addWidget(label("Очередь проверки байтов — состояние приложения"))
        self.state_label = label("Текущее состояние: NOT_PROVIDED; это не нулевая очередь.")
        layout.addWidget(self.state_label)
        self.refresh_button = QPushButton("Обновить состояние очереди")
        self.refresh_button.clicked.connect(lambda: self.refresh())
        layout.addWidget(self.refresh_button)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Поле", "Сведения очереди"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        self.binding_label = label()
        layout.addWidget(self.binding_label)
        layout.addWidget(label(
            "Счётчики относятся к текущему запуску очереди и попыткам проверки байтов. "
            "Они не задают biological n, покрытие проектов или scientific valid-empty. "
            "Проверка байтов не декодирует CZI и не проверяет пиксели. "
            "Эта панель не настраивает и не запускает очередь, не меняет ограничения ресурсов и версии научных методов. "
            "Профиль удалённого сервера и его квалификация здесь не подтверждаются."))

    def refresh(self, *, environment=None):
        if self.closed:
            return
        if environment is not None:
            self.environment = environment
        self.serial += 1
        token = (self.serial, self.environment)
        if self.environment not in {"REAL", "SYNTHETIC"}:
            self._failed(token, ClientError("UI_QUEUE_ENVIRONMENT_NOT_CONFIRMED",
                                           "Среда реестра ещё не подтверждена."))
            return
        self.busy, self.phase = True, "LOADING"
        self.state_label.setText("Чтение текущего состояния… " +
                                 ("Предыдущие сведения исторические." if self.presentation else ""))
        self.calls.submit_latest(token, lambda: ByteQueuePresentation.parse(
            self.client.snapshot("/v1/platform/byte-queue", force=True),
            source_fingerprint=self.expected_fingerprint, namespace_id=self.namespace_id,
            environment=token[1]))

    def _done(self, token, presentation):
        if token != (self.serial, self.environment):
            return
        self.busy, self.presentation = False, presentation
        self.phase = presentation.data["configuration_state"]
        self.state_label.setText("Получено текущее состояние очереди; научная квалификация не подтверждена.")
        self.table.setRowCount(len(presentation.rows))
        for row, values in enumerate(presentation.rows):
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        self.binding_label.setText(
            "Namespace: " + self.namespace_id + "; snapshot: " + presentation.snapshot.revision)
        d = presentation.data
        self.binding_label.setToolTip(
            "Source: " + d["source_fingerprint"] + "\nConfiguration: "
            + str(d["configuration_revision"]) + "\nPolicy: " + str(d["bound_policy_revision"]))

    def _failed(self, token, error):
        if token != (self.serial, self.environment):
            return
        self.busy, self.phase = False, "ERROR"
        self.state_label.setText(
            getattr(error, "code", "UI_BYTE_QUEUE_ERROR") + ": текущее состояние NOT_PROVIDED. "
            + ("HISTORICAL — показаны последние подтверждённые сведения."
               if self.presentation else "Подтверждённых счётчиков нет; ноль не подставляется."))

    def closeEvent(self, event):
        self.closed = True
        self.serial += 1
        self.calls.discard_pending_reads()
        self.phase = "CLOSED"
        super().closeEvent(event)
