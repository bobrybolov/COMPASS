"""Explicit original copy-task capture then stat-only location observation, no import."""
from pathlib import Path
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QLineEdit,QPushButton,QTabWidget,QPlainTextEdit,QHeaderView
from compass_czi63x.contracts import identifier,canonical
from compass_czi63x.records import sha
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.input_copy_report_contract import FORMAT
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .error_presentation import ErrorPresentation
from .platform_panel import label
from .job_attempts_panel import table
from .input_copy_panel import fill_observation
from .input_copy_location_presentation import (CopyLocationOriginalRequest,CopyLocationOriginal,
    CopyLocationOriginalReader,CopyLocationPresentation)


class InputCopyLocationPanel(QWidget):
    originInvalidated=Signal()
    declarationRequested=Signal(object,object)
    def __init__(self,client,*,namespace_id,expected_fingerprint,history=None,profile_root=None,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.expected_fingerprint=client,namespace_id,expected_fingerprint
        self.history=history
        self.reader=None if profile_root is None else CopyLocationOriginalReader(client,Path(profile_root))
        self.parent_id=self.status=self.original=self.view=self.active=None
        self.source_scope=self.job_scope=None
        self.original_generation=None
        self.serial=0;self.current=self.busy=self.closed=False;self.phase="NOT_BOUND"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.project_label=label();layout.addWidget(self.project_label)
        self.state_label=label("Выберите отдельно прочитанный COMMITTED copy REPORT и явный проект.")
        layout.addWidget(self.state_label)
        layout.addWidget(label("Сначала отдельно читаются исходные JobSpec/task. Запрос места проверяет только "
            "файловые атрибуты сохранённой копии. CZI bytes и completion receipt не читаются; "
            "ожидаемый hash — исторический REPORT. Импорт, копирование, массивы и наука не разрешаются."))
        bar=QHBoxLayout();bar.addWidget(label("Producer JobID — явно"))
        self.job_input=QLineEdit();self.job_input.setMaxLength(2**31-1);bar.addWidget(self.job_input)
        self.producer_button=QPushButton("Взять JobID выбранного REPORT")
        self.producer_button.clicked.connect(self.copy_producer);bar.addWidget(self.producer_button)
        layout.addLayout(bar)
        self.capture_button=QPushButton("Прочитать независимые JobSpec/task")
        self.capture_button.clicked.connect(self.capture_job);layout.addWidget(self.capture_button)
        self.read_button=QPushButton("Проверить место копии — только stat")
        self.read_button.clicked.connect(self.read_location);layout.addWidget(self.read_button)
        self.declaration_button=QPushButton("Передать записанное наблюдение в предварительную декларацию")
        self.declaration_button.clicked.connect(self.request_declaration);layout.addWidget(self.declaration_button)
        self.path_label=label("Путь копии ещё не наблюдался.");layout.addWidget(self.path_label)
        self.tabs=QTabWidget();self.tabs.setMinimumHeight(260);self.tabs.setMaximumHeight(360)
        self.table=table(["Поле","Исходные сведения / наблюдение"])
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeMode.Stretch)
        self.raw=QPlainTextEdit();self.raw.setReadOnly(True)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.tabs.addTab(self.table,"Сведения");self.tabs.addTab(self.raw,"Полные сведения")
        layout.addWidget(self.tabs);layout.addStretch(1)
        self.job_input.textChanged.connect(self._edited)
        self._controls()

    def _project(self):
        return None if self.history is None else self.history.current.project_id

    def _key(self):
        return (self.namespace_id,self.expected_fingerprint,self._project(),self.source_scope,self.job_scope,
            self.parent_id,None if self.status is None else hash_value(self.status.to_dict()),self.job_input.text())

    def _cancel(self):
        self.serial+=1;self.active=None;self.busy=False;self.calls.discard_pending_reads()

    def _historical(self,text):
        return ("Прежнее наблюдение историческое. " if self.view else "")+text

    def clear(self):
        self._cancel();self.current=False
        self.parent_id=self.status=self.original=self.view=None
        self.original_generation=None;self.originInvalidated.emit()
        self.job_input.blockSignals(True);self.job_input.clear();self.job_input.blockSignals(False)
        self.table.setRowCount(0);self.raw.clear();self.path_label.setText("Путь копии ещё не наблюдался.")
        self.phase="NOT_BOUND";self.state_label.setText("Исходный copy REPORT не выбран; чтение закрыто.")
        self._controls()

    def set_scope(self,*,source_id=None,job_id=None):
        if (source_id,job_id)!=(self.source_scope,self.job_scope):
            self.clear();self.source_scope,self.job_scope=source_id,job_id
        self._controls()

    def begin_parent(self,artifact_id):
        if artifact_id!=self.parent_id:self.clear();self.parent_id=artifact_id
        else:self._cancel();self.original=None
        self.original_generation=None;self.originInvalidated.emit()
        self.current=False;self.phase="PARENT_NOT_CURRENT"
        self.state_label.setText(self._historical("Состояние REPORT перечитывается; новая привязка закрыта."))
        self._controls()

    def bind_parent(self,status):
        self._cancel()
        try:
            if not isinstance(status,ArtifactStorageStatus):raise ValueError("parent missing")
            status=ArtifactStorageStatus.from_dict(status.to_dict());a=status.to_dict()
            if self.parent_id!=a["spec"]["metadata"]["id"]:
                self.clear();self.parent_id=a["spec"]["metadata"]["id"]
            if self.status is None or self.status.to_dict()!=a:
                self.original=None;self.original_generation=None;self.originInvalidated.emit()
            self.status=status
            self.current=bool(a["state"]=="COMMITTED" and a["reason_code"] is None and a["job_id"] is not None
                and a["spec"]["metadata"]["role"]=="REPORT" and a["spec"]["metadata"]["format"]==FORMAT
                and self.source_scope is None and (self.job_scope is None or self.job_scope==a["job_id"]))
            self.phase="ORIGINAL_NOT_READ" if self.current else "UNSUPPORTED_PARENT"
            if self.source_scope is not None:
                message="Связь зарегистрированной source revision с byte-copy task не установлена; source-specific чтение закрыто."
            else:message=("Copy REPORT прочитан. Укажите JobID и захватите исходный task отдельно."
                if self.current else "Формат, состояние или producer не предоставляет copy-location привязку.")
            self.state_label.setText(self._historical(message))
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
            self.current=False;self.original=None;self.phase="INVALID_PARENT"
            self.state_label.setText(self._historical("Исходный REPORT не подтверждён."))
        self._controls()

    def navigation_changed(self):
        self._cancel();self.original=None;self.original_generation=None;self.originInvalidated.emit()
        self.phase="HISTORICAL_CONTEXT" if self.view else "ORIGINAL_NOT_READ"
        self.state_label.setText(self._historical("Навигационный контекст изменился; исходный task прочитайте заново."))
        self._controls()

    def _controls(self):
        if (self.original is not None
            and self.original_generation!=self.client.snapshot_cache_info()["generation"]):
            self.original=None;self.original_generation=None;self.current=False;self.originInvalidated.emit()
            self.state_label.setText(self._historical("Кэш контекста сброшен; требуется свежий parent REPORT."))
        project=self._project()
        self.project_label.setText("Явный проект: "+str(project) if project is not None else "Проект не выбран.")
        available=bool(not self.closed and not self.busy and self.current and self.reader is not None
            and identifier(project) and identifier(self.namespace_id) and sha(self.expected_fingerprint))
        job=self.job_input.text()
        valid=identifier(job) and len(job)<=256 and (self.job_scope is None or self.job_scope==job)
        self.capture_button.setEnabled(bool(available and valid))
        self.producer_button.setEnabled(bool(available and self.status is not None))
        self.read_button.setEnabled(bool(available and self.original is not None))
        self.declaration_button.setEnabled(bool(available and self.original is not None and self.view is not None
            and self.view.original.key==self.original.key))
        self.job_input.setReadOnly(self.closed or self.busy)

    def copy_producer(self):
        if self.status is not None:self.job_input.setText(self.status.to_dict()["job_id"] or "")

    def _edited(self,*_):
        self._cancel();self.original=None;self.original_generation=None;self.originInvalidated.emit();self.phase="ORIGINAL_NOT_READ"
        message=("JobID длиннее256; полное значение сохранено, чтение закрыто."
            if len(self.job_input.text())>256 else "JobID изменён; прежняя task-привязка отозвана.")
        self.state_label.setText(self._historical(message));self._controls()

    def _start(self,kind,key,function):
        self.originInvalidated.emit()
        self.serial+=1;history=None if self.history is None else self.history.begin_request("copy-location")
        token=(kind,self.serial,self._key(),history,self.client.snapshot_cache_info()["generation"],key)
        self.active,self.busy,self.phase=token,True,"READING_"+kind.upper()
        self.state_label.setText(self._historical("Чтение независимого task…" if kind=="job"
            else "Наблюдение только stat; bytes и импорт не проверяются…"))
        self._controls();self.calls.submit_latest(token,function)

    def capture_job(self):
        self._controls()
        if not self.capture_button.isEnabled():return
        try:r=CopyLocationOriginalRequest.capture(namespace_id=self.namespace_id,
            source_fingerprint=self.expected_fingerprint,project_id=self._project(),
            job_id=self.job_input.text(),artifact=self.status)
        except (ClientError,ValueError,TypeError,KeyError) as error:
            self.phase="INVALID_ORIGINAL";self.state_label.setText(self._historical("Исходный запрос task неверен; не отправлен."))
            self.state_label.setToolTip(getattr(error,"code","UI_INVALID_COPY_LOCATION_ORIGINAL"));return
        self._start("job",r.key,lambda:self.reader.capture(r))

    def read_location(self):
        self._controls()
        if not self.read_button.isEnabled():return
        original=self.original.validated()
        prior=self.view if self.view is not None and self.view.original.key==original.key else None
        self._start("location",original.key,lambda:self.client.read_input_copy_location(original,prior=prior))

    def request_declaration(self):
        self._controls()
        if self.declaration_button.isEnabled():
            original=self.original.validated()
            view=CopyLocationPresentation.parse(self.view.snapshot,original=original)
            self.declarationRequested.emit(original,view)

    def _accepts(self,token):
        return (not self.closed and token==self.active and token[2]==self._key()
            and (self.history is None or self.history.accepts(token[3])))

    def _done(self,token,value):
        if not self._accepts(token):return
        if self.client.snapshot_cache_info()["generation"]!=token[4]:
            self._failed(token,ClientError("UI_CACHE_INVALIDATED","Контекст copy-location сброшен."));return
        try:
            if token[0]=="job":
                if not isinstance(value,CopyLocationOriginal) or value.request.key!=token[5]:
                    raise ValueError("foreign original")
                value=value.validated();self.original=value;self.view=None
                self.original_generation=token[4]
                fill_observation(self.table,value.rows);self.raw.setPlainText(canonical(dict(
                    job=value.job.to_dict(),workspace=value.workspace.to_dict(),task=value.task.to_dict())))
                self.path_label.setText("Место копии не запрошено.")
                self.phase="ORIGINAL_CAPTURED";self.state_label.setText("Независимые JobSpec/task сохранены. Место ещё не наблюдалось.")
            else:
                if not isinstance(value,CopyLocationPresentation) or value.original.key!=token[5]:
                    raise ValueError("foreign location")
                value=CopyLocationPresentation.parse(value.snapshot,original=self.original)
                self.view=value
                fill_observation(self.table,value.rows);self.raw.setPlainText(canonical(dict(
                    snapshot_revision=value.snapshot.revision,data=value.location.to_dict())))
                self.path_label.setText("Путь — только наблюдаемые атрибуты: "+value.location.to_dict()["location"]["absolute_path"])
                self.phase="OBSERVED_STAT_ONLY";self.state_label.setText("Место наблюдалось только через stat; текущие bytes не проверены, импорт NOT_GRANTED.")
        except (ClientError,ValueError,TypeError,KeyError,AttributeError) as error:
            self._failed(token,error);return
        self.active,self.busy=None,False;self._controls()

    def _failed(self,token,error):
        if not self._accepts(token):return
        if self.client.snapshot_cache_info()["generation"]!=token[4]:
            error=ClientError("UI_CACHE_INVALIDATED","Контекст copy-location сброшен.")
        self.active,self.busy=None,False
        changed=(getattr(error,"code",None) in {"UI_COPY_LOCATION_WORKSPACE_CHANGED","UI_CACHE_INVALIDATED",
            "UI_INVALID_WORKSPACE_IDENTITY","WORKSPACE_RECIPIENT_MISMATCH"}
            or isinstance(error,ClientError) and error.status==409 and error.current_snapshot is not None
            and error.current_snapshot.resource_id=="platform/workspace")
        if changed:
            self.current=False;self.original=None;self.original_generation=None;self.originInvalidated.emit()
        self.phase="HISTORICAL_ERROR" if self.view else "ERROR"
        code=getattr(error,"code","UI_COPY_LOCATION_ERROR")
        messages={
            "INPUT_COPY_LOCATION_MISSING":"Место или файл сохранённой копии отсутствует; исходник не запрашивался.",
            "INPUT_COPY_LOCATION_UNSAFE":"Файл или каталог копии не соответствует требуемым атрибутам.",
            "INPUT_COPY_LOCATION_UNAVAILABLE":"Место копии недоступно; новое наблюдение не получено.",
            "INPUT_COPY_LOCATION_UNSUPPORTED":"Файловая система места копии не поддержана.",
            "INPUT_COPY_LOCATION_MISMATCH":"Место копии не совпало с исходной привязкой.",
        }
        heading=(messages[code]+" ["+code+"]" if code in messages
            else ErrorPresentation.from_error(error).heading)
        self.state_label.setText(self._historical(heading))
        self.state_label.setToolTip(str(error));self._controls()

    def closeEvent(self,event):
        self.closed=True;self._cancel();super().closeEvent(event)
