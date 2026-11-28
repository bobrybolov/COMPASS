"""Actual S02 administrative Save/history; no scanner/decoder/registration/worker."""
from urllib.parse import quote
from uuid import uuid4
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout,QPlainTextEdit,QPushButton,QVBoxLayout,QWidget,QTableWidgetItem
from compass_czi63x.contracts import closed
from compass_czi63x.records import sha
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .foundation_client import AdministrativeReceipt,ClientError,Command
from .import_selection_presentation import SavedSelections
from .platform_panel import label
from .runtime_panel import table


class ImportSelectionHistoryPanel(QWidget):
    observationRequested = Signal(object, str)
    def __init__(self,client,*,draft,expected_fingerprint,expected_namespace_id,parent=None):
        super().__init__(parent)
        self.client,self.draft=client,draft
        self.fingerprint,self.namespace_id=expected_fingerprint,expected_namespace_id
        self.project_id=self.view=self.pending=self.receipt=None
        self.serial=0
        self.active_read=self.active_save=None
        self.uncertain=False
        self.phase="NOT_LOADED"
        self.calls=AsyncCalls(self)
        self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Saved selection history ещё не прочитана.")
        self.context_label=label()
        self.command_label=label("Save не запрашивался.")
        self.draft_label=label()
        for widget in (self.state_label,self.context_label,self.command_label,self.draft_label):layout.addWidget(widget)
        layout.addWidget(label(
            "Сохраняется только административный выбор из вкладки черновика. plan_id — selection intent, job_id=null. "
            "Scan/hash/reader/source registration NOT_RUN; app_import_worker NOT_IMPLEMENTED. "
            "Путь внешнего реестра не преобразуется в REGISTERED IDs."))
        row=QHBoxLayout()
        self.refresh_button=QPushButton("Обновить сохранённый выбор")
        self.save_button=QPushButton("Сохранить выбор из черновика")
        self.retry_button=QPushButton("Повторить тот же Save")
        self.observe_button=QPushButton("Получить сведения о выбранных файлах")
        self.observe_button.setToolTip(
            "Только сохранённый текущий набор отдельных файлов; содержимое CZI не читается.")
        self.observe_button.clicked.connect(self.request_observation)
        self.refresh_button.clicked.connect(self.refresh);self.save_button.clicked.connect(self.save)
        self.retry_button.clicked.connect(self.retry_pending)
        for widget in (self.refresh_button,self.save_button,self.retry_button,self.observe_button):row.addWidget(widget)
        layout.addLayout(row)
        self.history=table(["Selection ID","Mode","Source binding","Paths / source IDs","Filename candidates","Execution / registration"])
        self.history.itemSelectionChanged.connect(self._selected)
        self.history.itemSelectionChanged.connect(self._controls)
        layout.addWidget(self.history,2)
        self.item_details=QPlainTextEdit();self.item_details.setReadOnly(True);layout.addWidget(self.item_details,2)
        self.diagnostics=QPlainTextEdit();self.diagnostics.setReadOnly(True);self.diagnostics.setMaximumHeight(160)
        layout.addWidget(self.diagnostics)
        self.draft.paths.textChanged.connect(self._controls)
        self.draft.kind.currentIndexChanged.connect(self._controls)
        self._unknown();self._controls()

    @property
    def busy(self):return self.active_read is not None or self.active_save is not None

    @property
    def selected_id(self):
        row=self.history.currentRow()
        item=self.history.item(row,0) if row>=0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None and item.isSelected() else None

    def set_project(self,project_id):
        if project_id==self.project_id:return
        self.project_id=project_id;self.active_read=None
        self._unknown();self.phase="NOT_LOADED"
        self.state_label.setText("Project-context изменён; прочитайте history новой области. Прежний pending Save не переназначен.")
        self._controls()

    def _unknown(self):
        self.view=None;self.history.setRowCount(0);self.item_details.clear()
        self.context_label.setText("Selection inventory/source manifest: NOT_PROVIDED; не пустая history/нулевая coverage.")

    def _candidate(self,id_):
        if self.view is None or self.project_id!=self.draft.project_id:
            raise ClientError("UI_SELECTION_SCOPE_UNCONFIRMED","Project черновика/selection snapshot не подтверждён.")
        if self.draft.environment_kind is not None and self.draft.environment_kind!=self.view.snapshot.environment_kind:
            raise ClientError("UI_SELECTION_SCOPE_UNCONFIRMED","Namespace черновика изменился; обновите scope.")
        return self.view.intent(self.draft.draft,id_)

    def observation_selection(self):
        """Return only an exact current persisted FILES intent; never scan a draft."""
        if self.view is None or self.project_id is None or self.busy or self.pending is not None:
            return None
        try:
            checked = self._parse(self.view.snapshot, self.project_id,
                                  self.view.snapshot.environment_kind)
            identity = self.selected_id
            item = next((row for row in checked.data.to_dict()["items"]
                         if row["intent"]["id"] == identity), None)
            if (item is None or item["source_binding"] != "CURRENT"
                    or item["intent"]["selection"]["mode"] != "FILES"):
                return None
            return checked, identity
        except (ClientError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return None

    def request_observation(self):
        original = self.observation_selection()
        if original is not None:
            self.observationRequested.emit(*original)

    def _controls(self,*_):
        self.observe_button.setEnabled(self.observation_selection() is not None)
        self.refresh_button.setEnabled(self.project_id is not None and self.active_save is None)
        self.retry_button.setEnabled(bool(self.pending and self.uncertain and not self.busy))
        valid=False
        try:
            self._candidate("00000000-0000-0000-0000-000000000000");valid=True
            reason="FILES/FOLDER сохраняются с exact source/manifest pins; не запускают чтение."
        except ClientError as error:reason=str(error)
        count=len(self.view.data.to_dict()["items"]) if self.view else None
        self.save_button.setEnabled(valid and not self.busy and self.pending is None and count is not None and count<32)
        if count==32:reason="IMPORT_SELECTION_LIMIT: history содержит32 записи; автоматического удаления нет."
        self.draft_label.setText(f"Текущий черновик: {self.draft.draft.kind}, строк {len(self.draft.draft.rows)}. "+reason)
        self.save_button.setToolTip(reason)

    def _parse(self,snapshot,project_id,environment):
        return SavedSelections.parse(snapshot,project_id=project_id,namespace_id=self.namespace_id,
            fingerprint=self.fingerprint,environment=environment)

    def _read(self,project_id):
        registry=self.client.snapshot("/v1/registry",force=True)
        if (registry.resource_id!="registry" or registry.state!="READY" or registry.blockers
                or not isinstance(registry.data.get("projects"),dict) or project_id not in registry.data["projects"]):
            raise ClientError("UI_SELECTION_SCOPE_UNCONFIRMED","Текущий registry project/namespace не подтверждён.")
        return self._parse(self.client.snapshot("/v1/projects/"+quote(project_id,safe="")+"/import-selections",force=True),
                           project_id,registry.environment_kind)

    def refresh(self):
        if self.project_id is None or self.active_save is not None:return
        self.serial+=1;token=("read",self.serial,self.project_id);self.active_read=token
        self.state_label.setText("Чтение persisted intent history; raw sources не открываются…")
        self._controls();self.calls.submit_latest(token,lambda:self._read(token[2]))

    def _render(self,view):
        previous=self.selected_id;self.view=view
        data=view.data.to_dict()
        self.context_label.setText(
            f"Project {data['project_id']}; namespace {view.snapshot.environment_kind}; app namespace {data['namespace_id']}. "
            f"Selection revision {view.snapshot.revision}; source manifest {data['source_manifest_revision']}. "
            f"Сохранено {len(data['items'])}/32 intents; expected file count UNKNOWN, не biological n/coverage.")
        self.history.blockSignals(True);self.history.setSortingEnabled(False)
        self.history.setRowCount(len(data["items"]))
        for row,item in enumerate(data["items"]):
            intent=item["intent"];selection=intent["selection"];candidate=item["preview"]["candidate_count"]
            values=(intent["id"],selection["mode"],item["source_binding"],
                    f"{len(selection['paths'])} / {len(selection['source_revision_ids'])}",
                    str(candidate) if candidate is not None else "NOT_PROVIDED",
                    "NOT_REQUESTED / NOT_PERFORMED")
            for column,text in enumerate(values):
                cell=QTableWidgetItem(text);cell.setData(Qt.ItemDataRole.UserRole,intent["id"])
                cell.setToolTip(text);self.history.setItem(row,column,cell)
        self.history.resizeColumnsToContents();self.history.clearSelection()
        self.history.setSortingEnabled(True);self.history.blockSignals(False);self.item_details.clear()
        for row in range(self.history.rowCount()):
            if self.history.item(row,0).data(Qt.ItemDataRole.UserRole)==previous:self.history.selectRow(row);break

    def _selected(self):
        identity=self.selected_id
        item=next((x for x in self.view.data.to_dict()["items"] if x["intent"]["id"]==identity),None) if self.view else None
        if item is None:
            self.item_details.clear()
            return
        intent, preview = item["intent"], item["preview"]
        candidate = preview["candidate_count"]
        count = str(candidate) if candidate is not None else "NOT_PROVIDED"
        manifest = intent["source_manifest_revision"]
        lines = [
            f"Selection {intent['id']} — {intent['selection']['mode']}",
            f"Project {intent['project_id']}; namespace {intent['environment_kind']}; source binding {item['source_binding']}.",
            "Исходный source fingerprint: " + intent["source_fingerprint"],
            "Исходный manifest pin: " + (manifest if manifest is not None else "null — manifest не зарегистрирован"),
            f"Кандидатов только по имени: {count}; expected file count NOT_PROVIDED; acquisition scope UNKNOWN.",
            "Execution NOT_REQUESTED; source registration NOT_PERFORMED. Это не reader proof.",
            "",
        ]
        for row in preview["rows"]:
            lines.extend((row["literal_path"], "  " + row["eligibility"] + " — " + row["reason"], ""))
        if intent["selection"]["source_revision_ids"]:
            lines.append("Зарегистрированные декларации — не проверка bytes:")
            lines.extend(intent["selection"]["source_revision_ids"])
        lines.extend((
            "Filename candidate_count=0 не является VALID_EMPTY reader result.",
            "CURRENT относится только к pins; STALE история не перепривязывается и не запускается автоматически.",
            "Intent SHA256: " + item["intent_sha256"],
        ))
        self.item_details.setPlainText("\n".join(lines))

    def save(self):
        if not self.save_button.isEnabled() or self.pending is not None:return
        try:intent=self._candidate(str(uuid4()))
        except ClientError as error:self.diagnostics.setPlainText(str(error));return
        command=Command.create({"intent":intent.to_dict()},expected_revision=self.view.snapshot.revision,
                               environment_kind=self.view.snapshot.environment_kind)
        self.pending=("/v1/projects/"+quote(self.project_id,safe="")+"/import-selections",command,
                      self.project_id,intent.to_dict()["id"])
        self.receipt=None;self.uncertain=False;self._send_pending()

    def retry_pending(self):
        if self.pending and self.uncertain and not self.busy:self._send_pending()

    def _send_pending(self):
        path,command,project,intent_id=self.pending
        self.serial+=1;token=("save",self.serial,command.command_id);self.active_save=token;self.active_read=None
        self.command_label.setText(f"Pending Save command_id={command.command_id}, project={project}, selection={intent_id}.")
        self.phase="COMMAND_PENDING";self._controls()
        def send():
            receipt=self.client.submit("POST",path,command)
            try:
                if not isinstance(receipt,AdministrativeReceipt):raise ValueError("untyped receipt")
                body=receipt.body
                closed(body,{"command_id","accepted","environment_kind","new_revision","blockers","job_id","plan_id"})
                if (receipt.http_status!=200 or receipt.command_id!=command.command_id
                        or receipt.environment_kind!=command.environment_kind or not sha(receipt.new_revision)
                        or receipt.new_revision!=body["new_revision"] or body["command_id"]!=command.command_id
                        or body["accepted"] is not True or body["environment_kind"]!=command.environment_kind
                        or body.get("job_id") is not None or body.get("plan_id")!=intent_id or body["blockers"]!=[]):
                    raise ValueError("selection receipt mismatch")
            except (ValueError,TypeError,KeyError) as error:
                raise ClientError("UI_INVALID_SELECTION_RECEIPT","Save receipt не подтверждён.",
                                  command_id=command.command_id) from error
            return receipt
        self.calls.submit(token,send)

    def _done(self,token,value):
        if token[0]=="read":
            if token!=self.active_read or token[2]!=self.project_id:return
            self.active_read=None;self._render(value)
            self.phase="COMMAND_UNCERTAIN" if self.pending else "LOADED"
            self.state_label.setText("Observed intent history прочитана; это не receipt прежнего Save и не import execution.")
        else:
            if token!=self.active_save:return
            self.active_save=None
            project=self.pending[2];self.receipt=value;self.pending=None;self.uncertain=False
            self.phase="COMMAND_ACCEPTED"
            self.command_label.setText(f"Accepted Save {value.command_id} для project={project}, selection={value.body['plan_id']}. "
                                       "Намерение сохранено; job не создан, источники не зарегистрированы/прочитаны.")
            self.state_label.setText("Save receipt подтверждён; последующее чтение history — отдельная операция.")
            self.refresh()
        self._controls()

    def _failed(self,token,error):
        if token[0]=="read":
            if token!=self.active_read or token[2]!=self.project_id:return
            self.active_read=None;self._unknown()
            self.phase="COMMAND_UNCERTAIN" if self.pending else (
                "COMMAND_ACCEPTED_SNAPSHOT_UNAVAILABLE" if self.receipt else "ERROR")
        else:
            if token!=self.active_save:return
            self.active_save=None
            path,command,project,intent_id=self.pending
            status,code=getattr(error,"status",None),getattr(error,"code","")
            # Authentication/recipient errors and an unbound rejection cannot
            # settle the original Save, even when history already shows an intent.
            definite=(isinstance(error,ClientError) and isinstance(code,str) and bool(code)
                and not code.startswith("UI_") and code not in {
                    "COMMAND_ID_CONFLICT","WORKSPACE_RECIPIENT_MISMATCH","WORKSPACE_STORAGE_CHANGED"}
                and getattr(error,"command_id",None)==command.command_id and type(status) is int
                and (400<=status<500 and status not in {401,403,408,425,429}
                     or status==501 and code=="UNSUPPORTED_ENDPOINT"))
            if definite:
                self.pending=None;self.uncertain=False;self.phase="CONFLICT" if status==409 else "REJECTED"
                if project==self.project_id:
                    self._unknown()
                    current=getattr(error,"current_snapshot",None)
                    if current is not None:
                        try:self._render(self._parse(current,project,command.environment_kind))
                        except ClientError:pass
                self.command_label.setText(f"Save {command.command_id} отклонён; автоматического retry нет.")
            else:
                self.uncertain=True;self.phase="COMMAND_UNCERTAIN"
                self.command_label.setText(f"Исход Save {command.command_id} для project={project} неизвестен. "
                                           "Сохранены exact ID/body/revision/адресат; новый Save закрыт.")
        presentation=ErrorPresentation.from_error(error)
        self.state_label.setText(presentation.heading+" Текущая history не объявляется пустой; receipt/сохранение/чтение различаются.")
        self.diagnostics.setPlainText(presentation.heading+"\n"+presentation.details)
        self._controls()


    def closeEvent(self,event):
        self.calls.discard_pending_reads()
        super().closeEvent(event)
