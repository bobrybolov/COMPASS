"""Explicit saved REPORT byte spans; no default budgets/range, export or raw viewer."""
from PySide6.QtWidgets import QHBoxLayout,QLineEdit,QPlainTextEdit,QPushButton,QTabWidget,QVBoxLayout,QWidget
from compass_czi63x.contracts import canonical,identifier
from compass_czi63x.records import sha
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.report_file_contract import REPORT_FILES
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError,Snapshot
from .job_attempts_panel import table,fill
from .platform_panel import label
from .report_file_presentation import (ReportFileOriginal,ReportFileGrantAttempt,
    ReportFileGrantPresentation,ReportFileChunkAttempt,ReportFileSpan)
from .report_file_client import ReportFileReader


class ReportFilePanel(QWidget):
    def __init__(self,client,*,namespace_id,source_fingerprint,history=None,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.source_fingerprint = client,namespace_id,source_fingerprint
        self.reader=ReportFileReader(client);self.history=history
        self.status=self.original=self.grant_attempt=self.view=self.span=self.active=None
        self.parent_id=None;self.scope=(None,None,None)
        self.serial=0
        self.current=self.busy=self.closed=False
        self.phase="NOT_BOUND"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Отчёт и рабочее пространство ещё не подтверждены; bytes не прочитаны.")
        layout.addWidget(self.state_label)
        layout.addWidget(label(
            "Точные bytes сохранённого инженерного JSON-отчёта. Частичный диапазон не является целым файлом. "
            "Текущий CZI, геометрия, массивы изображений/масок и научная квалификация этим чтением не проверяются."))
        self.bind_button=QPushButton("Подтвердить рабочее пространство выбранного отчёта")
        self.bind_button.clicked.connect(self.bind_workspace);layout.addWidget(self.bind_button)
        bar=QHBoxLayout()
        self.artifact_budget=QLineEdit();self.chunk_budget=QLineEdit()
        for title,edit in (("Предел проверки отчёта, байт",self.artifact_budget),
                           ("Предел одного ответа, байт",self.chunk_budget)):
            edit.setMaxLength(2**31-1);bar.addWidget(label(title));bar.addWidget(edit)
            edit.textChanged.connect(self._budget_changed)
        self.grant_button=QPushButton("Проверить файл отчёта")
        self.grant_button.clicked.connect(self.read_grant);bar.addWidget(self.grant_button)
        layout.addLayout(bar)
        bar=QHBoxLayout()
        self.offset_input=QLineEdit();self.count_input=QLineEdit()
        for title,edit in (("Смещение, байт",self.offset_input),("Прочитать, байт",self.count_input)):
            edit.setMaxLength(2**31-1);bar.addWidget(label(title));bar.addWidget(edit)
            edit.textChanged.connect(self._range_changed)
        self.read_button=QPushButton("Прочитать точный диапазон")
        self.read_button.clicked.connect(self.read_chunk);bar.addWidget(self.read_button);layout.addLayout(bar)
        self.input_error=label();layout.addWidget(self.input_error)
        self.summary=table(["Поле","Подтверждённые сведения"])
        self.summary.setMaximumHeight(205);layout.addWidget(self.summary)
        self.tabs=QTabWidget();self.tabs.setMinimumHeight(110);self.tabs.setMaximumHeight(230)
        self.text=QPlainTextEdit();self.hex=QPlainTextEdit();self.binding=QPlainTextEdit()
        for title,edit in (("UTF-8 фрагмент",self.text),("Точные bytes — HEX",self.hex),("Grant / receipt",self.binding)):
            edit.setReadOnly(True);edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.tabs.addTab(edit,title)
        layout.addWidget(self.tabs)
        layout.addWidget(label("Пределы и диапазон задаются явно. Новых страниц, повторов RPC и сохранения файла автоматически нет."))
        layout.addStretch(1);self._controls()

    def _key(self):
        project=None if self.history is None else self.history.current.project_id
        return (self.namespace_id,self.source_fingerprint,project,self.scope,self.parent_id,
                None if self.status is None else hash_value(self.status.to_dict()))

    def _cancel(self):
        self.serial+=1;self.active=None;self.busy=False;self.calls.discard_pending_reads()

    def _clear_values(self):
        self.original=self.grant_attempt=self.view=self.span=None
        self.summary.setRowCount(0);self.text.clear();self.hex.clear();self.binding.clear()

    def clear(self):
        self._cancel();self.status=None;self.parent_id=None;self.current=False;self._clear_values()
        for edit in (self.artifact_budget,self.chunk_budget,self.offset_input,self.count_input):edit.clear()
        self.phase="NOT_BOUND";self.state_label.setText("Подтверждённого отчёта нет; это не пустой файл.")
        self._controls()

    def set_scope(self,*,source_id=None,job_id=None,artifact_ids=None):
        scope=(source_id,job_id,None if artifact_ids is None else tuple(artifact_ids))
        if scope!=self.scope:self.clear();self.scope=scope

    def navigation_changed(self):
        self._cancel();self.original=self.grant_attempt=self.view=None;self.current=False
        self.phase="HISTORICAL_CONTEXT" if self.span else "NOT_BOUND"
        self.state_label.setText("Навигационный контекст изменился; прежний фрагмент исторический. Обновите артефакт.")
        self._controls()

    def begin_parent(self,artifact_id):
        self._cancel()
        if artifact_id!=self.parent_id:
            self.clear();self.parent_id=artifact_id
        self.current=False
        self.phase="HISTORICAL_PARENT" if self.span else "PARENT_UNCONFIRMED"
        self.state_label.setText("Текущий артефакт перечитывается. Прежние сведения исторические.")
        self._controls()

    def bind_parent(self,status):
        self._cancel()
        try:
            if not isinstance(status,ArtifactStorageStatus):raise ValueError("original status absent")
            status=ArtifactStorageStatus.from_dict(status.to_dict());d=status.to_dict();meta=d["spec"]["metadata"]
            if self.parent_id!=meta["id"]:
                self.clear();self.parent_id=meta["id"]
            if self.status is not None and self.status.to_dict()!=d:self._clear_values()
            self.status=status
            self.current=(d["state"]=="COMMITTED" and d["reason_code"] is None
                and meta["role"]=="REPORT" and meta["format"] in REPORT_FILES
                and identifier(self.namespace_id) and sha(self.source_fingerprint))
            self.phase="ORIGINAL_NOT_CAPTURED" if self.current and self.original is None else "PARENT_CONFIRMED" if self.current else d["state"]
            self.state_label.setText(
                "Выбран сохранённый REPORT. Подтвердите workspace; бюджеты и диапазон не подставлены."
                if self.current and self.original is None else
                "Сохранённые сведения привязки доступны; новое чтение выполняется только явно."
                if self.current else "Состояние или формат не предоставляет чтение сохранённых REPORT bytes.")
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
            self.current=False;self.phase="INVALID_PARENT"
            self.state_label.setText("Исходный артефакт не подтверждён; чтение закрыто.")
        self._controls()

    def _numbers(self,first,second):
        values=(first.text(),second.text())
        if not all(v and len(v)<=10 and v.isascii() and v.isdecimal() for v in values):return None
        return tuple(int(v) for v in values)

    def _controls(self):
        edits=(self.artifact_budget,self.chunk_budget,self.offset_input,self.count_input)
        invalid=any(e.text() and (len(e.text())>10 or not e.text().isascii() or not e.text().isdecimal()) for e in edits)
        self.input_error.setText("Числовое поле недопустимо [UI_INVALID_REPORT_BYTE_INPUT]: не более10 ASCII-цифр; ввод сохранён целиком."
            if invalid else "")
        available=bool(self.current and not self.busy and not self.closed)
        self.bind_button.setEnabled(available)
        self.grant_button.setEnabled(bool(available and self.original is not None
            and self._numbers(self.artifact_budget,self.chunk_budget) is not None))
        self.read_button.setEnabled(bool(available and self.view is not None
            and self._numbers(self.offset_input,self.count_input) is not None))
        for edit in (self.artifact_budget,self.chunk_budget,self.offset_input,self.count_input):
            edit.setReadOnly(self.busy or self.closed)

    def _budget_changed(self,*_):
        self._cancel();self.grant_attempt=self.view=None
        if self.span:self.phase="HISTORICAL_BUDGET";self.state_label.setText("Бюджет изменён; прежний фрагмент исторический.")
        self._controls()

    def _range_changed(self,*_):
        self._cancel()
        if self.span:self.phase="HISTORICAL_RANGE";self.state_label.setText("Диапазон изменён; ниже только прежний исторический фрагмент.")
        self._controls()

    def _start(self,kind,function,*,operation_key=None):
        self.serial+=1
        history=None if self.history is None else self.history.begin_request("report-file-bytes")
        token=(kind,self.serial,self._key(),history,self.client.snapshot_cache_info()["generation"],operation_key)
        self.active,self.busy,self.phase=token,True,"LOADING_"+kind.upper()
        self.state_label.setText("Чтение "+{"workspace":"workspace identity","grant":"сведений о файле","chunk":"точного диапазона"}[kind]+"…")
        self._controls();self.calls.submit_latest(token,function)

    def bind_workspace(self):
        self._controls()
        if not self.bind_button.isEnabled():return
        self._clear_values()
        status=self.status;environment=status.to_dict()["spec"]["metadata"]["environment_kind"]
        def read():
            workspace=self.client.workspace_identity(namespace_id=self.namespace_id,
                source_fingerprint=self.source_fingerprint,environment_kind=environment)
            return ReportFileOriginal.capture(namespace_id=self.namespace_id,source_fingerprint=self.source_fingerprint,
                environment_kind=environment,workspace=workspace,artifact=status)
        self._start("workspace",read)

    def read_grant(self):
        self._controls()
        if not self.grant_button.isEnabled():return
        try:
            numbers=self._numbers(self.artifact_budget,self.chunk_budget)
            attempt=ReportFileGrantAttempt.create(self.original,max_artifact_bytes=numbers[0],max_chunk_bytes=numbers[1])
        except (ClientError,ValueError,TypeError,KeyError,RecursionError) as exc:
            self._local_error(exc);return
        self.grant_attempt=attempt
        self._start("grant",lambda:self.reader.grant(attempt),operation_key=attempt.key)

    def read_chunk(self):
        self._controls()
        if not self.read_button.isEnabled():return
        try:
            numbers=self._numbers(self.offset_input,self.count_input)
            attempt=ReportFileChunkAttempt.create(self.view,offset=numbers[0],byte_count=numbers[1])
            previous=self.span if self.span is not None and self.span.attempt.key==attempt.key else None
        except (ClientError,ValueError,TypeError,KeyError,RecursionError) as exc:
            self._local_error(exc);return
        self._start("chunk",lambda:self.reader.chunk(attempt,previous=previous),operation_key=attempt.key)

    def _local_error(self,error):
        self.phase="INVALID_REQUEST"
        self.state_label.setText(("Прежний фрагмент исторический. " if self.span else "")
                                +ErrorPresentation.from_error(error).heading+" Запрос не отправлен.")
        self._controls()

    def _accepts(self,token):
        return (not self.closed and token==self.active and self.current and token[2]==self._key()
            and (self.history is None or self.history.accepts(token[3])))

    def _done(self,token,value):
        if not self._accepts(token):return
        if self.client.snapshot_cache_info()["generation"]!=token[4]:
            self._failed(token,ClientError("UI_CACHE_INVALIDATED","Контекст отчёта сброшен до принятия ответа."));return
        try:
            if token[0]=="workspace":
                if not isinstance(value,ReportFileOriginal):raise ValueError("original workspace absent")
                value=value.validated()
                if (value.namespace_id!=self.namespace_id or value.source_fingerprint!=self.source_fingerprint
                        or value.artifact.to_dict()!=self.status.to_dict()):raise ValueError("foreign parent/pins")
                self.original=value;self.phase="WORKSPACE_CAPTURED"
                self.state_label.setText("Исходный workspace сохранён. Явно задайте byte budgets; файл ещё не прочитан.")
            elif token[0]=="grant":
                if not isinstance(value,ReportFileGrantPresentation):raise ValueError("grant absent")
                value=value.validated()
                if value.attempt.key!=token[5] or value.attempt.key!=self.grant_attempt.key:raise ValueError("foreign request")
                self.view=value;self.phase="GRANTED_NOT_READ";fill(self.summary,value.rows)
                self.binding.setPlainText(canonical(value.grant.to_dict()))
                self.state_label.setText("Файл отчёта проверен; bytes нового диапазона ещё не запрошены. "
                    + ("Ниже только прежний исторический фрагмент." if self.span else ""))
            else:
                if not isinstance(value,ReportFileSpan):raise ValueError("span absent")
                value=value.validated()
                if value.attempt.key!=token[5] or value.attempt.view.key!=self.view.key:raise ValueError("foreign grant/range")
                self.span=value;self.phase="RECORDED_BYTES";fill(self.summary,value.rows)
                self.text.setPlainText(value.text);self.hex.setPlainText(value.data.hex(" "))
                self.binding.setPlainText(canonical(dict(grant=value.attempt.view.grant.to_dict(),receipt=value.receipt.to_dict())))
                self.state_label.setText("Получены точные bytes целого REPORT." if value.whole_file_verified
                                         else "Получен точный фрагмент REPORT; целый файл этим чтением не подтверждён.")
        except (ClientError,ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            self._failed(token,exc);return
        self.active,self.busy=None,False;self._controls()

    def _failed(self,token,error):
        if not self._accepts(token):return
        self.active,self.busy=None,False
        code=getattr(error,"code",None)
        if self.client.snapshot_cache_info()["generation"]!=token[4]:code="UI_CACHE_INVALIDATED"
        snapshot=getattr(error,"current_snapshot",None)
        recipient_revoked=(code in {"UI_REPORT_FILE_WORKSPACE_CHANGED","UI_INVALID_WORKSPACE_IDENTITY",
            "UI_CACHE_INVALIDATED","WORKSPACE_RECIPIENT_MISMATCH","REPORT_READ_CONTEXT_MISMATCH"}
            or isinstance(error,ClientError) and error.status==409 and isinstance(snapshot,Snapshot)
                and snapshot.resource_id=="platform/workspace")
        if recipient_revoked:
            self.current=False
            self.original=self.grant_attempt=self.view=None
        if code in {"REPORT_READ_FILE_CHANGED","REPORT_READ_NOT_AVAILABLE","REPORT_READ_GRANT_MISMATCH"}:
            self.current=False;self.original=self.grant_attempt=self.view=None
        self.phase="HISTORICAL_ERROR" if self.span else "ERROR"
        self.state_label.setText(("Ниже прежний исторический фрагмент. " if self.span else "")
                                +ErrorPresentation.from_error(error).heading)
        self._controls()

    def closeEvent(self,event):
        self.closed=True;self._cancel();self._controls();super().closeEvent(event)
