"""Pure provisional source-declaration form; no filesystem/HTTP/registry submission."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget,QVBoxLayout,QGridLayout,QLineEdit,QPushButton,QPlainTextEdit,QTabWidget,QHeaderView,QCheckBox
from compass_czi63x.cached_source_declaration import CachedSourceDeclarationRequest
from compass_czi63x.contracts import canonical
from compass_czi63x.cached_source_expectation import CachedSourceHashExpectationRequest
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .platform_panel import label
from .job_attempts_panel import table
from .input_copy_panel import fill_observation
from .input_copy_location_presentation import CopyLocationOriginal,CopyLocationPresentation
from .cached_source_presentation import CachedSourceDraftAttempt,CachedSourceDraftPresentation
from .cached_source_expectation_presentation import CachedSourceExpectationAttempt,CachedSourceExpectationPresentation


class CachedSourceDeclarationPanel(QWidget):
    draftInvalidated=Signal()
    submissionRequested=Signal(object)
    def __init__(self,client,*,namespace_id,expected_fingerprint,history=None,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.expected_fingerprint=client,namespace_id,expected_fingerprint
        self.history=history
        self.original=self.location=self.view=self.active=None
        self.basis_generation=self.basis_history=None
        self.serial=0;self.busy=self.closed=False;self.phase="NOT_BOUND"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Записанное наблюдение не передано; источник и reader не выбраны.")
        layout.addWidget(self.state_label)
        self.original_label=label();layout.addWidget(self.original_label)
        layout.addWidget(label("Строится только предварительная декларация, без сети и файловых обращений. "
            "Записанное место, workspace и registry CAS не перепроверяются. Исторический hash копии не становится "
            "текущим proof. Без отдельного выбора source hash null; read receipt всегда null. Reader только предполагаемый. "
            "Здесь строится только черновик; административная регистрация — отдельный явный шаг. "
            "Регистрация не запускает импорт, reader или workers."))
        grid=QGridLayout();self.inputs={}
        fields=(("source_revision_id","ID новой source revision"),("source_registry_id","ID реестра источников"),
            ("reader_name","Предполагаемый reader"),("reader_version","Версия reader"),
            ("expected_registry_revision","Registry CAS — явно"),("command_id","ID команды — явно"))
        for i,(key,title) in enumerate(fields):
            row,col=divmod(i,2);grid.addWidget(label(title),row,col*2)
            edit=QLineEdit();edit.setMaxLength(2**31-1);self.inputs[key]=edit
            grid.addWidget(edit,row,col*2+1)
        layout.addLayout(grid)
        self.expectation_opt_in=QCheckBox("Явно задать исторический ожидаемый SHA для будущего сравнения")
        layout.addWidget(self.expectation_opt_in)
        self.expected_hash=QLineEdit();self.expected_hash.setMaxLength(2**31-1)
        self.expected_hash.setAccessibleName("Явный ожидаемый SHA — не проверка текущих байтов")
        layout.addWidget(self.expected_hash)
        self.hash_hint=label("Ожидаемый SHA не выбран; автоматической подстановки нет.")
        layout.addWidget(self.hash_hint)
        layout.addWidget(label("Причина декларации — явно"))
        self.reason=QPlainTextEdit();self.reason.setFixedHeight(60)
        layout.addWidget(self.reason)
        self.build_button=QPushButton("Построить предварительную декларацию — без отправки")
        self.build_button.clicked.connect(self.build);layout.addWidget(self.build_button)
        self.submission_button=QPushButton("Передать черновик к регистрации — без отправки")
        self.submission_button.clicked.connect(self.request_submission);layout.addWidget(self.submission_button)
        self.tabs=QTabWidget();self.tabs.setMinimumHeight(210);self.tabs.setMaximumHeight(320)
        self.table=table(["Поле","Предварительная декларация"])
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeMode.Stretch)
        self.raw=QPlainTextEdit();self.raw.setReadOnly(True)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.provenance=QPlainTextEdit();self.provenance.setReadOnly(True)
        self.provenance.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.tabs.addTab(self.table,"Предварительный источник")
        self.tabs.addTab(self.provenance,"Полное происхождение")
        self.tabs.addTab(self.raw,"Полный черновик")
        layout.addWidget(self.tabs);layout.addStretch(1)
        for edit in self.inputs.values():edit.textChanged.connect(self._changed)
        self.reason.textChanged.connect(self._changed)
        self.expectation_opt_in.toggled.connect(self._changed)
        self.expected_hash.textChanged.connect(self._changed)
        self._controls()

    def _current(self):
        return (self.original is not None and self.location is not None
            and self.client.snapshot_cache_info()["generation"]==self.basis_generation
            and (self.history is None or (
                self.history.current.project_id==self.original.request.project_id
                and self.history.revision==self.basis_history)))

    def _controls(self):
        current=self._current()
        self.build_button.setEnabled(not self.closed and not self.busy and current
            and all(e.text() for e in self.inputs.values()) and bool(self.reason.toPlainText())
            and (not self.expectation_opt_in.isChecked() or bool(self.expected_hash.text())))
        valid_view=False
        if current and self.view is not None and self.phase=="PROVISIONAL_NOT_SUBMITTED":
            try:valid_view=self.view.attempt.key==self._attempt().key
            except (ClientError,ValueError,TypeError,KeyError,RecursionError):pass
        self.submission_button.setEnabled(not self.closed and not self.busy and valid_view)
        for edit in self.inputs.values():edit.setReadOnly(self.closed or self.busy)
        self.reason.setReadOnly(self.closed or self.busy)
        self.expectation_opt_in.setEnabled(not self.closed and not self.busy)
        self.expected_hash.setEnabled(self.expectation_opt_in.isChecked() and not self.closed and not self.busy)
        if self.original is not None and not current:
            self.state_label.setText(("Прежняя декларация историческая. " if self.view else "")
                +"UI-контекст изменился; передайте записанное наблюдение заново.")

    def clear(self,message="Исходная привязка отозвана; требуется явная передача записанного наблюдения."):
        self.draftInvalidated.emit()
        self.serial+=1;self.active=self.original=self.location=None;self.busy=False
        self.basis_generation=self.basis_history=None;self.calls.discard_pending_reads()
        for edit in self.inputs.values():
            edit.blockSignals(True);edit.clear();edit.blockSignals(False)
        self.reason.blockSignals(True);self.reason.clear();self.reason.blockSignals(False)
        self.expectation_opt_in.blockSignals(True);self.expectation_opt_in.setChecked(False);self.expectation_opt_in.blockSignals(False)
        self.expected_hash.blockSignals(True);self.expected_hash.clear();self.expected_hash.blockSignals(False)
        self.hash_hint.setText("Ожидаемый SHA не выбран; автоматической подстановки нет.")
        self.original_label.clear();self.phase="HISTORICAL" if self.view else "NOT_BOUND"
        self.state_label.setText(("Прежняя декларация историческая. " if self.view else "")+message)
        self._controls()

    def set_original(self,original,location):
        self.clear()
        try:
            if not isinstance(original,CopyLocationOriginal) or not isinstance(location,CopyLocationPresentation):
                raise ValueError("independent original and recorded location required")
            original=original.validated();location=CopyLocationPresentation.parse(location.snapshot,original=original)
            if (original.request.namespace_id!=self.namespace_id or original.request.source_fingerprint!=self.expected_fingerprint
                or self.history is not None and self.history.current.project_id!=original.request.project_id):
                raise ValueError("foreign source-declaration recipient")
            self.original,self.location=original,location
            self.basis_generation=self.client.snapshot_cache_info()["generation"]
            self.basis_history=None if self.history is None else self.history.revision
            self.phase="FIELDS_NOT_PROVIDED"
            self.hash_hint.setText("Историческое значение copy REPORT (не текущий proof): "
                +location.location.to_dict()["expected_content_sha256"]+" · ввод только явно.")
            self.original_label.setText("Записанный locator: "+location.location.to_dict()["location"]["absolute_path"]
                +" · "+location.snapshot.revision)
            self.state_label.setText(("Прежняя декларация историческая. " if self.view else "")
                +"Записанное наблюдение сохранено; новые ID, reader, CAS и причину задайте явно.")
        except (ClientError,ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            self.phase="INVALID_ORIGINAL"
            self.state_label.setText(("Прежняя декларация историческая. " if self.view else "")
                +"Исходное наблюдение не подтверждено; построение закрыто.")
            self.state_label.setToolTip(str(error))
        self._controls()

    def _changed(self,*_):
        self.draftInvalidated.emit()
        self.serial+=1;self.active=None;self.busy=False;self.calls.discard_pending_reads()
        self.phase="HISTORICAL_FORM" if self.view else "FIELDS_NOT_PROVIDED"
        self.state_label.setText(("Прежняя декларация историческая. " if self.view else "")
            +"Поля изменены; новая декларация не построена.")
        self._controls()

    def _attempt(self):
        values={k:e.text() for k,e in self.inputs.items()}
        request=CachedSourceDeclarationRequest.from_dict({
            "schema_version":"cached-source-declaration-request/1",
            "copy_task":self.original.task.to_dict(),"location_request":self.original.location_request.to_dict(),
            "location":self.location.location.to_dict(),"biological_project_id":self.original.request.project_id,
            "expected_registry_revision":values["expected_registry_revision"],
            "source_revision_id":values["source_revision_id"],"source_registry_id":values["source_registry_id"],
            "intended_reader":{"name":values["reader_name"],"version":values["reader_version"]},
            "command_id":values["command_id"],"reason":self.reason.toPlainText()})
        base=CachedSourceDraftAttempt.capture(original=self.original,location=self.location,request=request)
        if not self.expectation_opt_in.isChecked():return base
        expectation=CachedSourceHashExpectationRequest.from_dict({
            "schema_version":"cached-source-hash-expectation-request/1",
            "declaration_request":request.to_dict(),"declared_expected_sha256":self.expected_hash.text()})
        return CachedSourceExpectationAttempt.capture(base=base,request=expectation)

    def request_submission(self):
        self._controls()
        if self.submission_button.isEnabled():self.submissionRequested.emit(self.view)

    def build(self):
        self._controls()
        if not self.build_button.isEnabled():return
        try:attempt=self._attempt()
        except (ClientError,ValueError,TypeError,KeyError,RecursionError) as error:
            self.phase="INVALID_REQUEST"
            self.state_label.setText(("Прежняя декларация историческая. " if self.view else "")
                +"Параметры или полный размер происхождения недопустимы; ничего не отправлено.")
            self.state_label.setToolTip(str(error));return
        self.serial+=1;history=None if self.history is None else self.history.begin_request("cached-source-draft")
        token=(self.serial,attempt.key,history,self.client.snapshot_cache_info()["generation"])
        self.active,self.busy,self.phase=token,True,"BUILDING_PURE_DRAFT"
        self.state_label.setText("Построение только metadata-черновика; сеть и файлы не читаются…")
        presenter=(CachedSourceExpectationPresentation if isinstance(attempt,CachedSourceExpectationAttempt)
            else CachedSourceDraftPresentation)
        self._controls();self.calls.submit_latest(token,lambda:presenter.build(attempt))

    def _accepts(self,token):
        return (not self.closed and token==self.active and self._current()
            and (self.history is None or self.history.accepts(token[2])))

    def _done(self,token,value):
        if not self._accepts(token):
            if token==self.active and not self.closed:
                self._failed_context(token)
            return
        try:
            attempt=self._attempt()
            presenter=(CachedSourceExpectationPresentation if isinstance(attempt,CachedSourceExpectationAttempt)
                else CachedSourceDraftPresentation)
            if not isinstance(value,presenter) or value.attempt.key!=token[1]:
                raise ValueError("foreign pure result")
            value=presenter.parse(value.draft.to_dict(),attempt=attempt)
        except (ClientError,ValueError,TypeError,KeyError) as error:self._failed(token,error);return
        self.active,self.busy,self.view,self.phase=None,False,value,"PROVISIONAL_NOT_SUBMITTED"
        fill_observation(self.table,value.rows)
        self.raw.setPlainText(canonical(value.draft.to_dict()));self.provenance.setPlainText(value.provenance_text)
        self.state_label.setText("Предварительная декларация построена [PROVISIONAL / NOT_SUBMITTED]. "
            +("Ожидаемый SHA заявлен явно, текущие байты NOT_RUN; read receipt null; импорт NOT_GRANTED."
                if isinstance(value,CachedSourceExpectationPresentation) else
                "Source hash и read receipt null; импорт NOT_GRANTED."))
        self._controls()

    def _failed_context(self,token):
        self.active,self.busy=None,False
        self.clear("UI-контекст изменился; нужен новый явный original.")
        self.phase="HISTORICAL_ERROR" if self.view else "ERROR"

    def _failed(self,token,error):
        if token!=self.active or self.closed:return
        if not self._current():self._failed_context(token);return
        self.active,self.busy=None,False
        self.phase="HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText(("Прежняя декларация историческая. " if self.view else "")
            +"Черновик отклонён; происхождение не усечено, отправки не было.")
        self.state_label.setToolTip(str(error));self._controls()

    def closeEvent(self,event):
        self.closed=True;self.clear();super().closeEvent(event)
