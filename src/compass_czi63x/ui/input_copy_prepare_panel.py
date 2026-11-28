"""Explicit one-plan metadata draft form. No defaults, submission, IO or admission."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QGridLayout,QLineEdit,QComboBox,
    QPushButton,QTabWidget,QPlainTextEdit)
from compass_czi63x.contracts import canonical
from compass_czi63x.input_copy_contract import InputCacheCopyPlan
from compass_czi63x.input_copy_prepare import PrepareInputCopyJobRequest
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .error_presentation import ErrorPresentation
from .job_attempts_panel import table
from .platform_panel import label
from .input_copy_presentation import InputCopySelection
from .input_copy_prepare_presentation import InputCopyPreparationAttempt,PreparedInputCopyPresentation


class InputCopyPreparationPanel(QWidget):
    submissionRequested = Signal(object)

    def __init__(self,client,*,namespace_id,expected_fingerprint,history=None,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.expected_fingerprint=client,namespace_id,expected_fingerprint
        self.history=history
        self.selection=self.plan=self.view=self.active=None
        self.prepared_generation = self.prepared_history_revision = None
        self.serial=0;self.busy=self.closed=False;self.phase="NOT_BOUND"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("План не выбран. Выберите ровно один из исходного набора явно; отправка выполняется отдельно.")
        layout.addWidget(self.state_label)
        self.original_label=label();layout.addWidget(self.original_label)
        layout.addWidget(label("Черновик только описывает будущую команду. Место, исходник и cache не проверяются. "
            "Редакция очереди задаётся явно и здесь не перепроверяется. Все параметры обязательны; "
            "продолжение копии потребует отдельного подтверждения исполнителем при запуске."))
        grid=QGridLayout();self.inputs={}
        labels=(("job_id","ID задачи"),("command_id","ID команды"),
            ("expected_queue_revision","Редакция очереди"),("request_generation","Поколение запроса"),
            ("cpu_time_limit_seconds","CPU, с"),("heartbeat_seconds","Heartbeat, с"),
            ("lease_expiry_seconds","Lease, с"),("max_attempts","Максимум попыток"))
        for i,(key,title) in enumerate(labels):
            row,col=divmod(i,2);grid.addWidget(label(title),row,col*2)
            edit=QLineEdit();edit.setMaxLength(2**31-1);self.inputs[key]=edit
            grid.addWidget(edit,row,col*2+1)
        self.action=QComboBox()
        self.action.addItems(["Выберите действие","Начать новую копию","Продолжить подтверждённую копию"])
        grid.addWidget(label("Запрошенное действие"),4,0);grid.addWidget(self.action,4,1,1,3)
        layout.addLayout(grid)
        self.prepare_button=QPushButton("Подготовить черновик — без отправки")
        self.prepare_button.clicked.connect(self.prepare);layout.addWidget(self.prepare_button)
        self.submission_button = QPushButton("Перейти к отдельной отправке")
        self.submission_button.clicked.connect(self.open_submission)
        layout.addWidget(self.submission_button)
        self.tabs=QTabWidget();self.tabs.setMinimumHeight(190);self.tabs.setMaximumHeight(300)
        self.table=table(["Поле","Черновик"])
        from PySide6.QtWidgets import QHeaderView
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeMode.Stretch)
        self.raw=QPlainTextEdit();self.raw.setReadOnly(True)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.tabs.addTab(self.table,"Черновик");self.tabs.addTab(self.raw,"Полные сведения")
        layout.addWidget(self.tabs);layout.addStretch(1)
        for edit in self.inputs.values():edit.textChanged.connect(self._changed)
        self.action.currentIndexChanged.connect(self._changed)
        self._controls()

    def _current(self):
        return self.selection is not None and self.plan is not None and (
            self.history is None or self.history.current.project_id==self.selection.project_id)

    def _controls(self):
        self.prepare_button.setEnabled(not self.closed and not self.busy and self._current()
            and self.action.currentIndex() in {1,2} and all(e.text() for e in self.inputs.values()))
        self.submission_button.setEnabled(not self.closed and not self.busy and self.current_prepared() is not None)
        for edit in self.inputs.values():edit.setReadOnly(self.closed or self.busy)
        self.action.setEnabled(not self.closed and not self.busy)

    def current_prepared(self):
        if (self.closed or self.busy or self.phase != "PREPARED_NOT_SUBMITTED"
                or self.view is None or not self._current()
                or self.client.snapshot_cache_info()["generation"] != self.prepared_generation
                or self.history is not None and self.history.revision != self.prepared_history_revision):
            return None
        try:
            return PreparedInputCopyPresentation.parse(self.view.prepared.to_dict(), attempt=self._request())
        except (ClientError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return None

    def open_submission(self):
        view = self.current_prepared()
        if view is not None:
            self.submissionRequested.emit(view)

    def clear(self,message="Исходный план отозван; требуется новый явный выбор."):
        self.serial+=1;self.active=self.selection=self.plan=None;self.busy=False
        self.calls.discard_pending_reads()
        for edit in self.inputs.values():
            edit.blockSignals(True);edit.clear();edit.blockSignals(False)
        self.action.blockSignals(True);self.action.setCurrentIndex(0);self.action.blockSignals(False)
        self.original_label.clear()
        self.phase="HISTORICAL" if self.view else "NOT_BOUND"
        self.state_label.setText(("Прежний черновик исторический. " if self.view else "")+message)
        self._controls()

    def set_original_plan(self,selection,plan):
        self.clear()
        try:
            if not isinstance(selection,InputCopySelection) or not isinstance(plan,InputCacheCopyPlan):
                raise ValueError("independent original selection and explicit plan missing")
            selection=selection.validated();plan=InputCacheCopyPlan.from_dict(plan.to_dict())
            if (selection.namespace_id!=self.namespace_id or selection.source_fingerprint!=self.expected_fingerprint
                or sum(p.to_dict()==plan.to_dict() for p in selection.plans)!=1
                or self.history is not None and self.history.current.project_id!=selection.project_id):
                raise ValueError("foreign original plan/context")
            self.selection,self.plan=selection,plan;self.phase="FIELDS_NOT_PROVIDED"
            self.original_label.setText("Явно выбран: "+plan.to_dict()["source_record"]["relative_path"]
                +" · "+str(plan.to_dict()["source_record"]["identity"]["size_bytes"])+" байт · "+plan.sha256)
            self.state_label.setText(("Прежний черновик исторический. " if self.view else "")
                +"Исходный план сохранён; все параметры команды задайте явно.")
        except (ClientError,ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            self.phase="INVALID_ORIGINAL";self.state_label.setText(("Прежний черновик исторический. " if self.view else "")
                +"Исходный план не подтверждён; подготовка закрыта.")
            self.state_label.setToolTip(getattr(error,"code","UI_INVALID_COPY_PREPARATION"))
        self._controls()

    def navigation_changed(self):
        self.clear("Навигационный контекст изменился; требуется новый исходный план.")

    def _changed(self,*_):
        self.serial+=1;self.active=None;self.busy=False;self.calls.discard_pending_reads()
        self.phase="HISTORICAL_FORM" if self.view else "FIELDS_NOT_PROVIDED"
        self.state_label.setText(("Прежний черновик исторический. " if self.view else "")
            +"Параметры изменены; новый черновик не подготовлен.")
        self._controls()

    def _request(self):
        values={k:e.text() for k,e in self.inputs.items()}
        def number(key):
            value=values[key]
            if not value or len(value)>19 or not value.isascii() or not value.isdecimal():
                raise ClientError("UI_INVALID_COPY_BOUNDS","Требуются полные целые границы без усечения.")
            return int(value)
        s=self.selection
        body=dict(schema_version="prepare-input-copy-job-request/1",
            **s.identity,biological_project_id=s.project_id,expected_workspace_revision=s.workspace.revision,
            expected_registry_revision=s.registry.revision,expected_queue_revision=values["expected_queue_revision"],
            plan=self.plan.to_dict(),resume=self.action.currentIndex()==2,
            request_generation=values["request_generation"],cpu_time_limit_seconds=number("cpu_time_limit_seconds"),
            lease_parameters={k:number(k) for k in ("heartbeat_seconds","lease_expiry_seconds","max_attempts")},
            job_id=values["job_id"],command_id=values["command_id"])
        return InputCopyPreparationAttempt.capture(selection=s,plan=self.plan,
            request=PrepareInputCopyJobRequest.from_dict(body))

    def prepare(self):
        self._controls()
        if not self.prepare_button.isEnabled():return
        try:attempt=self._request()
        except (ClientError,ValueError,TypeError,KeyError,RecursionError) as error:
            self.phase="INVALID_REQUEST"
            self.state_label.setText(("Прежний черновик исторический. " if self.view else "")
                +"Параметры или исходная привязка неверны; запрос не отправлен.")
            self.state_label.setToolTip(getattr(error,"code","UI_INVALID_COPY_PREPARATION"));return
        self.serial+=1;history=None if self.history is None else self.history.begin_request("copy-preparation")
        token=(self.serial,attempt.key,history,self.client.snapshot_cache_info()["generation"])
        self.active,self.busy,self.phase=token,True,"PREPARING"
        self.state_label.setText("Подготовка metadata-черновика; отправки и копирования нет…")
        self._controls();self.calls.submit_latest(token,lambda:self.client.prepare_input_copy_job(attempt))

    def _accepts(self,token):
        return (not self.closed and token==self.active and self._current()
            and (self.history is None or self.history.accepts(token[2])))

    def _done(self,token,view):
        if not self._accepts(token):return
        if self.client.snapshot_cache_info()["generation"]!=token[3]:
            self._failed(token,ClientError("UI_CACHE_INVALIDATED","Контекст черновика сброшен."));return
        try:
            if not isinstance(view,PreparedInputCopyPresentation) or view.attempt.key!=token[1]:
                raise ClientError("UI_INVALID_PREPARED_COPY","Черновик принадлежит другому исходному запросу.")
            view=PreparedInputCopyPresentation.parse(view.prepared.to_dict(),attempt=self._request())
        except (ClientError,ValueError,TypeError,KeyError) as error:self._failed(token,error);return
        self.active,self.busy,self.view,self.phase=None,False,view,"PREPARED_NOT_SUBMITTED"
        self.prepared_generation = token[3]
        self.prepared_history_revision = None if self.history is None else self.history.revision
        from .input_copy_panel import fill_observation
        fill_observation(self.table,view.rows)
        self.raw.setPlainText(canonical(view.prepared.to_dict()))
        self.state_label.setText("Черновик подготовлен. Не отправлен; место и допуск не предоставлены.")
        self._controls()

    def _failed(self,token,error):
        if not self._accepts(token):return
        if self.client.snapshot_cache_info()["generation"]!=token[3]:
            error=ClientError("UI_CACHE_INVALIDATED","Контекст черновика сброшен.")
        self.active,self.busy=None,False
        from .input_copy_panel import recipient_changed
        if recipient_changed(error) or getattr(error,"code",None) in {"PREPARE_CONTEXT_MISMATCH","STALE_INPUT_COPY_TASK"}:
            self.clear()
        self.phase="HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText(("Прежний черновик исторический. " if self.view else "")
            +ErrorPresentation.from_error(error).heading)
        self.state_label.setToolTip(getattr(error,"code","UI_COPY_PREPARATION_ERROR"));self._controls()

    def closeEvent(self,event):
        self.closed=True;self.clear();super().closeEvent(event)
