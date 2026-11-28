"""Explicit durable administrative source registration; no source/byte worker/import dispatch."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QComboBox,QPushButton,QPlainTextEdit,QTabWidget,QLineEdit
from compass_czi63x.contracts import canonical
from compass_czi63x.records import sha
from compass_czi63x.sources import load_profile
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .platform_panel import label
from .job_attempts_panel import table
from .input_copy_panel import fill_observation
from .cached_source_presentation import CachedSourceDraftPresentation
from .cached_source_expectation_presentation import CachedSourceExpectationPresentation
from .source_command_submission import SourceCommandGateway,SourceSubmissionOutcome
from .source_copy_lineage_presentation import SourceCopyOriginal

class SourceCommandSubmissionPanel(QWidget):
    lineageReady=Signal(object)
    def __init__(self,client,*,namespace_id,expected_fingerprint,profile_root,history=None,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.expected_fingerprint=client,namespace_id,expected_fingerprint
        self.profile_root,self.history=profile_root,history
        self.draft=self.outcome=self.active=None;self.draft_generation=self.draft_history=None
        self.serial=0;self.busy=self.closed=False;self.phase="NOT_CONNECTED"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Черновик не передан. Восстановление записи не разрешает повторную отправку.")
        layout.addWidget(self.state_label)
        layout.addWidget(label("Это только административная декларация PROVISIONAL. Исходная команда и workspace "
            "надёжно сохраняются до первой сети. Source read receipt остаётся null; импорт, CZI/cache bytes, "
            "массивы и workers не запускаются. Неизвестный исход не снимается отсутствием команды в момент запроса."))
        self.submit_button=QPushButton("Сохранить оригинал и зарегистрировать PROVISIONAL декларацию")
        self.submit_button.clicked.connect(self.submit);layout.addWidget(self.submit_button)
        bar=QHBoxLayout();self.environment=QComboBox()
        self.environment.addItem("Выберите среду сохранённой записи",None)
        self.environment.addItem("SYNTHETIC — тестовые данные","SYNTHETIC")
        self.environment.addItem("REAL — реальная декларация, без reader proof","REAL")
        self.environment.currentIndexChanged.connect(self._controls);bar.addWidget(self.environment)
        self.restore_button=QPushButton("Восстановить сохранённый оригинал — без отправки")
        self.restore_button.clicked.connect(self.restore);bar.addWidget(self.restore_button);layout.addLayout(bar)
        archive_bar=QHBoxLayout();self.archive_sha=QLineEdit()
        self.archive_sha.setMaxLength(2**31-1)
        self.archive_sha.setPlaceholderText("Полный SHA256 исходной записи — 64 строчных hex-символа")
        self.archive_sha.textChanged.connect(self._controls);archive_bar.addWidget(self.archive_sha)
        self.archive_button=QPushButton("Открыть принятый архив по точному SHA — без сети")
        self.archive_button.clicked.connect(self.restore_archive);archive_bar.addWidget(self.archive_button)
        layout.addLayout(archive_bar)
        self.archive_input_error=label();layout.addWidget(self.archive_input_error)
        self.lookup_button=QPushButton("Прочитать квитанцию точной исходной команды")
        self.lookup_button.clicked.connect(self.lookup);layout.addWidget(self.lookup_button)
        self.lineage_button=QPushButton("Подтвердить текущий источник для просмотра связи")
        self.lineage_button.clicked.connect(self.capture_lineage);layout.addWidget(self.lineage_button)
        self.finalize_button=QPushButton("Завершить сохранённую запись принятой команды")
        self.finalize_button.clicked.connect(self.finalize);layout.addWidget(self.finalize_button)
        self.tabs=QTabWidget();self.summary=table(["Поле","Сохранённая команда / административный результат"])
        self.raw=QPlainTextEdit();self.raw.setReadOnly(True);self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.receipt_raw=QPlainTextEdit();self.receipt_raw.setReadOnly(True)
        self.receipt_raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.tabs.addTab(self.summary,"Состояние и ограничения");self.tabs.addTab(self.raw,"Полный pre-POST original")
        self.tabs.addTab(self.receipt_raw,"Квитанция / точное readback")
        self.archive_raw=QPlainTextEdit();self.archive_raw.setReadOnly(True)
        self.archive_raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.tabs.addTab(self.archive_raw,"Полный принятый архив — история")
        self.tabs.setMinimumHeight(200)
        self.tabs.setMaximumHeight(320);layout.addWidget(self.tabs);layout.addStretch(1);self._controls()

    def _gateway(self):
        profile=load_profile(self.profile_root,expected_fingerprint=self.expected_fingerprint)
        if profile.project_id!=self.namespace_id:raise ValueError("foreign local source profile")
        return SourceCommandGateway(self.client,profile)

    def _draft_current(self):
        if self.draft is None:return False
        base=self.draft.attempt.base if isinstance(self.draft,CachedSourceExpectationPresentation) else self.draft.attempt
        return (self.client.snapshot_cache_info()["generation"]==self.draft_generation
            and (self.history is None or (self.history.current.project_id==base.original.request.project_id
                and self.history.revision==self.draft_history)))

    def _outcome_current_project(self):
        return self.outcome is not None and (self.history is None or
            self.history.current.project_id==self.outcome.record.data["biological_project_id"])

    def _controls(self,*_):
        allowed=not self.busy and not self.closed and self.profile_root is not None
        archived=self.outcome is not None and self.outcome.state in {
            "ARCHIVED_ACCEPTED_ADMINISTRATIVE_ONLY","RESTORED_ARCHIVED_ADMINISTRATIVE_ONLY"}
        self.submit_button.setEnabled(allowed and self._draft_current() and self.outcome is None)
        self.environment.setEnabled(allowed)
        self.restore_button.setEnabled(allowed and self.environment.currentData() in {"REAL","SYNTHETIC"})
        digest=self.archive_sha.text()
        self.archive_button.setEnabled(bool(allowed and (self.outcome is None or archived)
            and self.environment.currentData() in {"REAL","SYNTHETIC"} and sha(digest)))
        self.archive_sha.setEnabled(allowed)
        self.archive_input_error.setText("" if not digest or sha(digest) else
            "Архив закрыт: требуется полный SHA256 исходной записи (64 строчных hex-символа), без пробелов или сокращения.")
        current=self._outcome_current_project()
        self.lookup_button.setEnabled(allowed and current and not archived)
        accepted=current and self.outcome.receipt is not None and self.outcome.archive_saved
        self.lineage_button.setEnabled(bool(allowed and accepted))
        self.finalize_button.setEnabled(bool(allowed and accepted and not archived))

    def invalidate_draft(self,*_):
        self.draft=None;self.draft_generation=self.draft_history=None
        if not self.busy:
            self.phase="HISTORICAL" if self.outcome else "NOT_CONNECTED"
            self.state_label.setText("Исходный UI-контекст отозван. Сохранённая команда не изменена; повторная отправка закрыта."
                if self.outcome is not None else "Переданный черновик отозван; новой отправки не было.")
        self._controls()

    def navigation_changed(self):self.invalidate_draft()

    def set_draft(self,view):
        if self.busy:return
        if self.outcome is not None and self.outcome.state not in {
            "ARCHIVED_ACCEPTED_ADMINISTRATIVE_ONLY","RESTORED_ARCHIVED_ADMINISTRATIVE_ONLY"}:
            self.state_label.setText("Сначала проверьте исход сохранённой команды; новая команда не заменяет pending original.")
            self._controls();return
        try:
            if not isinstance(view,(CachedSourceDraftPresentation,CachedSourceExpectationPresentation)):
                raise ValueError("complete independent draft required")
            view=type(view).parse(view.draft.to_dict(),attempt=view.attempt)
            base=view.attempt.base if isinstance(view,CachedSourceExpectationPresentation) else view.attempt
            r=base.original.request
            if r.namespace_id!=self.namespace_id or r.source_fingerprint!=self.expected_fingerprint or (
                self.history is not None and self.history.current.project_id!=r.project_id):raise ValueError("foreign project")
            self.draft,self.outcome=view,None;self.draft_generation=self.client.snapshot_cache_info()["generation"]
            self.draft_history=None if self.history is None else self.history.revision
            self.environment.setCurrentIndex(self.environment.findData(r.environment_kind))
            self.phase="DRAFT_NOT_SENT";self.raw.setPlainText(canonical(view.draft.to_dict()));self.receipt_raw.clear();self.archive_raw.clear()
            self.summary.setRowCount(0)
            self.state_label.setText("Полный черновик передан. Ничего не отправлено; регистрация только отдельной явной кнопкой.")
        except Exception as error:
            self.invalidate_draft();self.state_label.setText("Черновик не подтверждён; отправка закрыта.")
            self.state_label.setToolTip(str(error))
        self._controls()

    def _start(self,kind,fn):
        self.serial+=1;history=None if self.history is None else self.history.begin_request("source-command-"+kind)
        token=(kind,self.serial,history,self.client.snapshot_cache_info()["generation"])
        self.active,self.busy=token,True;self.phase="RUNNING_"+kind.upper()
        self.state_label.setText("Выполняется "+{"submit":"одна административная регистрация после durable записи",
            "restore":"чтение сохранённой записи без сети","archive":"чтение точного принятого архива без сети","lookup":"только чтение квитанции без повторной отправки",
            "lineage":"отдельное чтение текущего registry/source inventory","finalize":"проверка accepted archive и завершение записи"}[kind]+"…")
        self._controls()
        # Commands must never enter a replaceable latest-read queue.
        self.calls.submit(token,fn)

    def submit(self):
        self._controls()
        if not self.submit_button.isEnabled():return
        view=self.draft;self._start("submit",lambda:self._gateway().submit_draft(view))

    def restore(self):
        self._controls()
        if not self.restore_button.isEnabled():return
        environment=self.environment.currentData();self._start("restore",lambda:self._gateway().restore(environment))

    def restore_archive(self):
        self._controls()
        if not self.archive_button.isEnabled():return
        environment,digest=self.environment.currentData(),self.archive_sha.text()
        self._start("archive",lambda:self._gateway().restore_archive(environment,digest))

    def lookup(self):
        self._controls()
        if not self.lookup_button.isEnabled():return
        outcome=self.outcome;prior=outcome.observation
        self._start("lookup",lambda:self._gateway().lookup(outcome,prior=prior))

    def capture_lineage(self):
        self._controls()
        if self.lineage_button.isEnabled():
            outcome=self.outcome;self._start("lineage",lambda:self._gateway().lineage_original(outcome))

    def finalize(self):
        self._controls()
        if self.finalize_button.isEnabled():
            outcome=self.outcome;self._start("finalize",lambda:self._gateway().finalize(outcome))

    def _done(self,token,value):
        if token!=self.active or self.closed:return
        current=(self.client.snapshot_cache_info()["generation"]==token[3]
            and (self.history is None or self.history.accepts(token[2])))
        self.active=None;self.busy=False
        if token[0]=="lineage":
            if current and isinstance(value,SourceCopyOriginal):
                self.lineageReady.emit(value);self.state_label.setText("Текущий source context подтверждён для отдельного чтения связи; REPORT ещё не запрошен.")
            else:self.state_label.setText("Ответ текущего контекста исторический; привязка связи не передана.")
        elif value is None:
            self.draft=None;self.outcome=None;self.phase="NO_PENDING_RECORD"
            self.state_label.setText("Сохранённая незавершённая запись не найдена. Это не доказательство отсутствия source.")
        elif isinstance(value,SourceSubmissionOutcome):
            self.draft=None;self.outcome=value;self.phase=value.state
            messages={
                "UNKNOWN":"Исход регистрации неизвестен. Оригинал сохранён; повторная отправка закрыта.",
                "RESTORED_UNKNOWN":"Оригинал восстановлен; исход не подтверждён. Допустимо только явное чтение квитанции.",
                "UNKNOWN_NOT_RECORDED_AT_QUERY":"Команда не записана в момент запроса. Исход остаётся неизвестным; это не source absence и не разрешение повтора.",
                "ACCEPTED_ADMINISTRATIVE_ONLY":"Декларация принята административно. Source PROVISIONAL; read receipt null. Завершение сохранённой записи только явно.",
                "ACCEPTED_ARCHIVE_PENDING":"Административное принятие получено; archive не сохранён. Pending original удерживается, отправка не повторяется.",
                "ARCHIVED_ACCEPTED_ADMINISTRATIVE_ONLY":"Оригинал и административная квитанция сохранены; pending завершён. Import/reader/science не предоставлены.",
                "RESTORED_ARCHIVED_ADMINISTRATIVE_ONLY":"Открыт исторический принятый архив. Текущие workspace/source не проверялись. Source PROVISIONAL; read receipt null. Повторной отправки нет."}
            self.state_label.setText(("Исторический UI-ответ; текущий контекст изменился. " if not current else "")+messages.get(value.state,value.state))
            self.state_label.setToolTip(value.error or "")
            r=value.record;d=r.data
            rows=(("Состояние",value.state),("Проект / source",d["biological_project_id"]+" / "+d["source_revision_id"]),
                ("Исходная команда / CAS",r.command.command_id+" / "+r.command.expected_revision),
                ("Workspace — исходный",r.workspace.revision),("Original record SHA",r.sha256),
                ("Административный receipt","Не подтверждён [null]" if value.receipt is None else value.receipt.new_revision),
                ("Source read receipt","null; source PROVISIONAL / NOT_VERIFIED"),
                ("Import / CZI bytes / worker / science","NOT_GRANTED / NOT_RUN / NOT_RUN / NOT_RUN"),
                ("Автоматический retry / rebase","NOT_PERFORMED"))
            fill_observation(self.summary,rows);self.raw.setPlainText(r.record_json)
            self.archive_raw.setPlainText("NOT_LOADED" if value.archive is None else value.archive.record_json)
            self.receipt_raw.setPlainText(canonical(value.observation.status.to_dict()) if value.observation is not None
                else "NOT_PROVIDED" if value.receipt is None else canonical(value.receipt.body))
        else:
            self.state_label.setText("Неподдержанный ответ; original не заменён, повтор закрыт.");self.draft=None
        self._controls()

    def _failed(self,token,error):
        if token!=self.active or self.closed:return
        self.active=None;self.busy=False;self.draft=None;self.phase="RECOVERY_REQUIRED"
        if token[0]=="archive":
            self.phase="ARCHIVE_READ_FAILED"
            reason=(error.message_ru+" " if isinstance(error,ClientError) else "Принятый архив не подтверждён. ")
            self.state_label.setText(reason+"Существующие original/pending не изменены; отправка не выполнялась.")
        else:
            self.state_label.setText("Операция не подтверждена. Существующая запись сохранена; восстановите original и прочитайте точную квитанцию.")
        self.state_label.setToolTip(str(error));self._controls()

    def closeEvent(self,event):
        self.closed=True;self.draft=None;self._controls();super().closeEvent(event)
