"""Explicit original job/source and bounded recorded page selection for plane reports."""
from PySide6.QtCore import Qt,Signal
from PySide6.QtWidgets import QHBoxLayout,QLineEdit,QPlainTextEdit,QPushButton,QTabWidget,QVBoxLayout,QWidget
from compass_czi63x.contracts import identifier,canonical
from compass_czi63x.records import sha
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.native_plane_report_contract import FORMAT
from .async_calls import AsyncCalls
from .foundation_client import ClientError,Snapshot
from .error_presentation import ErrorPresentation
from .job_attempts_panel import table,fill
from .platform_panel import label
from .native_plane_originals import (NativePlaneOriginalRequest,NativePlaneOriginalReader,
    NativePlaneCapturedJob,NativePlaneCapturedPage)


class NativePlaneOriginalCapturePanel(QWidget):
    originalReady=Signal(object)
    bindingInvalidated=Signal()

    def __init__(self,client,*,namespace_id,source_fingerprint,profile_root=None,history=None,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.source_fingerprint=client,namespace_id,source_fingerprint
        self.profile_root,self.history=profile_root,history
        self.consumer=None
        self.reader=None if profile_root is None else NativePlaneOriginalReader(client,profile_root)
        self.status=self.original=self.page=self.active=None
        self.parent_id=self.source_scope=None
        self.serial=0;self.current=self.busy=self.closed=False;self.phase="NOT_BOUND"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Исходные сведения ещё не прочитаны; report read закрыт.")
        self.project_label=label()
        layout.addWidget(self.state_label);layout.addWidget(self.project_label)
        bar=QHBoxLayout();bar.addWidget(label("Явная source revision"))
        self.source_input=QLineEdit();self.source_input.setMaxLength(2**31-1);bar.addWidget(self.source_input)
        self.source_button=QPushButton("Из выбранной декларации")
        self.source_button.clicked.connect(lambda:self.source_input.setText(self.source_scope or ""));bar.addWidget(self.source_button)
        layout.addLayout(bar)
        bar=QHBoxLayout();bar.addWidget(label("Исходный job ID"))
        self.job_input=QLineEdit();self.job_input.setMaxLength(2**31-1);bar.addWidget(self.job_input)
        self.producer_button=QPushButton("Из записи сохранения")
        self.producer_button.clicked.connect(self.copy_producer);bar.addWidget(self.producer_button);layout.addLayout(bar)
        self.read_job_button=QPushButton("Прочитать исходную задачу и декларацию файла")
        self.read_job_button.clicked.connect(self.read_job);layout.addWidget(self.read_job_button)
        self.tabs=QTabWidget();self.tabs.setMinimumHeight(260);self.tabs.setMaximumHeight(440)
        self.summary=table(["Поле","Независимо прочитанные сведения"]);self.tabs.addTab(self.summary,"Исходная задача")
        attempts=QWidget();part=QVBoxLayout(attempts)
        self.page_label=label("Страница попыток не запрошена; это не пустая история.");part.addWidget(self.page_label)
        bar=QHBoxLayout();bar.addWidget(label("После fence"))
        self.cursor_input=QLineEdit();self.cursor_input.setMaxLength(2**31-1);bar.addWidget(self.cursor_input)
        bar.addWidget(label("Лимит (1–100)"))
        self.limit_input=QLineEdit();self.limit_input.setMaxLength(2**31-1);bar.addWidget(self.limit_input)
        self.read_page_button=QPushButton("Прочитать одну страницу");self.read_page_button.clicked.connect(self.read_page);bar.addWidget(self.read_page_button)
        self.next_button=QPushButton("Следующая страница — явно");self.next_button.clicked.connect(self.next_page);bar.addWidget(self.next_button)
        part.addLayout(bar)
        self.attempts=table(["Fence","Attempt ID","Записанное состояние","Старт подтверждён","Terminal exit","Producer артефакта"])
        self.attempts.itemSelectionChanged.connect(self._controls);part.addWidget(self.attempts)
        self.bind_button=QPushButton("Связать выбранную попытку и открыть просмотр отчёта")
        self.bind_button.clicked.connect(self.bind_selected);part.addWidget(self.bind_button)
        self.tabs.addTab(attempts,"Записанные попытки")
        self.raw=QPlainTextEdit();self.raw.setReadOnly(True);self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.tabs.addTab(self.raw,"Полные исходные сведения")
        layout.addWidget(self.tabs)
        layout.addWidget(label(
            "Метаданные читаются из отдельных job/spec, source registry, profile и workspace запросов. "
            "Оригиналы не извлекаются из payload отчёта. Страница ограничена; выбранная попытка должна совпасть "
            "с producer/fence артефакта. Текущие CZI bytes, процесс, caps и научная квалификация не перепроверяются."))
        layout.addStretch(1)
        self.source_input.textChanged.connect(self._original_changed)
        self.job_input.textChanged.connect(self._original_changed)
        self.cursor_input.textChanged.connect(self._page_changed);self.limit_input.textChanged.connect(self._page_changed)
        self._controls()

    def _project(self):
        return None if self.history is None else self.history.current.project_id
    def _key(self):
        return (self.namespace_id,self.source_fingerprint,self._project(),self.source_scope,self.parent_id,
            None if self.status is None else hash_value(self.status.to_dict()),self.job_input.text(),self.source_input.text())
    def _cancel(self):
        self.serial+=1;self.active=None;self.busy=False;self.calls.discard_pending_reads()
    def _drop_page(self):
        self.page=None;self.attempts.clearSelection();self.attempts.setRowCount(0)
        self.page_label.setText("Страница попыток не запрошена; это не пустая история.")
    def _drop_original(self):
        self.original=None;self._drop_page();self.summary.setRowCount(0);self.raw.clear()
        self.bindingInvalidated.emit()
    def clear(self):
        self._cancel();self.current=False;self.status=None;self.parent_id=None;self._drop_original()
        for edit in (self.source_input,self.job_input,self.cursor_input,self.limit_input):edit.clear()
        self.phase="NOT_BOUND";self.state_label.setText("Выберите принятый plane REPORT и проект; исходные сведения не прочитаны.")
        self._controls()
    def navigation_changed(self):
        self._cancel();self.current=False;self._drop_original()
        self.phase="CONTEXT_UNCONFIRMED";self.state_label.setText("Навигационный контекст изменился; обновите выбранный артефакт.")
        self._controls()
    def set_source_scope(self,source_id):
        if source_id!=self.source_scope:self.clear();self.source_scope=source_id
        self._controls()
    def begin_parent(self,artifact_id):
        self._cancel();self.current=False
        if artifact_id!=self.parent_id:self.clear();self.parent_id=artifact_id
        else:self._drop_original()
        self.state_label.setText("Состояние артефакта перечитывается; новые исходные сведения не принимаются.")
        self._controls()
    def bind_parent(self,status):
        self._cancel()
        try:
            if not isinstance(status,ArtifactStorageStatus):raise ValueError("parent missing")
            status=ArtifactStorageStatus.from_dict(status.to_dict());a=status.to_dict()
            if self.parent_id!=a["spec"]["metadata"]["id"]:
                self.clear();self.parent_id=a["spec"]["metadata"]["id"]
            if self.status is None or self.status.to_dict()!=a:self._drop_original()
            self.status=status
            self.current=(a["state"]=="COMMITTED" and a["reason_code"] is None
                and a["spec"]["metadata"]["role"]=="REPORT" and a["spec"]["metadata"]["format"]==FORMAT and a["job_id"] is not None)
            self.phase="ORIGINALS_NOT_READ" if self.current else "UNSUPPORTED_PARENT"
            self.state_label.setText("Выбран plane REPORT. Job/source/page/attempt нужно указать явно."
                if self.current else "Состояние, producer или формат не предоставляет исходную plane-привязку.")
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError):
            self.current=False;self._drop_original();self.phase="INVALID_PARENT"
        self._controls()

    def _cursor(self):
        values=(self.cursor_input.text(),self.limit_input.text())
        if len(values[0])>19 or len(values[1])>3:return None
        if not all(v and v.isascii() and v.isdecimal() for v in values):return None
        a,n=map(int,values)
        return (a,n) if a<=2**63-1 and 1<=n<=100 else None
    def _selected(self):
        row=self.attempts.currentRow()
        item=self.attempts.item(row,0) if row>=0 else None
        return None if item is None or not item.isSelected() else item.data(Qt.ItemDataRole.UserRole)
    def _controls(self,*_):
        project=self._project()
        self.project_label.setText("Выбранный проект: "+str(project) if project is not None
            else "Проект не выбран. Выберите зарегистрированный проект в интерфейсе.")
        available=bool(self.current and not self.busy and not self.closed and self.reader is not None
            and identifier(project) and identifier(self.namespace_id) and sha(self.source_fingerprint))
        source=self.source_input.text();job=self.job_input.text()
        valid=identifier(source) and identifier(job) and len(job)<=256 and (self.source_scope is None or source==self.source_scope)
        self.read_job_button.setEnabled(bool(available and valid))
        self.source_button.setEnabled(bool(available and self.source_scope is not None))
        self.producer_button.setEnabled(bool(available and self.status is not None))
        self.read_page_button.setEnabled(bool(available and self.original is not None and self._cursor() is not None))
        self.next_button.setEnabled(bool(available and self.page is not None and self.page.page.to_dict()["has_more"]))
        selected=self._selected();a=None if self.status is None else self.status.to_dict()
        selected_row=next((r for r in self.page.page.to_dict()["attempts"] if
            (r["attempt_id"],r["fencing_token"])==selected),None) if self.page is not None else None
        self.bind_button.setEnabled(bool(available and selected_row is not None and selected_row["started_confirmed"]
            and a is not None and selected==(a["attempt_id"],a["fencing_token"])))
        for edit in (self.source_input,self.job_input,self.cursor_input,self.limit_input):edit.setReadOnly(self.busy or self.closed)
    def _original_changed(self,*_):
        self._cancel();self._drop_original();self.phase="ORIGINALS_NOT_READ"
        self.state_label.setText("Job ID длиннее допустимых 256 символов. Значение сохранено полностью; чтение закрыто."
            if len(self.job_input.text())>256 else
            "Job/source изменены. Прежняя привязка отозвана; прочитайте исходные сведения заново.")
        self._controls()
    def _page_changed(self,*_):
        self._cancel();self._drop_page();self.bindingInvalidated.emit();self.phase="PAGE_NOT_READ"
        invalid=bool(self.cursor_input.text() and self.limit_input.text() and self._cursor() is None)
        if invalid:self.phase="INVALID_PAGE_INPUT"
        self.state_label.setText("Cursor/limit вне границ: cursor 0..2**63-1, limit 1..100. "
            "Полные значения сохранены; запрос страницы закрыт."
            if invalid else "Cursor/limit изменены. Привязка попытки отозвана; запросите одну страницу заново.")
        self._controls()
    def copy_producer(self):
        if self.status is not None:self.job_input.setText(self.status.to_dict()["job_id"] or "")

    def _start(self,kind,key,function):
        self.serial+=1;history=None if self.history is None else self.history.begin_request("native-plane-original-capture")
        token=(kind,self.serial,self._key(),history,self.client.snapshot_cache_info()["generation"],key)
        self.active,self.busy,self.phase=token,True,"READING_"+kind.upper()
        self.state_label.setText("Чтение независимых metadata-сведений… Прежняя привязка не используется.")
        self._controls();self.calls.submit_latest(token,function)
    def read_job(self):
        self._controls()
        if not self.read_job_button.isEnabled():return
        try:
            request=NativePlaneOriginalRequest.capture(namespace_id=self.namespace_id,source_fingerprint=self.source_fingerprint,
                project_id=self._project(),source_revision_id=self.source_input.text(),job_id=self.job_input.text(),artifact=self.status)
        except (ClientError,ValueError,TypeError,KeyError) as exc:self._error(exc);return
        self._drop_original();self._start("job",request.key,lambda:self.reader.job(request))
    def read_page(self):
        self._controls()
        if not self.read_page_button.isEnabled():return
        original=self.original;cursor,limit=self._cursor()
        self._drop_page();self.bindingInvalidated.emit()
        self._start("page",(original.key,cursor,limit),lambda:self.reader.page(original,after_fence=cursor,limit=limit))
    def next_page(self):
        self._controls()
        if not self.next_button.isEnabled():return
        cursor=self.page.page.to_dict()["next_after_fence"]
        self.cursor_input.setText(str(cursor));self.read_page()
    def _accepts(self,token):
        return (not self.closed and self.current and token==self.active and token[2]==self._key()
            and (self.history is None or self.history.accepts(token[3])))
    def _done(self,token,value):
        if not self._accepts(token):return
        if self.client.snapshot_cache_info()["generation"]!=token[4]:
            self._failed(token,ClientError("UI_CACHE_INVALIDATED","Контекст исходных сведений сброшен."));return
        try:
            if token[0]=="job":
                if not isinstance(value,NativePlaneCapturedJob):raise ValueError("original job missing")
                value=value.validated()
                if value.request.key!=token[5]:raise ValueError("foreign original request")
                self.original=value;fill(self.summary,value.rows);self.phase="JOB_SOURCE_CAPTURED"
                self.raw.setPlainText(canonical(dict(job=value.job.to_dict(),source=value.context.source.to_dict(),
                    plan=value.plan.to_dict(),workspace=value.context.workspace.to_dict())))
                self.state_label.setText("Исходные задача и декларация прочитаны. Явно запросите страницу и выберите producer attempt.")
            else:
                if not isinstance(value,NativePlaneCapturedPage):raise ValueError("original page missing")
                value=value.validated()
                if (value.original.key,value.after_fence,value.limit)!=token[5]:raise ValueError("foreign page")
                self.page=value;data=value.page.to_dict();a=value.original.request.artifact.to_dict()
                rows=[(r["fencing_token"],r["attempt_id"],r["state"],r["started_confirmed"],
                    "UNKNOWN — terminal отсутствует" if r["terminal_receipt"] is None else r["terminal_receipt"]["exit_code"],
                    (r["attempt_id"],r["fencing_token"])==(a["attempt_id"],a["fencing_token"])) for r in data["attempts"]]
                fill(self.attempts,rows)
                for row,r in enumerate(data["attempts"]):
                    self.attempts.item(row,0).setData(Qt.ItemDataRole.UserRole,(r["attempt_id"],r["fencing_token"]))
                self.attempts.clearSelection()
                self.page_label.setText(f"После fence {value.after_fence}; лимит {value.limit}; получено {len(rows)}; has_more={data['has_more']}. "
                    +"Пустая страница не означает отсутствия попыток вне страницы. Записанный current pointer: "+str(data["current_attempt_id"]))
                self.raw.setPlainText(canonical(dict(job=value.original.job.to_dict(),source=value.original.context.source.to_dict(),
                    plan=value.original.plan.to_dict(),page=data)))
                self.phase="PAGE_NOT_SELECTED";self.state_label.setText("Страница прочитана. Выберите producer attempt/fence артефакта; строка не выбирается автоматически.")
        except (ClientError,ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:self._failed(token,exc);return
        self.active,self.busy=None,False;self._controls()
    def bind_selected(self):
        self._controls()
        if not self.bind_button.isEnabled():return
        try:
            aid,fence=self._selected();original=self.page.bind_selected(attempt_id=aid,fencing_token=fence)
            if self.consumer is not None:self.consumer(original)
            self.originalReady.emit(original)
            self.phase="ORIGINAL_BOUND";self.state_label.setText("Исходные сведения переданы в просмотр. GET отчёта ещё не выполнялся.")
        except (ClientError,ValueError,TypeError,KeyError,RecursionError) as exc:self._error(exc)
    def _error(self,error):
        self.phase="ERROR";self.state_label.setText(ErrorPresentation.from_error(error).heading);self._controls()
    def _failed(self,token,error):
        if not self._accepts(token):return
        self.active,self.busy=None,False
        snapshot=getattr(error,"current_snapshot",None)
        if (getattr(error,"code",None) in {"UI_NATIVE_PLANE_WORKSPACE_CHANGED","UI_INVALID_WORKSPACE_IDENTITY","UI_CACHE_INVALIDATED"}
                or isinstance(error,ClientError) and error.status==409 and isinstance(snapshot,Snapshot)
                    and snapshot.resource_id=="platform/workspace"):
            self.current=False
        self._drop_original();self._error(error)
    def closeEvent(self,event):
        self.closed=True;self._cancel();self._controls();super().closeEvent(event)
