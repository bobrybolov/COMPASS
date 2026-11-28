"""S15 explicit engineering policy editor; no default quantities, auto HTTP, grant or spawn."""
from dataclasses import dataclass
from pathlib import Path
import json
import re

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox,QFormLayout,QHBoxLayout,QLineEdit,
    QPlainTextEdit,QPushButton,QVBoxLayout,QWidget)
from compass_czi63x.contracts import canonical, closed
from compass_czi63x.records import sha
from compass_czi63x.resource_contract import ResourcePolicy, ENGINEERING_SCOPES
from compass_czi63x.sources import load_profile
from .admission_presentation import AdmissionView
from .async_calls import AsyncCalls
from .foundation_client import AdministrativeReceipt, ClientError, Command
from .platform_panel import label
from .resource_policy_pending import PendingResourcePolicy, ResourcePolicyJournal, POLICY_PATH

ADMISSION_PATH = "/v1/platform/admission"
ROOT = Path(__file__).resolve().parents[3]
FIELDS = (
    ("profile_id","Имя профиля ограничений"),
    ("limits.cpu_tokens","Всего CPU tokens"),
    ("limits.ram_bytes","Всего RAM, байт"),
    ("limits.vram_bytes","Всего VRAM, байт (только явный 0)"),
    ("limits.io_slots","Всего слотов I/O"),
    ("interactive_reserve.cpu_tokens","Резерв UI: CPU tokens"),
    ("interactive_reserve.ram_bytes","Резерв UI: RAM, байт"),
    ("interactive_reserve.vram_bytes","Резерв UI: VRAM, байт (только явный 0)"),
    ("interactive_reserve.io_slots","Резерв UI: слоты I/O"),
    ("system_ram_floor_bytes","Неприкосновенный резерв ОС, байт"),
    ("max_blas_threads","Предел BLAS threads"),
    ("observation_max_age_seconds","Допустимый возраст OS sample, секунд (1–60)"),
)


def recipient(client):
    value = dict(host=client._host,port=client._port,method="POST",path=POLICY_PATH)
    if value["host"] != "127.0.0.1" or type(value["port"]) is not int:
        raise ClientError("UI_POLICY_RECIPIENT_INVALID","Нужен исходный локальный API.")
    return value


@dataclass(frozen=True)
class PolicyRead:
    view: AdmissionView
    workspace: object
    journal: ResourcePolicyJournal
    pending: object


@dataclass(frozen=True)
class PolicyResult:
    receipt: AdministrativeReceipt
    observed: object
    resolved: bool
    journal_error: object


def read_policy(client, root, fingerprint, journal=None):
    target = recipient(client)
    profile = load_profile(root,expected_fingerprint=fingerprint)
    registry = client.snapshot("/v1/registry",force=True)
    if registry.resource_id != "registry" or registry.state != "READY" or registry.blockers:
        raise ClientError("UI_POLICY_NAMESPACE_UNKNOWN","Область реестра не подтверждена.")
    namespace = registry.environment_kind
    workspace = client.workspace_identity(namespace_id=profile.project_id,
        source_fingerprint=fingerprint,environment_kind=namespace)
    view = AdmissionView.from_snapshot(client.snapshot(ADMISSION_PATH,force=True),
        expected_namespace=namespace,expected_fingerprint=fingerprint)
    final_workspace = client.workspace_identity(namespace_id=profile.project_id,
        source_fingerprint=fingerprint,environment_kind=namespace)
    if final_workspace != workspace or recipient(client) != target:
        raise ClientError("UI_POLICY_WORKSPACE_CHANGED","Хранилище или адрес изменились при чтении.")
    opened = journal is None
    if opened:
        journal = ResourcePolicyJournal(Path(client.pending_directory)/"resource-policy",
            namespace_id=profile.project_id,environment_kind=namespace)
    try:
        pending = journal.load()
        return PolicyRead(view,workspace,journal,pending)
    except Exception:
        if opened:
            journal.close()
        raise


def send_policy(client, root, fingerprint, journal, record):
    journal.verify_original(record)
    data = record.data
    if recipient(client) != data["recipient"] or data["source_fingerprint"] != fingerprint:
        raise ClientError("UI_POLICY_RECIPIENT_CHANGED","Исходный адрес или источник изменился.",
                          command_id=record.command.command_id)
    workspace = client.workspace_identity(namespace_id=data["namespace_id"],
        source_fingerprint=data["source_fingerprint"],environment_kind=data["environment_kind"])
    if workspace != record.workspace:
        raise ClientError("UI_POLICY_WORKSPACE_CHANGED","Исходное хранилище не подтверждено.",
                          command_id=record.command.command_id)
    journal.verify_original(record)
    command = record.command
    receipt = client.submit("POST",POLICY_PATH,command,workspace_revision=workspace.revision)
    try:
        if type(receipt) is not AdministrativeReceipt:
            raise ValueError("typed receipt required")
        body = receipt.body
        closed(body,{"command_id","accepted","environment_kind","blockers","new_revision"},
               {"job_id","plan_id"})
        if (receipt.command_id != command.command_id or receipt.http_status != 200
                or receipt.environment_kind != command.environment_kind
                or body["command_id"] != command.command_id or body["accepted"] is not True
                or body["environment_kind"] != command.environment_kind
                or body["new_revision"] != receipt.new_revision or not sha(receipt.new_revision)
                or body["blockers"] != [] or body.get("job_id") is not None
                or body.get("plan_id") is not None):
            raise ValueError("policy receipt differs")
    except (ValueError,TypeError,KeyError) as error:
        raise ClientError("UI_INVALID_POLICY_RECEIPT","Receipt изменения лимитов не подтверждён.",
                          command_id=command.command_id) from error
    resolved,journal_error = False,None
    try:
        journal.resolve(record)
        resolved = True
    except Exception as error:
        journal_error = error
    try:
        if recipient(client) != data["recipient"]:
            raise ClientError("UI_POLICY_RECIPIENT_CHANGED","Адрес изменён после исходного receipt.")
        observed = read_policy(client,root,fingerprint,journal)
        if observed.workspace != record.workspace:
            raise ClientError("UI_POLICY_WORKSPACE_CHANGED","Receipt относится к прежнему хранилищу.")
    except Exception as error:
        observed = error
    return PolicyResult(receipt,observed,resolved,journal_error)


class ResourcePolicyPanel(QWidget):
    ledger_changed = Signal(object)

    def __init__(self, client, *, expected_fingerprint, profile_root=ROOT, parent=None):
        super().__init__(parent)
        self.client,self.fingerprint,self.root = client,expected_fingerprint,Path(profile_root)
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial,self.active,self.busy,self.closed = 0,None,False,False
        self.view = self.workspace = self.journal = self.pending = self.receipt = None
        self.phase,self.uncertain,self.journal_ok = "NOT_LOADED",False,False
        layout = QVBoxLayout(self)
        self.state_label = label("Ограничения ещё не запрошены. Поля пусты; defaults не выбраны.")
        self.scope_label = label("Источник / хранилище / admission revision: NOT_PROVIDED.")
        self.command_label = label("Изменение лимитов не отправлялось.")
        self.validation_label = label("")
        for item in [self.state_label,self.scope_label,self.command_label]:
            layout.addWidget(item)
        layout.addWidget(label("Только ENGINEERING_ONLY. Лимиты — выделения, не измеренная capacity. "
            "GPU/scientific dispatch не квалифицированы; эта форма не запускает jobs, не меняет "
            "алгоритм, dtype, модель или процессы. При удержанных leases изменение policy запрещено."))
        row = QHBoxLayout()
        self.refresh_button = QPushButton("Прочитать лимиты и исход сохранённого запроса")
        self.load_button = QPushButton("Заполнить из прочитанной policy")
        self.apply_button = QPushButton("Применить явные инженерные лимиты")
        self.retry_button = QPushButton("Повторить только тот же неизвестный запрос")
        for widget in [self.refresh_button,self.load_button,self.apply_button,self.retry_button]:
            row.addWidget(widget)
        layout.addLayout(row)
        self.fields = {}
        form = QFormLayout()
        for key,title in FIELDS:
            edit = QLineEdit()
            edit.setMaxLength(200 if key=="profile_id" else 20)
            edit.textChanged.connect(self._controls)
            self.fields[key] = edit
            form.addRow(title,edit)
        layout.addLayout(form)
        layout.addWidget(label("Явные разрешённые engineering scopes (ни один не выбран автоматически):"))
        self.scopes = {}
        for scope in sorted(ENGINEERING_SCOPES):
            box = QCheckBox({
                "DOCUMENT_ADMIN":"Административные документы",
                "SYNTHETIC_ENGINEERING":"Инженерные синтетические проверки",
                "SOURCE_BYTE_IO":"Проверка байтов источника",
                "NATIVE_METADATA_IO":"Чтение native метаданных",
                "NATIVE_PLANE_IO":"Чтение native плоскостей",
                "NATIVE_PLANE_COLLECTION_IO":"Наборы native плоскостей",
                "INPUT_CACHE_COPY_IO":"Копирование во входной кэш"}[scope])
            box.setToolTip(scope)
            box.toggled.connect(self._controls)
            self.scopes[scope] = box
            layout.addWidget(box)
        layout.addWidget(self.validation_label)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details)
        self.refresh_button.clicked.connect(self.refresh)
        self.load_button.clicked.connect(self.load_current)
        self.apply_button.clicked.connect(self.apply)
        self.retry_button.clicked.connect(self.retry_original)
        self._controls()

    def policy(self):
        values = {}
        for key,title in FIELDS:
            text = self.fields[key].text()
            if key == "profile_id":
                if not text:
                    raise ValueError("Укажите имя профиля.")
                values[key] = text
            else:
                if re.fullmatch(r"0|[1-9][0-9]*",text) is None:
                    raise ValueError("Нужно явное целое число: "+title+".")
                values[key] = int(text)
        value = dict(schema_version="resource-policy/1",profile_id=values["profile_id"],
            source_fingerprint=self.fingerprint,qualification="ENGINEERING_ONLY",
            limits={k:values["limits."+k] for k in ("cpu_tokens","ram_bytes","vram_bytes","io_slots")},
            interactive_reserve={k:values["interactive_reserve."+k]
                                 for k in ("cpu_tokens","ram_bytes","vram_bytes","io_slots")},
            system_ram_floor_bytes=values["system_ram_floor_bytes"],
            max_blas_threads=values["max_blas_threads"],
            observation_max_age_seconds=values["observation_max_age_seconds"],
            allowed_scopes=[k for k,v in self.scopes.items() if v.isChecked()])
        if value["limits"]["vram_bytes"] or value["interactive_reserve"]["vram_bytes"]:
            raise ValueError("GPU capacity не квалифицирована: явные VRAM allocations должны быть 0.")
        if any(value["interactive_reserve"][k] > value["limits"][k] for k in value["limits"]):
            raise ValueError("Резерв UI не может превышать общий лимит.")
        if value["limits"]["cpu_tokens"]<=0 or value["limits"]["ram_bytes"]<=0:
            raise ValueError("Общие CPU/RAM должны быть положительными.")
        if value["interactive_reserve"]["cpu_tokens"]<=0 or value["interactive_reserve"]["ram_bytes"]<=0:
            raise ValueError("Нужен положительный защищённый резерв CPU/RAM для интерфейса.")
        if value["system_ram_floor_bytes"]<=0:
            raise ValueError("Нужен положительный резерв RAM для ОС.")
        if not 0<value["max_blas_threads"]<=value["limits"]["cpu_tokens"]:
            raise ValueError("BLAS threads должны быть положительными и не выше общего CPU лимита.")
        if not 1<=value["observation_max_age_seconds"]<=60:
            raise ValueError("Возраст OS sample должен быть целым от 1 до 60 секунд.")
        if not value["allowed_scopes"]:
            raise ValueError("Явно выберите разрешённые инженерные операции.")
        return ResourcePolicy.from_dict(value)

    def _matches(self):
        if self.pending is None or self.workspace is None:
            return False
        data = self.pending.data
        return (data["source_fingerprint"]==self.fingerprint
            and data["recipient"]==recipient(self.client)
            and self.pending.workspace==self.workspace)

    def _controls(self,*_):
        if not hasattr(self,"fields"):
            return
        editable = not self.closed and not self.busy and self.pending is None
        for edit in self.fields.values():
            edit.setEnabled(editable)
        for box in self.scopes.values():
            box.setEnabled(editable)
        try:
            self.policy()
            valid = True
            text = "Форма валидна; сервер отдельно проверит CAS, held leases и fresh OS observation."
        except Exception as error:
            valid = False
            text = str(error)
        self.validation_label.setText(text)
        ready = (self.view is not None and self.workspace is not None and self.journal_ok
                 and editable)
        held = self.view is not None and any(x.state!="RELEASED" for x in self.view.leases)
        self.refresh_button.setEnabled(not self.closed and not self.busy)
        self.load_button.setEnabled(bool(ready and self.view.policy_present))
        self.apply_button.setEnabled(bool(ready and valid and not held))
        try:
            retry = self.pending is not None and self.uncertain and self._matches()
        except Exception:
            retry = False
        self.retry_button.setEnabled(bool(not self.closed and not self.busy and self.journal_ok and retry))

    def refresh(self):
        if self.closed or self.busy:
            return
        self.serial += 1
        self.active,self.busy,self.phase = ("read",self.serial),True,"LOADING"
        self.state_label.setText("Чтение подтверждённого хранилища и отдельного admission snapshot…")
        self._controls()
        client,root,fp,journal = self.client,self.root,self.fingerprint,self.journal
        self.calls.submit(self.active,lambda:read_policy(client,root,fp,journal))

    def load_current(self):
        if self.closed or self.busy or self.pending is not None or self.view is None or not self.view.policy_present:
            return
        self._fill_policy(self.view.snapshot.data["policy"])

    def _fill_policy(self,value):
        for key,_ in FIELDS:
            parts = key.split(".")
            number = value[parts[0]][parts[1]] if len(parts)==2 else value[key]
            self.fields[key].setText(str(number))
        for key,box in self.scopes.items():
            box.setChecked(key in value["allowed_scopes"])
        self._controls()

    def apply(self):
        self._controls()
        if not self.apply_button.isEnabled():
            return
        command = Command.create({"policy":self.policy().to_dict()},
            expected_revision=self.view.snapshot.revision,
            environment_kind=self.view.snapshot.environment_kind)
        record = PendingResourcePolicy.create(command,workspace=self.workspace,
            host=self.client._host,port=self.client._port)
        self.pending,self.receipt,self.uncertain = record,None,False
        try:
            self.journal.save_before_submit(record)
        except Exception as error:
            self.journal_ok,self.phase = False,"JOURNAL_ERROR"
            self.state_label.setText("Журнал исходного запроса не подтверждён; отправка не начата.")
            self.details.setPlainText(str(error))
            self._controls()
            return
        self._submit()

    def retry_original(self):
        if not self.closed and not self.busy and self.retry_button.isEnabled():
            self._submit()

    def _submit(self):
        record = self.pending
        self.serial += 1
        self.active,self.busy,self.phase = ("policy",self.serial),True,"COMMAND_PENDING"
        self.command_label.setText("Исходный command_id="+record.command.command_id+
            "; CAS="+record.command.expected_revision+". Receipt ещё не получен.")
        self._controls()
        client,root,fp,journal = self.client,self.root,self.fingerprint,self.journal
        self.calls.submit(self.active,lambda:send_policy(client,root,fp,journal,record))

    def _render(self,result):
        self.view,self.workspace,self.journal = result.view,result.workspace,result.journal
        self.journal_ok = True
        self.scope_label.setText("Источник "+self.fingerprint+"; workspace "+
            self.workspace.to_dict()["workspace_id"]+"; admission revision="+self.view.snapshot.revision)
        self.details.setPlainText("Прочитанная policy (не draft, не capacity qualification):\n"+
                                  canonical(self.view.snapshot.data["policy"]))

    def _done(self,token,result):
        if self.closed or token != self.active:
            if isinstance(result,PolicyRead) and result.journal is not self.journal:
                result.journal.close()
            if self.closed and self.journal is not None:
                self.journal.close()
            return
        self.busy,self.active = False,None
        if token[0] == "read":
            prior = self.pending
            self._render(result)
            if prior is not None and result.pending is None and self.receipt is None:
                self.journal_ok,self.phase = False,"JOURNAL_CHANGED"
                self.state_label.setText("Исходный journal исчез; исход команды не объявлен известным.")
            else:
                self.pending = result.pending
                self.uncertain = self.pending is not None and self.receipt is None
                if self.pending is not None and self.receipt is not None:
                    try:
                        if self.pending.command.command_id != self.receipt.command_id:
                            raise ValueError("receipt belongs to another original")
                        self.journal.resolve(self.pending)
                        self.pending = None
                    except Exception as error:
                        self.journal_ok,self.phase = False,"ACCEPTED_JOURNAL_UNRESOLVED"
                        self.state_label.setText("Receipt известен; local journal пока не очищен.")
                        self.details.appendPlainText(str(error))
                if self.pending is not None and self.receipt is None:
                    self.phase = "COMMAND_UNCERTAIN"
                    self._fill_policy(json.loads(self.pending.command.payload_json)["policy"])
                    self.command_label.setText("Сохранён исходный command_id="+self.pending.command.command_id+
                        "; receipt не подтверждён. Совпадение текущей policy не доказывает исход.")
                    self.details.appendPlainText("\nИсходный неизменный запрос:\n"+
                        self.pending.command.to_bytes().decode())
                    self.state_label.setText("Исход неизвестен. Новый CID закрыт; автоматического POST нет."
                        if self._matches() else
                        "Сохранённый запрос относится к иному источнику/адресу/хранилищу; повтор закрыт.")
                elif self.pending is None:
                    self.phase = "LOADED" if self.view.policy_present else "POLICY_NOT_CONFIGURED"
                    self.state_label.setText("Policy прочитана." if self.view.policy_present else
                        "Policy=null: лимиты неизвестны, defaults не выбраны.")
        else:
            record = self.pending
            self.receipt,self.uncertain = result.receipt,False
            if result.resolved:
                self.pending = None
            else:
                self.journal_ok = False
            self.command_label.setText("Принято изменение ENGINEERING_ONLY policy; command_id="+
                result.receipt.command_id+"; receipt revision="+result.receipt.new_revision+
                ". Это не job, grant или scientific admission.")
            observed = result.observed
            if isinstance(observed,PolicyRead):
                self._render(observed)
                current = observed.view.snapshot.data["policy_revision"]
                requested = ResourcePolicy.from_dict(json.loads(record.command.payload_json)["policy"]).revision
                self.phase = "ACCEPTED_OBSERVED" if current==requested else "ACCEPTED_CURRENT_DIFFERS"
                self.state_label.setText("Receipt принят. Ниже отдельно показана текущая observed policy."
                    if current==requested else
                    "Receipt исходного запроса принят; текущая policy уже отличается. Не перезаписывается автоматически.")
                self.ledger_changed.emit(observed.view)
            else:
                self.view,self.workspace = None,None
                self.phase = "ACCEPTED_SNAPSHOT_UNAVAILABLE"
                self.state_label.setText("Изменение принято; текущая policy не прочитана. Повтор POST не нужен.")
                self.details.setPlainText(str(observed))
                self.ledger_changed.emit(None)
            if not result.resolved:
                self.journal_ok,self.phase = False,"ACCEPTED_JOURNAL_UNRESOLVED"
                self.details.appendPlainText("Receipt известен, local journal не очищен: "+str(result.journal_error))
        self._controls()

    def _failed(self,token,error):
        if self.closed or token != self.active:
            if self.closed and self.journal is not None:
                self.journal.close()
            return
        self.busy,self.active = False,None
        self.view,self.workspace = None,None
        self.details.setPlainText(getattr(error,"code",type(error).__name__)+": "+str(error))
        if token[0] == "policy":
            command = self.pending.command
            status,code = getattr(error,"status",None),getattr(error,"code","")
            correlated = getattr(error,"command_id",None)==command.command_id
            definite = (type(code) is str and correlated and not code.startswith("UI_")
                and code not in {"COMMAND_ID_CONFLICT","WORKSPACE_RECIPIENT_MISMATCH","WORKSPACE_STORAGE_CHANGED"}
                and type(status) is int and (400<=status<500 and status not in {401,403,408,425,429}
                    or status==501 and code=="UNSUPPORTED_ENDPOINT"))
            if definite:
                try:
                    self.journal.resolve(self.pending)
                    self.pending,self.uncertain = None,False
                    self.phase = "CONFLICT" if status==409 else "REJECTED"
                except Exception as failure:
                    self.journal_ok,self.uncertain,self.phase = False,True,"JOURNAL_ERROR"
                    self.details.appendPlainText(str(failure))
                self.state_label.setText("Запрос отклонён. Автоматического retry нет; перечитайте current ledger.")
            else:
                self.uncertain,self.phase = True,"COMMAND_UNCERTAIN"
                self.state_label.setText("Исход команды неизвестен. Исходный CID/CAS/payload сохранены; новый CID закрыт.")
            self.command_label.setText("Исходный command_id="+command.command_id+
                "; expected revision="+command.expected_revision)
        else:
            self.phase = "UNSUPPORTED" if getattr(error,"code","") in {
                "UI_UNSUPPORTED_SCHEMA","UNSUPPORTED_ENDPOINT"} else "ERROR"
            self.state_label.setText("Хранилище/ledger/journal не прочитаны; неизвестное не равно нулю.")
            if self.pending is not None:
                self.uncertain,self.phase = True,"COMMAND_UNCERTAIN"
        self._controls()

    def closeEvent(self,event):
        self.closed = True
        self._controls()
        self.calls.discard_pending_reads()
        if self.journal is not None and not self.calls._calls:
            self.journal.close()
        super().closeEvent(event)
